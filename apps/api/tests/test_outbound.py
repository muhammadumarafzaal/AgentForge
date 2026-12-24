"""Requests to tenant-supplied addresses must not reach internal networks."""

import asyncio
import ssl
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

import httpcore2
import httpx2
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from agentforge.core import outbound
from agentforge.core.outbound import (
    BlockedAddress,
    ResponseTooLarge,
    check_url,
    is_public,
    outbound_client,
)

PUBLIC = "93.184.216.34"


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "10.1.2.3",
        "172.16.0.1",
        "192.168.1.1",
        "169.254.169.254",
        "168.63.129.16",
        "100.100.100.200",
        "0.0.0.0",  # noqa: S104
        "224.0.1.1",
        "255.255.255.255",
        "240.0.0.1",
        "192.0.2.1",
        "::1",
        "::",
        "::ffff:127.0.0.1",
        "::ffff:169.254.169.254",
        "::127.0.0.1",
        "64:ff9b::a9fe:a9fe",
        "2002:7f00:1::",
        "2001:0:7f00:1::",
        "fe80::1",
        "fec0::1",
        "fc00::1",
        "fd00:ec2::254",
        "ff02::1",
        "2001:db8::1",
    ],
)
def test_internal_addresses_are_not_public(address):
    assert not is_public(address)
    with pytest.raises(ValueError, match="not allowed"):
        check_url(f"https://[{address}]/" if ":" in address else f"https://{address}/")


@pytest.mark.parametrize("address", [PUBLIC, "2606:4700:4700::1111", f"::ffff:{PUBLIC}"])
def test_public_addresses_are_allowed(address):
    assert is_public(address)


@pytest.mark.parametrize(
    "url",
    [
        "http://example.com/",
        "ftp://example.com/",
        "file:///etc/passwd",
        "https://",
        "https://user@example.com/",
        "https://example.com/#fragment",
        "https://exa mple.com/",
        "example.com",
        "http://internal:8001/",
    ],
)
def test_other_schemes_and_forms_are_refused(url):
    with pytest.raises(ValueError):
        check_url(url, frozenset({"internal:8000"}))


def test_only_the_listed_host_and_port_may_use_http():
    allowed = frozenset({"internal:8000"})
    assert check_url("http://internal:8000/x", allowed) == "http://internal:8000/x"
    assert check_url("https://example.com/mcp") == "https://example.com/mcp"


def answers(monkeypatch, *replies: list[str]) -> None:
    """Replace DNS. Each lookup gets the next reply, and the last one repeats."""
    remaining = list(replies)

    async def resolve(_host, _port):
        return remaining.pop(0) if len(remaining) > 1 else remaining[0]

    monkeypatch.setattr(outbound, "resolve", resolve)


@pytest.fixture
def dialled(monkeypatch) -> list[str]:
    """Record the addresses that sockets are opened to, without opening them."""
    hosts: list[str] = []

    async def connect_tcp(_self, host, *_args, **_kwargs):
        hosts.append(host)
        raise httpcore2.ConnectError("not connected in tests")

    monkeypatch.setattr(httpcore2.AnyIOBackend, "connect_tcp", connect_tcp)
    return hosts


@pytest.mark.parametrize(
    "reply",
    [["127.0.0.1"], ["::1"], ["::ffff:10.0.0.1"], ["fe80::1%eth0"], [PUBLIC, "169.254.169.254"]],
)
async def test_a_name_with_any_internal_address_is_refused(monkeypatch, dialled, reply):
    answers(monkeypatch, reply)
    async with outbound_client() as client:
        with pytest.raises(BlockedAddress):
            await client.get("https://example.com/")
    assert dialled == []


@pytest.mark.parametrize("host", ["2130706433", "0x7f.1", "127.1", "localhost"])
async def test_other_spellings_of_loopback_are_refused(dialled, host):
    # Uses the real resolver, which decides what these mean on this system.
    async with outbound_client() as client:
        with pytest.raises(httpx2.ConnectError):
            await client.get(f"https://{host}/")
    assert dialled == []


async def test_rebinding_cannot_replace_the_checked_address(monkeypatch, dialled):
    answers(monkeypatch, [PUBLIC], ["127.0.0.1"])
    async with outbound_client() as client:
        with pytest.raises(httpx2.ConnectError):
            await client.get("https://example.com/")
        # The socket went to the address of the checked answer, not to the name.
        assert dialled == [PUBLIC]
        with pytest.raises(BlockedAddress):
            await client.get("https://example.com/")
    assert dialled == [PUBLIC]


