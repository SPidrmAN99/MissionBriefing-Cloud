# MissionBriefing Cloud

MissionBriefing is an AI research and adaptive learning workspace. It turns learning documents into a source-grounded knowledge graph, combines graph traversal with local semantic and lexical retrieval, and supports image analysis and external web research.

## Project structure

- `frontend/` contains the React, TypeScript, and Vite interface.
- `backend/` contains the FastAPI API, document and image pipeline, graph retrieval, vector index, persistence, and Blob Storage adapter.
- `backend/static/` contains the built frontend served from the same origin as the API.
- `README-AZURE.md` describes the current Azure App Service configuration and required settings.

## Local development

1. Create a Python virtual environment and install the root `requirements.txt`.
2. Create `backend/.env` from `backend/.env.example` and supply local development values.
3. Install frontend dependencies with `npm ci` in `frontend/`.
4. Start the FastAPI service from `backend/` with `uvicorn app:app --reload` and run Vite with `npm run dev` from `frontend/`.

Never commit `.env` files, API keys, uploaded documents, generated workspace data, SQLite databases, or `node_modules`. The root `.gitignore` excludes these by default.

## Cloud deployment

The deployed build serves the frontend and API from one Azure App Service origin. Azure app settings provide Foundry deployment names and credentials. The App Service managed identity accesses private Blob containers; do not place cloud secrets in this repository. See `README-AZURE.md` for the deployment-specific configuration and compatibility notes.
