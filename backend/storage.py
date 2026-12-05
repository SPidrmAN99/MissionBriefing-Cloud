"""Private object storage abstraction with local and Azure Blob implementations."""

from __future__ import annotations

import mimetypes
import shutil
from pathlib import Path, PurePosixPath
from typing import Protocol


AREAS = {"documents", "artifacts", "attachments"}


def safe_key(value: str) -> str:
    key = PurePosixPath(str(value).replace("\\", "/"))
    if key.is_absolute() or not key.parts or any(part in ("", ".", "..") for part in key.parts):
        raise ValueError("Invalid storage object key.")
    return key.as_posix()


class Storage(Protocol):
    provider: str
    def save_bytes(self, area: str, key: str, data: bytes, content_type: str | None = None) -> None: ...
    def upload_file(self, area: str, key: str, path: Path, content_type: str | None = None) -> None: ...
    def read_bytes(self, area: str, key: str) -> bytes: ...
    def download_to_path(self, area: str, key: str, path: Path) -> None: ...
    def delete(self, area: str, key: str) -> None: ...
    def delete_prefix(self, area: str, prefix: str) -> None: ...


class LocalStorage:
    provider = "local"

    def __init__(self, root: Path):
        self.root = root.resolve()
        for area in AREAS:
            (self.root / area).mkdir(parents=True, exist_ok=True)

    def _path(self, area: str, key: str) -> Path:
        if area not in AREAS:
            raise ValueError("Unknown storage area.")
        root = (self.root / area).resolve()
        path = (root / safe_key(key)).resolve()
        if not path.is_relative_to(root):
            raise ValueError("Storage path escaped its configured area.")
        return path

    def save_bytes(self, area: str, key: str, data: bytes, content_type: str | None = None) -> None:
        path = self._path(area, key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def upload_file(self, area: str, key: str, path: Path, content_type: str | None = None) -> None:
        target = self._path(area, key)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)

    def read_bytes(self, area: str, key: str) -> bytes:
        return self._path(area, key).read_bytes()

    def download_to_path(self, area: str, key: str, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(self._path(area, key), path)

    def delete(self, area: str, key: str) -> None:
        self._path(area, key).unlink(missing_ok=True)

    def delete_prefix(self, area: str, prefix: str) -> None:
        path = self._path(area, prefix)
        if path.is_dir():
            shutil.rmtree(path)
        elif path.is_file():
            path.unlink()


class AzureBlobStorage:
    provider = "azure"

    def __init__(self, account_url: str | None, connection_string: str | None, containers: dict[str, str]):
        try:
            from azure.identity import DefaultAzureCredential
            from azure.storage.blob import BlobServiceClient
        except ImportError as error:
            raise RuntimeError("Install azure-identity and azure-storage-blob for Azure storage.") from error
        if connection_string:
            self.client = BlobServiceClient.from_connection_string(connection_string)
        elif account_url:
            self.client = BlobServiceClient(account_url, credential=DefaultAzureCredential())
        else:
            raise ValueError("Set AZURE_STORAGE_ACCOUNT_URL for managed identity or AZURE_STORAGE_CONNECTION_STRING for development.")
        self.containers = containers

    def _blob(self, area: str, key: str):
        if area not in AREAS or area not in self.containers:
            raise ValueError("Unknown Azure storage area.")
        return self.client.get_blob_client(self.containers[area], safe_key(key))

    def save_bytes(self, area: str, key: str, data: bytes, content_type: str | None = None) -> None:
        from azure.storage.blob import ContentSettings
        self._blob(area, key).upload_blob(data, overwrite=True,
            content_settings=ContentSettings(content_type=content_type) if content_type else None)

    def upload_file(self, area: str, key: str, path: Path, content_type: str | None = None) -> None:
        from azure.storage.blob import ContentSettings
        with path.open("rb") as stream:
            self._blob(area, key).upload_blob(stream, overwrite=True,
                content_settings=ContentSettings(content_type=content_type or mimetypes.guess_type(path.name)[0] or "application/octet-stream"))

    def read_bytes(self, area: str, key: str) -> bytes:
        return self._blob(area, key).download_blob().readall()

    def download_to_path(self, area: str, key: str, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("wb") as stream:
            self._blob(area, key).download_blob().readinto(stream)

    def delete(self, area: str, key: str) -> None:
        from azure.core.exceptions import ResourceNotFoundError
        try:
            self._blob(area, key).delete_blob(delete_snapshots="include")
        except ResourceNotFoundError:
            pass

    def delete_prefix(self, area: str, prefix: str) -> None:
        container = self.client.get_container_client(self.containers[area])
        blob_prefix = safe_key(prefix).rstrip("/") + "/"
        for item in container.list_blobs(name_starts_with=blob_prefix):
            container.delete_blob(item.name, delete_snapshots="include")


def create_storage(provider: str, *, root: Path, account_url: str | None,
                   connection_string: str | None, documents_container: str,
                   artifacts_container: str, attachments_container: str) -> Storage:
    if provider == "local":
        return LocalStorage(root)
    if provider == "azure":
        return AzureBlobStorage(account_url, connection_string, {
            "documents": documents_container, "artifacts": artifacts_container,
            "attachments": attachments_container,
        })
    raise ValueError("MB_STORAGE_PROVIDER must be local or azure.")
