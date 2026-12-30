"""Library-level discovery: sound clusters, outliers, group similarity and bridges."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import cache
from os.path import isfile
from pathlib import Path
import math
import sqlite3

import numpy as np

from .audio import DIMENSIONS, decoder_binary
from .catalog import (
    CALIBRATION_SAMPLES, cached_boundary_ids, embedding_batches, has_boundary_cache, lookup, lookup_tags,
    open_catalog, path_key, sample_embedding_rows,
)
from .discovery import (
    Recording, RecordingReader, recording_from_row, recording_from_tags, save_recordings, song_key,
)
from .journey import (
    BOUNDARY_WEIGHT, MAX_INTERMEDIATE_TRACKS, NO_DURATION_LIMIT, NoJourneyRoute, RouteBoundaries,
    audio_tags, candidate_layers, center_vectors, decode_boundaries, estimate_centering, recording_tags,
    shortest_route,
)


DEFAULT_CLUSTERS = 20
DEFAULT_STRANGE_TRACKS = 20
DEFAULT_CLUSTER_SAMPLES = 20_000
DEFAULT_STRANGE_REFERENCE = 2_048
DEFAULT_STRANGE_NEIGHBORS = 5
TAG_PROBE_WORKERS = 16
TAG_PROBE_BATCH = 64


@dataclass(frozen=True)
class ClusterPick:
    cluster: int
    path: str
    similarity: float
    size: int


@dataclass(frozen=True)
class StrangeTrack:
    path: str
    strangeness: float
    typicality: float


@dataclass(frozen=True)
class GroupMatch:
    kind: str
    artist: str
    album: str
    score: float
    cohesion: float | None
    tracks: int
    path: str


@dataclass
class _GroupAccumulator:
    kind: str
    artist: str
    album: str
    sum: np.ndarray
    norm2: float = 0.0
    count: int = 0

    @property
    def key(self) -> tuple[str, str]:
        return (self.artist, self.album)

    def add(self, vectors: np.ndarray) -> None:
        if len(vectors) == 0:
            return
        norms = np.einsum("ij,ij->i", vectors, vectors)
        self.sum += vectors.sum(axis=0, dtype=np.float64)
        self.norm2 += float(norms.sum())
        self.count += len(vectors)

    def finish(self) -> tuple[np.ndarray, float | None] | None:
        norm = float(np.linalg.norm(self.sum))
        if norm <= 1e-9 or self.count == 0:
            return None
        centroid = (self.sum / norm).astype(np.float32)
        if self.count < 2:
            cohesion = None
        else:
            pair_sum = norm * norm - self.norm2
            cohesion = float(np.clip(pair_sum / (self.count * (self.count - 1)), -1.0, 1.0))
        return centroid, cohesion


def _normalize_rows(vectors: np.ndarray) -> np.ndarray:
    matrix = np.asarray(vectors, dtype=np.float32)
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    return (matrix / np.where(norms > 1e-6, norms, 1.0)).astype(np.float32, copy=False)


def _top_k_mean(similarities: np.ndarray, neighbors: int) -> np.ndarray:
    if similarities.size == 0:
        return np.zeros(similarities.shape[0], dtype=np.float64)
    k = min(max(1, neighbors), similarities.shape[1])
    top = np.partition(similarities, -k, axis=1)[:, -k:]
    finite = np.isfinite(top)
    counts = finite.sum(axis=1)
    sums = np.where(finite, top, 0.0).sum(axis=1)
    return sums / np.maximum(counts, 1)


def kmeans(vectors: np.ndarray, count: int, *, max_iter: int = 30, tolerance: float = 1e-4,
           report=None):
    """Deterministic spherical k-means with farthest-first seeding."""
    points = _normalize_rows(vectors)
    if len(points) == 0 or count <= 0:
        return np.empty((0, points.shape[1]), dtype=np.float32), np.empty(0, dtype=np.int64)
    cluster_count = min(count, len(points))
    mean = points.mean(axis=0, dtype=np.float64)
    mean_norm = float(mean @ mean)
    distances = np.einsum("ij,ij->i", points, points, dtype=np.float64) - 2.0 * (points @ mean) + mean_norm
    first = int(np.argmax(distances))
    centers = [points[first]]
    nearest = 2.0 - 2.0 * (points @ points[first])
    for _ in range(1, cluster_count):
        index = int(np.argmax(nearest))
        if float(nearest[index]) <= 1e-12:
            break
        centers.append(points[index])
        distance = 2.0 - 2.0 * (points @ points[index])
        nearest = np.minimum(nearest, distance)
    center_matrix = _normalize_rows(np.stack(centers))
    if len(center_matrix) == 1:
        return center_matrix, np.zeros(len(points), dtype=np.int64)
    labels = np.full(len(points), -1, dtype=np.int64)
    passes = max(1, max_iter)
    indices = np.arange(len(points))
    for pass_index in range(1, passes + 1):
        similarities = points @ center_matrix.T
        new_labels = np.argmax(similarities, axis=1)
        counts = np.bincount(new_labels, minlength=len(center_matrix))
        for empty in np.flatnonzero(counts == 0):
            assigned = similarities[indices, new_labels]
            for candidate in np.argsort(assigned):
                if counts[new_labels[candidate]] > 1:
                    counts[new_labels[candidate]] -= 1
                    new_labels[candidate] = empty
                    counts[empty] = 1
                    break
        membership = np.zeros((len(center_matrix), len(points)), dtype=np.float32)
        membership[new_labels, indices] = 1.0
        sums = membership @ points
        norms = np.linalg.norm(sums, axis=1, keepdims=True)
        updated = np.where(norms > 1e-9, sums / np.where(norms > 1e-9, norms, 1.0), center_matrix)
        updated = updated.astype(np.float32)
        shift = float(np.max(np.linalg.norm(updated - center_matrix, axis=1)))
        converged = np.array_equal(new_labels, labels) or shift <= tolerance
        labels, center_matrix = new_labels, updated
        if converged:
            if report is not None:
                report(f"Clustering completed after {pass_index} passes (100%).")
            break
        if report is not None:
            report(f"Clustering pass {pass_index}/{passes} "
                   f"({pass_index * 100 // passes}%).")
    else:
        if report is not None:
            report(f"Clustering completed after {passes} passes (100%).")
    return center_matrix, labels


def strangeness_scores(vectors: np.ndarray, reference: np.ndarray | None = None, *,
                       neighbors: int = DEFAULT_STRANGE_NEIGHBORS) -> np.ndarray:
    """Return 1 - mean top-neighbor similarity; higher means more isolated."""
    queries = _normalize_rows(vectors)
    if len(queries) == 0:
        return np.empty(0, dtype=np.float64)
    if reference is None:
        similarities = queries @ queries.T
        np.fill_diagonal(similarities, -np.inf)
    else:
        refs = _normalize_rows(reference)
        if len(refs) == 0:
            return np.ones(len(queries), dtype=np.float64)
        similarities = queries @ refs.T
    return np.clip(1.0 - _top_k_mean(similarities, neighbors), 0.0, 2.0)


def _catalog_mean(conn: sqlite3.Connection, center: bool) -> np.ndarray | None:
    if not center:
        return None
    space = estimate_centering(conn)
    return None if space is None else space.mean


def _embedding_sample(conn: sqlite3.Connection, limit: int) -> tuple[np.ndarray, np.ndarray]:
    rows = sample_embedding_rows(conn, limit)
    if not rows:
        return np.empty(0, dtype=np.int64), np.empty((0, DIMENSIONS), dtype=np.float32)
    ids = np.fromiter((row[0] for row in rows), dtype=np.int64, count=len(rows))
    matrix = np.frombuffer(b"".join(row[1] for row in rows), dtype="<f4").reshape(-1, DIMENSIONS)
    return ids, matrix


def _paths_by_ids(conn: sqlite3.Connection, ids) -> dict[int, Path]:
    result = {}
    for item in ids:
        row = conn.execute("SELECT path FROM tracks WHERE id = ?", (int(item),)).fetchone()
        if row is not None:
            result[int(item)] = Path(row[0])
    return result


def one_per_cluster(database: Path, count: int = DEFAULT_CLUSTERS, *,
                    samples: int = DEFAULT_CLUSTER_SAMPLES, center: bool = True,
                    report=None) -> list[ClusterPick]:
    """Pick the most representative accessible track from each sound cluster."""
    if count <= 0:
        raise ValueError("The number of sound clusters must be positive.")
    if samples <= 0:
        raise ValueError("The cluster sample size must be positive.")
    with open_catalog(database) as conn:
        conn.execute("BEGIN")
        mean = _catalog_mean(conn, center)
        ids, matrix = _embedding_sample(conn, samples)
        if len(ids) == 0:
            return []
        if mean is not None:
            matrix = center_vectors(matrix, mean)
        else:
            matrix = _normalize_rows(matrix)
        if report is not None:
            report(f"Clustering {len(ids)} sampled tracks into up to {count} sound clusters (0%).")
        centers, _ = kmeans(matrix, count, report=report)
        cluster_count = len(centers)
        if cluster_count == 0:
            return []
        best_similarity = np.full(cluster_count, -np.inf, dtype=np.float64)
        best_paths: list[Path | None] = [None] * cluster_count
        sizes = np.zeros(cluster_count, dtype=np.int64)
        selection = "FROM tracks t WHERE t.embedding IS NOT NULL ORDER BY t.id"
        for rows in embedding_batches(conn, selection, report=report, fast_count=True):
            batch_ids = np.fromiter((row[0] for row in rows), dtype=np.int64, count=len(rows))
            batch_matrix = np.frombuffer(b"".join(row[1] for row in rows), dtype="<f4").reshape(-1, DIMENSIONS)
            if mean is not None:
                batch_matrix = center_vectors(batch_matrix, mean)
            else:
                batch_matrix = _normalize_rows(batch_matrix)
            similarities = batch_matrix @ centers.T
            labels = np.argmax(similarities, axis=1)
            sizes += np.bincount(labels, minlength=cluster_count)
            candidates = []
            for cluster in np.flatnonzero(np.bincount(labels, minlength=cluster_count)):
                members = np.flatnonzero(labels == cluster)
                local = similarities[members, cluster]
                winner = int(members[int(np.argmax(local))])
                similarity = float(similarities[winner, cluster])
                if similarity > best_similarity[cluster]:
                    candidates.append((int(cluster), int(batch_ids[winner]), similarity))
            if not candidates:
                continue
            paths = _paths_by_ids(conn, (item[1] for item in candidates))
            for cluster, item_id, similarity in candidates:
                path = paths.get(item_id)
                if path is not None and isfile(path) and similarity > best_similarity[cluster]:
                    best_similarity[cluster] = similarity
                    best_paths[cluster] = path
        return [
            ClusterPick(int(cluster), str(best_paths[cluster]), float(best_similarity[cluster]),
                        int(sizes[cluster]))
            for cluster in range(cluster_count) if best_paths[cluster] is not None
        ]


def strange_tracks(database: Path, limit: int = DEFAULT_STRANGE_TRACKS, *,
                   reference: int = DEFAULT_STRANGE_REFERENCE,
                   neighbors: int = DEFAULT_STRANGE_NEIGHBORS, center: bool = True,
                   report=None) -> list[StrangeTrack]:
    """Rank the least typical tracks by their distance from their nearest neighbors."""
    if limit <= 0:
        raise ValueError("The number of strange tracks must be positive.")
    if reference <= 0:
        raise ValueError("The reference sample size must be positive.")
    if neighbors <= 0:
        raise ValueError("The number of neighbors must be positive.")
    with open_catalog(database) as conn:
        conn.execute("BEGIN")
        mean = _catalog_mean(conn, center)
        ref_ids, ref_matrix = _embedding_sample(conn, reference)
        if len(ref_ids) < 2:
            return []
        if mean is not None:
            ref_matrix = center_vectors(ref_matrix, mean)
        else:
            ref_matrix = _normalize_rows(ref_matrix)
        ref_positions = {int(item): index for index, item in enumerate(ref_ids)}
        top_ids = np.empty(0, dtype=np.int64)
        top_scores = np.empty(0, dtype=np.float64)
        if report is not None:
            report(f"Comparing the library against {len(ref_ids)} reference tracks (0%).")
        selection = "FROM tracks t WHERE t.embedding IS NOT NULL ORDER BY t.id"
        for rows in embedding_batches(conn, selection, report=report, fast_count=True):
            batch_ids = np.fromiter((row[0] for row in rows), dtype=np.int64, count=len(rows))
            batch_matrix = np.frombuffer(b"".join(row[1] for row in rows), dtype="<f4").reshape(-1, DIMENSIONS)
            if mean is not None:
                batch_matrix = center_vectors(batch_matrix, mean)
            else:
                batch_matrix = _normalize_rows(batch_matrix)
            similarities = batch_matrix @ ref_matrix.T
            for row_index, item in enumerate(batch_ids):
                column = ref_positions.get(int(item))
                if column is not None:
                    similarities[row_index, column] = -np.inf
            typicality = _top_k_mean(similarities, neighbors)
            scores = np.clip(1.0 - typicality, 0.0, 2.0)
            top_ids = np.concatenate((top_ids, batch_ids))
            top_scores = np.concatenate((top_scores, scores))
            order = np.lexsort((top_ids, -top_scores))[:limit]
            top_ids, top_scores = top_ids[order], top_scores[order]
        paths = _paths_by_ids(conn, top_ids)
        results = []
        for item, score in zip(top_ids, top_scores):
            path = paths.get(int(item))
            if path is None or not isfile(path):
                continue
            typical = float(np.clip(1.0 - score, -1.0, 1.0))
            results.append(StrangeTrack(str(path), float(score), typical))
        return results


def _probe_missing_tags(database: Path, *, probe: bool, report=None) -> None:
    if not probe:
        return
    with open_catalog(database) as conn:
        missing = conn.execute("""
            SELECT t.path FROM tracks t
            LEFT JOIN track_tags g ON g.path_key = t.path_key
                AND g.mtime_ns = t.mtime_ns AND g.size = t.size
            WHERE t.embedding IS NOT NULL AND g.path_key IS NULL
            ORDER BY t.id
        """).fetchall()
    if not missing:
        return
    ffprobe = decoder_binary("ffprobe")
    if not ffprobe:
        raise ValueError("Reading library tags requires FFprobe.")
    pending = {}
    reader = RecordingReader(lambda path, probe_duration=False: _read_recording_tags(path, ffprobe),
                             database, pending)
    total = len(missing)
    processed = 0
    try:
        with ThreadPoolExecutor(max_workers=TAG_PROBE_WORKERS) as workers:
            if report is not None:
                report(f"Reading library tags: 0/{total} tracks checked (0%).")
            for offset in range(0, total, TAG_PROBE_BATCH):
                batch = [Path(row[0]) for row in missing[offset:offset + TAG_PROBE_BATCH]]
                list(workers.map(reader, batch))
                processed += len(batch)
                if pending:
                    save_recordings(database, pending)
                    pending.clear()
                if report is not None:
                    percent = processed * 100 // total
                    report(f"Reading library tags: {processed}/{total} tracks checked ({percent}%).")
    finally:
        reader.close()
        if pending:
            save_recordings(database, pending)


def _read_recording_tags(path: Path, ffprobe):
    from .discovery import read_recording

    return read_recording(path, ffprobe)


def _group_accumulators(conn: sqlite3.Connection, group_by: str, *, center: bool):
    if group_by not in {"album", "artist"}:
        raise ValueError("Group by either album or artist.")
    mean = _catalog_mean(conn, center)
    accumulators: dict[tuple[str, str], _GroupAccumulator] = {}
    query = """
        SELECT t.embedding, g.artist, g.album, g.album_artist
        FROM tracks t JOIN track_tags g ON g.path_key = t.path_key
            AND g.mtime_ns = t.mtime_ns AND g.size = t.size
        WHERE t.embedding IS NOT NULL
        ORDER BY t.id
    """
    cursor = conn.execute(query)
    while rows := cursor.fetchmany(1024):
        matrix = np.frombuffer(b"".join(row[0] for row in rows), dtype="<f4").reshape(-1, DIMENSIONS)
        if mean is not None:
            vectors = center_vectors(matrix, mean)
        else:
            vectors = _normalize_rows(matrix)
        keys = []
        details = []
        for _, artist, album, album_artist in rows:
            if group_by == "album":
                credit = album_artist or artist
                if not credit or not album:
                    keys.append(None)
                    details.append(None)
                else:
                    keys.append((credit, album))
                    details.append(("album", credit, album))
            else:
                if not artist:
                    keys.append(None)
                    details.append(None)
                else:
                    keys.append((artist, ""))
                    details.append(("artist", artist, ""))
        grouped: dict[tuple[str, str], list[int]] = {}
        for index, key in enumerate(keys):
            if key is not None:
                grouped.setdefault(key, []).append(index)
        for key, indexes in grouped.items():
            accumulator = accumulators.get(key)
            if accumulator is None:
                kind, artist, album = details[indexes[0]]
                accumulator = _GroupAccumulator(kind, artist, album, np.zeros(DIMENSIONS, dtype=np.float64))
                accumulators[key] = accumulator
            accumulator.add(vectors[indexes])
    finished = {}
    for key, accumulator in accumulators.items():
        done = accumulator.finish()
        if done is not None:
            centroid, cohesion = done
            finished[key] = (accumulator, centroid, cohesion)
    return finished, mean


def _source_key(record: Recording, group_by: str) -> tuple[str, str] | None:
    if group_by == "album":
        return record.album_key
    return (record.artist, "") if record.artist else None


def _source_record(database: Path, source: Path, *, probe_missing: bool = True) -> Recording:
    source = source.absolute()
    if not source.is_file():
        raise ValueError(f"The source track is not an accessible file: {source}")
    pending = {}
    reader = RecordingReader(lambda path, probe_duration=False: _read_recording_tags(
        path, decoder_binary("ffprobe")), database, pending) if probe_missing else RecordingReader(
        lambda path, probe_duration=False: Recording(), database, pending)
    try:
        record = reader(source)
    finally:
        reader.close()
    if pending:
        save_recordings(database, pending)
    if record is None:
        raise ValueError(f"Could not read tags for the source track: {source}")
    return record


def _group_representatives(conn: sqlite3.Connection, needed: dict[tuple[str, str], np.ndarray],
                           group_by: str, mean: np.ndarray | None) -> dict[tuple[str, str], tuple[Path, float]]:
    best: dict[tuple[str, str], tuple[Path, float]] = {}
    if not needed:
        return best
    query = """
        SELECT t.embedding, t.path, g.artist, g.album, g.album_artist
        FROM tracks t JOIN track_tags g ON g.path_key = t.path_key
            AND g.mtime_ns = t.mtime_ns AND g.size = t.size
        WHERE t.embedding IS NOT NULL
        ORDER BY t.id
    """
    cursor = conn.execute(query)
    while rows := cursor.fetchmany(1024):
        matrix = np.frombuffer(b"".join(row[0] for row in rows), dtype="<f4").reshape(-1, DIMENSIONS)
        if mean is not None:
            vectors = center_vectors(matrix, mean)
        else:
            vectors = _normalize_rows(matrix)
        for index, (_, path, artist, album, album_artist) in enumerate(rows):
            if group_by == "album":
                credit = album_artist or artist
                key = (credit, album) if credit and album else None
            else:
                key = (artist, "") if artist else None
            centroid = needed.get(key) if key is not None else None
            if centroid is None:
                continue
            similarity = float(vectors[index] @ centroid)
            previous = best.get(key)
            candidate = Path(path)
            if previous is None or similarity > previous[1]:
                if isfile(candidate):
                    best[key] = (candidate, similarity)
    return best


def _group_match(accumulator: _GroupAccumulator, centroid: np.ndarray, cohesion: float | None,
                 score: float, path: Path) -> GroupMatch:
    return GroupMatch(accumulator.kind, accumulator.artist, accumulator.album, float(score),
                      cohesion, accumulator.count, str(path))


def group_discovery(database: Path, source: Path, limit: int = 20, *,
                    group_by: str = "album", center: bool = True, probe_missing: bool = True,
                    report=None) -> tuple[GroupMatch, list[GroupMatch]]:
    """Return the source group summary and similar groups in one catalogue pass."""
    if limit < 0:
        raise ValueError("The number of similar groups must not be negative.")
    record = _source_record(database, source, probe_missing=probe_missing)
    key = _source_key(record, group_by)
    if key is None:
        noun = "album" if group_by == "album" else "artist"
        raise ValueError(f"The source track has no {noun} tag.")
    _probe_missing_tags(database, probe=probe_missing, report=report)
    with open_catalog(database) as conn:
        conn.execute("BEGIN")
        groups, mean = _group_accumulators(conn, group_by, center=center)
        if key not in groups:
            raise ValueError("The source track is not part of the tagged library.")
        source_accumulator, source_centroid, source_cohesion = groups[key]
        ranked = []
        for other_key, (accumulator, centroid, cohesion) in groups.items():
            if other_key == key:
                continue
            score = float(source_centroid @ centroid)
            ranked.append((-score, accumulator.artist, accumulator.album, other_key,
                           accumulator, centroid, cohesion))
        ranked.sort(key=lambda item: item[:3])
        selected = ranked[:limit] if limit else []
        needed = {key: source_centroid, **{item[3]: item[5] for item in selected}}
        representatives = _group_representatives(conn, needed, group_by, mean)
        if key not in representatives:
            raise ValueError("No accessible track represents the source group.")
        source_match = _group_match(source_accumulator, source_centroid, source_cohesion, 1.0,
                                    representatives[key][0])
        results = []
        for negative_score, _, _, other_key, accumulator, centroid, cohesion in selected:
            representative = representatives.get(other_key)
            if representative is None:
                continue
            results.append(_group_match(accumulator, centroid, cohesion, -negative_score,
                                        representative[0]))
        return source_match, results


def group_summary(database: Path, source: Path, *, group_by: str = "album",
                  center: bool = True, probe_missing: bool = True, report=None) -> GroupMatch:
    """Return one group's centroid, cohesion and representative track."""
    summary, _ = group_discovery(database, source, 0, group_by=group_by, center=center,
                                 probe_missing=probe_missing, report=report)
    return summary


