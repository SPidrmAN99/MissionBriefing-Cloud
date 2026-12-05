"""Load one isolated pipeline module per deployment for safe runtime model selection."""

from __future__ import annotations

import hashlib
import importlib.util
import sys
import threading
from pathlib import Path


class PipelineRegistry:
    def __init__(self, pipeline_path: Path, endpoint: str | None, api_key: str | None,
                 models: tuple[str, ...], default_model: str):
        self.path = pipeline_path
        self.endpoint = endpoint
        self.api_key = api_key
        self.models = models
        self.default_model = default_model
        self.modules = {}
        self.lock = threading.Lock()
        if not self.path.is_file():
            raise RuntimeError(f"The bundled processing pipeline is missing: {self.path.name}")

    def get(self, model: str | None = None):
        name = model or self.default_model
        if name not in self.models:
            raise ValueError("Select a model deployment listed in model_available.")
        with self.lock:
            if name not in self.modules:
                suffix = hashlib.sha256(name.encode("utf-8")).hexdigest()[:14]
                module_name = f"_missionbriefing_pipeline_{suffix}"
                spec = importlib.util.spec_from_file_location(module_name, self.path)
                if spec is None or spec.loader is None:
                    raise RuntimeError("Could not load the bundled processing pipeline.")
                module = importlib.util.module_from_spec(spec)
                sys.modules[module_name] = module
                spec.loader.exec_module(module)
                module.ENDPOINT = self.endpoint
                module.API_KEY = self.api_key
                module.MODEL = name
                module.webbrowser.open = lambda *_args, **_kwargs: True
                self.modules[name] = module
            return self.modules[name]
