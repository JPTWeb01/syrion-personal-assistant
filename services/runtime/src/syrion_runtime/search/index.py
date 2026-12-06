"""The local search index (ADR-0033): passages of notes and past chats, in ``syrion.db``.

Search combines two rankings: FTS5's BM25 over the passages' words, and the cosine similarity of
their embeddings to the question's. Reciprocal rank fusion merges them, so a passage that is good
on either shows up, and one good on both comes first. Without embeddings (the model isn't
installed yet) search is by words alone.

Embeddings are float32 vectors of unit length. A few thousand of them are compared in plain
Python fast enough; the index refuses to grow past ``MAX_PASSAGES``.

Removing anything runs with secure_delete, so SQLite overwrites the text instead of leaving it in
free pages, like the chat history.
"""

from __future__ import annotations

import math
import re
import sqlite3
import threading
import time
from array import array
from collections.abc import Callable, Sequence
from dataclasses import dataclass

import numpy as np
import numpy.typing as npt
from sqlalchemy import Connection, Engine, bindparam, delete, func, insert, select, text, update

from syrion_runtime.search.chunks import Passage
from syrion_runtime.storage.models import SearchChunk, SearchDoc

MAX_PASSAGES = 20_000
MAX_BYTES = 200 * 1024 * 1024
RRF_K = 60
CANDIDATES = 50  # from each ranking
# Below this cosine similarity a passage is unrelated, however it ranks (nomic-embed-text puts
# unrelated text around 0.3-0.45 and related text above 0.5).
MIN_SIMILARITY = 0.5
MAX_QUERY_WORDS = 24
_WORD = re.compile(r"\w+", re.UNICODE)
_STOP_WORDS = (
    "a an and are as at be but by can did do does for from had has have how i if in is it its "
    "me my no not of on or so that the their them then there these they this to was we were what "
    "when where which who why will with you your about into than"
)
_STOP = frozenset(_STOP_WORDS.split())


class IndexFull(Exception):  # noqa: N818 - a refusal
    """Adding this would pass the passage or size cap."""


@dataclass(frozen=True, slots=True)
class DocInfo:
    id: int
    sha256: str
    size: int
    mtime: int


@dataclass(frozen=True, slots=True)
class Hit:
    chunk_id: int
    source: str
    path: str
    heading: str
    text: str
    sha256: str
    mtime: int
    score: float


@dataclass(frozen=True, slots=True)
class IndexStats:
    documents: dict[str, int]
    passages: int
    embedded: int
    bytes: int


def pack(vector: Sequence[float]) -> bytes:
    """A unit-length float32 vector; a zero vector packs as is."""
    norm = math.sqrt(sum(x * x for x in vector)) or 1.0
    return array("f", (x / norm for x in vector)).tobytes()


def unpack(data: bytes) -> array[float]:
    vector = array("f")
    vector.frombytes(data)
    return vector


def fts_query(question: str) -> str | None:
    """An FTS5 query matching any meaningful word of the question, each quoted as a phrase so
    nothing in it is read as FTS syntax. None when no word is left."""
    words: list[str] = []
    for word in _WORD.findall(question.casefold()):
        if len(word) < 2 or word in _STOP or word in words:
            continue
        words.append(word)
        if len(words) >= MAX_QUERY_WORDS:
            break
    if not words:
        return None
    return " OR ".join(f'"{w}"' for w in words)


@dataclass(frozen=True, slots=True)
class _Vectors:
    """Every embedding of one length as one matrix, so a question is scored in one product."""

    ids: npt.NDArray[np.int64]
    sources: npt.NDArray[np.object_]
    matrix: npt.NDArray[np.float32]  # one unit-length row per passage


@dataclass(frozen=True, slots=True)
class _Cache:
    source_of: dict[int, str]  # every passage, embedded or not
    by_length: dict[int, _Vectors]


def _secure_delete(connection: Connection) -> None:
    connection.exec_driver_sql("PRAGMA secure_delete=ON")