async def test_an_allowed_host_still_cannot_reach_cloud_metadata(monkeypatch, dialled):
    answers(monkeypatch, ["169.254.169.254"])
    async with outbound_client(allowed_hosts=frozenset({"internal:80"})) as client:
        with pytest.raises(BlockedAddress):
            await client.get("http://internal/latest/meta-data")
    assert dialled == []


@asynccontextmanager
async def http_server(*chunks: bytes, delay: float = 0, tls: ssl.SSLContext | None = None):
    """Send raw bytes to each client. Yields the port and the requests received."""
    requests: list[bytes] = []

    async def handle(reader, writer):
        requests.append(await reader.readuntil(b"\r\n\r\n"))
        try:
            for chunk in chunks:
                writer.write(chunk)
                await writer.drain()
                await asyncio.sleep(delay)
        except ConnectionError:
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0, ssl=tls)
    try:
        yield server.sockets[0].getsockname()[1], requests
    finally:
        server.close()


async def test_a_redirect_is_not_followed():
    reply = b"HTTP/1.1 302 Found\r\nLocation: http://169.254.169.254/\r\nContent-Length: 0\r\n\r\n"
    async with http_server(reply) as (port, requests):
        hosts = frozenset({f"127.0.0.1:{port}"})
        async with outbound_client(allowed_hosts=hosts) as client:
            response = await client.get(f"http://127.0.0.1:{port}/")
            assert response.status_code == 302
            # Even a caller that asks for it cannot leave the checked hosts.
            with pytest.raises(BlockedAddress):
                await client.get(f"http://127.0.0.1:{port}/", follow_redirects=True)
    assert len(requests) == 2


HEAD = b"HTTP/1.1 200 OK\r\nConnection: close\r\n"


async def test_size_time_and_encoding_are_limited():
    async def fetch(*chunks, delay=0.0, **limits):
        async with http_server(*chunks, delay=delay) as (port, _):
            hosts = frozenset({f"127.0.0.1:{port}"})
            async with outbound_client(allowed_hosts=hosts, **limits) as client:
                return await client.get(f"http://127.0.0.1:{port}/")

    assert (await fetch(HEAD + b"\r\n", b"x" * 100, max_response_bytes=100)).text == "x" * 100
    with pytest.raises(ResponseTooLarge):
        await fetch(HEAD + b"\r\n", b"x" * 101, max_response_bytes=100)
    with pytest.raises(httpx2.ReadTimeout):
        await fetch(HEAD + b"\r\n", b"x", b"x", delay=5, read_timeout=0.3)
    # Each part arrives in time, but the whole response takes too long.
    with pytest.raises(httpx2.ReadTimeout):
        await fetch(HEAD + b"\r\n", *[b"x"] * 100, delay=0.1, read_timeout=5, total_timeout=0.5)
    with pytest.raises(httpx2.RemoteProtocolError, match="compressed"):
        await fetch(HEAD + b"Content-Encoding: gzip\r\n\r\n", b"x")


def certificate(name: str, folder) -> tuple[ssl.SSLContext, ssl.SSLContext]:
    """A self-signed certificate as (server context, client context that trusts it)."""
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = datetime.now(UTC)
    signed = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(name)]), critical=False)
        .sign(key, hashes.SHA256())
    )
    pem = signed.public_bytes(serialization.Encoding.PEM)
    path = folder / "server.pem"
    path.write_bytes(
        pem
        + key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(path)
    return server, ssl.create_default_context(cadata=pem.decode())


async def test_tls_verifies_the_name_although_the_address_is_pinned(monkeypatch, tmp_path):
    server, client_context = certificate("mcp.test", tmp_path)
    monkeypatch.setattr(outbound, "_ssl_context", lambda: client_context)
    answers(monkeypatch, ["127.0.0.1"])
    async with http_server(HEAD + b"\r\n", b"ok", tls=server) as (port, requests):
        hosts = frozenset({f"mcp.test:{port}", f"other.test:{port}"})
        async with outbound_client(allowed_hosts=hosts) as client:
            assert (await client.get(f"https://mcp.test:{port}/")).text == "ok"
            with pytest.raises(httpx2.ConnectError):
                await client.get(f"https://other.test:{port}/")
    assert f"Host: mcp.test:{port}".encode() in requests[0]
