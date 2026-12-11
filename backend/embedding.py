"""Embedding providers: none / openai_compatible / ollama / local."""
from __future__ import annotations

from typing import List

import httpx

from .http_util import auth_headers, base_url_candidates, human_http_error


class EmbeddingError(RuntimeError):
    pass


class EmbeddingProvider:
    name = "base"
    enabled = True
    dim = 0

    def embed(self, texts: List[str]) -> List[List[float]]:
        raise NotImplementedError

    def embed_one(self, text: str) -> List[float]:
        return self.embed([text])[0]

    def probe(self, timeout: float = 20.0) -> int:
        """Verify connectivity and return the real vector dimension."""
        vec = self.embed_one("ping")
        self.dim = len(vec)
        return self.dim

    def describe(self) -> dict:
        return {"provider": self.name, "enabled": self.enabled, "model": getattr(self, "model", ""), "dim": self.dim}


class NullEmbeddingProvider(EmbeddingProvider):
    """Vector search turned off: keyword (FTS5) search keeps working."""

    name = "none"
    enabled = False
    dim = 0

    def embed(self, texts: List[str]) -> List[List[float]]:
        raise EmbeddingError("向量检索未启用")


class OpenAICompatibleProvider(EmbeddingProvider):
    """OpenAI / DeepSeek 兼容 / 通义 / 智谱 / 硅基流动 / Ollama / 中转站。"""

    name = "openai_compatible"

    def __init__(self, base_url: str, api_key: str, model: str, dim: int = 0, name: str | None = None):
        self.base_url = base_url
        self.api_key = api_key
        self.model = model
        self.dim = int(dim or 0)
        self._working_base: str | None = None
        if name:
            self.name = name

    def _request(self, texts: List[str], timeout: float) -> List[List[float]]:
        payload = {"model": self.model, "input": texts}
        headers = auth_headers(self.api_key)
        errors = []

        candidates = [self._working_base] if self._working_base else base_url_candidates(self.base_url)
        for base in candidates:
            try:
                with httpx.Client(timeout=timeout) as client:
                    r = client.post(f"{base}/embeddings", json=payload, headers=headers)
            except httpx.HTTPError as e:
                errors.append(f"{base} 连接失败（{type(e).__name__}）")
                continue

            if r.status_code == 200:
                try:
                    data = r.json()
                    items = sorted(data["data"], key=lambda x: x.get("index", 0))
                    self._working_base = base
                    return [item["embedding"] for item in items]
                except (KeyError, TypeError, ValueError):
                    errors.append(f"{base} 返回了无法解析的响应")
                    continue

            errors.append(f"{base} → {human_http_error(r)}")
            if r.status_code in (401, 403):
                break  # no point retrying another path with a bad key

        raise EmbeddingError("；".join(errors) or "未知错误")

    def embed(self, texts: List[str]) -> List[List[float]]:
        if not self.model:
            raise EmbeddingError("未填写 embedding 模型名")
        return self._request(texts, timeout=20.0)

    def probe(self, timeout: float = 20.0) -> int:
        vecs = self._request(["ping"], timeout=timeout)
        self.dim = len(vecs[0])
        return self.dim


class LocalFastembedProvider(EmbeddingProvider):
    """Optional fully-offline backend (requires pip install fastembed)."""

    name = "local"

    def __init__(self, model: str, dim: int = 0):
        from fastembed import TextEmbedding  # may raise ImportError

        self.model = model or "sentence-transformers/all-MiniLM-L6-v2"
        self.dim = int(dim or 384)
        self._model = TextEmbedding(model_name=self.model)

    def embed(self, texts: List[str]) -> List[List[float]]:
        import numpy as np

        return [np.asarray(v, dtype=np.float32).tolist() for v in self._model.embed(texts)]

    def probe(self, timeout: float = 20.0) -> int:
        vec = self.embed_one("ping")
        self.dim = len(vec)
        return self.dim


def build_embedding_provider(cfg: dict) -> EmbeddingProvider:
    provider = str(cfg.get("provider") or "none").lower()
    base_url = str(cfg.get("base_url") or "").strip()
    api_key = str(cfg.get("api_key") or "").strip()
    model = str(cfg.get("model") or "").strip()
    dim = int(cfg.get("dim") or 0)

    if provider in ("none", "off", "disabled", ""):
        return NullEmbeddingProvider()

    if provider == "ollama":
        return OpenAICompatibleProvider(
            base_url=base_url or "http://localhost:11434/v1",
            api_key=api_key or "ollama",
            model=model or "bge-m3",
            dim=dim,
            name="ollama",
        )

    if provider == "local":
        try:
            return LocalFastembedProvider(model=model, dim=dim)
        except ImportError:
            print("[warn] 未安装 fastembed，向量检索已关闭。pip install fastembed 可启用本地模型")
            return NullEmbeddingProvider()

    # Anything else with a usable endpoint is treated as OpenAI-compatible,
    # so vendor names coming from the UI (openai / zhipu / dashscope / ...)
    # all work without extra backend code.
    if base_url and model:
        return OpenAICompatibleProvider(base_url=base_url, api_key=api_key, model=model, dim=dim)

    return NullEmbeddingProvider()