def similar_groups(database: Path, source: Path, limit: int = 20, *,
                   group_by: str = "album", center: bool = True, probe_missing: bool = True,
                   report=None) -> list[GroupMatch]:
    """Find albums or artists whose centered sound resembles the source group."""
    if limit <= 0:
        raise ValueError("The number of similar groups must be positive.")
    _, matches = group_discovery(database, source, limit, group_by=group_by, center=center,
                                 probe_missing=probe_missing, report=report)
    return matches


def _group_centroid(conn: sqlite3.Connection, paths, mean: np.ndarray | None):
    vectors = []
    accessible = []
    for path in paths:
        absolute = Path(path).absolute()
        try:
            track = Path(absolute)
            stat = track.stat()
        except OSError as exc:
            raise ValueError(f"The group track is not accessible: {absolute}") from exc
        key = path_key(absolute)
        row = lookup(conn, key)
        if row is None or row[:2] != (stat.st_mtime_ns, stat.st_size) or row[2] is None:
            raise ValueError(f"The group track is not indexed: {absolute}")
        vector = np.frombuffer(row[2], dtype="<f4")
        centered = center_vectors(vector, mean)
        vectors.append(centered)
        accessible.append((absolute, centered))
    if not vectors:
        raise ValueError("Choose at least one track for each group.")
    centroid = np.mean(np.stack(vectors), axis=0, dtype=np.float64)
    norm = float(np.linalg.norm(centroid))
    if not np.isfinite(norm) or norm <= 1e-9:
        raise ValueError("The group tracks do not have a comparable sound.")
    return (centroid / norm).astype(np.float32), accessible


