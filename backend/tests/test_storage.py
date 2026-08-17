from hashlib import sha256

import pytest
from botocore.exceptions import ClientError

from backend.app.config import get_settings
from backend.app.storage import (
    ArtifactNotFound,
    ArtifactStore,
    ArtifactStoreError,
    MinioArtifactStore,
)


def missing_error() -> ClientError:
    return ClientError({"Error": {"Code": "404", "Message": "missing"}}, "HeadObject")


class FakeS3:
    def __init__(self) -> None:
        self.objects: dict[str, tuple[bytes, str, dict[str, str]]] = {}

    def head_bucket(self, **_kwargs: object) -> None:
        return None

    def create_bucket(self, **_kwargs: object) -> None:
        return None

    def head_object(self, *, Key: str, **_kwargs: object) -> dict[str, object]:
        if Key not in self.objects:
            raise missing_error()
        content, content_type, metadata = self.objects[Key]
        return {"ContentLength": len(content), "ContentType": content_type, "Metadata": metadata}

    def put_object(self, *, Key: str, Body: bytes, ContentType: str, Metadata: dict[str, str], **_kwargs: object) -> None:
        self.objects[Key] = (Body, ContentType, Metadata)

    def get_object(self, *, Key: str, **_kwargs: object) -> dict[str, object]:
        if Key not in self.objects:
            raise missing_error()

        class Body:
            def __init__(self, value: bytes) -> None:
                self.value = value

            def read(self) -> bytes:
                return self.value

        return {"Body": Body(self.objects[Key][0])}


def test_local_store_round_trip_metadata_and_fail_closed(tmp_path) -> None:  # type: ignore[no-untyped-def]
    store = ArtifactStore(tmp_path / "artifacts")
    content = b"hello"
    stored = store.put("projects/p/runs/r/attempts/a/result.json/" + sha256(content).hexdigest(), content, "application/json")
    assert stored.byte_size == 5
    assert stored.sha256 == sha256(content).hexdigest()
    assert store.get(stored.object_key) == content
    assert store.head(stored.object_key).byte_size == 5
    assert store.verify(stored.object_key, stored.sha256, stored.byte_size)
    assert store.put(stored.object_key, content, "application/json") == stored
    with pytest.raises(ArtifactNotFound):
        store.get("projects/p/missing")
    assert not store.verify(stored.object_key, "0" * 64, stored.byte_size)


def test_local_store_rejects_path_traversal_and_conflicting_idempotency(tmp_path) -> None:  # type: ignore[no-untyped-def]
    store = ArtifactStore(tmp_path / "artifacts")
    with pytest.raises(ValueError):
        store.put("../escape", b"bad")
    store.put("projects/p/object", b"one")
    with pytest.raises(ArtifactStoreError):
        store.put("projects/p/object", b"two")


def test_minio_store_round_trip_with_s3_compatible_client(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("S3_ENDPOINT_URL", "http://minio.test:9000")
    get_settings.cache_clear()
    try:
        fake = FakeS3()
        store = MinioArtifactStore(fake)
        stored = store.put("projects/p/runs/r/attempts/a/result.json/hash", b"body", "application/json")
        assert store.get(stored.object_key) == b"body"
        assert store.head(stored.object_key).content_type == "application/json"
        assert store.verify(stored.object_key, stored.sha256, stored.byte_size)
    finally:
        get_settings.cache_clear()
