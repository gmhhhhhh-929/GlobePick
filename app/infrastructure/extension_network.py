"""扩展专用 HTTPS 传输：在建连处固定公网地址，禁止代理、重定向及无限响应。"""
from __future__ import annotations

import asyncio
import ipaddress
import socket
from urllib.parse import urlsplit

import httpx
from httpcore._backends.auto import AutoBackend


class ExtensionNetworkDenied(ValueError):
    pass


def public_address(value: str) -> bool:
    try:
        address = ipaddress.ip_address(value)
        mapped = getattr(address, "ipv4_mapped", None)
        return address.is_global and not address.is_multicast and not address.is_reserved and (mapped is None or public_address(str(mapped)))
    except ValueError:
        return False


def validate_endpoint(url: str):
    parsed = urlsplit(url)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
            or parsed.fragment or parsed.query or parsed.port not in (None, 443)
            or any(ord(c) < 33 for c in url) or "\\" in url):
        raise ExtensionNetworkDenied("连接器只支持无凭据的标准 HTTPS 地址（443 端口）")
    return parsed.hostname.encode("idna").decode("ascii").lower()


class PublicNetworkBackend(AutoBackend):
    def __init__(self, hostname):
        self.hostname = hostname

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        host = host.decode() if isinstance(host, bytes) else host
        if host.lower() != self.hostname or port != 443:
            raise ExtensionNetworkDenied("连接目标超出已授权服务")
        # 解析结果直接用于 socket，避免校验后底层再次 DNS 解析产生重绑定。
        records = await asyncio.wait_for(asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM), 5)
        addresses = list(dict.fromkeys(record[4][0] for record in records))
        if not addresses or not all(public_address(address) for address in addresses):
            raise ExtensionNetworkDenied("拒绝访问本机、内网、保留地址或云元数据")
        return await super().connect_tcp(addresses[0], port, timeout, local_address, socket_options)

    async def connect_unix_socket(self, *args, **kwargs):
        raise ExtensionNetworkDenied("连接器不能访问本地 socket")


class BoundedStream(httpx.AsyncByteStream):
    def __init__(self, stream, limit=512 * 1024):
        self.stream, self.limit = stream, limit

    async def __aiter__(self):
        size = 0
        async for block in self.stream:
            size += len(block)
            if size > self.limit:
                raise ExtensionNetworkDenied("MCP 响应超出 512 KiB 限额")
            yield block

    async def aclose(self):
        await self.stream.aclose()


class PublicHTTPTransport(httpx.AsyncHTTPTransport):
    def __init__(self, endpoint):
        self.endpoint = httpx.URL(endpoint)
        hostname = validate_endpoint(endpoint)
        super().__init__(trust_env=False, retries=0, limits=httpx.Limits(max_connections=3, max_keepalive_connections=0))
        # httpx 0.28 / httpcore 1.x 的连接池后端；版本由工程 lock 固定并有真实 TLS 验证。
        self._pool._network_backend = PublicNetworkBackend(hostname)

    async def handle_async_request(self, request):
        if request.url != self.endpoint:
            raise ExtensionNetworkDenied("拒绝访问连接器以外的地址")
        request.headers["accept-encoding"] = "identity"
        response = await super().handle_async_request(request)
        if 300 <= response.status_code < 400 or response.headers.get("content-encoding", "identity") != "identity":
            await response.aclose()
            raise ExtensionNetworkDenied("连接器重定向或压缩响应未获准")
        response.stream = BoundedStream(response.stream)
        return response
