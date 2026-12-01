"""打包并验收独立课程源码；从不复制本机凭据、运行库或兄弟工程。

示例：python scripts/verify_delivery.py run --kind voyager --project /path/to/voyager-agent
      --output /path/to/new-evidence
模型配置只继承当前进程环境，绝不写入源码包；健康检查不代表模型质量验收。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from urllib.error import URLError
from urllib.request import urlopen


DENIED_PARTS = {'.git', '.venv', 'node_modules', '__pycache__', '.pytest_cache', '.cache',
    '.ruff_cache', 'runtime', 'dist', 'build', '.research', 'verification'}
SOURCE_DIRS = {'app', 'backend', 'scripts', 'tests', 'skills', 'knowledge', 'configs',
    'assets', 'examples', 'docker', '.github'}
ROOT_FILES = {'pyproject.toml', 'uv.lock', 'agent-core.lock.json', 'README.md', 'Makefile',
    'Dockerfile', 'LICENSE', 'LICENSE.md', '.gitignore', '.dockerignore', '.python-version',
    '.env.example', 'AGENTS.md'}
DENIED_SUFFIXES = {'.db', '.sqlite', '.sqlite3', '.pem', '.key', '.p12', '.pfx', '.pyc', '.log'}


def allowed(relative: Path, kind: str) -> bool:
    parts = relative.parts
    if not parts or any(p in DENIED_PARTS or p.endswith('.egg-info') for p in parts):
        return False
    if relative.suffix in DENIED_SUFFIXES or relative.name.endswith(('-wal', '-shm')):
        return False
    if relative.name.startswith('.env') and relative.as_posix() != '.env.example':
        return False
    if len(parts) == 1:
        return relative.name in ROOT_FILES
    if parts[0] in SOURCE_DIRS:
        return True
    if parts[0] == 'packages':
        return len(parts) > 2 and parts[1] == 'agent-core'
    if parts[0] == 'frontend':
        return len(parts) == 2 or parts[1] in {'src', 'public', 'tests'}
    if parts[0] == 'data':
        return ((len(parts) == 2 and (relative.name in {'catalog.manifest.json', 'opportunities.json'}
            or re.fullmatch(r'catalog-v\d+\.jsonl', relative.name) is not None))
            or (len(parts) > 2 and parts[1] == 'knowledge' and relative.suffix == '.md'))
    if parts[0] == 'docs':
        return 'research' not in parts and relative.suffix in {'.md', '.svg', '.png', '.jpg', '.webp'}
    if parts[0] == 'eval':
        fixtures = {'v1', 'v2', 'v3', 'harness', 'proposals', 'extensions', 'learning', 'memory', 'context'}
        root_fixtures = {'category_recall.jsonl', 'cases.yaml', 'optimization_search.jsonl', 'product_recall.jsonl'}
        return ((len(parts) > 2 and parts[1] in fixtures and relative.suffix in {'.json', '.jsonl', '.yaml', '.yml', '.md'})
            or (len(parts) == 2 and parts[1] in root_fixtures))
    return False


def selected_files(project: Path, kind: str) -> list[Path]:
    if kind not in {'globex', 'voyager'}:
        raise ValueError('未知产品类型')
    project = Path(project).resolve()
    selected = []
    paths = []
    for directory, directories, files in os.walk(project):
        # 不遍历虚拟环境和大型向量库；源码符号链接仍然在下面明确拒绝。
        directories[:] = sorted(name for name in directories if name not in DENIED_PARTS
            and not name.endswith('.egg-info'))
        for name in directories:
            path = Path(directory)/name
            if path.is_symlink() and allowed(path.relative_to(project), kind):
                raise ValueError('交付源码不允许符号链接：' + path.relative_to(project).as_posix())
        paths.extend(Path(directory)/name for name in files)
    for path in sorted(paths):
        if not allowed(path.relative_to(project), kind):
            continue
        if path.is_symlink():
            raise ValueError('交付源码不允许符号链接：' + path.relative_to(project).as_posix())
        if path.is_file():
            selected.append(path)
    return selected


def package_project(project: Path, kind: str, archive: Path) -> dict:
    project, archive = Path(project).resolve(), Path(archive).resolve()
    files = selected_files(project, kind)
    names = {p.relative_to(project).as_posix() for p in files}
    required = {'pyproject.toml', 'uv.lock', 'agent-core.lock.json', 'data/catalog-v3.jsonl',
        'packages/agent-core/pyproject.toml', 'packages/agent-core/src/agent_core/__init__.py',
        'app/presentation/server.py' if kind == 'globex' else 'backend/voyager/server.py'}
    if missing := required - names:
        raise ValueError('完整源码缺少必要文件：' + ', '.join(sorted(missing)))
    if archive.exists():
        raise ValueError('源码包已存在，请使用新路径保留旧证据')
    manifest = {'schemaVersion': 'agent-core-delivery-v1', 'product': kind,
        'files': {p.relative_to(project).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in files},
        'exclusions': ['实际环境凭据', '运行数据库和向量库', '虚拟环境', 'node_modules', '历史验证原始资料']}
    manifest['sourceHash'] = hashlib.sha256(json.dumps(manifest['files'], sort_keys=True).encode()).hexdigest()
    archive.parent.mkdir(parents=True, exist_ok=True)
    root_name = kind + '-agent'
    with tarfile.open(archive, 'w:gz') as tar:
        for path in files:
            tar.add(path, arcname=root_name + '/' + path.relative_to(project).as_posix(), recursive=False)
        payload = json.dumps(manifest, ensure_ascii=False, indent=2).encode()
        import io
        entry = tarfile.TarInfo(root_name + '/delivery.manifest.json')
        entry.size = len(payload)
        entry.mode = 0o644
        tar.addfile(entry, io.BytesIO(payload))
    return manifest


def extract_verified(archive: Path, destination: Path) -> tuple[Path, dict]:
    destination = Path(destination).resolve()
    destination.mkdir(parents=True, exist_ok=True)
    names = set()
    with tarfile.open(archive, 'r:gz') as tar:
        for member in tar.getmembers():
            path = PurePosixPath(member.name)
            if path.is_absolute() or '..' in path.parts or '\\' in member.name or not path.parts:
                raise ValueError('源码包包含非法路径')
            if not member.isfile() or member.issym() or member.islnk():
                raise ValueError('源码包只允许普通文件，禁止符号链接')
            if member.name in names:
                raise ValueError('源码包包含重复路径')
            names.add(member.name)
            target = destination.joinpath(*path.parts)
            if not target.resolve().is_relative_to(destination):
                raise ValueError('源码包路径越界')
            target.parent.mkdir(parents=True, exist_ok=True)
            with tar.extractfile(member) as source:
                target.write_bytes(source.read())
    roots = list(destination.iterdir())
    if len(roots) != 1 or not roots[0].is_dir():
        raise ValueError('源码包必须包含一个独立工程目录')
    project = roots[0]
    manifest = json.loads((project/'delivery.manifest.json').read_text())
    found = {p.relative_to(project).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in project.rglob('*') if p.is_file() and p.name != 'delivery.manifest.json'}
    if found != manifest['files'] or any(not allowed(Path(n), manifest['product']) for n in found):
        raise ValueError('交付源码清单或哈希不匹配')
    return project, manifest


def sanitize(text: str, env: dict) -> str:
    for key, value in env.items():
        if value and len(value) >= 4 and re.search(r'(API_KEY|SECRET|PASSWORD|TOKEN)', key, re.I):
            text = text.replace(value, '[REDACTED]')
    return re.sub(r'(https?://)[^/@\s]+:[^/@\s]+@', r'\1[REDACTED]@', text)


def python_json(project: Path, python: Path, env: dict, source: str) -> dict:
    completed = subprocess.run([str(python), '-c', source], cwd=project, env=env,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=180)
    if completed.returncode:
        # 模块异常可能携带凭据，只向上层报告分类；完整健康日志另行脱敏保存。
        raise RuntimeError('独立 Python 探测失败：' + sanitize(completed.stderr[-1600:], env))
    return json.loads(completed.stdout.strip().splitlines()[-1])


def verify_student_edit(project: Path, python: Path, env: dict) -> dict:
    source = 'import agent_core,json;print(json.dumps({"path":agent_core.__file__,"version":agent_core.__version__}))'
    initial = python_json(project, python, env, source)
    module_path = Path(initial['path']).resolve()
    expected = (project/'packages/agent-core/src/agent_core').resolve()
    internal = module_path.is_relative_to(expected)
    if not internal:
        raise ValueError('agent_core 未从当前源码包内部导入')
    original = module_path.read_bytes()
    try:
        module_path.write_bytes(original + b'\n__version__ = "student-edit-proof"\n')
        changed = python_json(project, python, env, source)
        effective = changed['version'] == 'student-edit-proof' and Path(changed['path']).resolve() == module_path
    finally:
        module_path.write_bytes(original)
    restored = python_json(project, python, env, source)
    return {'internalImport': internal, 'studentEditEffective': effective,
        'restored': restored['version'] == initial['version'] and module_path.read_bytes() == original,
        'moduleRelativePath': module_path.relative_to(project).as_posix()}


def isolated_environment(project: Path, kind: str) -> dict:
    env = dict(os.environ)
    env.pop('PYTHONPATH', None)
    env.pop('PYTHONHOME', None)
    env.pop('VOYAGER_CATALOG_PATH', None)
    env.pop('VOYAGER_MODEL_ENV_FILE', None)
    env['UV_LINK_MODE'] = 'copy'
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    runtime = project/'runtime'
    runtime.mkdir(exist_ok=True)
    if kind == 'voyager':
        env['PYTHONPATH'] = str(project/'backend')
        env['VOYAGER_DATABASE_PATH'] = str(runtime/'voyager.sqlite3')
        env['VOYAGER_TEACHING_MODE'] = 'true'
    else:
        env['DATA_DIR'] = str(runtime)
        env['DATABASE_URL'] = 'sqlite+aiosqlite:///' + str(runtime/'globex.sqlite3')
        env['REDIS_URL'] = ''
        env['QUEUE_ENABLED'] = '0'
        env['AUTOMATION_WORKER_MODE'] = 'off'
    return env


def verify_seed(project: Path, python: Path, env: dict, kind: str) -> dict:
    if kind == 'voyager':
        source = '''import json
from voyager.repository import Database
from voyager.seed import initialize_teaching_data
from voyager.domain.catalog import initialize_source_catalog
from voyager.settings import Settings
db=Database(Settings.from_env().db_path)
initialize_source_catalog(db);initialize_teaching_data(db)
with db.transaction('workspace-main','delivery-verifier') as repo:
    before={k:repo.all(k) for k in ['products','shops','orders','localPlatformOrders','sourceProducts']}
initialize_source_catalog(db);initialize_teaching_data(db)
with db.transaction('workspace-main','delivery-verifier') as repo:
    after={k:repo.all(k) for k in before}
print(json.dumps({'catalogCount':len(before['sourceProducts']),'productCount':len(before['products']),'shopCount':len(before['shops']),'orderCount':len(before['orders']),'sourceOrderCount':len(before['localPlatformOrders']),'idempotent':before==after}))'''
    else:
        source = '''import asyncio,json,os
from app.infrastructure.persistence.seed_products import build_seed_products
from app.infrastructure.persistence.sql.repositories import create_engine
from app.infrastructure.persistence.sql.trade_store import SqlTradeStore
async def main():
    products=build_seed_products();engine=create_engine(os.environ['DATABASE_URL']);store=SqlTradeStore(engine)
    try:
        await store.initialize_inventory(products);before=await store.get_inventory()
        await store.initialize_inventory(products);after=await store.get_inventory()
        print(json.dumps({'catalogCount':len(products),'inventorySkuCount':len(before),'idempotent':before==after}))
    finally:await engine.dispose()
asyncio.run(main())'''
    result = python_json(project, python, env, source)
    result['passed'] = result.get('catalogCount') == 3700 and result.get('idempotent') is True
    if kind == 'voyager':
        result['passed'] &= (result.get('productCount') == 8 and result.get('shopCount') == 3
            and result.get('orderCount') == 6 and result.get('sourceOrderCount') == 36)
    else:
        result['passed'] &= result.get('inventorySkuCount', 0) >= 3700
    return result


def health_probe(project: Path, python: Path, env: dict, kind: str, output: Path, timeout: int) -> dict:
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    app = 'app.presentation.server:app' if kind == 'globex' else 'voyager.server:app'
    log_path = output/'startup.log'
    process = subprocess.Popen([str(python), '-m', 'uvicorn', app, '--host', '127.0.0.1', '--port', str(port)],
        cwd=project, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    def collect():
        with log_path.open('w', encoding='utf-8') as log:
            for line in process.stdout:
                log.write(sanitize(line, env));log.flush()
    reader = threading.Thread(target=collect, daemon=True)
    reader.start()
    result = {'passed': False, 'status': 'NOT_READY', 'sharedCatalogConfigured': bool(
        env.get('AGENT_SHARED_CATALOG_URL') or env.get('VOYAGER_SHARED_CATALOG_URL') or env.get('SHARED_CATALOG_URL')),
        'notice': '只验证独立源码包、数据库与实际HTTP启动；真实RAG质量由专门报告验证。'}
    deadline = time.monotonic() + timeout
    try:
        while time.monotonic() < deadline and process.poll() is None:
            try:
                with urlopen(f'http://127.0.0.1:{port}' + ('/health' if kind == 'globex' else '/api/health'), timeout=3) as response:
                    body = json.load(response)
                    result.update(passed=response.status == 200 and body.get('status') == 'ok',
                        status=body.get('status'), health=body)
                    break
            except (URLError, TimeoutError, OSError, json.JSONDecodeError):
                time.sleep(.25)
    finally:
        if process.poll() is None:
            process.terminate()
            try:process.wait(timeout=15)
            except subprocess.TimeoutExpired:process.kill();process.wait(timeout=5)
        reader.join(timeout=5)
    result['processExitCode'] = process.returncode
    return result


def docker_status() -> dict:
    if not shutil.which('docker'):
        return {'available': False, 'built': False, 'reason': '未安装 Docker CLI'}
    try:
        result = subprocess.run(['docker', 'info', '--format', '{{.ServerVersion}}'], capture_output=True, text=True, timeout=15)
    except subprocess.TimeoutExpired:
        return {'available': False, 'built': False, 'reason': 'Docker daemon 检查超时'}
    return {'available': result.returncode == 0, 'built': False,
        'reason': '独立源码验收不代替镜像构建' if result.returncode == 0 else 'Docker daemon 不可用，未执行镜像构建'}


def verify_archive(archive: Path, output: Path, *, health_timeout=300, keep_workdir=False) -> dict:
    output = Path(output).resolve()
    if (output/'report.json').exists():
        raise ValueError('报告目录已有结果，请使用新目录')
    output.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix='独立交付 中文 空格 '))
    report = {'schemaVersion': 'agent-core-delivery-verification-v1', 'passed': False,
        'archiveSha256': hashlib.sha256(Path(archive).read_bytes()).hexdigest(), 'docker': docker_status()}
    try:
        project, manifest = extract_verified(archive, work)
        kind = manifest['product']
        report.update(product=kind, sourceHash=manifest['sourceHash'], fileCount=len(manifest['files']),
            extractedToChineseSpacePath=True, credentialsIncluded=False)
        env = isolated_environment(project, kind)
        uv = shutil.which('uv')
        if not uv:
            raise RuntimeError('未安装 uv，无法执行独立冻结安装')
        sync = subprocess.run([uv, 'sync', '--frozen'], cwd=project, env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=600)
        (output/'uv-sync.log').write_text(sanitize(sync.stdout, env), encoding='utf-8')
        report['frozenInstall'] = sync.returncode == 0
        if sync.returncode:
            raise RuntimeError('uv sync --frozen 未通过，见脱敏安装日志')
        python = project/'.venv/bin/python'
        report['editableCore'] = verify_student_edit(project, python, env)
        report['emptyDatabase'] = verify_seed(project, python, env, kind)
        report['startup'] = health_probe(project, python, env, kind, output, health_timeout)
        report['passed'] = all(report['editableCore'][key] for key in ['internalImport', 'studentEditEffective', 'restored']) \
            and report['emptyDatabase']['passed'] and report['startup']['passed']
    except (Exception, subprocess.SubprocessError) as exc:
        report['error'] = {'type': type(exc).__name__, 'message': sanitize(str(exc), os.environ)}
    finally:
        if keep_workdir:
            report['workDirectory'] = str(work)
        else:
            shutil.rmtree(work, ignore_errors=True)
        (output/'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['package', 'verify', 'run'])
    parser.add_argument('--project', type=Path)
    parser.add_argument('--kind', choices=['globex', 'voyager'])
    parser.add_argument('--archive', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--health-timeout', type=int, default=300)
    parser.add_argument('--keep-workdir', action='store_true')
    args = parser.parse_args()
    if args.command in {'package', 'run'}:
        if not args.project or not args.kind:
            parser.error('打包需要 --project 和 --kind')
        archive = args.archive or args.output/(args.kind+'-agent-source.tar.gz')
        manifest = package_project(args.project, args.kind, archive)
        if args.command == 'package':
            print(json.dumps({'archive': str(archive), 'sourceHash': manifest['sourceHash'],
                'fileCount': len(manifest['files'])}, ensure_ascii=False))
            return 0
    else:
        if not args.archive:
            parser.error('verify 需要 --archive')
        archive = args.archive
    report = verify_archive(archive, args.output, health_timeout=args.health_timeout, keep_workdir=args.keep_workdir)
    print(json.dumps({'passed': report['passed'], 'product': report.get('product'),
        'report': str(args.output/'report.json')}, ensure_ascii=False))
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
