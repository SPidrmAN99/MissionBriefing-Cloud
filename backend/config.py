"""Centralized runtime configuration for MissionBriefing local and Azure modes."""

from __future__ import annotations

import json
import os
import secrets
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


APP_DIR = Path(__file__).resolve().parent
KNOWN_VISION_DEPLOYMENTS = {"gpt-4o", "gpt-4o-mini", "gpt-4.1", "gpt-4.1-mini", "gpt-4.1-nano"}


def env_value(*names: str, default: str | None = None) -> str | None:
    for name in names:
        value = os.getenv(name)
        if value is not None and value.strip():
            return value.strip()
    return default


def _model_capabilities(raw: str | None, models: tuple[str, ...]) -> dict[str, frozenset[str]]:
    result = {name: frozenset({"text", "json"} | ({"vision"} if name.lower() in KNOWN_VISION_DEPLOYMENTS else set())) for name in models}
    if not raw:
        return result
    declared = json.loads(raw)
    if not isinstance(declared, dict):
        raise ValueError("model_capabilities must be a JSON object keyed by deployment name.")
    for name, values in declared.items():
        if name not in models:
            continue
        if isinstance(values, list):
            caps = {str(item).lower() for item in values}
        elif isinstance(values, dict):
            caps = {str(key).lower() for key, enabled in values.items() if enabled is True}
        else:
            raise ValueError(f"model_capabilities for {name} must be a list or boolean map.")
        if caps - {"text", "json", "vision"}:
            raise ValueError(f"model_capabilities for {name} contains an unsupported capability.")
        result[name] = frozenset(caps)
    return result


@dataclass(frozen=True)
class Settings:
    app_env: str
    endpoint: str | None
    api_key: str | None
    default_model: str
    available_models: tuple[str, ...]
    model_capabilities: dict[str, frozenset[str]]
    image_model: str | None
    storage_provider: str
    storage_root: Path
    documents_container: str
    artifacts_container: str
    attachments_container: str
    azure_storage_account_url: str | None
    azure_storage_connection_string: str | None
    database_provider: str
    database_path: Path
    vector_index_provider: str
    vector_index_path: Path
    cors_origins: tuple[str, ...]
    asset_signing_key: str
    max_upload_bytes: int
    max_image_bytes: int
    max_image_total_bytes: int
    max_image_files: int
    retrieval_chunk_limit: int
    retrieval_node_limit: int
    retrieval_image_limit: int
    vector_min_similarity: float

    @classmethod
    def load(cls) -> "Settings":
        load_dotenv(APP_DIR / ".env", override=False)
        app_env = (env_value("APP_ENV", default="development") or "development").lower()
        default = env_value("DEFAULT_MODEL", "model", default="") or ""
        model_value = env_value("AVAILABLE_MODELS", "model_available", default=default) or default
        models = tuple(dict.fromkeys(name.strip() for name in model_value.split(",") if name.strip()))
        if default and default not in models:
            models = (default, *models)
        if not default and models:
            default = models[0]
        caps = _model_capabilities(env_value("MODEL_CAPABILITIES", "model_capabilities"), models)
        origins_value = env_value("CORS_ORIGINS", default="" if app_env == "production" else "http://localhost:5173,http://127.0.0.1:5173") or ""
        cors = tuple(dict.fromkeys(item.strip().rstrip("/") for item in origins_value.split(",") if item.strip()))
        if app_env == "production" and "*" in cors:
            raise ValueError("CORS_ORIGINS must use explicit origins in production.")
        signing_key = env_value("ASSET_SIGNING_KEY", default="") or ""
        if app_env == "production" and not signing_key:
            raise ValueError("ASSET_SIGNING_KEY is required in production.")
        if not signing_key:
            signing_key = secrets.token_urlsafe(32)
        return cls(
            app_env=app_env,
            endpoint=env_value("FOUNDRY_ENDPOINT", "endpoint"),
            api_key=env_value("FOUNDRY_API_KEY", "key"),
            default_model=default,
            available_models=models,
            model_capabilities=caps,
            image_model=env_value("IMAGE_MODEL", "image_model") or next(
                (name for name in models if "vision" in caps.get(name, frozenset())), None),
            storage_provider=(env_value("MB_STORAGE_PROVIDER", default="local") or "local").lower(),
            storage_root=Path(env_value("MB_LOCAL_STORAGE_PATH", default=str(APP_DIR / "data")) or APP_DIR / "data").expanduser().resolve(),
            documents_container=(env_value("AZURE_BLOB_DOCUMENTS_CONTAINER", default="missionbriefing-documents") or "missionbriefing-documents").lower(),
            artifacts_container=(env_value("AZURE_BLOB_ARTIFACTS_CONTAINER", default="missionbriefing-artifacts") or "missionbriefing-artifacts").lower(),
            attachments_container=(env_value("AZURE_BLOB_ATTACHMENTS_CONTAINER", default="missionbriefing-attachments") or "missionbriefing-attachments").lower(),
            azure_storage_account_url=env_value("AZURE_STORAGE_ACCOUNT_URL"),
            azure_storage_connection_string=env_value("AZURE_STORAGE_CONNECTION_STRING"),
            database_provider=(env_value("MB_DATABASE_PROVIDER", default="sqlite") or "sqlite").lower(),
            database_path=Path(env_value("MB_SQLITE_PATH", default=str(APP_DIR / "missionbriefing.sqlite3")) or APP_DIR / "missionbriefing.sqlite3").expanduser().resolve(),
            vector_index_provider=(env_value("MB_VECTOR_INDEX_PROVIDER", default="sqlite") or "sqlite").lower(),
            vector_index_path=Path(env_value("MB_VECTOR_INDEX_PATH", default=str(APP_DIR / "data" / "vector_index.sqlite3")) or APP_DIR / "data" / "vector_index.sqlite3").expanduser().resolve(),
            cors_origins=cors,
            asset_signing_key=signing_key,
            max_upload_bytes=int(env_value("MAX_UPLOAD_BYTES", default=str(50 * 1024 * 1024)) or 0),
            max_image_bytes=int(env_value("MAX_IMAGE_BYTES", default=str(12 * 1024 * 1024)) or 0),
            max_image_total_bytes=int(env_value("MAX_IMAGE_TOTAL_BYTES", default=str(25 * 1024 * 1024)) or 0),
            max_image_files=int(env_value("MAX_IMAGE_FILES", default="5") or 0),
            retrieval_chunk_limit=int(env_value("RETRIEVAL_CHUNK_LIMIT", default="8") or 0),
            retrieval_node_limit=int(env_value("RETRIEVAL_NODE_LIMIT", default="12") or 0),
            retrieval_image_limit=int(env_value("RETRIEVAL_IMAGE_LIMIT", default="5") or 0),
            vector_min_similarity=float(env_value("VECTOR_MIN_SIMILARITY", default="0.08") or 0),
        )
