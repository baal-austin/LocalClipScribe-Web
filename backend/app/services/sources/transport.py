"""Bounded HTTPS GET transport for reviewed public endpoints.

No proxies, credentials, automatic redirects or arbitrary host access. DNS is
resolved once per hop and the TLS socket connects to a validated numeric IP
while retaining the original hostname for certificate validation and SNI.
Deployment egress isolation remains mandatory.
"""
import asyncio
import http.client
import ipaddress
import socket
import ssl
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit

from app.core.execution import ExecutionContext
from app.core.provider_errors import ProviderError, ProviderErrorCode


@dataclass(frozen=True, slots=True)
class Response:
    status: int
    body: bytes
    location: str | None = None


def checked_host(url: str, hosts: frozenset[str]) -> str:
    try:
        if not url or len(url) > 8192 or not url.isascii() or any(
            c.isspace() or ord(c) < 32 or ord(c) == 127 or c == "\\" for c in url
        ):
            raise ValueError
        p = urlsplit(url)
        host = p.hostname
        if (
            p.scheme != "https" or host not in hosts or p.username is not None
            or p.password is not None or p.port not in (None, 443)
            or p.fragment or p.netloc.lower() not in (host, host + ":443")
        ):
            raise ValueError
        return host
    except (ValueError, TypeError):
        raise ProviderError(ProviderErrorCode.ACCESS_DENIED) from None


def public_addresses(host: str) -> tuple[str, ...]:
    return tuple(dict.fromkeys(
        item[4][0] for item in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    ))


def validate_addresses(addresses: tuple[str, ...]) -> tuple[str, ...]:
    try:
        if not addresses:
            raise ValueError
        for value in addresses:
            ip = ipaddress.ip_address(value)
            # Avoid transition/tunnel addresses, scoped addresses and non-global ranges.
            if (
                not ip.is_global or ip.is_multicast or ip.is_reserved or ip.is_loopback
                or ip.is_link_local or ip.is_unspecified or "%" in value
                or (isinstance(ip, ipaddress.IPv6Address) and (
                    ip.ipv4_mapped is not None or ip.sixtofour is not None
                    or ip.teredo is not None or ip in ipaddress.ip_network("64:ff9b::/96")
                    or ip in ipaddress.ip_network("64:ff9b:1::/48")
                ))
            ):
                raise ValueError
        return addresses
    except ValueError:
        raise ProviderError(ProviderErrorCode.ACCESS_DENIED) from None


class _PinnedHTTPS(http.client.HTTPSConnection):
    def __init__(self, host: str, address: str, timeout: float):
        super().__init__(host, port=443, timeout=timeout, context=ssl.create_default_context())
        self.address = address

    def connect(self):
        # Numeric socket address avoids a second hostname resolution.
        ip = ipaddress.ip_address(self.address)
        family = socket.AF_INET6 if ip.version == 6 else socket.AF_INET
        sock = socket.socket(family, socket.SOCK_STREAM)
        try:
            sock.settimeout(self.timeout)
            destination = (self.address, 443, 0, 0) if ip.version == 6 else (self.address, 443)
            sock.connect(destination)
            self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
        except BaseException:
            sock.close()
            raise


def _request(
    url: str, host: str, address: str, timeout: float, max_bytes: int, ctx: ExecutionContext
) -> Response:
    p = urlsplit(url)
    target = (p.path or "/") + ("?" + p.query if p.query else "")
    conn = _PinnedHTTPS(host, address, timeout)
    try:
        conn.request("GET", target, headers={
            "Accept": "application/json, text/plain, */*",
            "Accept-Encoding": "identity",
            "User-Agent": "LocalClipScribe/0.1",
            "Connection": "close",
        })
        response = conn.getresponse()
        if response.status in {301, 302, 303, 307, 308}:
            return Response(response.status, b"", response.getheader("Location"))
        if response.status != 200:
            return Response(response.status, b"")
        if response.getheader("Content-Encoding", "identity").lower() != "identity":
            raise ProviderError(ProviderErrorCode.INVALID_RESULT)
        length = response.getheader("Content-Length")
        if length is not None and (not length.isdecimal() or int(length) > max_bytes):
            raise ProviderError(ProviderErrorCode.INVALID_RESULT)
        body = bytearray()
        while True:
            ctx.checkpoint()
            remaining = ctx.deadline - ctx.clock()
            if remaining <= 0:
                ctx.checkpoint()
            if conn.sock is not None:
                conn.sock.settimeout(min(timeout, max(0.001, remaining)))
            chunk = response.read1(min(65536, max_bytes + 1 - len(body)))
            if not chunk:
                break
            body.extend(chunk)
            if len(body) > max_bytes:
                raise ProviderError(ProviderErrorCode.INVALID_RESULT)
        if length is not None and len(body) != int(length):
            raise ProviderError(ProviderErrorCode.INVALID_RESULT)
        return Response(response.status, bytes(body))
    finally:
        conn.close()


class SafeHTTPS:
    def __init__(
        self, hosts: frozenset[str], *, max_bytes: int = 8 * 1024 * 1024,
        max_redirects: int = 3, timeout: float = 10,
        resolver: Callable = public_addresses, requester: Callable = _request,
    ):
        if not hosts or max_bytes <= 0 or max_redirects < 0 or timeout <= 0:
            raise ValueError("invalid transport limits")
        self.hosts = hosts
        self.max_bytes = max_bytes
        self.max_redirects = max_redirects
        self.timeout = timeout
        self.resolver = resolver
        self.requester = requester

    async def get(self, url: str, ctx: ExecutionContext) -> bytes:
        for hop in range(self.max_redirects + 1):
            ctx.checkpoint()
            host = checked_host(url, self.hosts)
            try:
                remaining = min(self.timeout, ctx.deadline - ctx.clock())
                addresses = validate_addresses(await asyncio.wait_for(
                    asyncio.to_thread(self.resolver, host), timeout=remaining
                ))
                ctx.checkpoint()
                remaining = min(self.timeout, ctx.deadline - ctx.clock())
                response = await asyncio.wait_for(asyncio.to_thread(
                    self.requester, url, host, addresses[0], remaining, self.max_bytes, ctx
                ), timeout=remaining)
            except (OSError, http.client.HTTPException, TimeoutError):
                ctx.checkpoint()
                raise ProviderError(ProviderErrorCode.TEMPORARY_FAILURE, retryable=True) from None
            ctx.checkpoint()
            if response.status in {301, 302, 303, 307, 308}:
                if hop == self.max_redirects or not response.location:
                    raise ProviderError(ProviderErrorCode.ACCESS_DENIED)
                # Validate raw Location before urljoin can normalize whitespace.
                if any(c.isspace() or ord(c) < 32 or c == "\\" for c in response.location):
                    raise ProviderError(ProviderErrorCode.ACCESS_DENIED)
                url = urljoin(url, response.location)
                continue
            if response.status in {401, 403, 404, 451}:
                raise ProviderError(ProviderErrorCode.ACCESS_DENIED)
            if response.status == 429:
                raise ProviderError(ProviderErrorCode.RATE_LIMITED, retryable=True)
            if response.status >= 500:
                raise ProviderError(ProviderErrorCode.TEMPORARY_FAILURE, retryable=True)
            if response.status != 200 or len(response.body) > self.max_bytes:
                raise ProviderError(ProviderErrorCode.INVALID_RESULT)
            return response.body
        raise ProviderError(ProviderErrorCode.ACCESS_DENIED)
