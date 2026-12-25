"""Vector memory: embeddings from Ollama (nomic-embed-text, on the CPU), stored in each MongoDB document.

The collections are small (tens to hundreds of items per world), so search is a plain cosine
similarity in Python: no vector server, nothing to keep in sync. A document is embedded again
only when the text it was made from changes (`embed_hash`).

Everything degrades gracefully: if the model is missing or Ollama is down, `vector()` returns
None, `rank()` keeps the original order, and the app works exactly as before (just unranked).
"""
from __future__ import annotations

import hashlib
import logging
import math
from collections.abc import Callable
from typing import Any

import requests

from .config import Settings
from .store import Store

log = logging.getLogger(__name__)

# nomic-embed-text was trained with task prefixes; they matter for retrieval quality.
DOC, QUERY = "search_document: ", "search_query: "


def entity_text(coll: str, doc: dict) -> str:
    """The text that represents a document in vector memory."""
    if coll == "worlds":
        regions = ", ".join(r.get("name", "") for r in doc.get("regions") or [])
        return f"World {doc.get('name', '')}. {doc.get('summary', '')} Regions: {regions}."
    if coll == "places":
        return (f"{doc.get('name', '')}, a {doc.get('kind', 'place')} in {doc.get('region', '')}. "
                f"{doc.get('description', '')} {doc.get('visual', '')}")
    if coll == "relics":
        return f"{doc.get('name', '')}: {doc.get('description', '')}"
    if coll == "characters":
        return (f"{doc.get('name', '')}, {doc.get('role', '')}, {doc.get('species', '')}. "
                f"{doc.get('personality', '')}. {doc.get('history', '')}")
    if coll == "stories":
        o = doc.get("outline") or {}
        return f"{o.get('title', doc.get('title', ''))}. {o.get('logline', '')} {o.get('synopsis', doc.get('idea', ''))}"
    if coll == "episodes":
        return f"Episode {doc.get('n', '')} {doc.get('title', '')}. {doc.get('recap') or doc.get('summary', '')}"
    return str(doc.get("name", ""))


def cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


class Embedder:
    def __init__(self, settings: Settings, store: Store, session: requests.Session | None = None):
        self.cfg = settings.embed
        self.url = settings.llm.base_url.rstrip("/")
        self.store = store
        self.http = session or requests.Session()
        self._down = False   # after one failure, stop trying for this process (no slow timeouts per call)

    @property
    def available(self) -> bool:
        return self.cfg.enabled and not self._down

    def vector(self, text: str, query: bool = False) -> list[float] | None:
        if not self.available or not text.strip():
            return None
        payload: dict[str, Any] = {"model": self.cfg.model, "input": (QUERY if query else DOC) + text[:6000]}
        if self.cfg.on_cpu:
            payload["options"] = {"num_gpu": 0}
        try:
            r = self.http.post(f"{self.url}/api/embed", json=payload, timeout=self.cfg.timeout)
            if r.status_code >= 400:
                raise RuntimeError(f"{r.status_code} {r.text[:200]}")
            vecs = r.json().get("embeddings") or []
            return [float(x) for x in vecs[0]] if vecs else None
        except Exception as exc:  # noqa: BLE001 - memory is optional
            log.warning("embeddings unavailable (%s); lists will not be ranked. Run: ollama pull %s",
                        exc, self.cfg.model)
            self._down = True
            return None

    def index(self, coll: str, doc: dict) -> bool:
        """Embed a document if its text changed. Returns True when a new vector was stored."""
        from .store import ENTITIES

        key, _ = ENTITIES[coll]
        text = entity_text(coll, doc)
        h = hashlib.sha256(f"{self.cfg.model}:{text}".encode()).hexdigest()[:24]
        if self.store.embed_hash(coll, doc[key]) == h:
            return False
        vec = self.vector(text)
        if vec is None:
            return False
        self.store.set_vector(coll, doc[key], vec, h)
        return True

    def index_many(self, coll: str, docs: list[dict]) -> int:
        return sum(self.index(coll, d) for d in docs)

    def rank(self, coll: str, query: str, docs_query: dict, limit: int = 12,
             keep: Callable[[dict], bool] | None = None) -> list[dict]:
        """Documents matching `docs_query`, most similar to `query` first. Unranked if memory is off."""
        docs = self.store.find(coll, docs_query, with_vectors=True)
        if keep:
            docs = [d for d in docs if keep(d)]
        qv = self.vector(query, query=True) if docs else None
        if qv is not None:
            for d in docs:
                d["_score"] = cosine(qv, d["embedding"]) if d.get("embedding") else -1.0
            docs.sort(key=lambda d: d["_score"], reverse=True)
        for d in docs:
            d.pop("embedding", None)
        return docs[:limit] if limit else docs
