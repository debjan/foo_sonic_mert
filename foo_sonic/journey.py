"""Find a sequence of nearby tracks between two recordings."""

from concurrent.futures import ThreadPoolExecutor
from functools import cache
import json
import math
from os.path import isfile
from pathlib import Path
import re
import subprocess

import numpy as np

from .audio import DIMENSIONS, Embedder, decoder_binary, duration_from_probe
from .catalog import Track, embedding_batches, lookup, open_catalog, path_key
from .discovery import tag_key


DEFAULT_INTERMEDIATE_TRACKS = 9
MAX_INTERMEDIATE_TRACKS = 20
CANDIDATES_PER_STOP = 192
NO_DURATION_LIMIT = (None, None)
# Heuristics for this embedding model, expressed as cosine distances.
AUTO_COMFORT_DISTANCE = 0.065
AUTO_IMPROVEMENT = 0.20
REEL_PREFIX = re.compile(r"^(?:reel|tape)\s*#?\s*\d+[a-z]?\s*[:–—-]\s*")
TRACK_PREFIX = re.compile(r"^\d+(?:[.-]\d+)*[. _-]+")
TITLE_SUFFIX = re.compile(r"\s*(?:\(([^()]*)\)|\[([^\[\]]*)\])$")
DASH_SUFFIX = re.compile(r"^(.*)\s+[-–—]\s+(.+)$")
BARE_TAKE_SUFFIX = re.compile(r"\s+(?:take|prise)\s*#?\s*\d+[a-z]?$")
VERSION_LABEL = re.compile(
    r"^(?:take|prise|reel|tape|version|mix)\s*#?\s*\d+\b"
    r"|^(?:alternate|alternative|acoustic|demo|instrumental|rehearsal|outtake|mono|stereo)"
    r"(?:$|[\s:–—-]+(?:version|mix|take|recording|\d+))"
    r"|^live(?:$|[\s:–—-]+(?:at|from|in|on|version|recording|\d+)\b)"
    r"|\b(?:false start|remix|remaster(?:ed)?|(?:radio|single) edit|"
    r"(?:album|single|original|extended) version|(?:album|original|extended|club) mix)(?:\s+\d{4})?$"
)


class NoJourneyRoute(ValueError):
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


def candidate_layers(conn, start, finish, count, exclude, bounds, *, report=None):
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


def shortest_route(layers, start, finish, excluded, *, smoothest=False):
    if not layers or any(len(ids) == 0 for ids, _, _ in layers):
        return None
    costs = np.zeros(1)
    previous = start[None, :]
    parents_by_layer = []
    for ids, vectors, scores in layers:
        distances = np.clip(1 - previous @ vectors.T, 0, 2)
        if smoothest:
            costs_by_pair = np.maximum(costs[:, None], distances)
        else:
            costs_by_pair = costs[:, None] + distances**1.5
        parents = np.argmin(costs_by_pair, axis=0)
        costs = costs_by_pair[parents, np.arange(len(ids))]
        if not smoothest:
            costs += 0.08 * np.clip(1 - scores, 0, 2)
        costs[np.isin(ids, list(excluded))] = np.inf
        parents_by_layer.append(parents)
        previous = vectors
    final_distances = np.clip(1 - previous @ finish, 0, 2)
    final_costs = np.maximum(costs, final_distances) if smoothest else costs + final_distances**1.5
    choice = int(np.argmin(final_costs))
    if not np.isfinite(final_costs[choice]):
        return None
    route = []
    for (ids, _, _), parents in reversed(list(zip(layers, parents_by_layer))):
        route.append(int(ids[choice]))
        choice = int(parents[choice])
    return route[::-1]