def _reserved_song_keys(conn: sqlite3.Connection, paths) -> set:
    reserved = set()
    for path in paths:
        try:
            stat = Path(path).stat()
        except OSError:
            continue
        row = lookup_tags(conn, path_key(path), stat.st_mtime_ns, stat.st_size)
        if row is None:
            continue
        record = recording_from_row(row)
        song = song_key({"artist": record.artist, "title": record.title}, Path(path))
        if song is not None:
            reserved.add(song)
    return reserved


def plan_group_journey(database: Path, source_tracks, destination_tracks, count: int = 9, *,
                       center: bool = True, use_boundaries: bool = True,
                       boundary_weight: float = BOUNDARY_WEIGHT,
                       report=None) -> list[Path]:
    """Plan a smooth route from a source track group to a destination track group."""
    source_tracks = [Path(path).absolute() for path in source_tracks]
    destination_tracks = [Path(path).absolute() for path in destination_tracks]
    if not source_tracks or not destination_tracks:
        raise ValueError("Choose at least one track for each group.")
    if not 0 <= count <= MAX_INTERMEDIATE_TRACKS:
        raise ValueError(f"Choose 0 to {MAX_INTERMEDIATE_TRACKS} bridge tracks.")
    if (not isinstance(boundary_weight, (int, float)) or not math.isfinite(boundary_weight)
            or not 0 <= boundary_weight <= 1):
        raise ValueError("Boundary weight must be between 0 and 1.")
    with open_catalog(database) as conn:
        conn.execute("BEGIN")
        space = estimate_centering(conn, has_boundaries=False) if center else None
        mean = space.mean if space is not None else None
        start, source_vectors = _group_centroid(conn, source_tracks, mean)
        finish, destination_vectors = _group_centroid(conn, destination_tracks, mean)
        if count == 0:
            source_rep = max(source_vectors, key=lambda item: float(item[1] @ start))[0]
            destination_rep = max(destination_vectors, key=lambda item: float(item[1] @ finish))[0]
            return [source_rep, destination_rep]
        source_rep = max(source_vectors, key=lambda item: float(item[1] @ start))[0]
        destination_rep = max(destination_vectors, key=lambda item: float(item[1] @ finish))[0]
        excluded_ids = set()
        for path in (*source_tracks, *destination_tracks):
            row = conn.execute("SELECT id FROM tracks WHERE path_key = ?", (path_key(path),)).fetchone()
            if row is not None:
                excluded_ids.add(row[0])
        reserved_songs = _reserved_song_keys(conn, (*source_tracks, *destination_tracks))
        has_boundaries = use_boundaries and boundary_weight > 0 and has_boundary_cache(conn)
        layers, fallback = candidate_layers(conn, start, finish, count, excluded_ids,
                                            NO_DURATION_LIMIT, report=report, mean=mean)
        candidate_ids = {int(item) for pool in (layers, fallback) for ids, _, _ in pool for item in ids}
        paths = _paths_by_ids(conn, candidate_ids)
        route_boundaries = None
        if has_boundaries and candidate_ids:
            start_mean = space.start_mean if space is not None and space.start_mean is not None else mean
            end_mean = space.end_mean if space is not None and space.end_mean is not None else mean
            starts, ends = {}, {}
            for item, row in cached_boundary_ids(conn, candidate_ids).items():
                decoded = decode_boundaries(row)
                if decoded is not None:
                    starts[item] = center_vectors(decoded[0], start_mean)
                    ends[item] = center_vectors(decoded[1], end_mean)
            if starts and ends:
                route_boundaries = RouteBoundaries(None, None, starts, ends, weight=boundary_weight)
        ffprobe = decoder_binary("ffprobe")
        pending = {}
        found = None
        reader = RecordingReader(lambda path, probe_duration=False: recording_from_tags(
            audio_tags(path, ffprobe, probe_duration)), database, pending)

        @cache
        def inspect(path, probe_duration=False):
            return recording_tags(reader(path, probe_duration))

        try:
            for pools in (layers, fallback):
                active = pools
                unavailable = set()
                for _ in range(12):
                    route = shortest_route(active, start, finish, unavailable, smoothest=True,
                                           boundaries=route_boundaries)
                    if route is None:
                        remaining = [pool for pool in active
                                     if any(int(item) not in unavailable for item in pool[0])]
                        if pools is layers or len(remaining) == len(active):
                            break
                        active = remaining
                        continue
                    conflicts = set()
                    used_songs = set(reserved_songs)
                    for item in route:
                        path = paths.get(item)
                        if path is None or not isfile(path):
                            conflicts.add(item)
                            continue
                        record = inspect(path)
                        if record is None:
                            conflicts.add(item)
                            continue
                        song = song_key(record, path)
                        if song is not None and song in used_songs:
                            conflicts.add(item)
                            continue
                        if song is not None:
                            used_songs.add(song)
                    if not conflicts:
                        found = [source_rep, *(paths[item] for item in route), destination_rep]
                        break
                    unavailable.update(conflicts)
                if found is not None or pools is fallback:
                    break
        finally:
            reader.close()
    save_recordings(database, pending)
    if found is not None:
        return found
    raise NoJourneyRoute("The index does not contain enough accessible tracks for a sonic bridge.")
