"""Incremental catalogue and exact cosine search in bounded batches."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from collections.abc import Iterable, Iterator
from itertools import batched
import os
from pathlib import Path
import sqlite3
import sys
from time import monotonic

import numpy as np

from .audio import (
    DIMENSIONS, KNOWN_PIPELINE_IDS, PIPELINE_ID, Embedder, SilentTrack, TrackError,
    model_pipeline_id,
)

CATALOG_MISMATCH = (
    "Incompatible catalogue. It was built with a different model or pipeline; "
    "delete it or use a separate database."
)


AUDIO_EXTENSIONS = {
    ".aac", ".aif", ".aiff", ".alac", ".ape", ".dsf", ".dff", ".flac", ".m4a",
    ".m4b", ".mp2", ".mp3", ".mp4", ".mpc", ".ogg", ".oga", ".opus", ".tak",
    ".tta", ".wav", ".wma", ".wv",
}
VECTOR_BYTES = DIMENSIONS * np.dtype("<f4").itemsize
BOUNDARY_BYTES = DIMENSIONS * np.dtype("<f2").itemsize
SEARCH_BATCH_SIZE = 4096
CALIBRATION_SAMPLES = 512


@dataclass(frozen=True)
class Calibration:
    samples: int
    nn_distance_median: float
    pair_distance_median: float
    pair_distance_p05: float
    pair_distance_p95: float


@dataclass(frozen=True)
class Track:
    path: Path
    key: str
    mtime_ns: int
    size: int

    @classmethod
    def read(cls, path: Path):
        stat = path.stat()
        return cls(path, path_key(path), stat.st_mtime_ns, stat.st_size)


@dataclass(frozen=True)
class Neighbor:
    path: str
    score: float


def path_key(path: Path) -> str:
    return os.path.normcase(os.path.abspath(path))


def write_playlist(destination: Path, paths: Iterable[str]) -> None:
    paths = list(paths)
    if any("\n" in path or "\r" in path for path in paths):
        raise ValueError("A result contains a line break and cannot be exported to M3U8.")
    with destination.open("x", encoding="utf-8-sig", newline="\r\n") as playlist:
        playlist.write("#EXTM3U\n")
        playlist.writelines(f"{path}\n" for path in paths)


def log(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def walk_audio(roots: list[Path], on_error):
    for root in roots:
        if root.is_file():
            if root.suffix.lower() not in AUDIO_EXTENSIONS:
                raise ValueError(f"Unsupported audio extension: {root}")
            yield root
            continue
        for folder, directories, files in os.walk(root, onerror=on_error):
            parent = Path(folder)
            directories[:] = [
                name for name in directories if not (parent / name).is_junction()
            ]
            for name in files:
                path = parent / name
                if path.suffix.lower() in AUDIO_EXTENSIONS:
                    yield path


@contextmanager
def open_catalog(path: Path, write: bool = False, *, create: bool = True,
                 pipeline_id: str | None = None, timeout: float = 30):
    if write and create:
        path.parent.mkdir(parents=True, exist_ok=True)
    mode = "ro"
    if write:
        mode = "rwc" if create else "rw"
    conn = sqlite3.connect(
        path.absolute().as_uri() + f"?mode={mode}",
        uri=True, timeout=timeout,
    )
    accepted = {pipeline_id} if pipeline_id is not None else KNOWN_PIPELINE_IDS
    try:
        if write:
            conn.execute("BEGIN IMMEDIATE")
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version == 0 and write and create and not conn.execute("SELECT 1 FROM sqlite_schema").fetchone():
            conn.execute("CREATE TABLE pipeline (id TEXT NOT NULL)")
            conn.execute("INSERT INTO pipeline VALUES (?)", (pipeline_id or PIPELINE_ID,))
            conn.execute(f"""
                CREATE TABLE tracks (
                    id INTEGER PRIMARY KEY,
                    path_key TEXT NOT NULL UNIQUE,
                    path TEXT NOT NULL,
                    mtime_ns INTEGER NOT NULL,
                    size INTEGER NOT NULL,
                    embedding BLOB CHECK (length(embedding) = {VECTOR_BYTES}),
                    error TEXT,
                    CHECK ((embedding IS NULL) <> (error IS NULL))
                )
            """)
            conn.execute("PRAGMA user_version = 1")
            version = 1
        if version != 1:
            raise ValueError(CATALOG_MISMATCH)
        stored = conn.execute("SELECT id FROM pipeline").fetchall()
        if len(stored) != 1 or stored[0][0] not in accepted:
            raise ValueError(CATALOG_MISMATCH)
        if write:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS silent_tracks (
                    path_key TEXT PRIMARY KEY, path TEXT NOT NULL, mtime_ns INTEGER NOT NULL, size INTEGER NOT NULL
                ) WITHOUT ROWID
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS track_tags (
                    path_key TEXT PRIMARY KEY,
                    mtime_ns INTEGER NOT NULL,
                    size INTEGER NOT NULL,
                    artist TEXT NOT NULL,
                    title TEXT NOT NULL,
                    album TEXT NOT NULL,
                    album_artist TEXT NOT NULL,
                    musicbrainz_id TEXT,
                    duration REAL
                ) WITHOUT ROWID
            """)
            conn.execute(f"""
                CREATE TABLE IF NOT EXISTS track_boundaries (
                    path_key TEXT PRIMARY KEY,
                    mtime_ns INTEGER NOT NULL,
                    size INTEGER NOT NULL,
                    start_vec BLOB NOT NULL CHECK (length(start_vec) = {BOUNDARY_BYTES}),
                    end_vec BLOB NOT NULL CHECK (length(end_vec) = {BOUNDARY_BYTES})
                ) WITHOUT ROWID
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS catalog_stats (
                    pipeline_id TEXT PRIMARY KEY,
                    samples INTEGER NOT NULL,
                    nn_distance_median REAL NOT NULL,
                    pair_distance_median REAL NOT NULL,
                    pair_distance_p05 REAL NOT NULL,
                    pair_distance_p95 REAL NOT NULL
                ) WITHOUT ROWID
            """)
            conn.commit()
            conn.execute("PRAGMA journal_mode = WAL")
        yield conn
    finally:
        conn.close()


