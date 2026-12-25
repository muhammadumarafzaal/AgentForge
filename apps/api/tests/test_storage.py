import hashlib
from datetime import UTC, datetime
from uuid import uuid4

import httpx
import pytest

from agentforge.knowledge.storage import LocalStore, S3Store, StorageError, new_key

NIL = "00000000-0000-0000-0000-000000000000"
LARGE = bytes(range(256)) * 9000
SECRET = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"


async def test_local_files_are_stored_read_and_deleted(tmp_path):
    store, key = LocalStore(tmp_path), new_key(uuid4(), uuid4())
    await store.put(key, b"data")
    assert await store.get(key) == b"data"
    assert [p.name for p in tmp_path.rglob("*") if p.is_file()] == [key.split("/")[-1]]
    await store.delete(key)
    await store.delete(key)
    with pytest.raises(StorageError) as error:
        await store.get(key)
    assert str(tmp_path) not in str(error.value)


@pytest.mark.parametrize("key", ["../secret", "/etc/passwd", "C:\\x", f"{NIL}/{NIL}/../x"])
async def test_only_generated_keys_are_accepted(tmp_path, key):
    for store in (LocalStore(tmp_path), S3Store("https://s3.test", "r", "b", "id", "secret")):
        with pytest.raises(StorageError, match="Invalid"):
            await store.get(key)


def test_s3_signature_matches_the_published_example():
    """The GET Object example in the AWS Signature Version 4 documentation."""
    store = S3Store("https://unused", "us-east-1", "examplebucket", "AKIAIOSFODNN7EXAMPLE", SECRET)
    headers = store.sign(
        "GET",
        "https://examplebucket.s3.amazonaws.com/test.txt",
        {"Range": "bytes=0-9"},
        "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
        datetime(2013, 5, 24, tzinfo=UTC),
    )
    assert headers["authorization"].endswith(
        "Signature=f0e8bdb87c964420e857bd35b5d6ed310bd44f0170aba48dd91039c6036bdb41"
    )


async def test_s3_requests_and_errors(tmp_path):
    objects: dict[str, bytes] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"].startswith("AWS4-HMAC-SHA256 ")
        path = request.url.path
        if request.method == "PUT":
            objects[path] = request.read()
            assert request.headers["content-length"] == str(len(objects[path]))
            assert "transfer-encoding" not in request.headers
            digest = hashlib.sha256(objects[path]).hexdigest()
            assert request.headers["x-amz-content-sha256"] == digest
            return httpx.Response(200)
        if request.method == "DELETE":
            objects.pop(path, None)
            return httpx.Response(204)
        return (
            httpx.Response(200, content=objects[path]) if path in objects else httpx.Response(404)
        )

    store = S3Store(
        "https://s3.test/", "eu-west-1", "docs", "id", "secret", httpx.MockTransport(handler)
    )
    key = new_key(uuid4(), uuid4())
    await store.put(key, b"data")
    assert list(objects) == [f"/docs/{key}"]
    assert await store.get(key) == b"data"
    source = tmp_path / "large"
    source.write_bytes(LARGE)
    await store.put_file(key, source)
    assert objects[f"/docs/{key}"] == LARGE
    assert b"".join([chunk async for chunk in store.stream(key)]) == LARGE
    await store.delete(key)
    with pytest.raises(StorageError, match="404"):
        await store.get(key)
