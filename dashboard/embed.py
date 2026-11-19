"""Local embeddings shared by Docs and Ops Board search.

One Ollama call per batch, plus the chunking, cosine and blob helpers both
indexes use. The vector tables stay separate (docs chunks, card chunks) because
their rows join different parents; only this part is common.
"""

import array
import hashlib
import json
import math
import re
import threading
import urllib.error
import urllib.request
from datetime import datetime

import numpy as np

from . import config

# Default ordering for semantic hits. Relevance leads, and a fresh item gets a
# bounded nudge so a slightly older, slightly better match can lose to a current
# one: rank = score + 0.1 * exp(-age_days / 30). At zero age the boost is 0.10,
# at 30 days 0.037, at 90 days 0.005, so it breaks ties without overruling the
# vector score. Callers can ask for pure "score" or "recent" instead.
RECENCY_WEIGHT = 0.10
RECENCY_TAU_DAYS = 30
SORTS = ("blend", "score", "recent")

CHUNK_CHARS = 1200
CHUNK_OVERLAP = 200
MAX_CHUNKS = 60
DEFAULT_MIN_SCORE = 0.35
EXCERPT_CHARS = 280


class EmbedError(Exception):
    """Embedding backend unavailable or answering with garbage."""


# ---------------------------------------------------------------- embedding


def document_input(text):
    """Text as the model expects a document: task prefix plus the chunk."""
    return config.EMBED_DOC_PREFIX + text


def query_input(text):
    """Text as the model expects a query: task prefix plus the question."""
    return config.EMBED_QUERY_PREFIX + text


def embed_texts(texts):
    """Return one vector per text from the configured Ollama model."""
    if not texts:
        return []
    body = json.dumps(
        {"model": config.EMBED_MODEL, "input": list(texts), "keep_alive": config.EMBED_KEEP_ALIVE}
    ).encode()
    request = urllib.request.Request(
        f"{config.OLLAMA_URL}/api/embed",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=config.EMBED_TIMEOUT_S) as response:
            payload = json.loads(response.read().decode())
    except urllib.error.HTTPError as error:
        detail = error.read().decode(errors="replace")[:200]
        raise EmbedError(f"ollama answered {error.code}: {detail}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise EmbedError(
            f"ollama unreachable at {config.OLLAMA_URL} ({type(error).__name__}); "
            f"start it with `ollama serve` and `ollama pull {config.EMBED_MODEL}`"
        ) from None
    except ValueError as error:
        raise EmbedError(f"ollama returned invalid JSON: {error}") from None
    vectors = payload.get("embeddings")
    if not isinstance(vectors, list) or len(vectors) != len(texts):
        raise EmbedError("ollama returned no embeddings")
    return vectors


def chunk(text):
    """Split content into overlapping windows that respect paragraph breaks."""
    clean = (text or "").strip()
    if not clean:
        return []
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", clean) if p.strip()]
    chunks, current = [], ""
    for paragraph in paragraphs:
        while len(paragraph) > CHUNK_CHARS:
            head, paragraph = paragraph[:CHUNK_CHARS], paragraph[CHUNK_CHARS - CHUNK_OVERLAP :]
            if current:
                chunks.append(current)
                current = ""
            chunks.append(head)
        if not current:
            current = paragraph
        elif len(current) + 2 + len(paragraph) <= CHUNK_CHARS:
            current += "\n\n" + paragraph
        else:
            chunks.append(current)
            tail = current[-CHUNK_OVERLAP:]
            current = tail + "\n\n" + paragraph
    if current:
        chunks.append(current)
    return chunks[:MAX_CHUNKS]


def age_days(updated_at, now=None):
    """Age of an ISO timestamp in days; 0 for anything in the future or broken."""
    try:
        stamp = datetime.fromisoformat(str(updated_at))
    except (TypeError, ValueError):
        return 0.0
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=datetime.now().astimezone().tzinfo)
    now = now or datetime.now().astimezone()
    return max(0.0, (now - stamp).total_seconds() / 86400)


def blend_rank(score, updated_at, now=None, weight=RECENCY_WEIGHT, tau_days=RECENCY_TAU_DAYS):
    """Semantic score plus an exponential age nudge (see RECENCY_WEIGHT)."""
    return score + weight * math.exp(-age_days(updated_at, now) / tau_days)


# Weighted reciprocal-rank fusion for the unified search. Classic RRF (Cormack
# et al. 2009) merges ranked lists with incomparable score scales by comparing
# positions instead of scores: each list contributes 1/(k + rank). k=60 is the
# paper's robust constant — it dampens the top-vs-second gap so one list's
# ordering noise cannot dominate. Lists may carry weights (standard weighted
# RRF): the FTS list gets EXACT_WEIGHT so exact-text matches outweigh equal-
# ranking semantic hits, and a doc found by both lists fuses above either alone.
# Decay then multiplies an exponential half-life over age so newer results
# bubble up; it is a multiplier (not an additive nudge) so a fresh doc can
# genuinely overtake a stale one rather than just win ties.
RRF_K = 60
EXACT_WEIGHT = 2.0
DECAY_HALF_LIFE_DAYS = 30.0