def require_model_pipeline(conn: sqlite3.Connection, model: Path) -> None:
    expected = model_pipeline_id(model)
    if conn.execute("SELECT id FROM pipeline").fetchall() != [(expected,)]:
        raise ValueError(CATALOG_MISMATCH)


def lookup(conn: sqlite3.Connection, key: str):
    return conn.execute(
        "SELECT mtime_ns, size, embedding, error FROM tracks WHERE path_key = ?", (key,)
    ).fetchone()


def encode_boundaries(start: np.ndarray, end: np.ndarray) -> tuple[bytes, bytes]:
    return (_as_float16(start), _as_float16(end))


def _as_float16(vector: np.ndarray) -> bytes:
    values = np.asarray(vector, dtype=np.float32).reshape(-1)
    if values.shape != (DIMENSIONS,) or not np.isfinite(values).all():
        raise ValueError("Unexpected boundary embedding shape.")
    return values.astype("<f2").tobytes()


def _embed_boundaries(embedder: Embedder, path: Path):
    method = getattr(embedder, "embed_boundaries", None)
    if method is None:
        return None
    try:
        start, end = method(path)
        return encode_boundaries(start, end)
    except (TrackError, OSError, ValueError, TypeError, AttributeError):
        return None


def analyze(embedder: Embedder, track: Track, *, boundaries: bool = False):
    combined = getattr(embedder, "embed_with_boundaries", None) if boundaries else None
    if combined is not None:
        try:
            combined_result = combined(track.path)
        except SilentTrack as exc:
            return track, None, exc
        except (TrackError, OSError) as exc:
            return track, None, str(exc)
        try:
            vector, start, end = combined_result
        except (TypeError, ValueError):
            vector = None
        if isinstance(vector, np.ndarray) and vector.shape == (DIMENSIONS,):
            try:
                encoded = encode_boundaries(start, end)
            except (TypeError, ValueError):
                encoded = None
            return track, vector.astype("<f4", copy=False).tobytes(), None, encoded
    try:
        vector = embedder.embed(track.path).astype("<f4", copy=False).tobytes()
    except SilentTrack as exc:
        return track, None, exc
    except (TrackError, OSError) as exc:
        return track, None, str(exc)
    if not boundaries:
        return track, vector, None
    return track, vector, None, _embed_boundaries(embedder, track.path)


