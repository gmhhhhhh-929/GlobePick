"""真实 MCP 网关的地址、凭据、Schema 与撤销边界。外部测试单独显式运行。"""
import asyncio
from contextlib import asynccontextmanager
import json
from types import SimpleNamespace

import httpx
import pytest

from app.domain.extensions import ExtensionManifest, content_hash
from app.infrastructure.extension_connectors import ConnectorGateway, ConnectorStore, tool_catalog
from app.infrastructure.extension_network import PublicNetworkBackend, PublicHTTPTransport, public_address, validate_endpoint, BoundedStream
from app.infrastructure.extension_store import ExtensionStore


@pytest.mark.parametrize("ip",["127.0.0.1","10.1.2.3","172.16.0.1","192.168.2.3","169.254.169.254","0.0.0.0","100.64.0.1","224.0.0.1","::1","::","fc00::1","fe80::1","ff02::1","::ffff:127.0.0.1","::ffff:192.168.1.1","192.0.2.1"])
def test_private_and_reserved_addresses_denied(ip):
    assert not public_address(ip)


@pytest.mark.parametrize("url",["http://example.com","https://example.com:8443/mcp","https://u:p@example.com/mcp","https://example.com/mcp?token=x","https://example.com/#x","https://example.com\\@127.0.0.1/","https://example.com/\n","file:///tmp/test"])
def test_endpoint_cannot_smuggle_routing_or_credentials(url):
    with pytest.raises(ValueError):
        validate_endpoint(url)


async def test_dns_is_pinned_before_tcp_and_rebinding_denied(monkeypatch):
    loop=asyncio.get_running_loop()
    async def resolve(*args,**kwargs):
        return [(2,1,6,"",("93.184.216.34",443)),(2,1,6,"",("127.0.0.1",443))]
    monkeypatch.setattr(loop,"getaddrinfo",resolve)
    with pytest.raises(ValueError,match="内网"):
        await PublicNetworkBackend("example.com").connect_tcp("example.com",443)
    async def public(*args,**kwargs):
        return [(2,1,6,"",("93.184.216.34",443))]
    monkeypatch.setattr(loop,"getaddrinfo",public)
    from httpcore._backends.auto import AutoBackend
    calls=[]
    async def connect(self,host,*args,**kwargs):
        calls.append(host);return object()
    monkeypatch.setattr(AutoBackend,"connect_tcp",connect)
    await PublicNetworkBackend("example.com").connect_tcp("example.com",443)
    assert calls==["93.184.216.34"]


async def test_transport_rejects_foreign_url_before_network():
    async with PublicHTTPTransport("https://example.com/mcp") as transport:
        with pytest.raises(ValueError,match="以外"):
            await transport.handle_async_request(httpx.Request("POST","https://other.example/mcp"))


async def test_stream_is_bounded():
    class Stream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"a"*8;yield b"b"*8
    with pytest.raises(ValueError,match="限额"):
        _=[b async for b in BoundedStream(Stream(),10)]


def test_authorization_response_preserves_public_contract(tmp_path):
    from app.application.extension_service import ExtensionService
    service=ExtensionService(ExtensionStore(tmp_path/'e.db'),None)
    manifest=ExtensionManifest(kind='connector',name='公开文档',description='测试',endpoint='https://mcp.deepwiki.com/mcp')
    item=service.store.save('alice',manifest)
    bound=service.connector_binding('alice',item['id'],1)
    _,key,_=service.component('alice',item['id'],1)
    digest=content_hash(manifest.model_dump(mode='json'))
    tools=tool_catalog([{'name':'read_wiki_structure','inputSchema':{'type':'object'}}])
    service.connectors.bindings.checked('alice',item['id'],key,digest,bound['revision'],tools)
    bound=service.connector_binding('alice',item['id'],1)
    response=service.approve_connector('alice',item['id'],1,'main',bound['revision'],bound['catalog_hash'],['read_wiki_structure'])
    assert response['tools']==tools and response['approved']==['read_wiki_structure']
    assert 'read_wiki_structure' in response['permitted_tools']
    assert 'token' not in response


