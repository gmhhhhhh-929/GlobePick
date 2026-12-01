"""公开 MCP 端到端验收；使用临时账号目录，不写入开发者真实扩展库。"""
import asyncio
import json
from pathlib import Path
import tempfile
import time

from app.application.extension_service import ExtensionService
from app.domain.extensions import ExtensionManifest
from app.infrastructure.extension_store import ExtensionStore


async def main():
    output=Path('eval/verification/extensions-complete-20261010/public-mcp.json')
    if output.exists():
        raise RuntimeError('证据文件已存在，请更换输出目录')
    started=time.monotonic()
    record={'service':'https://mcp.deepwiki.com/mcp','protocol':'streamable_http','credential_required':False,'status':'failed'}
    with tempfile.TemporaryDirectory(prefix='globex-mcp-acceptance-') as folder:
        service=ExtensionService(ExtensionStore(Path(folder)/'extensions.db'),None)
        item=service.store.save('synthetic-mcp-evidence',ExtensionManifest(kind='connector',name='DeepWiki',description='公开源码文档',endpoint=record['service']))
        try:
            binding=await service.check_connector('synthetic-mcp-evidence',item['id'],1)
            record['tools']=[t['name'] for t in binding['tools']]
            approved=service.approve_connector('synthetic-mcp-evidence',item['id'],1,'main',binding['revision'],binding['catalog_hash'],['read_wiki_structure'])
            result=await service.invoke_connector('synthetic-mcp-evidence',item['id'],1,'main','read_wiki_structure',{'repoName':'openai/codex'})
            record.update(status='passed',catalog_hash=approved['catalog_hash'],approved=approved['approved'],result=result)
        except Exception as exc:
            record['error_type']=type(exc).__name__
            raise
        finally:
            record['elapsed_seconds']=round(time.monotonic()-started,3)
            output.write_text(json.dumps(record,ensure_ascii=False,indent=2))
    print(json.dumps({k:v for k,v in record.items() if k!='result'},ensure_ascii=False))

if __name__=='__main__':
    asyncio.run(main())