def analyze_boundaries(embedder: Embedder, track: Track):
    return track, _embed_boundaries(embedder, track.path)


def catalogue_counts(conn: sqlite3.Connection) -> tuple[int, int, int]:
    if has_silence_table(conn):
        return conn.execute("""
            SELECT count(embedding), count(error), (SELECT count(*) FROM silent_tracks) FROM tracks
        """).fetchone()
    return conn.execute("SELECT count(embedding), count(error), 0 FROM tracks").fetchone()


def boundary_counts(conn: sqlite3.Connection) -> tuple[int, int]:
    """Return (ready, missing) boundary rows for currently indexed tracks."""
    indexed, = conn.execute("SELECT count(*) FROM tracks WHERE embedding IS NOT NULL").fetchone()
    if not has_boundary_cache(conn):
        return 0, indexed
    ready, = conn.execute("""
        SELECT count(b.path_key) FROM tracks t
        LEFT JOIN track_boundaries b ON b.path_key = t.path_key
            AND b.mtime_ns = t.mtime_ns AND b.size = t.size
        WHERE t.embedding IS NOT NULL
    """).fetchone()
    return ready, indexed - ready


def has_silence_table(conn: sqlite3.Connection) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = 'silent_tracks'"
    ).fetchone() is not None


def cached_silence(conn: sqlite3.Connection, track: Track) -> bool:
    return conn.execute(
        "SELECT 1 FROM silent_tracks WHERE path_key = ? AND mtime_ns = ? AND size = ?",
        (track.key, track.mtime_ns, track.size),
    ).fetchone() is not None


def has_tag_cache(conn: sqlite3.Connection) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = 'track_tags'"
    ).fetchone() is not None


def lookup_tags(conn: sqlite3.Connection, key: str, mtime_ns: int, size: int):
    return conn.execute(
        "SELECT artist, title, album, album_artist, musicbrainz_id, duration FROM track_tags "
        "WHERE path_key = ? AND mtime_ns = ? AND size = ?",
        (key, mtime_ns, size),
    ).fetchone()


def has_boundary_cache(conn: sqlite3.Connection) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = 'track_boundaries'"
    ).fetchone() is not None


def lookup_boundaries(conn: sqlite3.Connection, key: str, mtime_ns: int, size: int):
    return conn.execute(
        "SELECT start_vec, end_vec FROM track_boundaries "
        "WHERE path_key = ? AND mtime_ns = ? AND size = ?",
        (key, mtime_ns, size),
    ).fetchone()


def cached_boundary_ids(conn: sqlite3.Connection, ids: Iterable[int]) -> dict[int, tuple[bytes, bytes]]:
    cached = {}
    for batch in batched(ids, 500):
        placeholders = ",".join("?" * len(batch))
        rows = conn.execute(f"""
            SELECT t.id, b.start_vec, b.end_vec FROM tracks t
            JOIN track_boundaries b ON b.path_key = t.path_key
                AND b.mtime_ns = t.mtime_ns AND b.size = t.size
            WHERE t.id IN ({placeholders})
        """, batch)
        cached.update({row[0]: (row[1], row[2]) for row in rows})
    return cached


def has_calibration_table(conn: sqlite3.Connection) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = 'catalog_stats'"
    ).fetchone() is not None


def lookup_calibration(conn: sqlite3.Connection) -> Calibration | None:
    try:
        if not has_calibration_table(conn):
            return None
        pipeline = conn.execute("SELECT id FROM pipeline").fetchall()
        if len(pipeline) != 1:
            return None
        row = conn.execute(
            "SELECT samples, nn_distance_median, pair_distance_median, pair_distance_p05, pair_distance_p95 "
            "FROM catalog_stats WHERE pipeline_id = ?", pipeline[0]
        ).fetchone()
    except sqlite3.Error:
        return None
    return Calibration(*row) if row is not None else None


