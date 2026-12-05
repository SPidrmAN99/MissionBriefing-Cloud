# MissionBriefing backend

The backend bundles its own document extraction and graph creation pipeline in `missionbriefing_pipeline.py`. Uploaded files are staged in a temporary directory while they are processed. Source documents and generated artifacts then go through the storage adapter. SQLite application metadata and the separate SQLite vector index remain on local disk.

## Local run

1. Create a virtual environment and install `requirements.txt`.
2. Copy `.env.example` to `.env` and set the exact Azure AI Foundry endpoint, key, and deployed model IDs. The existing model names are treated as deployment names; a 404 from Foundry means the endpoint/deployment pair must be corrected in `.env`.
3. From this directory run `uvicorn app:app --host 127.0.0.1 --port 8000`.

The frontend can obtain model IDs and capability labels from `GET /api/models`. Vision requests require a deployment listed with the `vision` capability. Override inferred capabilities using `model_capabilities` as a JSON object in `.env`.

## Retrieval

The JSON graph remains authoritative. `vector_index.sqlite3` stores document chunks, graph node text and image descriptions alongside fixed-width local embeddings and provenance metadata. Embeddings use corpus-fitted word context profiles (PPMI) combined with signed hashed word and phrase features. This avoids an external embedding deployment but is not a pretrained language model; semantic recall across unrelated vocabulary will be lower than a trained embedding service. Retrieval combines vector ranking with graph keyword retrieval and bounded one-hop graph expansion. A Foundry JSON sufficiency check decides whether corpus evidence answers the question; web search is the fallback.

## Cloud preparation

Set `MB_STORAGE_PROVIDER=azure`, `AZURE_STORAGE_ACCOUNT_URL`, and the three container names to use Azure Blob Storage with `DefaultAzureCredential`/managed identity. The containers and identity permissions must be configured separately. SQLite metadata and the local vector index are intentionally not placed in Blob Storage. A managed database and Azure AI Search adapter are still infrastructure/migration work; no Azure resources are created here. Set explicit production CORS origins and a durable `ASSET_SIGNING_KEY` before exposing the API.