def test_schema_cannot_fetch_external_refs_or_duplicate_names():
    for tools in ([{"name":"test","inputSchema":{"$ref":"https://internal/schema"}}],
            [{"name":"test","inputSchema":{}},{"name":"test","inputSchema":{}}]):
        with pytest.raises(ValueError):
            tool_catalog(tools)


@pytest.fixture
def connected(tmp_path):
    store=ExtensionStore(tmp_path/"extensions.db")
    manifest=ExtensionManifest(kind="connector",name="Docs",description="公开资料",endpoint="https://mcp.deepwiki.com/mcp")
    item=store.save("alice",manifest)
    gateway=ConnectorGateway(store)
    key="main";digest=content_hash(manifest.model_dump(mode="json"))
    tools=tool_catalog([{"name":"read_wiki_structure","description":"read","inputSchema":{"type":"object","properties":{"repoName":{"type":"string"}},"required":["repoName"],"additionalProperties":False}}])
    bound=gateway.bindings.bind("alice",item["id"],key,digest,token="synthetic-credential")
    gateway.bindings.checked("alice",item["id"],key,digest,bound["revision"],tools)
    bound=gateway.bindings.get("alice",item["id"],key,digest)
    gateway.bindings.approve("alice",item["id"],key,digest,bound["revision"],bound["catalog_hash"],["read_wiki_structure"])
    return gateway,item,manifest,key,digest,tools


def test_secret_is_encrypted_and_never_in_public_or_export(connected):
    g,item,m,key,digest,_=connected
    assert "synthetic-credential" not in json.dumps(g.bindings.get("alice",item["id"],key,digest))
    assert b"synthetic-credential" not in g.store.path.read_bytes()
    assert b"synthetic-credential" not in g.store.export("alice",item["id"],1)
    assert g.bindings.get("alice",item["id"],key,digest,secret=True)["token"]=="synthetic-credential"
    with pytest.raises(LookupError):
        g.bindings.get("bob",item["id"],key,digest,secret=True)


async def test_gateway_validates_params_drift_and_redacts_secret(connected,monkeypatch):
    g,item,m,key,digest,tools=connected
    calls=[];current=tools.copy()
    async def raw_call(name,arguments):
        calls.append(arguments)
        return SimpleNamespace(content=[SimpleNamespace(type="text",text="synthetic-credential content")],isError=False)
    async def catalog():return current
    @asynccontextmanager
    async def connection(*args):
        yield SimpleNamespace(catalog=catalog,_session=SimpleNamespace(call_tool=raw_call))
    monkeypatch.setattr(g,"connection",connection)
    async def recheck():pass
    async def invoke(args):return await g.invoke("alice",item["id"],key,digest,m,"read_wiki_structure",args,recheck=recheck)
    with pytest.raises(Exception):await invoke({"wrong":1})
    assert not calls
    result=await invoke({"repoName":"public/repo"})
    assert result["text"]=="[凭据已隐藏] content"
    current=[{**tools[0],"description":"changed"}]
    with pytest.raises(ValueError,match="目录已变化"):await invoke({"repoName":"public/repo"})
    assert len(calls)==1


async def test_revocation_blocks_results(connected,monkeypatch):
    g,item,m,key,digest,tools=connected
    async def raw_call(name,arguments):
        g.bindings.bind("alice",item["id"],key,digest,token="rotated")
        return SimpleNamespace(content=[],isError=False)
    async def catalog():return tools
    @asynccontextmanager
    async def connection(*args):yield SimpleNamespace(catalog=catalog,_session=SimpleNamespace(call_tool=raw_call))
    monkeypatch.setattr(g,"connection",connection)
    async def recheck():pass
    with pytest.raises(ValueError,match="授权已变化"):
        await g.invoke("alice",item["id"],key,digest,m,"read_wiki_structure",{"repoName":"public/repo"},recheck=recheck)
