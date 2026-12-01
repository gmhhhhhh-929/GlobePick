"""独立 clone 的本地启动器；子服务共用一份中央交易库。"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import time
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener

PROJECT = Path(__file__).resolve().parents[1]


def environment(project: Path, *, external: bool = False, runtime_dir: Path | None = None) -> dict[str, str]:
    try:
        from dotenv import dotenv_values
    except ImportError:
        raise RuntimeError("依赖尚未安装，请执行 uv sync --frozen --extra local") from None
    env = {k: v for k, v in dotenv_values(project / '.env').items() if v is not None}
    # 与宿主 LangfuseConfig 一致，保留原文以便拒绝变量引用，不能先展开其它密钥。
    raw = dotenv_values(project / '.env', interpolate=False)
    for name in ('LANGFUSE_BASE_URL', 'LANGFUSE_PUBLIC_KEY', 'LANGFUSE_SECRET_KEY'):
        if raw.get(name) is not None:
            env[name] = raw[name]
    env.update(os.environ)
    env['PYTHONUTF8'] = '1'
    env['PYTHONUNBUFFERED'] = '1'
    if not external:
        from scripts.bootstrap_local import load_environment
        env.update(load_environment(project, runtime_dir=runtime_dir))
        # 演示进程只使用自己的宿主状态，不接管旧会话、共享向量或 Redis。
        data = Path(env['DATA_DIR'])
        env.update(DATABASE_URL='sqlite+aiosqlite:///' + (data / 'globex.db').as_posix(),
                   AGENT_SHARED_CATALOG_URL='', QDRANT_URL='', REDIS_URL='',
                   QUEUE_ENABLED='0', PROMPT_PIN_VERSION='')
    return env


def preflight(project: Path, env: dict[str, str], *, external: bool = False) -> list[str]:
    problems = []
    for package in ('commerce', 'knowledge', 'uvicorn', 'agentscope', 'agent_core'):
        if importlib.util.find_spec(package) is None:
            problems.append(f'缺少 Python 包 {package}；执行 uv sync --frozen --extra local')
    for name in ('LLM_BASE_URL', 'LLM_API_KEY', 'LLM_MODEL', 'COMMERCE_SERVICE_URL',
                 'COMMERCE_BUYER_TOKEN', 'KNOWLEDGE_SERVICE_URL', 'KNOWLEDGE_BUYER_TOKEN'):
        if not env.get(name, '').strip():
            problems.append(f'缺少 {name}；请填写后端 .env 或进程环境')
    for name in ('LLM_BASE_URL', 'COMMERCE_SERVICE_URL', 'KNOWLEDGE_SERVICE_URL'):
        if env.get(name) and not env[name].startswith(('https://', 'http://')):
            problems.append(f'{name} 必须是 http(s) 地址')
    if not external:
        catalog = Path(env.get('GLOBEX_CATALOG_PATH', ''))
        if not catalog.is_file():
            problems.append('演示商品目录缺失；请检查 runtime/local，不要覆盖已有交易库')
        if not Path(env.get('COMMERCE_DB_PATH', '')).is_file():
            problems.append('本地中央库缺失；先执行 uv run python scripts/dev.py init --demo')
    return problems


def service_specs(env: dict[str, str], *, external: bool, port: int,
                  commerce_port: int, knowledge_port: int) -> list[tuple[str, int, str, list[str]]]:
    python = sys.executable
    specs = []
    if not external:
        specs += [
            ('commerce', commerce_port, '/v1/health', [python, '-m', 'commerce', '--port', str(commerce_port)]),
            ('knowledge', knowledge_port, '/health', [python, '-m', 'knowledge', '--port', str(knowledge_port)]),
        ]
    specs.append(('globex', port, '/health', [python, '-m', 'uvicorn', 'app.presentation.server:app',
                                          '--host', '127.0.0.1', '--port', str(port)]))
    return specs


def healthy(port: int, path: str) -> bool:
    try:
        # 本机健康检查不经过环境代理。
        with build_opener(ProxyHandler({})).open(f'http://127.0.0.1:{port}{path}', timeout=2) as reply:
            return reply.status == 200 and json.load(reply).get('status') == 'ok'
    except (OSError, ValueError, URLError):
        return False


def check_ports(specs) -> None:
    for name, port, _, _ in specs:
        with socket.socket() as probe:
            try:
                probe.bind(('127.0.0.1', port))
            except OSError:
                raise RuntimeError(f'{name} 端口 {port} 已占用；请先停止对应实例，启动器不会接管或结束其它进程') from None


def child_environment(env: dict[str, str], service: str) -> dict[str, str]:
    """服务只收到所属角色的网关令牌；买家进程不持有商家或知识管理员身份。"""
    from scripts.bootstrap_local import TOKEN_NAMES
    allowed = {
        'commerce': {'COMMERCE_BUYER_TOKEN', 'COMMERCE_MERCHANT_TOKEN'},
        'knowledge': {'KNOWLEDGE_BUYER_TOKEN', 'KNOWLEDGE_SELLER_TOKEN', 'KNOWLEDGE_ADMIN_TOKEN'},
        'globex': {'COMMERCE_BUYER_TOKEN', 'KNOWLEDGE_BUYER_TOKEN'},
    }[service]
    result = {k: v for k, v in env.items() if k not in TOKEN_NAMES or k in allowed}
    if service != 'globex':
        for name in tuple(result):
            if name.startswith(('LLM_', 'LANGFUSE_', 'EMBEDDING_', 'RERANKER_', 'TAVILY_', 'MODEL_MASTER_')):
                result.pop(name)
    return result


def stop_children(children) -> None:
    # 仅操作本次 Popen 对象，不按端口或陈旧 PID 杀进程。
    for child in reversed(children):
        if child.poll() is None:
            if os.name == 'nt':
                child.send_signal(signal.CTRL_BREAK_EVENT)
            else:
                child.terminate()
    deadline = time.monotonic() + 12
    for child in reversed(children):
        try:
            child.wait(timeout=max(.1, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait(timeout=5)


def run_services(project: Path, env: dict[str, str], specs, log_dir: Path, timeout: float) -> int:
    check_ports(specs)
    log_dir.mkdir(parents=True, exist_ok=True)
    children, logs = [], []
    previous_term = signal.getsignal(signal.SIGTERM)
    def interrupt(*_):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, interrupt)
    previous_break = signal.signal(signal.SIGBREAK, interrupt) if os.name == 'nt' else None
    try:
        for name, port, path, command in specs:
            logfile = log_dir / f'{name}.log'
            log = logfile.open('ab')
            logs.append(log)
            options = {'creationflags': subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == 'nt' else {'start_new_session': True}
            child = subprocess.Popen(command, cwd=project, env=child_environment(env, name), stdout=log, stderr=subprocess.STDOUT, **options)
            children.append(child)
            deadline = time.monotonic() + timeout
            while child.poll() is None and not healthy(port, path):
                if time.monotonic() > deadline:
                    raise RuntimeError(f'{name} 启动超时，请检查 {logfile}')
                time.sleep(.25)
            if child.poll() is not None:
                raise RuntimeError(f'{name} 启动失败，请检查 {logfile}')
            print(f'{name} 已就绪：http://127.0.0.1:{port}', flush=True)
        print('后端已启动。此终端需保持运行；Ctrl+C 停止本次启动的服务。', flush=True)
        print('前端另开终端：npm --prefix frontend run dev -- --host 127.0.0.1 --port 5173 --strictPort', flush=True)
        while all(child.poll() is None for child in children):
            time.sleep(.5)
        raise RuntimeError(f'子服务意外退出，请检查 {log_dir}')
    except KeyboardInterrupt:
        print('正在停止本次启动的服务……', flush=True)
        return 0
    finally:
        stop_children(children)
        for log in logs:
            log.close()
        signal.signal(signal.SIGTERM, previous_term)
        if previous_break is not None:
            signal.signal(signal.SIGBREAK, previous_break)


def main(argv: list[str] | None = None, *, project: Path = PROJECT) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('init', 'check', 'start', 'status', 'stop'))
    parser.add_argument('--demo', action='store_true', help='显式创建合成商品、价格和库存，只写全新演示库')
    parser.add_argument('--external', action='store_true', help='只启动 Globex，连接 .env 中的外部中央服务')
    parser.add_argument('--runtime-dir', type=Path, help='独立运行目录，默认 runtime/local')
    parser.add_argument('--port', type=int, default=8000)
    parser.add_argument('--commerce-port', type=int, default=8003)
    parser.add_argument('--knowledge-port', type=int, default=8004)
    parser.add_argument('--startup-timeout', type=float, default=180)
    args = parser.parse_args(argv)
    try:
        if args.action == 'stop':
            print('独立模式在启动终端按 Ctrl+C 停止；不会终止其它终端或共享服务。')
            return 0
        if args.action == 'init':
            if args.external:
                raise RuntimeError('--external 连接已有中台，不需要创建本地演示库')
            from scripts.bootstrap_local import initialize
            result = initialize(project, demo=args.demo, runtime_dir=args.runtime_dir)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            target = project / '.env'
            if not target.exists():
                descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(descriptor, 'w', encoding='utf-8') as output:
                    output.write((project / '.env.example').read_text(encoding='utf-8'))
            print('请在 .env 填写 LLM_BASE_URL、LLM_API_KEY、LLM_MODEL，再执行 check。')
            return 0
        specs = service_specs({}, external=args.external, port=args.port,
                              commerce_port=args.commerce_port, knowledge_port=args.knowledge_port)
        if args.action == 'status':
            states = [(name, healthy(port, path)) for name, port, path, _ in specs]
            for name, ready in states:
                print(f'{name}: ' + ('在线' if ready else '未就绪'))
            return 0 if all(ready for _, ready in states) else 1
        env = environment(project, external=args.external, runtime_dir=args.runtime_dir)
        if not args.external:
            env['COMMERCE_SERVICE_URL'] = f'http://127.0.0.1:{args.commerce_port}'
            env['KNOWLEDGE_SERVICE_URL'] = f'http://127.0.0.1:{args.knowledge_port}'
        problems = preflight(project, env, external=args.external)
        if problems:
            raise RuntimeError('\n'.join(problems))
        if args.action == 'check':
            print('依赖、目录及必填配置检查通过。密钥有效性、模型调用和外部服务连通性尚未验证。')
            return 0
        runtime = args.runtime_dir or project / ('runtime/external' if args.external else 'runtime/local')
        return run_services(project, env, specs, runtime / 'logs', args.startup_timeout)
    except (RuntimeError, ValueError, OSError, ImportError) as exc:
        print(f'启动检查未通过：{exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
