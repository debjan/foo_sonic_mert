"""Find a sequence of nearby tracks between two recordings."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import cache
import math
from os.path import isfile
from pathlib import Path
import sqlite3

import numpy as np

from .audio import DIMENSIONS, Embedder, TrackError, decoder_binary
from .catalog import (
    BOUNDARY_BYTES, CALIBRATION_SAMPLES, Track, cached_boundary_ids, embedding_batches, encode_boundaries,
    has_boundary_cache, lookup, lookup_boundaries, open_catalog, path_key, require_model_pipeline,
)
from .discovery import (
    AUTO_COMFORT_DISTANCE, AUTO_COMFORT_NN_SCALE, Recording, RecordingReader, compact_tag, load_thresholds,
    read_recording, recording_from_tags, save_recordings, song_key,
)


DEFAULT_INTERMEDIATE_TRACKS = 9
MAX_INTERMEDIATE_TRACKS = 20
CANDIDATES_PER_STOP = 192
RADIO_CANDIDATES = 512
NO_DURATION_LIMIT = (None, None)
MIN_CENTER_SAMPLES = 64
# Heuristics for this embedding model, expressed as cosine distances.
AUTO_IMPROVEMENT = 0.20
# Boundaries only refine the overall track similarity, never replace it: a matching
# intro/outro must not make sonically unrelated tracks cheaper than close ones.
BOUNDARY_WEIGHT = 0.2


@dataclass(frozen=True)
class EmbeddingSpace:
    mean: np.ndarray
    comfort: float
    start_mean: np.ndarray | None = None
    end_mean: np.ndarray | None = None


def center_vectors(vectors: np.ndarray, mean: np.ndarray | None) -> np.ndarray:
    if mean is None:
        return vectors
    centered = np.asarray(vectors, dtype=np.float32) - mean
    norms = np.linalg.norm(centered, axis=-1, keepdims=True)
    return (centered / np.where(norms > 1e-6, norms, 1.0)).astype(np.float32, copy=False)


def estimate_centering(conn: sqlite3.Connection, *, samples: int = CALIBRATION_SAMPLES,
                       has_boundaries: bool = False) -> EmbeddingSpace | None:
    """Estimate catalog mean and centered comfort distance from a bounded stride sample."""
    try:
        total, = conn.execute("SELECT count(*) FROM tracks WHERE embedding IS NOT NULL").fetchone()
    except sqlite3.Error:
        return None
    if total < MIN_CENTER_SAMPLES:
        return None
    stride = max(1, total // samples)
    try:
        rows = conn.execute(
            "SELECT embedding FROM tracks WHERE embedding IS NOT NULL AND id % ? = 0 ORDER BY id LIMIT ?",
            (stride, samples),
        ).fetchall()
    except sqlite3.Error:
        return None
    if len(rows) < MIN_CENTER_SAMPLES:
        return None
    matrix = np.frombuffer(b"".join(row[0] for row in rows), dtype="<f4").reshape(-1, DIMENSIONS)
    matrix = matrix.astype(np.float64)
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    matrix /= np.where(norms > 1e-12, norms, 1.0)
    mean64 = matrix.mean(axis=0)
    if float(np.linalg.norm(mean64)) <= 1e-6:
        return None
    centered = matrix - mean64
    c_norms = np.linalg.norm(centered, axis=1, keepdims=True)
    centered /= np.where(c_norms > 1e-12, c_norms, 1.0)
    similarity = centered @ centered.T
    np.fill_diagonal(similarity, -np.inf)
    nearest_distances = np.clip(1 - np.max(similarity, axis=1), 0, 2)
    comfort = float(np.clip(AUTO_COMFORT_NN_SCALE * float(np.median(nearest_distances)), 0.01, 0.5))
    start_mean = end_mean = None
    if has_boundaries:
        start_mean, end_mean = estimate_boundary_means(conn, stride, samples)
    return EmbeddingSpace(mean64.astype(np.float32), comfort, start_mean, end_mean)


def estimate_boundary_means(conn: sqlite3.Connection, stride: int,
                            samples: int) -> tuple[np.ndarray | None, np.ndarray | None]:
    try:
        rows = conn.execute("""
            SELECT b.start_vec, b.end_vec
            FROM tracks t JOIN track_boundaries b
                ON b.path_key = t.path_key AND b.mtime_ns = t.mtime_ns AND b.size = t.size
            WHERE t.embedding IS NOT NULL AND t.id % ? = 0
            ORDER BY t.id LIMIT ?
        """, (stride, samples)).fetchall()
    except sqlite3.Error:
        return None, None
    starts, ends = [], []
    for row in rows:
        decoded = decode_boundaries(row)
        if decoded is not None:
            starts.append(decoded[0])
            ends.append(decoded[1])
    if len(starts) < MIN_CENTER_SAMPLES:
        return None, None
    return (np.mean(starts, axis=0, dtype=np.float64).astype(np.float32),
            np.mean(ends, axis=0, dtype=np.float64).astype(np.float32))


class NoJourneyRoute(ValueError):
    pass


@dataclass(frozen=True)
class RouteBoundaries:
    source_end: np.ndarray | None
    destination_start: np.ndarray | None
    starts: dict[int, np.ndarray]
    ends: dict[int, np.ndarray]
    weight: float = BOUNDARY_WEIGHT

    @staticmethod
    def _matrix(ids, mapping):
        matrix = np.zeros((len(ids), DIMENSIONS), dtype=np.float32)
        valid = np.zeros(len(ids), dtype=bool)
        for index, item in enumerate(ids):
            vector = mapping.get(int(item))
            if vector is not None:
                matrix[index] = vector
                valid[index] = True
        return matrix, valid

    def start_matrix(self, ids):
        return self._matrix(ids, self.starts)

    def end_matrix(self, ids):
        return self._matrix(ids, self.ends)


def endpoint_boundary(vector):
    if vector is None:
        return None
    return vector[None, :], np.ones(1, dtype=bool)


def blend_distances(mean_distances, previous_ends, next_starts, weight):
    if previous_ends is None or next_starts is None:
        return mean_distances
    prev_matrix, prev_valid = previous_ends
    next_matrix, next_valid = next_starts
    if not prev_valid.any() or not next_valid.any():
        return mean_distances
    boundary = np.clip(1 - prev_matrix @ next_matrix.T, 0, 2)
    valid = prev_valid[:, None] & next_valid[None, :]
    return np.where(valid, weight * boundary + (1 - weight) * mean_distances, mean_distances)


def decode_boundary(blob):
    if blob is None or len(blob) != BOUNDARY_BYTES:
        return None
    vector = np.frombuffer(blob, dtype="<f2").astype(np.float32)
    norm = float(np.linalg.norm(vector))
    return vector / norm if math.isfinite(norm) and norm > 1e-6 else None


def decode_boundaries(row):
    if row is None:
        return None
    start, end = decode_boundary(row[0]), decode_boundary(row[1])
    return (start, end) if start is not None and end is not None else None


def save_boundaries(database: Path, pending: dict) -> None:
    """Store newly analyzed boundaries best-effort; a busy or missing catalogue is left unchanged."""
    if not pending:
        return
    rows = [(key, mtime_ns, size, start, end)
            for key, (mtime_ns, size, start, end) in pending.items()]
    try:
        with open_catalog(database, write=True, create=False, timeout=1.0) as conn:
            conn.executemany("INSERT OR REPLACE INTO track_boundaries VALUES (?, ?, ?, ?, ?)", rows)
            conn.commit()
    except (sqlite3.Error, ValueError, OSError):
        pass


def cache_durations(conn, filename):
    conn.execute("CREATE TEMP TABLE journey_durations (path_key TEXT PRIMARY KEY, seconds REAL) WITHOUT ROWID")
    if filename is None:
        return

    def records():
        with filename.open(encoding="utf-8-sig") as source:
            for line in source:
                seconds, _, filename_text = line.rstrip("\n").partition("\t")
                path = Path(filename_text)
                value = float(seconds)
                if path.is_absolute() and math.isfinite(value) and value > 0:
                    yield path_key(path), value

    conn.executemany("INSERT OR IGNORE INTO journey_durations VALUES (?, ?)", records())


def shortlist(ids, vectors, scores, previous, limit):
    old_ids, old_vectors, old_scores = previous
    ids = np.concatenate((old_ids, ids))
    scores = np.concatenate((old_scores, scores))
    best = np.lexsort((ids, -scores))[:limit]
    return ids[best], np.concatenate((old_vectors, vectors))[best], scores[best]


def candidate_layers(conn, start, finish, count, exclude, bounds, *, report=None, mean=None):
    stops = np.linspace(0, 1, count + 2)[1:-1]
    direction = finish.astype(np.float64) - start
    length_squared = direction @ direction
    progress_vector = direction / length_squared if length_squared > 1e-10 else np.zeros_like(direction)
    origin = start @ progress_vector
    anchors = start + stops[:, None] * direction
    norms = np.linalg.norm(anchors, axis=1, keepdims=True)
    anchors = (anchors / np.where(norms > 1e-10, norms, 1)).astype(np.float32)
    midpoint = (start + finish) / 2
    norm = np.linalg.norm(midpoint)
    if norm > 1e-10:
        midpoint /= norm
    empty = (np.empty(0, dtype=np.int64), np.empty((0, DIMENSIONS), dtype=np.float32),
             np.empty(0, dtype=np.float32))
    layers, reserve = [empty] * count, empty
    excluded_ids = np.asarray(sorted(exclude), dtype=np.int64)
    parameters = ()
    if bounds == NO_DURATION_LIMIT:
        selection = "FROM tracks t WHERE t.embedding IS NOT NULL"
    else:
        minimum, maximum = bounds
        selection = """
            FROM tracks t LEFT JOIN journey_durations d ON t.path_key = d.path_key
            WHERE t.embedding IS NOT NULL AND (d.seconds IS NULL OR d.seconds BETWEEN ? AND ?)
        """
        parameters = (minimum if minimum is not None else 0, maximum if maximum is not None else math.inf)
    for rows in embedding_batches(conn, selection, parameters, report=report):
        ids = np.fromiter((row[0] for row in rows), dtype=np.int64, count=len(rows))
        matrix = np.frombuffer(b"".join(row[1] for row in rows), dtype="<f4").reshape(-1, DIMENSIONS)
        keep = ~np.isin(ids, excluded_ids)
        if not keep.all():
            ids, matrix = ids[keep], matrix[keep]
        if mean is not None:
            matrix = center_vectors(matrix, mean)
        progress = np.einsum("ij,j->i", matrix, progress_vector) - origin
        reserve = shortlist(ids, matrix, np.einsum("ij,j->i", matrix, midpoint),
                            reserve, 2 * CANDIDATES_PER_STOP)
        for layer, anchor in enumerate(anchors):
            lower = (layer + 0.5) / (count + 1)
            upper = (layer + 1.5) / (count + 1)
            mask = (progress >= lower) & (progress < upper)
            if np.any(mask):
                vectors = matrix[mask]
                layers[layer] = shortlist(ids[mask], vectors, np.einsum("ij,j->i", vectors, anchor),
                                          layers[layer], CANDIDATES_PER_STOP)

    # A sparse catalogue or two nearly identical embeddings may leave gaps.
    ids, vectors, _ = reserve
    order = np.lexsort((ids, np.einsum("ij,j->i", vectors, progress_vector)))
    fallback = []
    if len(ids):
        groups = np.array_split(order, min(len(ids), count))
        for group, fraction in zip(groups, np.linspace(0, 1, len(groups) + 2)[1:-1]):
            anchor = start + fraction * direction
            norm = np.linalg.norm(anchor)
            scores = vectors[group] @ (anchor / norm if norm > 1e-10 else anchor)
            fallback.append((ids[group], vectors[group], scores))
    return layers, fallback


def shortest_route(layers, start, finish, excluded, *, smoothest=True, boundaries=None):
    if not layers or any(len(ids) == 0 for ids, _, _ in layers):
        return None
    costs = np.zeros(1)
    secondary = np.zeros(1)
    previous = start[None, :]
    previous_ends = endpoint_boundary(boundaries.source_end) if boundaries is not None else None
    parents_by_layer = []
    for ids, vectors, scores in layers:
        mean_distances = np.clip(1 - previous @ vectors.T, 0, 2)
        if boundaries is not None:
            distances = blend_distances(mean_distances, previous_ends,
                                        boundaries.start_matrix(ids), boundaries.weight)
        else:
            distances = mean_distances
        if smoothest:
            costs_by_pair = np.maximum(costs[:, None], distances)
            secondary_by_pair = secondary[:, None] + distances**2
            best = np.min(costs_by_pair, axis=0)
            tied = np.where(costs_by_pair == best[None, :], secondary_by_pair, np.inf)
            parents = np.argmin(tied, axis=0)
            costs = best
            secondary = tied[parents, np.arange(len(ids))]
        else:
            costs_by_pair = costs[:, None] + distances**1.5
            parents = np.argmin(costs_by_pair, axis=0)
            costs = costs_by_pair[parents, np.arange(len(ids))]
            costs += 0.08 * np.clip(1 - scores, 0, 2)
        blocked = np.isin(ids, list(excluded))
        costs[blocked] = np.inf
        secondary[blocked] = np.inf
        parents_by_layer.append(parents)
        previous = vectors
        previous_ends = boundaries.end_matrix(ids) if boundaries is not None else None
    final_mean = np.clip(1 - previous @ finish, 0, 2)
    if boundaries is not None:
        final_distances = blend_distances(
            final_mean[:, None], previous_ends, endpoint_boundary(boundaries.destination_start), boundaries.weight
        )[:, 0]
    else:
        final_distances = final_mean
    if smoothest:
        final_costs = np.maximum(costs, final_distances)
        final_secondary = secondary + final_distances**2
        best_final = np.min(final_costs)
        choice = int(np.argmin(np.where(final_costs == best_final, final_secondary, np.inf)))
    else:
        final_costs = costs + final_distances**1.5
        choice = int(np.argmin(final_costs))
    if not np.isfinite(final_costs[choice]):
        return None
    route = []
    for (ids, _, _), parents in reversed(list(zip(layers, parents_by_layer))):
        route.append(int(ids[choice]))
        choice = int(parents[choice])
    return route[::-1]


def audio_tags(path, ffprobe, probe_duration=False):
    record = read_recording(path, ffprobe)
    if record is None:
        return None
    tags = {"artist": record.artist, "title": record.title,
            "album": record.album, "album_artist": record.album_artist}
    if record.duration is not None:
        tags["duration"] = record.duration
    return tags


def recording_tags(record: Recording | None) -> dict | None:
    if record is None:
        return None
    tags = {"artist": record.artist, "title": record.title}
    if record.duration is not None:
        tags["duration"] = record.duration
    return tags


def selected_songs(paths, inspect, allow_repeated_stops):
    songs = {}
    with ThreadPoolExecutor(max_workers=4) as workers:
        for path, record in zip(paths, workers.map(inspect, paths)):
            song = song_key(record, path)
            if song is None:
                continue
            if not allow_repeated_stops and song in songs:
                raise ValueError(
                    f"Choose one version of each song for the journey stops.\n{songs[song].name}\n{path.name}"
                )
            songs[song] = path
    return set(songs)


def choose_route(paths, start, finish, source, destination, layers, fallback, bounds, durations,
                 inspect, reserved_songs, *, smoothest=True, boundaries=None):
    restrict_duration = bounds != NO_DURATION_LIMIT
    minimum, maximum = bounds
    tags = {}
    with ThreadPoolExecutor(max_workers=4) as workers:
        endpoints = list(workers.map(inspect, (source, destination)))
        for path, endpoint in zip((source, destination), endpoints):
            if endpoint is None or not isfile(path):
                raise ValueError(f"Could not access a source track:\n{path}")
        endpoint_artists = {compact_tag(record.get("artist", "")) for record in endpoints}
        for pools in (layers, fallback):
            active_pools = pools
            unavailable, repeated_artists = set(), set()
            for attempt in range(12):
                require_distinct_artists = attempt < 8
                route = shortest_route(
                    active_pools, start, finish, unavailable | repeated_artists
                    if require_distinct_artists else unavailable,
                    smoothest=smoothest, boundaries=boundaries,
                )
                if route is None and require_distinct_artists and repeated_artists:
                    require_distinct_artists = False
                    route = shortest_route(active_pools, start, finish, unavailable,
                                           smoothest=smoothest, boundaries=boundaries)
                if route is None:
                    # Let a sparse catalogue offer a shorter route past exhausted stops.
                    remaining = [pool for pool in active_pools
                                 if any(int(item) not in unavailable for item in pool[0])]
                    if pools is layers or len(remaining) == len(active_pools):
                        break
                    active_pools = remaining
                    continue
                unchecked = [track_id for track_id in route if track_id not in tags]
                tags.update(zip(unchecked, workers.map(
                    lambda track_id: inspect(paths[track_id], restrict_duration and track_id not in durations),
                    unchecked,
                )))
                used_artists = endpoint_artists.copy()
                used_songs = reserved_songs.copy()
                conflicts, artist_conflicts = set(), set()
                for track_id in route:
                    record = tags[track_id]
                    if record is None or not isfile(paths[track_id]):
                        conflicts.add(track_id)
                        continue
                    if restrict_duration:
                        length = durations.get(track_id, record.get("duration"))
                        if (length is None or (minimum is not None and length < minimum) or
                                (maximum is not None and length > maximum)):
                            conflicts.add(track_id)
                            continue
                    song = song_key(record, paths[track_id])
                    if song in used_songs:
                        conflicts.add(track_id)
                        continue
                    if song is not None:
                        used_songs.add(song)
                    artist = compact_tag(record.get("artist", ""))
                    if artist and artist in used_artists:
                        artist_conflicts.add(track_id)
                    used_artists.add(artist)
                if not conflicts and (not require_distinct_artists or not artist_conflicts):
                    return route
                unavailable.update(conflicts)
                repeated_artists.update(artist_conflicts)
    suffix = " within the chosen duration range" if restrict_duration else ""
    raise NoJourneyRoute(
        f"The index does not contain enough accessible tracks with distinct songs{suffix} for a sonic journey."
    )


def auto_route(paths, start, finish, layers, fallback, limit, direct, pick, *,
               target=AUTO_COMFORT_DISTANCE, boundaries=None):
    """Compare route lengths on the same shortlist, without scanning SQLite again."""
    vectors_by_id = {
        int(item): vector for pool in (layers, fallback) for ids, vectors, _ in pool
        for item, vector in zip(ids, vectors)
    }
    if not vectors_by_id:
        return []
    ids = np.fromiter(vectors_by_id, dtype=np.int64)
    vectors = np.stack(list(vectors_by_id.values()))
    direction = finish.astype(np.float64) - start
    length_squared = float(direction @ direction)
    progress = (np.einsum("ij,j->i", vectors - start, direction) / length_squared
                if length_squared > 1e-10 else np.zeros(len(vectors), dtype=np.float64))
    order = np.lexsort((ids, progress))
    best, best_distance = [], direct

    def pool(group, fraction):
        anchor = start + fraction * direction
        norm = np.linalg.norm(anchor)
        scores = np.einsum("ij,j->i", vectors[group], anchor / norm if norm else anchor)
        ranked = np.lexsort((ids[group], -scores))[:CANDIDATES_PER_STOP]
        selected = group[ranked]
        return ids[selected], vectors[selected], scores[ranked]

    for count in range(1, min(limit, len(paths)) + 1):
        fractions = np.arange(1, count + 1) / (count + 1)
        half_step = 0.5 / (count + 1)
        stops = [pool(np.flatnonzero((progress >= fraction - half_step) &
                                      (progress < fraction + half_step)), fraction)
                 for fraction in fractions]
        reserve = [pool(group, fraction) for group, fraction in zip(np.array_split(order, count), fractions)]
        try:
            route = pick(stops, reserve, smoothest=True)
        except NoJourneyRoute:
            continue
        if len(route) != count:
            continue
        if boundaries is None:
            chain = np.stack([start, *(vectors_by_id[item] for item in route), finish])
            worst = float(np.max(np.clip(1 - np.einsum("ij,ij->i", chain[:-1], chain[1:]), 0, 2)))
        else:
            previous, previous_ends, worst = start, endpoint_boundary(boundaries.source_end), 0.0
            for item in (*route, None):
                current = finish if item is None else vectors_by_id[item]
                current_starts = (endpoint_boundary(boundaries.destination_start) if item is None
                                  else boundaries.start_matrix(np.asarray([item])))
                mean = np.array([[float(np.clip(1 - previous @ current, 0, 2))]], dtype=np.float64)
                worst = max(worst, float(blend_distances(
                    mean, previous_ends, current_starts, boundaries.weight
                )[0, 0]))
                if item is not None:
                    previous = current
                    previous_ends = boundaries.end_matrix(np.asarray([item]))
        if worst <= direct * (1 - AUTO_IMPROVEMENT) and worst < best_distance:
            best, best_distance = route, worst
            if worst <= target:
                break
    return best


def find_journey(database: Path, source: Path, destination: Path, model: Path, *,
                 device=None) -> list[Path]:
    return plan_journey(database, [source, destination], [DEFAULT_INTERMEDIATE_TRACKS],
                        model, require_full=False, device=device)


def plan_journey(database: Path, tracks: list[Path], gaps: list[int], model: Path, *,
                 require_full=True, on_segment=None, bounds=NO_DURATION_LIMIT, duration_file=None,
                 auto_max=None, played=(), report=None, allow_repeated_stops=False,
                 device=None, use_boundaries=True, boundary_weight=BOUNDARY_WEIGHT,
                 center=True) -> list[Path]:
    if not gaps or len(tracks) != len(gaps) + 1:
        raise ValueError("A sonic journey needs at least two tracks and one count per pair.")
    if any(not 0 <= gap <= MAX_INTERMEDIATE_TRACKS for gap in gaps):
        raise ValueError(f"Choose 0 to {MAX_INTERMEDIATE_TRACKS} tracks for each gap.")
    if auto_max is not None and not 0 <= auto_max <= MAX_INTERMEDIATE_TRACKS:
        raise ValueError(f"Choose an Auto maximum between 0 and {MAX_INTERMEDIATE_TRACKS}.")
    if (not isinstance(boundary_weight, (int, float)) or not math.isfinite(boundary_weight)
            or not 0 <= boundary_weight <= 1):
        raise ValueError("Boundary weight must be between 0 and 1.")
    if auto_max is not None:
        gaps = [auto_max] * len(gaps)
    minimum, maximum = bounds
    if ((minimum is not None and (not math.isfinite(minimum) or minimum < 0)) or
            (maximum is not None and (not math.isfinite(maximum) or maximum < 0))):
        raise ValueError("Track durations must be non-negative.")
    if minimum is not None and maximum is not None and minimum > maximum:
        raise ValueError("The minimum track duration must not exceed the maximum.")
    seeds = [Track.read(path.absolute()) for path in tracks]
    if not allow_repeated_stops and len({seed.key for seed in seeds}) != len(seeds):
        raise ValueError("Select two or more different tracks for a sonic journey.")
    initial = [seed.path for seed in seeds]
    ffprobe = decoder_binary("ffprobe")
    pending = {}
    pending_boundaries = {}
    thresholds = load_thresholds(database)

    def probe(path, probe_duration=False):
        return recording_from_tags(audio_tags(path, ffprobe, probe_duration))

    reader = RecordingReader(probe, database, pending)

    @cache
    def inspect(path, probe_duration=False):
        return recording_tags(reader(path, probe_duration))

    try:
        reserved_songs = selected_songs(dict.fromkeys(initial), inspect, allow_repeated_stops)
        if any(gaps):
            excluded_keys = {seed.key for seed in seeds}
            for path, artist, title in played:
                excluded_keys.add(path_key(path))
                if song := song_key({"artist": artist, "title": title}, path):
                    reserved_songs.add(song)
            result = fill_journey(
                database, seeds, gaps, model, require_full, on_segment, bounds, duration_file,
                auto_max is not None, inspect, reserved_songs, excluded_keys, report, device,
                comfort=thresholds.auto_comfort_distance, pending_boundaries=pending_boundaries,
                use_boundaries=use_boundaries, boundary_weight=boundary_weight, center=center,
            )
        else:
            result = initial
    finally:
        reader.close()
    save_recordings(database, pending)
    save_boundaries(database, pending_boundaries)
    return result


def next_radio_track(database: Path, seed: Path, model: Path, *,
                     played=(), bounds=NO_DURATION_LIMIT, duration_file=None,
                     device=None, use_boundaries=True, boundary_weight=BOUNDARY_WEIGHT,
                     center=True, report=None) -> Path | None:
    """Pick the closest eligible unplayed indexed track after seed for sonic radio."""
    if (not isinstance(boundary_weight, (int, float)) or not math.isfinite(boundary_weight)
            or not 0 <= boundary_weight <= 1):
        raise ValueError("Boundary weight must be between 0 and 1.")
    minimum, maximum = bounds
    if ((minimum is not None and (not math.isfinite(minimum) or minimum < 0)) or
            (maximum is not None and (not math.isfinite(maximum) or maximum < 0))):
        raise ValueError("Track durations must be non-negative.")
    if minimum is not None and maximum is not None and minimum > maximum:
        raise ValueError("The minimum track duration must not exceed the maximum.")
    seed = seed.absolute()
    seed_track = Track.read(seed)
    ffprobe = decoder_binary("ffprobe")
    pending = {}
    pending_boundaries = {}

    def probe(path, probe_duration=False):
        return recording_from_tags(audio_tags(path, ffprobe, probe_duration))

    reader = RecordingReader(probe, database, pending)

    @cache
    def inspect(path, probe_duration=False):
        return recording_tags(reader(path, probe_duration))

    try:
        reserved_songs = selected_songs(dict.fromkeys([seed]), inspect, False)
        excluded_keys = {seed_track.key}
        for path, artist, title in played:
            excluded_keys.add(path_key(path))
            if song := song_key({"artist": artist, "title": title}, path):
                reserved_songs.add(song)
        result = _radio_candidate(
            database, seed_track, model, excluded_keys, reserved_songs, bounds, duration_file,
            inspect, report, device, pending_boundaries=pending_boundaries,
            use_boundaries=use_boundaries, boundary_weight=boundary_weight, center=center,
        )
    finally:
        reader.close()
    save_recordings(database, pending)
    save_boundaries(database, pending_boundaries)
    return result


def _radio_candidate(database, seed, model, excluded_keys, reserved_songs, bounds, duration_file,
                     inspect, report, device, *, pending_boundaries, use_boundaries,
                     boundary_weight, center) -> Path | None:
    if pending_boundaries is None:
        pending_boundaries = {}
    with open_catalog(database) as conn:
        conn.execute("BEGIN")
        restricted = bounds != NO_DURATION_LIMIT
        has_boundaries = use_boundaries and boundary_weight > 0 and has_boundary_cache(conn)
        space = estimate_centering(conn, has_boundaries=has_boundaries) if center else None
        mean_vector = space.mean if space is not None else None
        start_mean = (space.start_mean if space.start_mean is not None else space.mean) if space is not None else None
        end_mean = (space.end_mean if space.end_mean is not None else space.mean) if space is not None else None
        embedder = None

        def require_embedder():
            nonlocal embedder
            if embedder is None:
                embedder = Embedder(model, device=device)
                require_model_pipeline(conn, model)
            return embedder

        def vector(track):
            cached = lookup(conn, track.key)
            if cached and cached[:2] == (track.mtime_ns, track.size) and cached[2] is not None:
                return np.frombuffer(cached[2], dtype="<f4")
            if report is not None:
                report("Analyzing the radio seed track.")
            return require_embedder().embed(track.path)

        def boundary_pair(track):
            if has_boundaries:
                decoded = decode_boundaries(lookup_boundaries(conn, track.key, track.mtime_ns, track.size))
                if decoded is not None:
                    return decoded
            try:
                start_boundary, end_boundary = require_embedder().embed_boundaries(track.path)
                encoded = encode_boundaries(start_boundary, end_boundary)
            except (TrackError, OSError, ValueError, TypeError, ImportError, AttributeError):
                return None
            pending_boundaries[track.key] = (track.mtime_ns, track.size, *encoded)
            return start_boundary, end_boundary

        excluded_ids = set()
        for key in excluded_keys:
            row = conn.execute("SELECT id FROM tracks WHERE path_key = ?", (key,)).fetchone()
            if row:
                excluded_ids.add(row[0])
        if restricted:
            cache_durations(conn, duration_file)
        minimum, maximum = bounds
        if bounds == NO_DURATION_LIMIT:
            selection = "FROM tracks t WHERE t.embedding IS NOT NULL"
            parameters = ()
        else:
            selection = """
                FROM tracks t LEFT JOIN journey_durations d ON t.path_key = d.path_key
                WHERE t.embedding IS NOT NULL AND (d.seconds IS NULL OR d.seconds BETWEEN ? AND ?)
            """
            parameters = (minimum if minimum is not None else 0, maximum if maximum is not None else math.inf)
        seed_vector = center_vectors(vector(seed), mean_vector)
        excluded_array = np.asarray(sorted(excluded_ids), dtype=np.int64)
        empty = (np.empty(0, dtype=np.int64), np.empty((0, DIMENSIONS), dtype=np.float32),
                 np.empty(0, dtype=np.float32))
        shortlisted = empty
        for rows in embedding_batches(conn, selection, parameters, report=report):
            ids = np.fromiter((row[0] for row in rows), dtype=np.int64, count=len(rows))
            matrix = np.frombuffer(b"".join(row[1] for row in rows), dtype="<f4").reshape(-1, DIMENSIONS)
            keep = ~np.isin(ids, excluded_array)
            if not keep.all():
                ids, matrix = ids[keep], matrix[keep]
            if len(ids) == 0:
                continue
            if mean_vector is not None:
                matrix = center_vectors(matrix, mean_vector)
            scores = np.einsum("ij,j->i", matrix, seed_vector)
            shortlisted = shortlist(ids, matrix, scores, shortlisted, RADIO_CANDIDATES)
        ids, vectors, _ = shortlisted
        if len(ids) == 0:
            return None
        distances = np.clip(1 - np.einsum("ij,j->i", vectors, seed_vector), 0, 2)
        if has_boundaries:
            starts = {}
            for item, row in cached_boundary_ids(conn, (int(value) for value in ids)).items():
                decoded = decode_boundaries(row)
                if decoded is not None:
                    starts[item] = center_vectors(decoded[0], start_mean)
            if starts:
                source_pair = boundary_pair(seed)
                source_end = center_vectors(source_pair[1], end_mean) if source_pair is not None else None
                if source_end is not None:
                    boundaries = RouteBoundaries(source_end, None, starts, {}, weight=boundary_weight)
                    distances = blend_distances(distances[None, :], endpoint_boundary(source_end),
                                                boundaries.start_matrix(ids), boundary_weight)[0]
        paths, durations = {}, {}
        query = (
            "SELECT t.path, d.seconds FROM tracks t LEFT JOIN journey_durations d "
            "ON t.path_key = d.path_key WHERE t.id = ?" if restricted
            else "SELECT path, NULL FROM tracks WHERE id = ?"
        )
        for item in ids:
            filename, length = conn.execute(query, (int(item),)).fetchone()
            paths[int(item)] = Path(filename)
            if length is not None:
                durations[int(item)] = length
        order = np.lexsort((ids, distances))
        seed_record = inspect(seed.path)
        seed_artist = compact_tag(seed_record.get("artist", "")) if seed_record else ""
        fallback = None
        for index in order:
            item = int(ids[index])
            path = paths[item]
            if not isfile(path):
                continue
            record = inspect(path, restricted and item not in durations)
            if record is None:
                continue
            if restricted:
                length = durations.get(item, record.get("duration"))
                if (length is None or (minimum is not None and length < minimum) or
                        (maximum is not None and length > maximum)):
                    continue
            song = song_key(record, path)
            if song is not None and song in reserved_songs:
                continue
            artist = compact_tag(record.get("artist", ""))
            if seed_artist and artist == seed_artist:
                if fallback is None:
                    fallback = path
                continue
            return path
        return fallback


def fill_journey(database, seeds, gaps, model, require_full, on_segment, bounds, duration_file, automatic,
                 inspect, reserved_songs, excluded_keys, report, device=None, *,
                 comfort=AUTO_COMFORT_DISTANCE, pending_boundaries=None, use_boundaries=True,
                 boundary_weight=BOUNDARY_WEIGHT, center=True):
    @cache
    def embedder():
        instance = Embedder(model, device=device)
        require_model_pipeline(conn, model)
        return instance

    @cache
    def vector(seed):
        cached = lookup(conn, seed.key)
        if cached and cached[:2] == (seed.mtime_ns, seed.size) and cached[2] is not None:
            return np.frombuffer(cached[2], dtype="<f4")
        if report is not None:
            report("Analyzing a transition endpoint.")
        return embedder().embed(seed.path)

    result = [seeds[0].path]
    if pending_boundaries is None:
        pending_boundaries = {}
    with open_catalog(database) as conn:
        conn.execute("BEGIN")
        restricted = bounds != NO_DURATION_LIMIT
        durations_loaded = False
        has_boundaries = use_boundaries and boundary_weight > 0 and has_boundary_cache(conn)
        space = estimate_centering(conn, has_boundaries=has_boundaries) if center else None
        effective_comfort = space.comfort if space is not None else comfort
        mean_vector = space.mean if space is not None else None
        start_mean = (space.start_mean if space.start_mean is not None else space.mean) if space is not None else None
        end_mean = (space.end_mean if space.end_mean is not None else space.mean) if space is not None else None

        @cache
        def boundary_pair(seed):
            if has_boundaries:
                decoded = decode_boundaries(
                    lookup_boundaries(conn, seed.key, seed.mtime_ns, seed.size)
                )
                if decoded is not None:
                    return decoded
            try:
                start_boundary, end_boundary = embedder().embed_boundaries(seed.path)
                encoded = encode_boundaries(start_boundary, end_boundary)
            except (TrackError, OSError, ValueError, TypeError, ImportError, AttributeError):
                return None
            pending_boundaries[seed.key] = (seed.mtime_ns, seed.size, *encoded)
            return start_boundary, end_boundary

        excluded = set()
        for key in excluded_keys:
            row = conn.execute("SELECT id FROM tracks WHERE path_key = ?", (key,)).fetchone()
            if row:
                excluded.add(row[0])
        for segment, (source, destination, count) in enumerate(zip(seeds, seeds[1:], gaps)):
            if on_segment:
                on_segment(segment)
            if count:
                start = center_vectors(vector(source), mean_vector)
                finish = center_vectors(vector(destination), mean_vector)
                direct = float(np.clip(1 - start @ finish, 0, 2))
                if automatic and report is not None:
                    report(f"Endpoint cosine similarity {1 - direct:.6f}. "
                           f"Direct transition threshold {1 - effective_comfort:.6f}.")
                if automatic and direct <= effective_comfort:
                    if report is not None:
                        report("The endpoints are already close enough for a direct transition.")
                    result.append(destination.path)
                    continue
                if restricted and not durations_loaded:
                    cache_durations(conn, duration_file)
                    durations_loaded = True
                layers, fallback = candidate_layers(conn, start, finish, count, excluded, bounds,
                                                    report=report, mean=mean_vector)
                candidate_ids = {int(item) for pool in (layers, fallback) for ids, _, _ in pool for item in ids}
                if report is not None:
                    report(f"Evaluating transitions across a shortlist of {len(candidate_ids)} candidates.")
                paths, durations = {}, {}
                query = (
                    "SELECT t.path, d.seconds FROM tracks t LEFT JOIN journey_durations d "
                    "ON t.path_key = d.path_key WHERE t.id = ?" if restricted
                    else "SELECT path, NULL FROM tracks WHERE id = ?"
                )
                for item in candidate_ids:
                    filename, length = conn.execute(query, (item,)).fetchone()
                    paths[item] = Path(filename)
                    if length is not None:
                        durations[item] = length
                starts, ends = {}, {}
                if has_boundaries:
                    for item, row in cached_boundary_ids(conn, candidate_ids).items():
                        decoded = decode_boundaries(row)
                        if decoded is not None:
                            starts[item] = center_vectors(decoded[0], start_mean)
                            ends[item] = center_vectors(decoded[1], end_mean)
                route_boundaries = None
                if starts:
                    source_pair = boundary_pair(source)
                    destination_pair = boundary_pair(destination)
                    route_boundaries = RouteBoundaries(
                        center_vectors(source_pair[1], end_mean) if source_pair is not None else None,
                        center_vectors(destination_pair[0], start_mean) if destination_pair is not None else None,
                        starts, ends, weight=boundary_weight,
                    )
                auto_direct = (
                    float(blend_distances(
                        np.array([[direct]], dtype=np.float64),
                        endpoint_boundary(route_boundaries.source_end),
                        endpoint_boundary(route_boundaries.destination_start),
                        route_boundaries.weight,
                    )[0, 0])
                    if route_boundaries is not None else direct
                )

                def pick(stops, reserve, *, smoothest=True):
                    return choose_route(paths, start, finish, source.path, destination.path, stops, reserve,
                                        bounds, durations, inspect, reserved_songs, smoothest=smoothest,
                                        boundaries=route_boundaries)

                try:
                    ids = (auto_route(paths, start, finish, layers, fallback, count, auto_direct, pick,
                                      target=effective_comfort, boundaries=route_boundaries)
                           if automatic else pick(layers, fallback))
                except ValueError as exc:
                    raise ValueError(f"Part {segment + 1} ({source.path.name} to {destination.path.name})\n{exc}") from exc
                if automatic and not ids and report is not None:
                    if candidate_ids:
                        required_similarity = 1 - auto_direct * (1 - AUTO_IMPROVEMENT)
                        report(f"No eligible route reached the required cosine similarity {required_similarity:.6f} "
                               f"on every step ({AUTO_IMPROVEMENT:.0%} less distance than going direct).")
                    else:
                        report("The index search found no intermediate candidates.")
                if require_full and not automatic and len(ids) != count:
                    raise ValueError(
                        f"Part {segment + 1} ({source.path.name} to {destination.path.name}) has "
                        f"only {len(ids)} of {count} requested tracks after filtering. Try a smaller number."
                    )
                excluded.update(ids)
                for item in ids:
                    song = song_key(inspect(paths[item], restricted and item not in durations), paths[item])
                    if song is not None:
                        reserved_songs.add(song)
                result.extend(paths[item] for item in ids)
            result.append(destination.path)
    return result
