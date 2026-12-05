# MissionBriefing Cloud deployment copy

This folder is an isolated deployment workspace exported from the pushed `frontend` and `backend` branches. It does not contain development `.env` files.

## Azure App Service

- Deploy this project as a ZIP package to the existing Linux App Service `missionbriefing`.
- Build automation must be enabled so Oryx installs the root `requirements.txt`.
- Startup command: `bash startup.sh` (binds to `0.0.0.0` and the platform `PORT`).
- The production UI is built from `frontend/` and copied to `backend/static/`; FastAPI serves it and the API from one origin.
- SQLite metadata and the local vector index must use `/home/data`. Keep the app at one instance; SQLite is not a multi-instance database.

## App settings (values entered in Azure, never committed)

- `APP_ENV=production`
- `FOUNDRY_ENDPOINT=https://missionbriefing-resource.services.ai.azure.com/openai/v1` and `FOUNDRY_API_KEY` from Foundry; use deployment names `gpt-6-luna`, `gpt-6-sol`, and `gpt-4o` (the deployed model name, not `gpt-4o-mini`).
- `DEFAULT_MODEL=gpt-6-luna`, `AVAILABLE_MODELS=gpt-6-luna,gpt-6-sol,gpt-4o`, `IMAGE_MODEL=gpt-4o`, and JSON `MODEL_CAPABILITIES` declaring vision only for `gpt-4o`.
- `MB_STORAGE_PROVIDER=azure`
- `AZURE_STORAGE_ACCOUNT_URL=https://missionbriefingsa.blob.core.windows.net`
- `AZURE_BLOB_DOCUMENTS_CONTAINER=documents`
- `AZURE_BLOB_ARTIFACTS_CONTAINER=artifacts`
- `AZURE_BLOB_ATTACHMENTS_CONTAINER=attachments`
- `MB_SQLITE_PATH=/home/data/missionbriefing.sqlite3`
- `MB_VECTOR_INDEX_PATH=/home/data/vector_index.sqlite3`
- `ASSET_SIGNING_KEY` set to a strong random value.
- `CORS_ORIGINS` may be empty when serving the frontend and API from the same host.
- `SCM_DO_BUILD_DURING_DEPLOYMENT=true`

The App Service system-assigned identity requires `Storage Blob Data Contributor` on the storage account. The three containers must exist and remain private. No Azure resources are provisioned by the package build.