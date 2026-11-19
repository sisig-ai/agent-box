"""Docs embeddings: chunk each doc, embed through Ollama, score in Python.

Storage and scoring live here; the shared model and maths live in
``dashboard.embed``. Vectors sit in ``doc_embedding`` as float32 blobs.
"""

import json
import queue
import threading
import time

import numpy as np

from . import config, db
from . import embed as embed_mod
from .dates import now_iso
from .embed import (
    DEFAULT_MIN_SCORE,
    EXCERPT_CHARS,
    EmbedError,
    VectorCache,
    chunk,
    content_hash,
    cosine,  # noqa: F401 - re-exported; tests call docs_embed.cosine
    document_input,
    embed_texts,
    order_hits,
    pack,
    query_input,
)

# One shared in-RAM vector index; the embed worker keeps it current.
_CACHE = VectorCache()

# Tests (and callers that want manual control) turn the background worker off:
# enqueue becomes a no-op and index_doc is called explicitly.
_AUTO_INDEX = True
_QUEUE = queue.Queue()
_WORKER = None
_WORKER_LOCK = threading.Lock()

# ---------------------------------------------------------------- storage


def init_schema(conn):
    """Create the vector table and the doc columns that track index state."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS doc_embedding (
            doc_id     INTEGER NOT NULL,
            chunk      INTEGER NOT NULL,
            model      TEXT NOT NULL,
            dim        INTEGER NOT NULL,
            vector     BLOB NOT NULL,
            text       TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL,
            PRIMARY KEY (doc_id, chunk, model)
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS doc_embedding_model ON doc_embedding (model)")
    columns = {row[1] for row in conn.execute("PRAGMA table_info(doc)")}
    if "embed_hash" not in columns:
        conn.execute("ALTER TABLE doc ADD COLUMN embed_hash TEXT")
    if "embed_model" not in columns:
        conn.execute("ALTER TABLE doc ADD COLUMN embed_model TEXT")
    if "embed_at" not in columns:
        conn.execute("ALTER TABLE doc ADD COLUMN embed_at TEXT")


def drop(doc_id, conn=None):
    """Remove every stored vector for one doc (called on delete)."""
    own = conn is None
    conn = conn or db.connect()
    try:
        with conn:
            conn.execute("DELETE FROM doc_embedding WHERE doc_id = ?", (doc_id,))
        _CACHE.replace_key(conn, "doc_embedding", "doc_id", config.EMBED_MODEL, doc_id)
    finally:
        if own:
            conn.close()


def index_doc(conn, doc_id, prefix=None, content=None, model=None):
    """Chunk and embed one doc, replacing its stored vectors. Returns chunk count."""
    model = model or config.EMBED_MODEL
    row = conn.execute("SELECT prefix, content FROM doc WHERE id = ?", (doc_id,)).fetchone()
    if row is None:
        return 0
    prefix = row["prefix"] if prefix is None else prefix
    content = row["content"] if content is None else content
    pieces = chunk(f"{prefix}\n\n{content}")
    if not pieces:
        with conn:
            conn.execute(
                "DELETE FROM doc_embedding WHERE doc_id = ? AND model = ?", (doc_id, model)
            )
            conn.execute(
                "UPDATE doc SET embed_hash = ?, embed_model = ?, embed_at = ? WHERE id = ?",
                (input_hash(content), model, now_iso(), doc_id),
            )
        _CACHE.replace_key(conn, "doc_embedding", "doc_id", model, doc_id)
        return 0
    vectors = embed_texts([document_input(piece) for piece in pieces])
    stamp = now_iso()
    with conn:
        conn.execute("DELETE FROM doc_embedding WHERE doc_id = ? AND model = ?", (doc_id, model))
        conn.executemany(
            "INSERT INTO doc_embedding (doc_id, chunk, model, dim, vector, text, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                (doc_id, index, model, len(vector), pack(vector), piece, stamp)
                for index, (piece, vector) in enumerate(zip(pieces, vectors, strict=True))
            ],
        )
        conn.execute(
            "UPDATE doc SET embed_hash = ?, embed_model = ?, embed_at = ? WHERE id = ?",
            (input_hash(content), model, stamp, doc_id),
        )
    _CACHE.replace_key(conn, "doc_embedding", "doc_id", model, doc_id)
    return len(pieces)


def input_hash(content):
    """Hash of what the model actually sees, so a prefix change invalidates too."""
    return content_hash(document_input(content))


def should_index(content, embed_hash, embed_model, model=None):
    """True when new content (or a new model) makes the stored vectors stale."""
    model = model or config.EMBED_MODEL
    return embed_model != model or embed_hash != input_hash(content)


def needs_index(row, model=None):
    """True when a doc row is missing vectors, stale, or from another model."""
    return should_index(row["content"], row["embed_hash"], row["embed_model"], model)


def pending_count():
    conn = db.connect()
    try:
        rows = conn.execute("SELECT content, embed_hash, embed_model FROM doc").fetchall()
        return sum(1 for row in rows if needs_index(row))
    finally:
        conn.close()


def reindex_all(limit=None):
    """Queue every stale doc; returns how many were queued."""
    conn = db.connect()
    try:
        rows = conn.execute("SELECT id, content, embed_hash, embed_model FROM doc").fetchall()
        stale = [row["id"] for row in rows if needs_index(row)]
    finally:
        conn.close()
    if limit is not None:
        stale = stale[:limit]
    for doc_id in stale:
        enqueue(doc_id)
    return len(stale)


# ---------------------------------------------------------------- worker


def enqueue(doc_id):
    """Mark one doc for (re)indexing; the worker does the network call."""
    if not _AUTO_INDEX:
        return
    _start_worker()
    _QUEUE.put(int(doc_id))


def _start_worker():
    global _WORKER
    if _WORKER is not None and _WORKER.is_alive():
        return
    with _WORKER_LOCK:
        if _WORKER is not None and _WORKER.is_alive():
            return
        _WORKER = threading.Thread(target=_work, name="docs-embed", daemon=True)
        _WORKER.start()


def _work():
    while True:
        doc_id = _QUEUE.get()
        conn = db.connect()
        try:
            index_doc(conn, doc_id)
        except EmbedError:
            # Ollama down or model missing: leave embed_hash NULL so a later
            # reindex or edit retries. Writes must never fail because of this.
            pass
        except Exception:  # noqa: BLE001 - the worker must survive any doc
            pass
        finally:
            conn.close()
            _QUEUE.task_done()


def wait_idle(timeout=30):
    """Block until the queue drains (tests and reindex reports)."""
    deadline = time.time() + timeout
    while not _QUEUE.empty() and time.time() < deadline:
        time.sleep(0.02)
    time.sleep(0.05)


# ---------------------------------------------------------------- search


def search(
    query,
    prefix=None,
    prefix_q=None,
    author=None,
    limit=50,
    sort="blend",
    conn=None,
    min_score=None,
    recency_weight=None,
    recency_tau_days=None,
):
    """Cosine-rank chunks of the active model; best chunk per doc wins.

    Chunks are scored from the in-RAM vector cache with one matvec; doc
    metadata is fetched only for docs whose best chunk clears the threshold,
    under the same prefix/author filters as before.
    """
    query = (query or "").strip()
    if not query:
        raise EmbedError("q is required")
    started = time.time()
    vector = np.asarray(embed_texts([query_input(query)])[0], dtype=np.float32)
    own = conn is None
    conn = conn or db.connect()
    try:
        matrix, rows, _key_rows = _CACHE.snapshot(
            conn, "doc_embedding", "doc_id", config.EMBED_MODEL
        )
        if matrix.shape[1] == len(vector):
            scores = matrix @ vector
        else:
            scores = np.zeros(0, dtype=np.float32)
        threshold = DEFAULT_MIN_SCORE if min_score is None else float(min_score)
        best_chunk = {}
        for i in np.nonzero(scores >= threshold)[0]:
            doc_id = rows[i][0]
            score = float(scores[i])
            current = best_chunk.get(doc_id)
            if current is None or score > current[0]:
                best_chunk[doc_id] = (score, int(i))
        meta = {}
        if best_chunk:
            clauses, args = [], []
            if prefix:
                escaped = prefix.replace("%", chr(92) + "%").replace("_", chr(92) + "_")
                clauses.append("(prefix = ? OR prefix LIKE ? ESCAPE '\\')")
                args.extend([prefix, f"{escaped}/%"])
            if prefix_q:
                escaped = prefix_q.replace("%", chr(92) + "%").replace("_", chr(92) + "_")
                clauses.append("prefix LIKE ? ESCAPE '\\'")
                args.append(f"%{escaped}%")
            if author is not None:
                if author == "":
                    clauses.append("(author IS NULL OR author = '')")
                else:
                    clauses.append("author = ? COLLATE NOCASE")
                    args.append(author)
            extra = (" AND " + " AND ".join(clauses)) if clauses else ""
            ids = list(best_chunk)
            for start in range(0, len(ids), 500):
                batch = ids[start : start + 500]
                marks = ",".join("?" for _ in batch)
                for row in conn.execute(
                    "SELECT id, prefix, author, tags, updated_at, length(content) AS size"
                    " FROM doc WHERE id IN (" + marks + ")" + extra,
                    (*batch, *args),
                ):
                    meta[row["id"]] = row
        indexed = conn.execute(
            "SELECT count(DISTINCT doc_id) FROM doc_embedding WHERE model = ?",
            (config.EMBED_MODEL,),
        ).fetchone()[0]
        total = conn.execute("SELECT count(*) FROM doc").fetchone()[0]
    finally:
        if own:
            conn.close()

    hits = []
    for doc_id, (score, row_i) in best_chunk.items():
        row = meta.get(doc_id)
        if row is None:
            continue  # dropped by the prefix/author filters
        hits.append(
            {
                "id": doc_id,
                "prefix": row["prefix"],
                "author": row["author"],
                "tags": json.loads(row["tags"] or "[]"),
                "updated_at": row["updated_at"],
                "size": row["size"],
                "score": round(score, 4),
                "excerpt": " ".join((rows[row_i][2] or "").split())[:EXCERPT_CHARS],
            }
        )
    ranked = order_hits(
        hits,
        sort,
        recency_weight=recency_weight,
        recency_tau_days=recency_tau_days,
    )
    hits = ranked[: max(1, min(limit, 200))]
    return {
        "q": query,
        "model": config.EMBED_MODEL,
        "hits": hits,
        "count": len(hits),
        "indexed": indexed,
        "total": total,
        "pending": max(0, total - indexed),
        "took_ms": int((time.time() - started) * 1000),
    }


def search_unified(
    query,
    prefix=None,
    prefix_q=None,
    author=None,
    limit=50,
    sort="blend",
    min_score=None,
    recency_weight=None,
    recency_tau_days=None,
    semantic_limit=None,
    half_life_days=None,
    conn=None,
):
    """Merge FTS and semantic hits into one list via weighted RRF + decay.

    Both passes run independently: FTS ordered by bm25 (position in its list),
    semantic by cosine. ``rrf_fuse`` merges the two rank lists — the FTS list
    carries ``EXACT_WEIGHT`` so exact-text matches weigh most, and a doc found
    by both lists fuses above either alone — then multiplies an exponential
    half-life over age so newer results bubble up. ``rank`` on each hit is the
    fused score; ``score`` stays the raw source score (1.0 for FTS, cosine for
    semantic). ``semantic_limit`` caps the semantic-only additions (the weak-
    match tail of a cosine search is usually noise). Each hit carries ``kind``
    ("exact" or "semantic") so the UI can style them differently.
    """
    from . import docs as docs_mod  # local import to avoid circular dependency

    started = time.time()
    q = (query or "").strip()

    # --- FTS pass (bm25 order is the rank order) ---
    fts_hits = {}
    try:
        fts_data = docs_mod.search(q, prefix=prefix, prefix_q=prefix_q, author=author, limit=limit)
        for hit in fts_data.get("hits", []):
            fts_hits[hit["prefix"]] = {
                **hit,
                "score": 1.0,
                "kind": "exact",
                "excerpt": hit.get("snippet") or hit.get("prefix_snip") or "",
            }
    except Exception:
        pass  # FTS failure is non-fatal; semantic alone is still useful

    # --- Semantic pass (cosine order is the rank order) ---
    sem_hits = {}
    if q:
        try:
            sem_data = search(
                q,
                prefix=prefix,
                prefix_q=prefix_q,
                author=author,
                limit=semantic_limit or limit,
                sort="score",
                conn=conn,
                min_score=min_score,
                recency_weight=recency_weight,
                recency_tau_days=recency_tau_days,
            )
            for hit in sem_data.get("hits", []):
                if hit["prefix"] not in fts_hits:
                    sem_hits[hit["prefix"]] = {**hit, "kind": "semantic"}
        except EmbedError:
            pass  # semantic unavailable; FTS alone still works

    # --- Fuse (weighted RRF) and decay (half-life over age) ---
    by_prefix = {**fts_hits, **sem_hits}
    fused = embed_mod.rrf_fuse(
        [
            (embed_mod.EXACT_WEIGHT, list(fts_hits.keys())),
            (1.0, list(sem_hits.keys())),
        ],
        ages={p: hit.get("updated_at") for p, hit in by_prefix.items()},
        half_life_days=(
            embed_mod.DECAY_HALF_LIFE_DAYS if half_life_days is None else half_life_days
        ),
    )
    ordered = sorted(
        by_prefix.items(),
        key=lambda pair: (fused[pair[0]], pair[1]["score"]),
        reverse=True,
    )
    if sort == "recent":
        ordered.sort(key=lambda pair: str(pair[1].get("updated_at") or ""), reverse=True)
    hits = []
    for prefix, hit in ordered[: max(1, min(limit, 200))]:
        hits.append({**hit, "rank": round(fused[prefix], 6)})

    return {
        "q": query,
        "model": config.EMBED_MODEL,
        "hits": hits,
        "count": len(hits),
        "took_ms": int((time.time() - started) * 1000),
    }
