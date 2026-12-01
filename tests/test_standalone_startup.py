"""真实子进程启动三后端；仅模型网关使用本测试显式模拟，不调用外部模型。"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time
from urllib.request import ProxyHandler, Request, build_opener

from scripts.bootstrap_local import initialize, load_environment
from scripts.local_dev import healthy

PROJECT = Path(__file__).resolve().parents[1]


def free_ports(count):
    sockets = [socket.socket() for _ in range(count)]
    try:
        for item in sockets:
            item.bind(('127.0.0.1', 0))
        return [item.getsockname()[1] for item in sockets]
    finally:
        for item in sockets:
            item.close()


def test_fresh_runtime_starts_without_parent_projects_or_existing_catalog(tmp_path):
    class ModelFixture(BaseHTTPRequestHandler):
        calls = 0
        def log_message(self, *_): pass
        def do_POST(self):
            assert self.path == '/v1/embeddings'
            payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            type(self).calls += len(payload['input'])
            response = {'model': payload['model'], 'data': [
                {'index': i, 'embedding': [1., .1, .2, .3]} for i, _ in enumerate(payload['input'])
            ], 'usage': {'prompt_tokens': 1, 'total_tokens': 1}}
            raw = json.dumps(response).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    model = ThreadingHTTPServer(('127.0.0.1', 0), ModelFixture)
    thread = threading.Thread(target=model.serve_forever, daemon=True)
    thread.start()
    runtime = tmp_path / '独立运行目录'
    initialize(PROJECT, demo=True, runtime_dir=runtime)
    api_port, commerce_port, knowledge_port = free_ports(3)
    url = f'http://127.0.0.1:{model.server_port}/v1'
    env = dict(os.environ, PYTHONUTF8='1', LLM_API_KEY='test-fixture-only', LLM_BASE_URL=url,
               LLM_MODEL='qwen3-max', LLM_FALLBACK_MODEL='', EMBEDDING_BASE_URL=url,
               EMBEDDING_API_KEY='test-fixture-only', EMBEDDING_MODEL='test-embedding',
               EMBEDDING_VERSION='', EMBEDDING_DIM='4', RERANKER_MODE='disabled',
               RERANKER_BASE_URL='', RERANKER_MODEL='', KNOWLEDGE_MODEL_URL='',
               TAVILY_API_KEY='', AUTOMATION_WORKER_MODE='off', LANGFUSE_BASE_URL='',
               LANGFUSE_PUBLIC_KEY='', LANGFUSE_SECRET_KEY='', OTEL_EXPORTER_OTLP_ENDPOINT='')
    # 不继承宿主模型配置目录或模块搜索路径，商品从安装包中读取。
    env.pop('PYTHONPATH', None)
    log_path = tmp_path / 'launcher.log'
    process = None
    try:
        with log_path.open('wb') as log:
            options = {'creationflags': subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == 'nt' else {}
            process = subprocess.Popen([sys.executable, 'scripts/dev.py', 'start', '--runtime-dir', str(runtime),
                '--port', str(api_port), '--commerce-port', str(commerce_port), '--knowledge-port', str(knowledge_port),
                '--startup-timeout', '90'], cwd=PROJECT, env=env, stdout=log, stderr=subprocess.STDOUT, **options)
            deadline = time.monotonic() + 100
            while process.poll() is None and not healthy(api_port, '/health') and time.monotonic() < deadline:
                time.sleep(.25)
            evidence = log_path.read_text(encoding='utf-8')
            for path in (runtime / 'logs').glob('*.log'):
                evidence += '\n' + path.read_text(encoding='utf-8', errors='replace')[-9000:]
            assert process.poll() is None and healthy(api_port, '/health'), evidence
            assert healthy(commerce_port, '/v1/health')
            assert healthy(knowledge_port, '/health')
            assert ModelFixture.calls == 12, '必须实际完成演示商品向量写入，不能只验证降级健康'
            local = load_environment(PROJECT, runtime_dir=runtime)
            request = Request(f'http://127.0.0.1:{knowledge_port}/v1/search',
                data=json.dumps({'query': '背包'}).encode(),
                headers={'Content-Type': 'application/json', 'X-Tenant-ID': 'default',
                         'Authorization': 'Bearer ' + local['KNOWLEDGE_BUYER_TOKEN']})
            with build_opener(ProxyHandler({})).open(request) as reply:
                assert reply.status == 200
                assert json.load(reply)['items'] == []
            with build_opener(ProxyHandler({})).open(f'http://127.0.0.1:{api_port}/commerce/orders?buyer_id=pao-coder') as reply:
                assert reply.status == 200
                assert json.load(reply)['orders'] == []
    finally:
        if process and process.poll() is None:
            # Windows 的 terminate 不分发 SIGTERM；用 CTRL_BREAK 走同一清理路径。
            if os.name == 'nt':
                import signal
                process.send_signal(signal.CTRL_BREAK_EVENT)
            else:
                process.terminate()
            process.wait(timeout=25)
        model.shutdown()
        model.server_close()
        thread.join(timeout=3)
    assert not healthy(api_port, '/health')
    assert not healthy(commerce_port, '/v1/health')
    assert not healthy(knowledge_port, '/health')