def audio_tags(path, ffprobe, probe_duration=False):
    try:
        with path.open("rb") as track:
            if not track.read(1):
                return None
    except OSError:
        return None
    if not ffprobe:
        return {}
    try:
        fields = "format_tags=artist,title:stream_tags=artist,title"
        if probe_duration:
            fields += ":format=duration:stream=duration"
        result = subprocess.run(
            [ffprobe, "-v", "error", "-protocol_whitelist", "file,pipe", "-select_streams", "a:0",
             "-show_entries", fields, "-of", "json=string_validation=ignore", str(path)],
            capture_output=True, timeout=10, check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        # Older ID3 tags can contain Windows-1252 bytes alongside valid UTF-8 tags.
        # Repair only the undecodable bytes before comparing artist and song titles.
        text = result.stdout.decode("utf-8", "surrogateescape")
        text = re.sub(r"[\udc80-\udcff]+",
                      lambda match: match[0].encode("utf-8", "surrogateescape").decode("cp1252", "replace"), text)
        details = json.loads(text)
    except (OSError, subprocess.SubprocessError, ValueError):
        return {}
    tags = {}
    for section in [*details.get("streams", []), details.get("format", {})]:
        tags.update({key.casefold(): value for key, value in section.get("tags", {}).items() if value.strip()})
    if probe_duration:
        tags["duration"] = duration_from_probe(details)
    return tags


def compact_tag(value):
    return re.sub(r"[\W_]+", "", tag_key(value))


def song_key(record, path):
    if not record:
        return None
    artist = compact_tag(record.get("artist", ""))
    if not artist:
        return None
    original = tag_key(record.get("title") or TRACK_PREFIX.sub("", path.stem))
    title = REEL_PREFIX.sub("", original)
    while title:
        if suffix := TITLE_SUFFIX.search(title):
            base = title[:suffix.start()]
            annotation = suffix[1] or suffix[2] or ""
        elif suffix := DASH_SUFFIX.match(title):
            base, annotation = suffix.groups()
        else:
            break
        if not VERSION_LABEL.search(annotation.strip()):
            break
        title = base.rstrip()
    title = compact_tag(BARE_TAKE_SUFFIX.sub("", title)) or compact_tag(original)
    return (artist, title) if title else None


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
                 inspect, reserved_songs, *, smoothest=False):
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
                    smoothest=smoothest,
                )
                if route is None and require_distinct_artists and repeated_artists:
                    require_distinct_artists = False
                    route = shortest_route(active_pools, start, finish, unavailable, smoothest=smoothest)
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


def auto_route(paths, start, finish, layers, fallback, limit, direct, pick):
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
    progress = np.einsum("ij,j->i", vectors - start, direction) / (direction @ direction)
    order = np.lexsort((ids, progress))
    best, best_distance = [], direct
    target = max(AUTO_COMFORT_DISTANCE, direct * 0.60)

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
        chain = np.stack([start, *(vectors_by_id[item] for item in route), finish])
        worst = float(np.max(np.clip(1 - np.einsum("ij,ij->i", chain[:-1], chain[1:]), 0, 2)))
        if worst <= direct * (1 - AUTO_IMPROVEMENT) and worst < best_distance:
            best, best_distance = route, worst
            if worst <= target:
                break
    return best


def find_journey(database: Path, source: Path, destination: Path, model: Path) -> list[Path]:
    return plan_journey(database, [source, destination], [DEFAULT_INTERMEDIATE_TRACKS],
                        model, require_full=False)


def plan_journey(database: Path, tracks: list[Path], gaps: list[int], model: Path, *,
                 require_full=True, on_segment=None, bounds=NO_DURATION_LIMIT, duration_file=None,
                 auto_max=None, played=(), report=None, allow_repeated_stops=False) -> list[Path]:
    if not gaps or len(tracks) != len(gaps) + 1:
        raise ValueError("A sonic journey needs at least two tracks and one count per pair.")
    if any(not 0 <= gap <= MAX_INTERMEDIATE_TRACKS for gap in gaps):
        raise ValueError(f"Choose 0 to {MAX_INTERMEDIATE_TRACKS} tracks for each gap.")
    if auto_max is not None and not 0 <= auto_max <= MAX_INTERMEDIATE_TRACKS:
        raise ValueError(f"Choose an Auto maximum between 0 and {MAX_INTERMEDIATE_TRACKS}.")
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

    @cache
    def inspect(path, probe_duration=False):
        return audio_tags(path, ffprobe, probe_duration)

    reserved_songs = selected_songs(dict.fromkeys(initial), inspect, allow_repeated_stops)
    if not any(gaps):
        return initial

    excluded_keys = {seed.key for seed in seeds}
    for path, artist, title in played:
        excluded_keys.add(path_key(path))
        if song := song_key({"artist": artist, "title": title}, path):
            reserved_songs.add(song)
    return fill_journey(database, seeds, gaps, model, require_full, on_segment, bounds, duration_file,
                        auto_max is not None, inspect, reserved_songs, excluded_keys, report)


