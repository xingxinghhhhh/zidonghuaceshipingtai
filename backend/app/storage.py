"""Artifact storage adapters with fail-closed integrity checks."""

import os
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path, PurePosixPath
from typing import Any, Protocol

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from .config import get_settings


class ArtifactStoreError(RuntimeError):
    """The artifact backend could not complete an operation safely."""


class ArtifactNotFound(ArtifactStoreError):
    """The requested artifact object does not exist."""


@dataclass(frozen=True)
class StoredObject:
    object_key: str
    sha256: str
    byte_size: int
    content_type: str

    # Compatibility with the original local adapter's two-value return shape.
    def __iter__(self):  # type: ignore[no-untyped-def]
        yield self.object_key
        yield self.sha256


def validate_object_key(object_key: str) -> None:
    if not object_key or "\\" in object_key or ":" in object_key:
        raise ValueError("invalid artifact object key")
    path = PurePosixPath(object_key)
    if path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts):
        raise ValueError("invalid artifact object key")


class ArtifactStoreProtocol(Protocol):
    def put(self, object_key: str, content: bytes, content_type: str = "application/octet-stream") -> StoredObject: ...

    def get(self, object_key: str) -> bytes: ...

    def head(self, object_key: str) -> StoredObject: ...

    def verify(self, object_key: str, expected_sha256: str, expected_byte_size: int | None = None) -> bool: ...

    def check(self) -> None: ...


class ArtifactStore:
    """Local filesystem adapter retained for development and unit tests."""

    def __init__(self, root: str | Path | None = None) -> None:
        self.root = Path(root or get_settings().artifact_root)

    def _path(self, object_key: str) -> Path:
        validate_object_key(object_key)
        root = self.root.resolve()
        path = (root / PurePosixPath(object_key)).resolve()
        if path != root and root not in path.parents:
            raise ValueError("artifact object key escapes storage root")
        # The logical key intentionally includes several UUIDs and a full SHA-256.
        # Enable Windows extended paths for the local development adapter.
        if os.name == "nt" and len(str(path)) >= 240:
            return Path("\\\\?\\" + str(path))
        return path

    def put(self, object_key: str, content: bytes, content_type: str = "application/octet-stream") -> StoredObject:
        path = self._path(object_key)
        digest = sha256(content).hexdigest()
        byte_size = len(content)
        if path.exists():
            existing = path.read_bytes()
            if existing != content:
                raise ArtifactStoreError("artifact object key already contains different content")
            return StoredObject(object_key, digest, byte_size, content_type)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return StoredObject(object_key, digest, byte_size, content_type)

    def get(self, object_key: str) -> bytes:
        path = self._path(object_key)
        try:
            return path.read_bytes()
        except FileNotFoundError as exc:
            raise ArtifactNotFound(object_key) from exc
        except OSError as exc:
            raise ArtifactStoreError("artifact read failed") from exc

    def head(self, object_key: str) -> StoredObject:
        path = self._path(object_key)
        try:
            content = path.read_bytes()
        except FileNotFoundError as exc:
            raise ArtifactNotFound(object_key) from exc
        except OSError as exc:
            raise ArtifactStoreError("artifact stat failed") from exc
        return StoredObject(object_key, sha256(content).hexdigest(), len(content), "application/octet-stream")

    def verify(self, object_key: str, expected_sha256: str, expected_byte_size: int | None = None) -> bool:
        try:
            actual = self.head(object_key)
        except ArtifactStoreError:
            return False
        return actual.sha256 == expected_sha256 and (expected_byte_size is None or actual.byte_size == expected_byte_size)

    def check(self) -> None:
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            probe = self.root / ".write-probe"
            probe.write_bytes(b"ok")
            probe.unlink()
        except OSError as exc:
            raise ArtifactStoreError("local artifact storage is unavailable") from exc