def sample_embedding_rows(conn: sqlite3.Connection, limit: int) -> list[tuple[int, bytes]]:
    """Return up to limit embedding rows spread across the primary-key range.

    Looking rows up by evenly spaced primary keys avoids scanning the whole
    embedding table, which is expensive when embeddings are stored inline.
    """
    if limit <= 0:
        return []
    try:
        first, last = conn.execute("SELECT min(id), max(id) FROM tracks").fetchone()
    except sqlite3.Error:
        return []
    if first is None or last is None:
        return []
    if last - first + 1 <= limit:
        return conn.execute(
            "SELECT id, embedding FROM tracks WHERE embedding IS NOT NULL ORDER BY id"
        ).fetchall()
    if limit == 1:
        targets = [first]
    else:
        targets = [first + (last - first) * index // (limit - 1) for index in range(limit)]
    rows = []
    for offset in range(0, len(targets), 512):
        chunk = targets[offset:offset + 512]
        placeholders = ",".join("?" * len(chunk))
        rows.extend(conn.execute(
            f"SELECT id, embedding FROM tracks WHERE id IN ({placeholders}) "
            "AND embedding IS NOT NULL ORDER BY id", chunk
        ).fetchall())
    rows.sort(key=lambda row: row[0])
    return rows


def sample_embeddings(conn: sqlite3.Connection, samples: int = CALIBRATION_SAMPLES) -> Calibration | None:
    try:
        total, = conn.execute("SELECT count(*) FROM tracks WHERE embedding IS NOT NULL").fetchone()
    except sqlite3.Error:
        return None
    if total < 2:
        return None
    stride = max(1, total // samples)
    try:
        rows = conn.execute(
            "SELECT embedding FROM tracks WHERE embedding IS NOT NULL AND id % ? = 0 ORDER BY id LIMIT ?",
            (stride, samples),
        ).fetchall()
    except sqlite3.Error:
        return None
    if len(rows) < 2:
        return None
    matrix = np.frombuffer(b"".join(row[0] for row in rows), dtype="<f4").reshape(-1, DIMENSIONS)
    matrix = matrix.astype(np.float64)
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    matrix = matrix / np.where(norms > 1e-12, norms, 1.0)
    similarity = matrix @ matrix.T
    off_diagonal = ~np.eye(len(matrix), dtype=bool)
    distances = np.clip(1 - similarity[off_diagonal], 0, 2)
    nearest = np.max(np.where(off_diagonal, similarity, -np.inf), axis=1)
    nearest_distances = np.clip(1 - nearest, 0, 2)
    return Calibration(
        len(matrix),
        float(np.median(nearest_distances)),
        float(np.median(distances)),
        float(np.percentile(distances, 5)),
        float(np.percentile(distances, 95)),
    )


def refresh_calibration(conn: sqlite3.Connection, samples: int = CALIBRATION_SAMPLES) -> Calibration | None:
    try:
        pipeline = conn.execute("SELECT id FROM pipeline").fetchall()
        if len(pipeline) != 1:
            return None
        stats = sample_embeddings(conn, samples)
        if stats is None:
            return None
        conn.execute(
            "INSERT OR REPLACE INTO catalog_stats VALUES (?, ?, ?, ?, ?, ?)",
            (pipeline[0][0], stats.samples, stats.nn_distance_median, stats.pair_distance_median,
             stats.pair_distance_p05, stats.pair_distance_p95),
        )
        conn.commit()
        return stats
    except sqlite3.Error:
        return None


def save_results(conn: sqlite3.Connection, results, *, only_errors=False) -> tuple[int, int, int, int]:
    saved = failed = deferred = silent = 0
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        for result in results:
            track, vector, error = result[:3]
            boundaries = result[3] if len(result) > 3 else None
            try:
                unchanged = Track.read(track.path) == track
            except OSError as exc:
                log(f"Skipped: {exc}")
                deferred += 1
                continue
            if not unchanged:
                log(f"Changed during indexing, will retry: {track.path}")
                deferred += 1
                continue
            if isinstance(error, SilentTrack):
                if only_errors:
                    accepted = conn.execute(
                        "DELETE FROM tracks WHERE path_key = ? AND error IS NOT NULL", (track.key,)
                    ).rowcount
                else:
                    conn.execute("""
                        DELETE FROM tracks WHERE path_key = ? AND
                            (mtime_ns <> ? OR size <> ? OR error IS NOT NULL)
                    """, (track.key, track.mtime_ns, track.size))
                    accepted = lookup(conn, track.key) is None
                if accepted:
                    conn.execute("INSERT OR REPLACE INTO silent_tracks VALUES (?, ?, ?, ?)",
                                 (track.key, str(track.path), track.mtime_ns, track.size))
                    silent += 1
                else:
                    deferred += 1
                continue
            if cached_silence(conn, track):
                deferred += 1
                continue
            if only_errors:
                cursor = conn.execute("""
                    UPDATE tracks SET path = ?, mtime_ns = ?, size = ?, embedding = ?, error = ?
                    WHERE path_key = ? AND error IS NOT NULL
                """, (str(track.path), track.mtime_ns, track.size, vector, error, track.key))
            else:
                cursor = conn.execute("""
                    INSERT INTO tracks (path_key, path, mtime_ns, size, embedding, error)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT (path_key) DO UPDATE SET
                        path = excluded.path, mtime_ns = excluded.mtime_ns, size = excluded.size,
                        embedding = excluded.embedding, error = excluded.error
                    WHERE tracks.mtime_ns <> excluded.mtime_ns OR tracks.size <> excluded.size
                        OR tracks.embedding IS NULL
                """, (track.key, str(track.path), track.mtime_ns, track.size, vector, error))
            if cursor.rowcount == 0:
                deferred += 1
                continue
            conn.execute("DELETE FROM silent_tracks WHERE path_key = ?", (track.key,))
            if error is None:
                if boundaries is not None:
                    conn.execute(
                        "INSERT OR REPLACE INTO track_boundaries VALUES (?, ?, ?, ?, ?)",
                        (track.key, track.mtime_ns, track.size, boundaries[0], boundaries[1]),
                    )
                saved += 1
            else:
                failed += 1
                log(f"Failed: {track.path}: {error}")
    return saved, failed, deferred, silent


def save_boundary_rows(conn: sqlite3.Connection, results) -> int:
    saved = 0
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        for track, boundaries in results:
            if boundaries is None:
                continue
            try:
                if Track.read(track.path) != track:
                    continue
            except OSError:
                continue
            row = lookup(conn, track.key)
            if row is None or row[:2] != (track.mtime_ns, track.size) or row[2] is None:
                continue
            conn.execute(
                "INSERT OR REPLACE INTO track_boundaries VALUES (?, ?, ?, ?, ?)",
                (track.key, track.mtime_ns, track.size, boundaries[0], boundaries[1]),
            )
            saved += 1
    return saved


def index(
    conn: sqlite3.Connection, roots: list[Path], embedder: Embedder, workers: int,
    retry_errors: bool, *, boundaries: bool = False,
) -> dict:
    walk_errors = 0

    def report_walk_error(exc: OSError) -> None:
        nonlocal walk_errors
        walk_errors += 1
        log(f"Could not scan: {exc}")

    result = index_paths(conn, walk_audio(roots, report_walk_error), embedder, workers, retry_errors,
                         boundaries=boundaries)
    return {**result, "walk_errors": walk_errors}


def index_paths(
    conn: sqlite3.Connection, paths: Iterable[Path], embedder: Embedder, workers: int,
    retry_errors: bool, *, only_errors=False, on_progress=None, boundaries=False,
) -> dict:
    stats = {
        "examined": 0, "indexed": 0, "failed": 0, "unchanged": 0,
        "known_errors": 0, "deferred": 0, "silent": 0, "boundaries": 0,
    }
    started = last_report = monotonic()
    boundaries_available = boundaries and has_boundary_cache(conn)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        for batch in batched(paths, min(32, 4 * workers)):
            pending = {}
            pending_boundaries = {}
            for path in batch:
                stats["examined"] += 1
                try:
                    track = Track.read(path)
                except OSError as exc:
                    log(f"Skipped: {exc}")
                    stats["deferred"] += 1
                    continue
                row = lookup(conn, track.key)
                if track.key in pending or (only_errors and (row is None or row[3] is None)):
                    stats["unchanged"] += 1
                    continue
                if row is None and cached_silence(conn, track):
                    stats["unchanged"] += 1
                    continue
                if row and row[:2] == (track.mtime_ns, track.size):
                    if row[3] is None:
                        if (not only_errors and boundaries_available
                                and lookup_boundaries(conn, track.key, track.mtime_ns, track.size) is None):
                            pending_boundaries[track.key] = track
                        stats["unchanged"] += 1
                        continue
                    if not retry_errors:
                        stats["known_errors"] += 1
                        continue
                pending[track.key] = track
            try:
                results = list(pool.map(
                    lambda track: analyze(embedder, track, boundaries=boundaries),
                    pending.values(),
                ))
                if pending_boundaries and boundaries_available:
                    boundary_results = list(pool.map(
                        lambda track: analyze_boundaries(embedder, track),
                        pending_boundaries.values(),
                    ))
                else:
                    boundary_results = []
            except KeyboardInterrupt:
                pool.shutdown(wait=False, cancel_futures=True)
                raise
            if results:
                saved, failed, deferred, silent = save_results(conn, results, only_errors=only_errors)
                stats["indexed"] += saved
                stats["failed"] += failed
                stats["deferred"] += deferred
                stats["silent"] += silent
            if boundary_results:
                stats["boundaries"] += save_boundary_rows(conn, boundary_results)
            if monotonic() - last_report >= 5:
                log(f'{stats["examined"]} examined, {stats["indexed"]} indexed, {stats["failed"]} failed')
                if on_progress is not None:
                    on_progress(stats["examined"], stats["indexed"])
                last_report = monotonic()
    refresh_calibration(conn)
    return {**stats, "seconds": round(monotonic() - started, 3)}


def backfill_boundaries(conn: sqlite3.Connection, embedder: Embedder, workers: int, *,
                        on_progress=None) -> dict:
    """Compute missing start/end boundary vectors for already indexed tracks."""
    stats = {"candidates": 0, "examined": 0, "backfilled": 0, "failed": 0}
    started = last_report = monotonic()
    if not has_boundary_cache(conn):
        return {**stats, "seconds": 0.0}
    try:
        rows = conn.execute("""
            SELECT t.path, t.path_key, t.mtime_ns, t.size FROM tracks t
            LEFT JOIN track_boundaries b ON b.path_key = t.path_key
                AND b.mtime_ns = t.mtime_ns AND b.size = t.size
            WHERE t.embedding IS NOT NULL AND b.path_key IS NULL
            ORDER BY t.id
        """).fetchall()
    except sqlite3.Error:
        rows = []
    tracks = [Track(Path(path), key, mtime_ns, size) for path, key, mtime_ns, size in rows]
    stats["candidates"] = len(tracks)
    batch_size = min(32, 4 * workers)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for start in range(0, len(tracks), batch_size):
            batch = tracks[start:start + batch_size]
            try:
                results = list(pool.map(
                    lambda track: analyze_boundaries(embedder, track),
                    batch,
                ))
            except KeyboardInterrupt:
                pool.shutdown(wait=False, cancel_futures=True)
                raise
            stats["examined"] += len(batch)
            stats["backfilled"] += save_boundary_rows(conn, results)
            stats["failed"] = stats["candidates"] - stats["backfilled"]
            if monotonic() - last_report >= 5:
                log(f'{stats["examined"]} examined, {stats["candidates"]} missing, '
                    f'{stats["backfilled"]} boundaries saved')
                if on_progress is not None:
                    on_progress(stats["examined"], stats["candidates"], stats["backfilled"])
                last_report = monotonic()
    if on_progress is not None:
        on_progress(stats["examined"], stats["candidates"], stats["backfilled"])
    return {**stats, "seconds": round(monotonic() - started, 3)}


def embedding_batches(conn, selection, parameters=(), *, report=None, fast_count=False):
    if report is not None:
        if fast_count:
            total, = conn.execute("SELECT count(*) FROM tracks").fetchone()
        else:
            total, = conn.execute("SELECT count(*) " + selection, parameters).fetchone()
        if total:
            report(f"Index scan 0% (0/{total} candidates examined).")
        else:
            report("No indexed candidates to examine.")
    examined, next_percent = 0, 25
    cursor = conn.execute("SELECT t.id, t.embedding " + selection, parameters)
    while rows := cursor.fetchmany(SEARCH_BATCH_SIZE):
        yield rows
        if report is not None and total:
            examined += len(rows)
            percent = 100 * examined // total
            if percent >= next_percent:
                report(f"Index scan {percent}% ({examined}/{total} candidates examined).")
                next_percent = (percent // 25 + 1) * 25
    if report is not None and fast_count and examined and examined != total:
        report(f"Index scan 100% ({examined}/{examined} candidates examined).")


def load_similarity_paths(conn: sqlite3.Connection, manifest: Path) -> None:
    conn.execute("CREATE TEMP TABLE similarity_paths (path_key TEXT PRIMARY KEY) WITHOUT ROWID")
    with manifest.open(encoding="utf-8-sig") as stream:
        paths = (Path(line.rstrip("\n")) for line in stream)
        conn.executemany("INSERT OR IGNORE INTO similarity_paths VALUES (?)",
                         ((path_key(path),) for path in paths if path.is_absolute()))


def ranked_neighbors(conn: sqlite3.Connection, query: np.ndarray, omit_key: str | Iterable[str],
                     limit: int | None, *, report=None, filtered=False) -> Iterator[Neighbor]:
    best = []
    batches = []
    keys = [omit_key] if isinstance(omit_key, str) else list(omit_key)
    selection = "FROM tracks t WHERE t.embedding IS NOT NULL"
    parameters: tuple[str, ...] = ()
    if len(keys) == 1:
        selection += " AND t.path_key <> ?"
        parameters = (keys[0],)
    elif keys:
        conn.execute("DROP TABLE IF EXISTS temp.omitted_seed_keys")
        conn.execute("CREATE TEMP TABLE omitted_seed_keys (path_key TEXT PRIMARY KEY) WITHOUT ROWID")
        conn.executemany("INSERT OR IGNORE INTO omitted_seed_keys VALUES (?)", ((key,) for key in keys))
        selection += " AND t.path_key NOT IN (SELECT path_key FROM omitted_seed_keys)"
    if filtered:
        # Resolve keys through the covering index before reading embeddings in row order.
        selection += """
            AND t.id IN (
                SELECT ix.id FROM similarity_paths p CROSS JOIN tracks ix ON ix.path_key = p.path_key
            )
        """
    for rows in embedding_batches(conn, selection, parameters, report=report):
        ids = np.fromiter((row[0] for row in rows), dtype=np.int64, count=len(rows))
        matrix = np.frombuffer(b"".join(row[1] for row in rows), dtype="<f4").reshape(-1, DIMENSIONS)
        scores = np.einsum("ij,j->i", matrix, query)
        if limit is None:
            batches.append((ids, scores))
        else:
            order = np.lexsort((ids, -scores))[:limit]
            best.extend((-float(scores[i]), int(ids[i])) for i in order)
            best = sorted(best)[:limit]
    if batches:
        # Keep only scores and IDs for the full ranking. Read paths as results are consumed.
        ids = np.concatenate([batch_ids for batch_ids, _ in batches])
        scores = np.concatenate([batch_scores for _, batch_scores in batches])
        order = np.lexsort((ids, -scores))
        return neighbor_rows(conn, ((-float(scores[i]), int(ids[i])) for i in order))
    return neighbor_rows(conn, best)


def neighbor_rows(conn, ranking):
    for negative_score, row_id in ranking:
        path, = conn.execute("SELECT path FROM tracks WHERE id = ?", (row_id,)).fetchone()
        yield Neighbor(path, min(1.0, max(-1.0, -negative_score)))


def neighbors(conn: sqlite3.Connection, query: np.ndarray, omit_key: str | Iterable[str], limit: int,
              *, report=None) -> list[Neighbor]:
    return list(ranked_neighbors(conn, query, omit_key, limit, report=report))
