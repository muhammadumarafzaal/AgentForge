"""HTTP client for addresses supplied by a tenant. It keeps them away from internal networks (SSRF).

The checks sit where the socket is opened: a name is resolved once, every address it returns is
checked, and the connection goes to a checked address. A second DNS answer (rebinding) or a redirect
therefore cannot reach a host that was not checked. TLS still verifies the name.
"""

import re
import socket
import ssl
from collections.abc import AsyncIterator, Iterable, Iterator
from contextlib import contextmanager
from functools import lru_cache
from ipaddress import IPv4Address, IPv6Address, IPv6Network, ip_address, ip_network

import anyio
import httpcore2
import httpx2

CONNECT_TIMEOUT_SECONDS = 10

_GLOBAL_IPV6 = IPv6Network("2000::/3")
# Tunnels to IPv4, which could carry an internal address.
_TUNNELS = (IPv6Network("2002::/16"), IPv6Network("2001::/32"))
# Azure answers platform requests on a public address.
_METADATA = frozenset({IPv4Address("168.63.129.16"), IPv6Address("fd00:ec2::254")})
_LINK_LOCAL = (ip_network("169.254.0.0/16"), ip_network("fe80::/10"))


class BlockedAddress(httpx2.ConnectError):
    """The address is not one that a tenant may use."""


class ResponseTooLarge(httpx2.ReadError):
    pass


def _unwrap(address: str) -> IPv4Address | IPv6Address:
    ip = ip_address(address)
    return ip.ipv4_mapped or ip if isinstance(ip, IPv6Address) else ip


def is_public(address: str) -> bool:
    ip = _unwrap(address)
    if not ip.is_global or ip.is_multicast or ip.is_reserved or ip in _METADATA:
        return False
    if isinstance(ip, IPv6Address):
        return ip in _GLOBAL_IPV6 and not any(ip in network for network in _TUNNELS)
    return True


def _never_allowed(address: str) -> bool:
    """Addresses that stay closed even for a host the operator allowed."""
    ip = _unwrap(address)
    link_local = any(ip in network for network in _LINK_LOCAL if network.version == ip.version)
    return link_local or ip in _METADATA or ip.is_multicast or ip.is_unspecified


def parse_hosts(value: str) -> frozenset[str]:
    """Read a comma-separated list of host:port values."""
    return frozenset(host.strip().lower() for host in value.split(",") if host.strip())


def check_url(url: str | httpx2.URL, allowed_hosts: frozenset[str] = frozenset()) -> str:
    """Return the normalised URL, or raise ValueError. Names are resolved later, on connection."""
    try:
        parsed = httpx2.URL(url)
    except httpx2.InvalidURL:
        raise ValueError("Enter a valid address.") from None
    valid_host = re.fullmatch(rb"[a-z0-9._:-]+", parsed.raw_host)
    if parsed.scheme not in ("http", "https") or not valid_host:
        raise ValueError("Enter an address that starts with https://.")
    if parsed.userinfo or parsed.fragment:
        raise ValueError("The address must not contain a user name, password or fragment.")
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    if f"{parsed.host}:{port}" in allowed_hosts:
        return str(parsed)
    if parsed.scheme != "https":
        raise ValueError("The address must use https.")
    try:
        public = is_public(parsed.host)
    except ValueError:
        public = True
    if not public:
        raise ValueError("Private and reserved addresses are not allowed.")
    return str(parsed)


async def resolve(host: str, port: int) -> list[str]:
    try:
        found = await anyio.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        raise httpx2.ConnectError("The host name could not be resolved.") from None
    return list(dict.fromkeys(str(entry[4][0]) for entry in found))


class _CheckedBackend(httpcore2.AsyncNetworkBackend):
    def __init__(self, allowed_hosts: frozenset[str]) -> None:
        self._allowed_hosts = allowed_hosts
        self._sockets = httpcore2.AnyIOBackend()

    async def _addresses(self, host: str, port: int) -> list[str]:
        addresses = await resolve(host, port)
        allowed = f"{host}:{port}" in self._allowed_hosts
        for address in addresses:
            if _never_allowed(address) or not (allowed or is_public(address)):
                raise BlockedAddress("The host name points to a private or reserved address.")
        return addresses

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,  # noqa: ASYNC109  # signature of the base class
        local_address: str | None = None,
        socket_options: Iterable[httpcore2.SOCKET_OPTION] | None = None,
    ) -> httpcore2.AsyncNetworkStream:
        failure: Exception = httpcore2.ConnectError("The host name has no address.")
        try:
            with anyio.fail_after(timeout):
                for address in await self._addresses(host, port):
                    try:
                        return await self._sockets.connect_tcp(
                            address, port, timeout, local_address, socket_options
                        )
                    except httpcore2.ConnectError as exc:
                        failure = exc
        except TimeoutError:
            raise httpcore2.ConnectTimeout from None
        raise failure

    async def sleep(self, seconds: float) -> None:
        await anyio.sleep(seconds)