class MinioArtifactStore:
    """S3-compatible adapter used by the Docker Compose runtime."""

    def __init__(self, client: Any | None = None) -> None:
        settings = get_settings()
        if not settings.s3_endpoint_url:
            raise ArtifactStoreError("S3_ENDPOINT_URL is required for the MinIO backend")
        self.bucket = settings.s3_bucket
        self.client = client or boto3.client(
            "s3",
            endpoint_url=settings.s3_endpoint_url,
            aws_access_key_id=settings.s3_access_key,
            aws_secret_access_key=settings.s3_secret_key,
            region_name=settings.s3_region,
            config=Config(connect_timeout=2, read_timeout=5, retries={"max_attempts": 1, "mode": "standard"}),
        )

    def _ensure_bucket(self) -> None:
        try:
            self.client.head_bucket(Bucket=self.bucket)
        except (BotoCoreError, ClientError) as exc:
            error_code = str(getattr(exc, "response", {}).get("Error", {}).get("Code", ""))
            if error_code not in {"404", "NoSuchBucket", "NotFound"}:
                raise ArtifactStoreError("S3 bucket is unavailable") from exc
            try:
                self.client.create_bucket(Bucket=self.bucket)
            except (BotoCoreError, ClientError) as create_exc:
                raise ArtifactStoreError("S3 bucket could not be created") from create_exc

    def put(self, object_key: str, content: bytes, content_type: str = "application/octet-stream") -> StoredObject:
        validate_object_key(object_key)
        digest = sha256(content).hexdigest()
        byte_size = len(content)
        self._ensure_bucket()
        try:
            existing = self.head(object_key)
        except ArtifactNotFound:
            existing = None
        if existing is not None:
            if existing.sha256 != digest or existing.byte_size != byte_size:
                raise ArtifactStoreError("artifact object key already contains different content")
            return StoredObject(object_key, digest, byte_size, content_type)
        try:
            self.client.put_object(
                Bucket=self.bucket,
                Key=object_key,
                Body=content,
                ContentType=content_type,
                Metadata={"sha256": digest},
            )
        except (BotoCoreError, ClientError) as exc:
            raise ArtifactStoreError("S3 artifact upload failed") from exc
        return StoredObject(object_key, digest, byte_size, content_type)

    def head(self, object_key: str) -> StoredObject:
        validate_object_key(object_key)
        self._ensure_bucket()
        try:
            response = self.client.head_object(Bucket=self.bucket, Key=object_key)
        except (BotoCoreError, ClientError) as exc:
            error_code = str(getattr(exc, "response", {}).get("Error", {}).get("Code", ""))
            if error_code in {"404", "NoSuchKey", "NotFound"}:
                raise ArtifactNotFound(object_key) from exc
            raise ArtifactStoreError("S3 artifact metadata read failed") from exc
        metadata = response.get("Metadata", {})
        return StoredObject(
            object_key=object_key,
            sha256=str(metadata.get("sha256", "")),
            byte_size=int(response.get("ContentLength", 0)),
            content_type=str(response.get("ContentType", "application/octet-stream")),
        )

    def get(self, object_key: str) -> bytes:
        validate_object_key(object_key)
        self._ensure_bucket()
        try:
            response = self.client.get_object(Bucket=self.bucket, Key=object_key)
            return bytes(response["Body"].read())
        except (BotoCoreError, ClientError) as exc:
            error_code = str(getattr(exc, "response", {}).get("Error", {}).get("Code", ""))
            if error_code in {"404", "NoSuchKey", "NotFound"}:
                raise ArtifactNotFound(object_key) from exc
            raise ArtifactStoreError("S3 artifact download failed") from exc

    def verify(self, object_key: str, expected_sha256: str, expected_byte_size: int | None = None) -> bool:
        try:
            metadata = self.head(object_key)
            if expected_byte_size is not None and metadata.byte_size != expected_byte_size:
                return False
            return sha256(self.get(object_key)).hexdigest() == expected_sha256
        except ArtifactStoreError:
            return False

    def check(self) -> None:
        self._ensure_bucket()


settings = get_settings()
if settings.artifact_backend == "minio":
    store: ArtifactStoreProtocol = MinioArtifactStore()
else:
    store = ArtifactStore()

LocalArtifactStore = ArtifactStore
