"""Local RAG over ChromaDB with on-device sentence-transformer embeddings.

Embeddings are computed locally with all-MiniLM-L6-v2; ChromaDB persists to
``memory/chroma``. Each agent gets its own collection so retrieval stays
domain-scoped. The whole module degrades gracefully: if the vector stack is
unavailable, James keeps working without retrieval instead of crashing.
"""

from __future__ import annotations

import sys
import threading

import config

EMBED_MODEL = "all-MiniLM-L6-v2"
KNOWLEDGE_COLLECTION = "knowledge"
_CHUNK_CHARS = 1000
_CHUNK_OVERLAP = 150

_lock = threading.Lock()
_client = None
_embedder = None
_unavailable = False


def _ensure_backend() -> bool:
    """Lazily initialise ChromaDB + the embedding function. Returns availability."""
    global _client, _embedder, _unavailable
    if _unavailable:
        return False
    if _client is not None and _embedder is not None:
        return True
    with _lock:
        if _client is not None and _embedder is not None:
            return True
        try:
            import chromadb
            from chromadb.utils import embedding_functions

            config.CHROMA_DIR.mkdir(parents=True, exist_ok=True)
            _embedder = embedding_functions.SentenceTransformerEmbeddingFunction(
                model_name=EMBED_MODEL
            )
            _client = chromadb.PersistentClient(path=str(config.CHROMA_DIR))
            return True
        except Exception as exc:
            print(f"[rag] Vector store unavailable ({exc}); retrieval disabled.", file=sys.stderr)
            _unavailable = True
            return False


def available() -> bool:
    """Cheap availability check that does NOT load the embedding model.

    Used by the frequently-polled /status endpoint. Reports the real state once
    the backend has been initialised, otherwise reports whether the vector stack
    is importable without paying the model-load cost.
    """
    if _unavailable:
        return False
    if _client is not None and _embedder is not None:
        return True
    try:
        import importlib.util

        return importlib.util.find_spec("chromadb") is not None
    except Exception:
        return False


def warmup() -> bool:
    """Force the (slow) embedding backend to initialise. Call at startup."""
    return _ensure_backend()


def _collection(name: str):
    if not _ensure_backend():
        return None
    safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in name)[:60] or "default"
    return _client.get_or_create_collection(name=safe, embedding_function=_embedder)


def _chunk(text: str) -> list[str]:
    text = text.strip()
    if len(text) <= _CHUNK_CHARS:
        return [text] if text else []
    chunks: list[str] = []
    start = 0
    while start < len(text):
        end = start + _CHUNK_CHARS
        chunks.append(text[start:end])
        start = end - _CHUNK_OVERLAP
    return chunks


def add_document(collection: str, text: str, doc_id: str, metadata: dict | None = None) -> int:
    """Chunk and upsert a document into a collection. Returns chunk count."""
    coll = _collection(collection)
    if coll is None:
        return 0
    chunks = _chunk(text)
    if not chunks:
        return 0
    ids = [f"{doc_id}::{i}" for i in range(len(chunks))]
    metadatas = [{**(metadata or {}), "doc_id": doc_id, "chunk": i} for i in range(len(chunks))]
    coll.upsert(ids=ids, documents=chunks, metadatas=metadatas)
    return len(chunks)


def search(collection: str, query: str, k: int = 4) -> list[dict]:
    coll = _collection(collection)
    if coll is None or not query.strip():
        return []
    try:
        res = coll.query(query_texts=[query], n_results=k)
    except Exception as exc:
        print(f"[rag] query failed: {exc}", file=sys.stderr)
        return []
    docs = (res.get("documents") or [[]])[0]
    metas = (res.get("metadatas") or [[]])[0]
    dists = (res.get("distances") or [[]])[0]
    out = []
    for i, doc in enumerate(docs):
        out.append(
            {
                "text": doc,
                "metadata": metas[i] if i < len(metas) else {},
                "distance": dists[i] if i < len(dists) else None,
            }
        )
    return out


def context_for(collection: str, query: str, k: int = 4, max_chars: int = 1800) -> str:
    """Return retrieved snippets formatted for injection into a system prompt."""
    hits = search(collection, query, k)
    if not hits:
        return ""
    parts, total = [], 0
    for hit in hits:
        source = hit["metadata"].get("source", hit["metadata"].get("doc_id", "kennisbank"))
        snippet = f"[{source}] {hit['text'].strip()}"
        if total + len(snippet) > max_chars:
            break
        parts.append(snippet)
        total += len(snippet)
    return "\n\n".join(parts)


def index_knowledge_base() -> dict:
    """Index all markdown/text files under KNOWLEDGE_ROOT into the knowledge collection."""
    if not _ensure_backend():
        return {"indexed_files": 0, "chunks": 0, "available": False}
    root = config.KNOWLEDGE_ROOT
    if not root.exists():
        return {"indexed_files": 0, "chunks": 0, "available": True}

    files = list(root.rglob("*.md")) + list(root.rglob("*.txt"))
    total_chunks = 0
    indexed = 0
    for path in files:
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        rel = str(path.relative_to(root))
        chunks = add_document(
            KNOWLEDGE_COLLECTION,
            text,
            doc_id=rel,
            metadata={"source": rel, "path": str(path)},
        )
        if chunks:
            total_chunks += chunks
            indexed += 1
    return {"indexed_files": indexed, "chunks": total_chunks, "available": True}


def knowledge_context(query: str, k: int = 4) -> str:
    return context_for(KNOWLEDGE_COLLECTION, query, k)