@contextmanager
def _translated() -> Iterator[None]:
    try:
        yield
    except httpcore2.ConnectTimeout:
        raise httpx2.ConnectTimeout("The connection timed out.") from None
    except (httpcore2.TimeoutException, TimeoutError):
        raise httpx2.ReadTimeout("The server did not respond in time.") from None
    except httpcore2.ConnectError as exc:
        raise httpx2.ConnectError(str(exc)) from None
    except httpcore2.NetworkError as exc:
        raise httpx2.ReadError(str(exc)) from None
    except httpcore2.ProtocolError as exc:
        raise httpx2.RemoteProtocolError(str(exc)) from None


class _LimitedStream(httpx2.AsyncByteStream):
    def __init__(self, response: httpcore2.Response, max_bytes: int, deadline: float) -> None:
        self._response = response
        self._max_bytes = max_bytes
        self._deadline = deadline

    async def __aiter__(self) -> AsyncIterator[bytes]:
        received = 0
        parts = self._response.aiter_stream()
        while True:
            with _translated(), anyio.fail_after(self._deadline - anyio.current_time()):
                part = await anext(parts, None)
            if part is None:
                return
            received += len(part)
            if received > self._max_bytes:
                raise ResponseTooLarge(f"The response is larger than {self._max_bytes} bytes.")
            yield part

    async def aclose(self) -> None:
        await self._response.aclose()


@lru_cache
def _ssl_context() -> ssl.SSLContext:
    return httpx2.create_ssl_context(trust_env=False)


class _CheckedTransport(httpx2.AsyncBaseTransport):
    def __init__(
        self, allowed_hosts: frozenset[str], max_response_bytes: int, total_timeout: float
    ) -> None:
        self._allowed_hosts = allowed_hosts
        self._max_response_bytes = max_response_bytes
        self._total_timeout = total_timeout
        self._pool = httpcore2.AsyncConnectionPool(
            ssl_context=_ssl_context(),
            keepalive_expiry=30,
            network_backend=_CheckedBackend(allowed_hosts),
        )

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        try:
            check_url(request.url, self._allowed_hosts)
        except ValueError as exc:
            raise BlockedAddress(str(exc)) from None
        url = request.url
        deadline = anyio.current_time() + self._total_timeout
        with _translated(), anyio.fail_after(self._total_timeout):
            response = await self._pool.handle_async_request(
                httpcore2.Request(
                    method=request.method,
                    url=httpcore2.URL(
                        scheme=url.raw_scheme, host=url.raw_host, port=url.port, target=url.raw_path
                    ),
                    headers=request.headers.raw,
                    content=request.stream,
                    extensions=request.extensions,
                )
            )
        headers = httpx2.Headers(response.headers)
        if headers.get("content-encoding", "identity") != "identity":
            # A small compressed body can expand far beyond the size limit.
            await response.aclose()
            raise httpx2.RemoteProtocolError("The server sent a compressed response.")
        return httpx2.Response(
            status_code=response.status,
            headers=response.headers,
            stream=_LimitedStream(response, self._max_response_bytes, deadline),
            extensions=response.extensions,
        )

    async def aclose(self) -> None:
        await self._pool.aclose()


def outbound_client(
    *,
    allowed_hosts: frozenset[str] = frozenset(),
    headers: dict[str, str] | None = None,
    read_timeout: float = 30,
    total_timeout: float = 60,
    max_response_bytes: int = 1_000_000,
) -> httpx2.AsyncClient:
    """A client for tenant-supplied URLs. It ignores proxy settings and does not follow redirects.

    `total_timeout` and `max_response_bytes` apply to each request. Hosts in `allowed_hosts`
    (host:port) may use plain HTTP and private addresses.
    """
    return httpx2.AsyncClient(
        transport=_CheckedTransport(allowed_hosts, max_response_bytes, total_timeout),
        headers={**(headers or {}), "Accept-Encoding": "identity"},
        timeout=httpx2.Timeout(CONNECT_TIMEOUT_SECONDS, read=read_timeout),
        follow_redirects=False,
        trust_env=False,
    )
