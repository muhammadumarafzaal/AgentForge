"""Where original files are kept. Keys come from generated ids, never from a user's file name."""

import asyncio
import hashlib
import hmac
import os
import re
from collections.abc import Callable
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from typing import Protocol
from urllib.parse import quote, urlsplit
from uuid import UUID, uuid4

import httpx

from agentforge.core.config import get_settings

_KEY = re.compile(r"^[0-9a-f-]{36}/[0-9a-f-]{36}/[0-9a-f]{32}$")


class StorageError(Exception):
    """The file could not be stored or read."""


class ObjectStore(Protocol):
    async def put(self, key: str, data: bytes) -> None: ...

    async def get(self, key: str) -> bytes: ...

    async def delete(self, key: str) -> None:
        """Deleting a file that does not exist is not an error."""
        ...


def new_key(org_id: UUID, knowledge_base_id: UUID) -> str:
    return f"{org_id}/{knowledge_base_id}/{uuid4().hex}"


def _checked(key: str) -> str:
    if not _KEY.match(key):
        raise StorageError("Invalid storage key.")
    return key


class LocalStore:
    def __init__(self, root: Path) -> None:
        self._root = root

    async def _run[T](self, action: Callable[[], T]) -> T:
        try:
            return await asyncio.to_thread(action)
        except OSError as exc:
            # The message holds a server path, so only the error type is passed on.
            raise StorageError(f"The file storage failed ({type(exc).__name__}).") from None

    async def put(self, key: str, data: bytes) -> None:
        path = self._root / _checked(key)

        def write() -> None:
            path.parent.mkdir(parents=True, exist_ok=True)
            partial = path.with_suffix(".part")
            partial.write_bytes(data)
            os.replace(partial, path)

        await self._run(write)

    async def get(self, key: str) -> bytes:
        return await self._run((self._root / _checked(key)).read_bytes)

    async def delete(self, key: str) -> None:
        path = self._root / _checked(key)
        await self._run(lambda: path.unlink(missing_ok=True))


class S3Store:
    """Any S3-compatible service, with path-style addresses and AWS Signature Version 4."""

    def __init__(
        self,
        endpoint: str,
        region: str,
        bucket: str,
        access_key_id: str,
        secret_access_key: str,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._endpoint = endpoint.rstrip("/")
        self._region = region
        self._bucket = bucket
        self._access_key_id = access_key_id
        self._secret = secret_access_key
        self._transport = transport

    def sign(
        self, method: str, url: str, headers: dict[str, str], payload_hash: str, now: datetime
    ) -> dict[str, str]:
        parts = urlsplit(url)
        stamp = now.strftime("%Y%m%dT%H%M%SZ")
        scope = f"{stamp[:8]}/{self._region}/s3/aws4_request"
        signed = {
            **{name.lower(): value for name, value in headers.items()},
            "host": parts.netloc,
            "x-amz-content-sha256": payload_hash,
            "x-amz-date": stamp,
        }
        names = ";".join(sorted(signed))
        canonical = "\n".join(
            [
                method,
                parts.path,
                parts.query,
                *(f"{name}:{signed[name]}" for name in sorted(signed)),
                "",
                names,
                payload_hash,
            ]
        )
        digest = hashlib.sha256(canonical.encode()).hexdigest()
        key = f"AWS4{self._secret}".encode()
        for part in scope.split("/"):
            key = hmac.digest(key, part.encode(), "sha256")
        signature = hmac.digest(
            key, f"AWS4-HMAC-SHA256\n{stamp}\n{scope}\n{digest}".encode(), "sha256"
        ).hex()
        return signed | {
            "authorization": f"AWS4-HMAC-SHA256 Credential={self._access_key_id}/{scope},"
            f"SignedHeaders={names},Signature={signature}"
        }

    async def _send(self, method: str, key: str, data: bytes = b"") -> httpx.Response:
        url = f"{self._endpoint}/{quote(self._bucket)}/{_checked(key)}"
        headers = self.sign(method, url, {}, hashlib.sha256(data).hexdigest(), datetime.now(UTC))
        try:
            async with httpx.AsyncClient(transport=self._transport, timeout=60) as client:
                response = await client.request(method, url, headers=headers, content=data)
        except httpx.HTTPError as exc:
            raise StorageError(f"The file storage failed ({type(exc).__name__}).") from None
        if not response.is_success and not (method == "DELETE" and response.status_code == 404):
            raise StorageError(f"The file storage returned HTTP {response.status_code}.")
        return response

    async def put(self, key: str, data: bytes) -> None:
        await self._send("PUT", key, data)

    async def get(self, key: str) -> bytes:
        return (await self._send("GET", key)).content

    async def delete(self, key: str) -> None:
        await self._send("DELETE", key)


@lru_cache
def get_store() -> ObjectStore:
    settings = get_settings()
    if settings.storage_backend == "local":
        return LocalStore(settings.storage_dir)
    if not (settings.s3_endpoint and settings.s3_bucket and settings.s3_secret_access_key):
        raise RuntimeError("STORAGE_BACKEND=s3 needs S3_ENDPOINT, S3_BUCKET and credentials")
    return S3Store(
        settings.s3_endpoint,
        settings.s3_region,
        settings.s3_bucket,
        settings.s3_access_key_id,
        settings.s3_secret_access_key.get_secret_value(),
    )