class SearchIndex:
    def __init__(self, engine: Engine, clock: Callable[[], float] = time.time) -> None:
        self._engine = engine
        self._clock = clock
        self._lock = threading.Lock()
        self._cache: _Cache | None = None  # rebuilt after any change

    def _changed(self) -> None:
        with self._lock:
            self._cache = None

    # -- reading ---------------------------------------------------------------------------------

    def documents(self, source: str) -> dict[str, DocInfo]:
        with self._engine.connect() as connection:
            rows = connection.execute(
                select(
                    SearchDoc.path, SearchDoc.id, SearchDoc.sha256, SearchDoc.size, SearchDoc.mtime
                ).where(SearchDoc.source == source)
            )
            return {r.path: DocInfo(r.id, r.sha256, r.size, r.mtime) for r in rows}

    def stats(self) -> IndexStats:
        with self._engine.connect() as connection:
            docs = dict(
                connection.execute(
                    select(SearchDoc.source, func.count()).group_by(SearchDoc.source)
                ).all()
            )
            passages, embedded, size = connection.execute(
                select(
                    func.count(),
                    func.count(SearchChunk.embedding),
                    func.coalesce(
                        func.sum(
                            func.length(SearchChunk.text)
                            + func.coalesce(func.length(SearchChunk.embedding), 0)
                        ),
                        0,
                    ),
                )
            ).one()
        return IndexStats(
            {str(k): int(v) for k, v in docs.items()}, int(passages), int(embedded), int(size)
        )

    def unembedded(self, limit: int) -> list[tuple[int, str, str]]:
        """Passages still without an embedding: (id, heading, text)."""
        with self._engine.connect() as connection:
            rows = connection.execute(
                select(SearchChunk.id, SearchChunk.heading, SearchChunk.text)
                .where(SearchChunk.embedding.is_(None))
                .order_by(SearchChunk.id)
                .limit(limit)
            )
            return [(r.id, r.heading, r.text) for r in rows]

    # -- writing ---------------------------------------------------------------------------------

    def put(
        self,
        source: str,
        path: str,
        *,
        sha256: str,
        size: int,
        mtime: int,
        classification: str,
        passages: Sequence[Passage],
        embeddings: Sequence[Sequence[float]] | None = None,
    ) -> None:
        """Replace a document and its passages. Raises IndexFull past the caps."""
        now = int(self._clock())
        added = sum(len(p.text) for p in passages)
        with self._engine.begin() as connection:
            _secure_delete(connection)
            old = connection.execute(
                select(SearchDoc.id).where(SearchDoc.source == source, SearchDoc.path == path)
            ).scalar_one_or_none()
            if old is not None:
                connection.execute(delete(SearchDoc).where(SearchDoc.id == old))
            count, size_now = connection.execute(
                select(
                    func.count(),
                    func.coalesce(
                        func.sum(
                            func.length(SearchChunk.text)
                            + func.coalesce(func.length(SearchChunk.embedding), 0)
                        ),
                        0,
                    ),
                )
            ).one()
            if count + len(passages) > MAX_PASSAGES or size_now + added > MAX_BYTES:
                raise IndexFull(path)
            doc_id = connection.execute(
                insert(SearchDoc)
                .values(
                    source=source,
                    path=path,
                    sha256=sha256,
                    size=size,
                    mtime=mtime,
                    classification=classification,
                    indexed_at=now,
                )
                .returning(SearchDoc.id)
            ).scalar_one()
            if passages:
                connection.execute(
                    insert(SearchChunk),
                    [
                        {
                            "doc_id": doc_id,
                            "position": n,
                            "heading": p.heading,
                            "text": p.text,
                            "embedding": None if embeddings is None else pack(embeddings[n]),
                        }
                        for n, p in enumerate(passages)
                    ],
                )
        self._changed()

    def touch(self, source: str, path: str, *, size: int, mtime: int) -> None:
        """The file was saved again with the same content: remember its new size and time."""
        with self._engine.begin() as connection:
            connection.execute(
                update(SearchDoc)
                .where(SearchDoc.source == source, SearchDoc.path == path)
                .values(size=size, mtime=mtime)
            )

    def set_embeddings(self, vectors: Sequence[tuple[int, Sequence[float]]]) -> None:
        with self._engine.begin() as connection:
            connection.execute(
                update(SearchChunk)
                .where(SearchChunk.id == bindparam("cid"))
                .values(embedding=bindparam("vec")),
                [{"cid": cid, "vec": pack(v)} for cid, v in vectors],
            )
        self._changed()

    def remove(self, source: str, paths: Sequence[str]) -> int:
        if not paths:
            return 0
        with self._engine.begin() as connection:
            _secure_delete(connection)
            gone = connection.execute(
                delete(SearchDoc).where(SearchDoc.source == source, SearchDoc.path.in_(paths))
            ).rowcount
        self._changed()
        return int(gone or 0)

    def clear(self, source: str | None = None) -> int:
        """Forget a source (or everything); the text is overwritten and the log checkpointed."""
        with self._engine.begin() as connection:
            _secure_delete(connection)
            query = delete(SearchDoc)
            if source is not None:
                query = query.where(SearchDoc.source == source)
            gone = int(connection.execute(query).rowcount or 0)
            if source is None:
                connection.exec_driver_sql("INSERT INTO search_fts(search_fts) VALUES ('rebuild')")
        self._changed()
        self._checkpoint()
        return gone

    def _checkpoint(self) -> None:
        raw = self._engine.raw_connection()
        try:
            cursor = raw.cursor()
            try:
                cursor.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            finally:
                cursor.close()
        except sqlite3.Error:
            pass
        finally:
            raw.close()

    # -- searching -------------------------------------------------------------------------------

    def _load(self, connection: Connection) -> _Cache:
        with self._lock:
            if self._cache is None:
                source_of: dict[int, str] = {}
                grouped: dict[int, tuple[list[int], list[str], list[bytes]]] = {}
                rows = connection.execute(
                    select(SearchChunk.id, SearchDoc.source, SearchChunk.embedding).join(
                        SearchDoc, SearchDoc.id == SearchChunk.doc_id
                    )
                )
                for cid, source, embedding in rows:
                    source_of[cid] = source
                    if embedding is not None:
                        ids, sources, blobs = grouped.setdefault(len(embedding), ([], [], []))
                        ids.append(cid)
                        sources.append(source)
                        blobs.append(embedding)
                self._cache = _Cache(
                    source_of,
                    {
                        size // 4: _Vectors(
                            np.array(ids, dtype=np.int64),
                            np.array(sources, dtype=object),
                            np.frombuffer(b"".join(blobs), dtype=np.float32).reshape(
                                len(blobs), size // 4
                            ),
                        )
                        for size, (ids, sources, blobs) in grouped.items()
                    },
                )
            return self._cache

    def search(
        self,
        question: str,
        sources: Sequence[str],
        *,
        vector: Sequence[float] | None = None,
        limit: int = 8,
    ) -> list[Hit]:
        if not sources:
            return []
        wanted = list(sources)
        ranks: dict[int, float] = {}
        with self._engine.connect() as connection:
            cache = self._load(connection)
            query = fts_query(question)
            if query is not None:
                words = connection.execute(
                    text(
                        "SELECT rowid FROM search_fts WHERE search_fts MATCH :q "
                        "ORDER BY bm25(search_fts) LIMIT :n"
                    ),
                    {"q": query, "n": CANDIDATES * 4},
                ).scalars()
                kept = [cid for cid in words if cache.source_of.get(cid) in wanted][:CANDIDATES]
                for rank, cid in enumerate(kept):
                    ranks[cid] = ranks.get(cid, 0.0) + 1.0 / (RRF_K + rank + 1)
            if vector is not None:
                for rank, cid in enumerate(_nearest(cache, wanted, unpack(pack(vector)))):
                    ranks[cid] = ranks.get(cid, 0.0) + 1.0 / (RRF_K + rank + 1)
            best = sorted(ranks.items(), key=lambda item: (-item[1], item[0]))[:limit]
            if not best:
                return []
            rows = {
                r.id: r
                for r in connection.execute(
                    select(
                        SearchChunk.id,
                        SearchChunk.heading,
                        SearchChunk.text,
                        SearchDoc.source,
                        SearchDoc.path,
                        SearchDoc.sha256,
                        SearchDoc.mtime,
                    )
                    .join(SearchDoc, SearchDoc.id == SearchChunk.doc_id)
                    .where(
                        SearchChunk.id.in_([cid for cid, _ in best]),
                        # read now, not from the cache: never a passage of a source left out
                        SearchDoc.source.in_(wanted),
                    )
                )
            }
        return [
            Hit(cid, r.source, r.path, r.heading, r.text, r.sha256, r.mtime, score)
            for cid, score in best
            if (r := rows.get(cid)) is not None
        ]


def _nearest(cache: _Cache, sources: list[str], vector: array[float]) -> list[int]:
    """The passages closest to ``vector`` among ``sources``: at most CANDIDATES, highest
    similarity first (a tie goes to the newer passage), none below MIN_SIMILARITY."""
    vectors = cache.by_length.get(len(vector))
    if vectors is None:
        return []
    keep = np.flatnonzero(np.isin(vectors.sources, sources))
    if keep.size == 0:
        return []
    scores = (vectors.matrix @ np.frombuffer(vector, dtype=np.float32))[keep]
    ids = vectors.ids[keep]
    order = np.lexsort((-ids, -scores))[:CANDIDATES]
    return [int(ids[n]) for n in order if scores[n] >= MIN_SIMILARITY]
