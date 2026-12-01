"""用独立临时数据库完成真实 Docker stdio MCP 验收。"""
import asyncio
import io
import json
from pathlib import Path
import shutil
import tempfile
import zipfile
from app.domain.extensions import ExtensionManifest,content_hash
from app.infrastructure.extension_store import ExtensionStore
from app.application.extension_service import ExtensionService


async def main():
    output=Path('eval/verification/extensions-complete-20261010/stdio-mcp.json')
    if output.exists():
        raise RuntimeError('不覆盖已有证据')
    fixture=Path('examples/extensions/offline-mcp')
    manifest=ExtensionManifest.model_validate_json((fixture/'globex-extension.json').read_bytes())
    record={'transport':'stdio','runtime':'docker-container','credential_injected':False,'status':'failed'}
    with tempfile.TemporaryDirectory(prefix='globex-mcp-stdio-') as temporary:
        folder=Path(temporary)
        shutil.copy('/tmp/globex-sandbox-preview-20261010/extension-sandbox.json',folder/'extension-sandbox.json')
        (folder/'connector-policies.json').write_text(json.dumps({'stdio:'+content_hash(manifest.model_dump(mode='json')):['unit_price']}))
        buffer=io.BytesIO()
        with zipfile.ZipFile(buffer,'w') as archive:
            for path in fixture.iterdir():
                if path.is_file():
                    archive.writestr(path.name,path.read_bytes())
        service=ExtensionService(ExtensionStore(folder/'extensions.db'),None)
        item=service.store.save('synthetic-stdio-evidence',manifest,package=buffer.getvalue())
        try:
            binding=await service.check_connector('synthetic-stdio-evidence',item['id'],1)
            approved=service.approve_connector('synthetic-stdio-evidence',item['id'],1,'main',binding['revision'],binding['catalog_hash'],['unit_price'])
            result=await service.invoke_connector('synthetic-stdio-evidence',item['id'],1,'main','unit_price',{'total':120,'quantity':3})
            record.update(status='passed',result=result,runs=service.store.history('synthetic-stdio-evidence',item['id'])['runs'])
        except BaseException as exc:
            record['error_type']=type(exc).__name__;raise
        finally:
            output.write_text(json.dumps(record,ensure_ascii=False,indent=2))
    print(json.dumps(record,ensure_ascii=False))

if __name__=='__main__':
    asyncio.run(main())
