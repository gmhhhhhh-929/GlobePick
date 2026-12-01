"""预览或同步底座源码；发生三方冲突时不覆盖学员修改。"""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from agent_core.distribution import sync_vendor


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--upstream', type=Path, required=True)
    parser.add_argument('--product', type=Path, required=True)
    parser.add_argument('--apply', action='store_true', help='无冲突才实际写入，默认仅预览')
    args = parser.parse_args()
    report = sync_vendor(args.upstream, args.product/'packages/agent-core',
                         args.product/'agent-core.lock.json', apply=args.apply)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 2 if report['conflicts'] else 0


if __name__ == '__main__':
    raise SystemExit(main())
