"""固定评测 worker；只执行平台评测程序，上传文件永不成为宿主入口。"""
import argparse
import asyncio
from pathlib import Path

from app.application.extension_service import ExtensionService
from app.infrastructure.extension_store import ExtensionStore
from app.infrastructure.extension_jobs import ExtensionJobs


async def work(folder):
    store=ExtensionStore(folder/'extensions.db')
    jobs=ExtensionJobs(store)
    service=ExtensionService(store,None)
    while (claimed:=await asyncio.to_thread(jobs.claim)) is not None:
        await service._evaluate(*claimed)

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--data-dir',required=True)
    args=parser.parse_args()
    asyncio.run(work(Path(args.data_dir).resolve()))
