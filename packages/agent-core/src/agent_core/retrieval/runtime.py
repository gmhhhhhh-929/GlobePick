"""导入时冻结实际底座源码指纹，避免运行中的旧进程虚报磁盘新代码。"""
import hashlib
import json
from pathlib import Path

CORE_IMPORT_PATH = Path(__file__).resolve().parents[1]
CORE_SOURCE_HASHES = {str(path.relative_to(CORE_IMPORT_PATH)): hashlib.sha256(path.read_bytes()).hexdigest()
                      for path in sorted(CORE_IMPORT_PATH.rglob('*.py')) if path.is_file()}
CORE_SOURCE_FINGERPRINT = hashlib.sha256(json.dumps(CORE_SOURCE_HASHES, sort_keys=True).encode()).hexdigest()


def runtime_metadata(module_file: str) -> dict:
    # 字典已在模块导入时冻结；health 不重新读取磁盘或暴露机器绝对路径。
    relative = str(Path(module_file).resolve().relative_to(CORE_IMPORT_PATH))
    return {'module': 'agent_core.' + relative.removesuffix('.py').replace('/', '.'),
            'sourceHash': CORE_SOURCE_HASHES[relative], 'coreSourceFingerprint': CORE_SOURCE_FINGERPRINT}