def fill_journey(database, seeds, gaps, model, require_full, on_segment, bounds, duration_file, automatic,
                 inspect, reserved_songs, excluded_keys, report):
    @cache
    def embedder():
        return Embedder(model)

    @cache
    def vector(seed):
        cached = lookup(conn, seed.key)
        if cached and cached[:2] == (seed.mtime_ns, seed.size) and cached[2] is not None:
            return np.frombuffer(cached[2], dtype="<f4")
        if report is not None:
            report("Analyzing a transition endpoint.")
        return embedder().embed(seed.path)

    result = [seeds[0].path]
    with open_catalog(database) as conn:
        conn.execute("BEGIN")
        restrict_duration = bounds != NO_DURATION_LIMIT
        durations_loaded = False
        excluded = set()
        for key in excluded_keys:
            row = conn.execute("SELECT id FROM tracks WHERE path_key = ?", (key,)).fetchone()
            if row:
                excluded.add(row[0])
        for segment, (source, destination, count) in enumerate(zip(seeds, seeds[1:], gaps)):
            if on_segment:
                on_segment(segment)
            if count:
                start, finish = vector(source), vector(destination)
                direct = float(np.clip(1 - start @ finish, 0, 2))
                if automatic and report is not None:
                    report(f"Endpoint cosine similarity {1 - direct:.6f}. "
                           f"Direct transition threshold {1 - AUTO_COMFORT_DISTANCE:.6f}.")
                if automatic and direct <= AUTO_COMFORT_DISTANCE:
                    if report is not None:
                        report("The endpoints are already close enough for a direct transition.")
                    result.append(destination.path)
                    continue
                if restrict_duration and not durations_loaded:
                    cache_durations(conn, duration_file)
                    durations_loaded = True
                layers, fallback = candidate_layers(conn, start, finish, count, excluded, bounds, report=report)
                candidate_ids = {int(item) for pool in (layers, fallback) for ids, _, _ in pool for item in ids}
                if report is not None:
                    report(f"Evaluating transitions across a shortlist of {len(candidate_ids)} candidates.")
                paths, durations = {}, {}
                query = (
                    "SELECT t.path, d.seconds FROM tracks t LEFT JOIN journey_durations d "
                    "ON t.path_key = d.path_key WHERE t.id = ?" if restrict_duration
                    else "SELECT path, NULL FROM tracks WHERE id = ?"
                )
                for item in candidate_ids:
                    filename, length = conn.execute(query, (item,)).fetchone()
                    paths[item] = Path(filename)
                    if length is not None:
                        durations[item] = length
                def pick(stops, reserve, *, smoothest=False):
                    return choose_route(paths, start, finish, source.path, destination.path, stops, reserve,
                                        bounds, durations, inspect, reserved_songs, smoothest=smoothest)

                try:
                    ids = (auto_route(paths, start, finish, layers, fallback, count, direct, pick)
                           if automatic else pick(layers, fallback))
                except ValueError as exc:
                    raise ValueError(f"Part {segment + 1} ({source.path.name} to {destination.path.name})\n{exc}") from exc
                if automatic and not ids and report is not None:
                    if candidate_ids:
                        required_similarity = 1 - direct * (1 - AUTO_IMPROVEMENT)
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
                    song = song_key(inspect(paths[item], restrict_duration and item not in durations), paths[item])
                    if song is not None:
                        reserved_songs.add(song)
                result.extend(paths[item] for item in ids)
            result.append(destination.path)
    return result