def rrf_fuse(rank_lists, ages=None, k=RRF_K, now=None, half_life_days=DECAY_HALF_LIFE_DAYS):
    """Fuse ranked lists into one score per key.

    ``rank_lists`` is [(weight, [key, ...]), ...] best-first within each list.
    ``ages`` maps key -> updated_at for the half-life decay; a key with no age
    or ``half_life_days=None`` skips the decay. Returns {key: fused score}.
    """
    fused = {}
    for weight, keys in rank_lists:
        for position, key in enumerate(keys, start=1):
            fused.setdefault(key, 0.0)
            fused[key] += weight * (1.0 / (k + position))
    if half_life_days and ages:
        decay = math.log(2) / float(half_life_days)
        for key, updated_at in ages.items():
            if key in fused:
                fused[key] *= math.exp(-decay * age_days(updated_at, now))
    return fused


def order_hits(hits, sort="blend", now=None, recency_weight=None, recency_tau_days=None):
    """Annotate hits with ``rank`` and return them in the requested order."""
    if sort not in SORTS:
        sort = "blend"
    weight = RECENCY_WEIGHT if recency_weight is None else float(recency_weight)
    tau = RECENCY_TAU_DAYS if recency_tau_days is None else float(recency_tau_days)
    for hit in hits:
        hit["rank"] = round(blend_rank(hit["score"], hit.get("updated_at"), now, weight, tau), 4)
    if sort == "recent":
        return sorted(hits, key=lambda hit: str(hit.get("updated_at") or ""), reverse=True)
    if sort == "score":
        return sorted(hits, key=lambda hit: hit["score"], reverse=True)
    return sorted(hits, key=lambda hit: (hit["rank"], hit["score"]), reverse=True)


def cosine(a, b):
    """Dot product of two L2-normalised vectors (Ollama normalises)."""
    if len(a) != len(b):
        return 0.0
    # numpy dot is ~10x faster than pure-Python zip-sum for 768-d vectors
    return float(np.dot(a, b))


def content_hash(text):
    return hashlib.sha256((text or "").encode()).hexdigest()


def _pack(vector):
    return array.array("f", [float(x) for x in vector]).tobytes()


def _unpack(blob):
    values = array.array("f")
    values.frombytes(blob)
    return values


def pack(vector):
    return _pack(vector)


def unpack(blob):
    return _unpack(blob)


# ---------------------------------------------------------------- vector cache


class VectorCache:
    """In-RAM cosine index for one (database, model) pair.

    Search used to re-read every chunk row (~90 MB of vectors plus text) from
    SQLite per query and cosine-score them row by row; this keeps the stacked
    float32 matrix resident and answers with one matvec. The embed workers
    swap in a fresh immutable snapshot per changed key, so readers take one
    attribute reference and never see a torn matrix/rows pair.
    """

    def __init__(self):
        self._snapshot = None  # (matrix, rows, key_rows); rows = ((key, chunk, text), ...)
        self._source = None  # (str(db_path), model)
        self._lock = threading.Lock()

    def snapshot(self, conn, table, key_col, model):
        """The current (matrix, rows, key_rows); loads from SQLite on first use."""
        source = (str(config.DB_PATH), model)
        snap = self._snapshot
        if snap is not None and self._source == source:
            return snap
        with self._lock:
            if self._snapshot is not None and self._source == source:
                return self._snapshot
            self._snapshot = self._build(conn, table, key_col, model)
            self._source = source
            return self._snapshot

    def _build(self, conn, table, key_col, model):
        db_rows = conn.execute(
            f"SELECT {key_col}, chunk, vector, text FROM {table}"
            f" WHERE model = ? ORDER BY {key_col}, chunk",
            (model,),
        ).fetchall()
        if not db_rows:
            return np.zeros((0, 0), dtype=np.float32), (), {}
        pieces = [np.frombuffer(row[2], dtype=np.float32) for row in db_rows]
        matrix = np.vstack(pieces)
        rows = tuple((row[0], row[1], row[3]) for row in db_rows)
        grouped = {}
        for index, row in enumerate(rows):
            grouped.setdefault(row[0], []).append(index)
        return matrix, rows, {key: tuple(ix) for key, ix in grouped.items()}

    def replace_key(self, conn, table, key_col, model, key_id):
        """Refresh one key's rows after an index write; a gone key drops out.

        No-op when the cache is cold or built for another database/model —
        the next search rebuilds it anyway."""
        source = (str(config.DB_PATH), model)
        with self._lock:
            if self._snapshot is None or self._source != source:
                return
            matrix, rows, key_rows = self._snapshot
            keep = np.ones(len(rows), dtype=bool)
            stale = key_rows.get(key_id, ())
            if stale:
                keep[np.asarray(stale, dtype=np.int64)] = False
            kept_indices = np.nonzero(keep)[0]
            kept_rows = [rows[i] for i in kept_indices]
            fresh = conn.execute(
                f"SELECT {key_col}, chunk, vector, text FROM {table}"
                f" WHERE model = ? AND {key_col} = ? ORDER BY chunk",
                (model, key_id),
            ).fetchall()
            new_key_rows = dict(key_rows)
            new_key_rows.pop(key_id, None)
            if fresh:
                add_matrix = np.vstack(
                    [np.frombuffer(row[2], dtype=np.float32) for row in fresh]
                )
                base = len(kept_rows)
                new_matrix = np.vstack([matrix[keep], add_matrix])
                kept_rows = kept_rows + [(row[0], row[1], row[3]) for row in fresh]
                new_key_rows[key_id] = tuple(range(base, base + len(fresh)))
            else:
                new_matrix = matrix[keep]
            self._snapshot = (new_matrix, tuple(kept_rows), new_key_rows)
