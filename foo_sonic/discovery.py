"""Select varied neighbors from a bounded shortlist, using local audio tags and embeddings."""

from collections import Counter
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from itertools import batched, islice
import json
from math import isfinite, isqrt
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import threading
import unicodedata
from uuid import UUID

import numpy as np

from .audio import decoder_binary, duration_from_probe
from .catalog import Neighbor, has_tag_cache, lookup_calibration, lookup_tags, open_catalog, path_key


TRACK_LIMIT = 20
MAX_TRACK_LIMIT = 100
# Ranked bands scale with the requested limit: at limit 20, keep 40 from ranks 0-40,
# 60 sampled from ranks 40-400 and 100 sampled from ranks 400-2000.
SHORTLIST_SCALE = 20
SHORTLIST_BANDS = ((0, 2, 2), (2, 20, 3), (20, 100, 5))
BAND_SCHEDULE = (0, 0, 1, 1, 1, 2, 2, 2, 2, 2)
ARTIST_LIMIT = 2
ALBUM_LIMIT = 1
TAG_BATCH_SIZE = 24
DUPLICATE_SCORE = 0.99
UNTAGGED_DUPLICATE_SCORE = 0.9995
DUPLICATE_DURATION = 2
EXTRA_CANDIDATES = 12
DIVERSITY_WEIGHT = 0.5
AUTO_COMFORT_DISTANCE = 0.065
TAG_MANIFEST_MIN_MISSING = 32
# Calibration factors chosen so a typical 0.05 nearest-neighbour distance reproduces the defaults.
DUPLICATE_NN_SCALE = 0.2
UNTAGGED_DUPLICATE_NN_SCALE = 0.01
AUTO_COMFORT_NN_SCALE = 1.0
REEL_PREFIX = re.compile(r"^(?:reel|tape)\s*#?\s*\d+[a-z]?\s*[:-]\s*")
TRACK_PREFIX = re.compile(r"^\d+(?:[.-]\d+)*[. _-]+")
TITLE_SUFFIX = re.compile(r"\s*(?:\(([^()]*)\)|\[([^\[\]]*)\])$")
DASH_SUFFIX = re.compile(r"^(.*)\s+-\s+(.+)$")
BARE_TAKE_SUFFIX = re.compile(r"\s+(?:take|prise)\s*#?\s*\d+[a-z]?$")
VERSION_LABEL = re.compile(
    r"^(?:take|prise|reel|tape|version|mix)\s*#?\s*\d+\b"
    r"|^(?:alternate|alternative|acoustic|demo|instrumental|rehearsal|outtake|mono|stereo)"
    r"(?:$|[\s:-]+(?:version|mix|take|recording|\d+))"
    r"|^live(?:$|[\s:-]+(?:at|from|in|on|version|recording|\d+)\b)"
    r"|\b(?:false start|remix|remaster(?:ed)?|(?:radio|single) edit|"
    r"(?:album|single|original|extended) version|(?:album|original|extended|club) mix)(?:\s+\d{4})?$"
)
EDITION_LABEL = re.compile(
    r"^(?:(?:\d{4}\s+)?remaster(?:ed)?(?:\s+\d{4})?|mono|stereo|"
    r"(?:album|single|original)\s+version(?:\s+\d{4})?)$"
)


@dataclass(frozen=True)
class Thresholds:
    duplicate_score: float = DUPLICATE_SCORE
    untagged_duplicate_score: float = UNTAGGED_DUPLICATE_SCORE
    diversity_weight: float = DIVERSITY_WEIGHT
    auto_comfort_distance: float = AUTO_COMFORT_DISTANCE


DEFAULT_THRESHOLDS = Thresholds()


def tag_key(value: str) -> str:
    if value.isascii():
        return " ".join(value.split()).casefold()
    return unicodedata.normalize("NFKC", " ".join(value.split())).casefold()


def compact_tag(value):
    return re.sub(r"[\W_]+", "", tag_key(value))


def canonical_title(title: str, *, edition_only: bool = False) -> str:
    original = tag_key(title)
    title = original if edition_only else REEL_PREFIX.sub("", original)
    while title:
        if suffix := TITLE_SUFFIX.search(title):
            base = title[:suffix.start()]
            annotation = suffix[1] or suffix[2] or ""
        elif suffix := DASH_SUFFIX.match(title):
            base, annotation = suffix.groups()
        else:
            break
        label = annotation.strip()
        if edition_only:
            if not EDITION_LABEL.match(label):
                break
        elif not VERSION_LABEL.search(label):
            break
        title = base.rstrip()
    if not edition_only:
        title = BARE_TAKE_SUFFIX.sub("", title)
    return compact_tag(title) or compact_tag(original)


def song_key(record, path):
    if not record:
        return None
    if not (artist := compact_tag(record.get("artist", ""))):
        return None
    title = canonical_title(record.get("title") or TRACK_PREFIX.sub("", path.stem))
    return (artist, title) if title else None


def thresholds_from(calibration) -> Thresholds:
    if calibration is None:
        return DEFAULT_THRESHOLDS
    nearest = calibration.nn_distance_median
    duplicate = float(np.clip(1 - DUPLICATE_NN_SCALE * nearest, 0.5, 0.999))
    untagged = float(np.clip(1 - UNTAGGED_DUPLICATE_NN_SCALE * nearest, duplicate, 0.99999))
    comfort = float(np.clip(AUTO_COMFORT_NN_SCALE * nearest, 0.01, 0.5))
    return Thresholds(duplicate, untagged, DIVERSITY_WEIGHT, comfort)


def load_thresholds(database: Path | None) -> Thresholds:
    if database is None:
        return DEFAULT_THRESHOLDS
    try:
        conn = sqlite3.connect(
            database.absolute().as_uri() + "?mode=ro", uri=True, timeout=5,
        )
        try:
            return thresholds_from(lookup_calibration(conn))
        finally:
            conn.close()
    except (sqlite3.Error, OSError, ValueError):
        return DEFAULT_THRESHOLDS


@dataclass(frozen=True)
class Recording:
    artist: str = ""
    title: str = ""
    album: str = ""
    album_artist: str = ""
    musicbrainz_id: UUID | None = None
    duration: float | None = None

    @property
    def album_key(self) -> tuple[str, str] | None:
        credit = self.album_artist or self.artist
        return (credit, self.album) if credit and self.album else None


def recording_from_probe(details: dict) -> Recording:
    tags = {}
    for section in (details.get("format", {}), *details.get("streams", [])):
        tags.update({re.sub(r"[\W_]+", "", key.casefold()): tag_key(value)
                     for key, value in section.get("tags", {}).items() if value.strip()})
    recording_id = tags.get("musicbrainzrecordingid") or tags.get("musicbrainztrackid")
    try:
        recording_id = UUID(recording_id) if recording_id else None
    except ValueError:
        recording_id = None
    return Recording(tags.get("artist", ""), tags.get("title", ""), tags.get("album", ""),
                     tags.get("albumartist", ""), recording_id, duration_from_probe(details))


def read_recording(path: Path, ffprobe: str | None) -> Recording | None:
    try:
        with path.open("rb") as stream:
            if not stream.read(1):
                return None
    except OSError:
        return None
    if not ffprobe:
        return Recording()

    formats = ([], ["-f", "mp3"]) if path.suffix.lower() == ".mp3" else ([],)
    for input_options in formats:
        try:
            result = subprocess.run(
                [ffprobe, "-v", "error", "-protocol_whitelist", "file,pipe", "-select_streams", "a:0",
                 "-show_entries", "format=duration:format_tags:stream=duration:stream_tags",
                 "-of", "json=string_validation=ignore", *input_options, str(path)],
                capture_output=True, timeout=10, check=True,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            # Older ID3 tags can contain Windows-1252 bytes alongside valid UTF-8 tags.
            # Repair only the undecodable bytes before parsing the probe output.
            text = result.stdout.decode("utf-8", "surrogateescape")
            text = re.sub(r"[\udc80-\udcff]+",
                          lambda match: match[0].encode("utf-8", "surrogateescape").decode("cp1252", "replace"),
                          text)
            return recording_from_probe(json.loads(text))
        except (OSError, subprocess.SubprocessError, ValueError):
            continue
    return Recording()


def recording_from_tags(tags: dict | None) -> Recording | None:
    if tags is None:
        return None
    duration = tags.get("duration")
    return Recording(tag_key(tags.get("artist", "")), tag_key(tags.get("title", "")),
                     tag_key(tags.get("album", "")), tag_key(tags.get("album_artist", "")),
                     None, float(duration) if isinstance(duration, (int, float)) else None)


def recording_from_row(row) -> Recording:
    artist, title, album, album_artist, recording_id, duration = row
    try:
        parsed_id = UUID(recording_id) if recording_id else None
    except ValueError:
        parsed_id = None
    return Recording(artist, title, album, album_artist, parsed_id, duration)


def recording_row(key: str, mtime_ns: int, size: int, record: Recording) -> tuple:
    return (key, mtime_ns, size, record.artist, record.title, record.album, record.album_artist,
            str(record.musicbrainz_id) if record.musicbrainz_id else None, record.duration)


class RecordingReader:
    """Read recording tags from the catalogue cache, probing files only on a miss."""

    def __init__(self, probe, database: Path | None = None, pending: dict | None = None):
        self.probe = probe
        self.database = database
        self.pending = {} if pending is None else pending
        self._lock = threading.Lock()
        self._connection = None
        self._checked = False

    def lookup(self, key: str, mtime_ns: int, size: int):
        with self._lock:
            if not self._checked:
                self._checked = True
                if self.database is not None:
                    try:
                        conn = sqlite3.connect(
                            self.database.absolute().as_uri() + "?mode=ro", uri=True, timeout=5,
                            check_same_thread=False,
                        )
                        if has_tag_cache(conn):
                            self._connection = conn
                        else:
                            conn.close()
                    except sqlite3.Error:
                        pass
            if self._connection is None:
                return None
            try:
                return lookup_tags(self._connection, key, mtime_ns, size)
            except sqlite3.Error:
                return None

    def close(self) -> None:
        with self._lock:
            if self._connection is not None:
                self._connection.close()
                self._connection = None

    def __call__(self, path: Path, probe_duration: bool = False) -> Recording | None:
        try:
            stat = path.stat()
        except OSError:
            # Missing paths need no cache entry; other probes may still identify them.
            return self.probe(path, probe_duration)
        key = path_key(path)
        queued = self.pending.get(key)
        if queued is not None:
            mtime_ns, size, record = queued
            if (mtime_ns, size) == (stat.st_mtime_ns, stat.st_size):
                return record
        else:
            row = self.lookup(key, stat.st_mtime_ns, stat.st_size)
            if row is not None:
                return recording_from_row(row)
        record = self.probe(path, probe_duration)
        if record is not None:
            self.pending[key] = (stat.st_mtime_ns, stat.st_size, record)
        return record


def save_recordings(database: Path, pending: dict) -> None:
    """Write newly probed tags to the catalogue cache; a busy or read-only catalogue is left unchanged."""
    if not pending:
        return
    rows = [recording_row(key, mtime_ns, size, record)
            for key, (mtime_ns, size, record) in pending.items()]
    try:
        with open_catalog(database, write=True, create=False, timeout=1.0) as conn:
            conn.executemany(
                "INSERT OR REPLACE INTO track_tags VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", rows
            )
            conn.commit()
    except (sqlite3.Error, ValueError, OSError):
        pass


def missing_tag_count(database: Path) -> int | None:
    """Count indexed tracks without a fresh cached tag row, or None if unreadable."""
    try:
        with open_catalog(database, create=False, timeout=1.0) as conn:
            if not has_tag_cache(conn):
                query = "SELECT count(*) FROM tracks WHERE embedding IS NOT NULL"
            else:
                query = """
                    SELECT count(*) FROM tracks t
                    WHERE t.embedding IS NOT NULL AND NOT EXISTS (
                        SELECT 1 FROM track_tags g
                        WHERE g.path_key = t.path_key AND g.mtime_ns = t.mtime_ns
                          AND g.size = t.size
                    )
                """
            count, = conn.execute(query).fetchone()
            return int(count)
    except (sqlite3.Error, ValueError, OSError):
        return None


def seed_tag_manifest(database: Path, manifest: Path) -> int:
    """Seed the tag cache unless only a few indexed tracks lack cached tags."""
    missing = missing_tag_count(database)
    if missing is not None and missing <= TAG_MANIFEST_MIN_MISSING:
        return 0
    return save_tag_manifest(database, manifest)


def save_tag_manifest(database: Path, manifest: Path) -> int:
    """Seed the tag cache from a foobar2000 media-library tag manifest.

    Each line holds artist, title, album, album artist, MusicBrainz recording ID,
    duration and path separated by tabs. Returns the number of cached tracks;
    malformed lines and database lock failures leave the operation best-effort.
    """
    try:
        with open_catalog(database, write=True, create=False, timeout=1.0) as conn:
            conn.execute("""
                CREATE TEMP TABLE tag_manifest (
                    path_key TEXT PRIMARY KEY,
                    artist TEXT NOT NULL,
                    title TEXT NOT NULL,
                    album TEXT NOT NULL,
                    album_artist TEXT NOT NULL,
                    musicbrainz_id TEXT,
                    duration REAL
                ) WITHOUT ROWID
            """)
            normalized = {}

            def cached_key(value):
                try:
                    return normalized[value]
                except KeyError:
                    key = tag_key(value)
                    normalized[value] = key
                    return key

            batch = []
            with manifest.open(encoding="utf-8", errors="replace") as stream:
                for line in stream:
                    parts = line.rstrip("\r\n").split("\t")
                    if len(parts) != 7:
                        continue
                    artist, title, album, album_artist, recording_id, duration_text, filename = parts
                    if not os.path.isabs(filename):
                        continue
                    try:
                        parsed_id = str(UUID(recording_id)) if recording_id else None
                    except ValueError:
                        parsed_id = None
                    try:
                        duration = float(duration_text) if duration_text else None
                    except ValueError:
                        duration = None
                    if duration is not None and (not isfinite(duration) or duration <= 0):
                        duration = None
                    batch.append((
                        os.path.normcase(os.path.abspath(filename)),
                        cached_key(artist), cached_key(title), cached_key(album),
                        cached_key(album_artist), parsed_id, duration,
                    ))
                    if len(batch) >= 4096:
                        conn.executemany(
                            "INSERT OR REPLACE INTO tag_manifest VALUES (?, ?, ?, ?, ?, ?, ?)", batch
                        )
                        batch.clear()
            if batch:
                conn.executemany(
                    "INSERT OR REPLACE INTO tag_manifest VALUES (?, ?, ?, ?, ?, ?, ?)", batch
                )
            before = conn.total_changes
            conn.execute("""
                INSERT OR REPLACE INTO track_tags
                    (path_key, mtime_ns, size, artist, title, album, album_artist,
                     musicbrainz_id, duration)
                SELECT t.path_key, t.mtime_ns, t.size, m.artist, m.title, m.album,
                       m.album_artist, m.musicbrainz_id, m.duration
                FROM tag_manifest m JOIN tracks t ON t.path_key = m.path_key
                WHERE t.embedding IS NOT NULL AND NOT EXISTS (
                    SELECT 1 FROM track_tags g
                    WHERE g.path_key = t.path_key AND g.mtime_ns = t.mtime_ns AND g.size = t.size
                      AND g.artist IS m.artist AND g.title IS m.title AND g.album IS m.album
                      AND g.album_artist IS m.album_artist
                      AND g.musicbrainz_id IS m.musicbrainz_id AND g.duration IS m.duration
                )
            """)
            conn.commit()
            return conn.total_changes - before
    except (sqlite3.Error, ValueError, OSError):
        return 0


def same_recording(left: Recording, left_vector: np.ndarray, right: Recording, right_vector: np.ndarray,
                   *, thresholds: Thresholds = DEFAULT_THRESHOLDS) -> bool:
    if left.musicbrainz_id is not None and right.musicbrainz_id is not None:
        return left.musicbrainz_id == right.musicbrainz_id
    if (left.title and right.title
            and canonical_title(left.title, edition_only=True) != canonical_title(right.title, edition_only=True)):
        return False
    if left.artist and right.artist and left.artist != right.artist:
        return False
    if left.duration is None or right.duration is None or abs(left.duration - right.duration) > DUPLICATE_DURATION:
        return False
    complete_tags = left.title and right.title and left.artist and right.artist
    threshold = thresholds.duplicate_score if complete_tags else thresholds.untagged_duplicate_score
    return float(left_vector @ right_vector) >= threshold


def shortlist_depth(limit: int = TRACK_LIMIT) -> int:
    scale = max(SHORTLIST_SCALE, limit)
    return max(end for _, end, _ in SHORTLIST_BANDS) * scale


def _shortlist_bands(limit: int) -> list[tuple[int, int, int]]:
    scale = max(SHORTLIST_SCALE, limit)
    return [(start * scale, end * scale, count * scale) for start, end, count in SHORTLIST_BANDS]


def _sampled_ranks(start: int, end: int, count: int) -> list[int]:
    span = end - start
    count = min(count, span)
    return [start + ((2 * index + 1) * span) // (2 * count) for index in range(count)]


def _spread_order(values: list[int]) -> list[int]:
    stride = isqrt(len(values))
    if stride <= 1:
        return values
    return [values[index] for offset in range(stride) for index in range(offset, len(values), stride)]


def stratified_shortlist(ranked: Iterable[Neighbor], limit: int = TRACK_LIMIT) -> list[Neighbor]:
    """Pick score bands from a ranked stream and interleave them for bounded selection.

    The top band keeps its nearest ranks; the middle and tail bands sample the whole
    range and are emitted in stride order so early tag-budget cuts still explore deep.
    """
    bands = _shortlist_bands(limit)
    selected = []
    for index, (start, end, count) in enumerate(bands):
        ranks = _sampled_ranks(start, end, count)
        selected.append(ranks if index == 0 else _spread_order(ranks))
    wanted = {rank for ranks in selected for rank in ranks}
    picked = {}
    for rank, neighbor in enumerate(islice(ranked, max(wanted) + 1)):
        if rank in wanted:
            picked[rank] = neighbor
    queues = [[picked[rank] for rank in ranks if rank in picked] for ranks in selected]
    positions = [0, 0, 0]
    result = []
    remaining = sum(len(queue) for queue in queues)
    while remaining:
        for band in BAND_SCHEDULE:
            if positions[band] < len(queues[band]):
                result.append(queues[band][positions[band]])
                positions[band] += 1
                remaining -= 1
    return result


def catalog_mean(database: Path | None) -> np.ndarray | None:
    """Estimate the catalog's dominant embedding direction for centered diversity."""
    if database is None:
        return None
    try:
        from .journey import estimate_centering

        conn = sqlite3.connect(
            database.absolute().as_uri() + "?mode=ro", uri=True, timeout=5,
        )
        try:
            space = estimate_centering(conn)
        finally:
            conn.close()
    except (sqlite3.Error, OSError, ValueError):
        return None
    return None if space is None else space.mean


def varied_order(pool: list[tuple[Neighbor, np.ndarray]], limit: int,
                 diversity_weight: float = DIVERSITY_WEIGHT, *,
                 mean: np.ndarray | None = None) -> list[Neighbor]:
    """Reorder and truncate an eligible pool with maximal marginal relevance.

    When a catalog mean is supplied, diversity is measured on centered embeddings so
    the shared catalog direction does not hide sonic differences between candidates.
    """
    if len(pool) <= limit:
        return [match for match, _ in pool]
    vectors = np.stack([vector for _, vector in pool])
    if mean is not None:
        centered = vectors.astype(np.float32) - mean
        norms = np.linalg.norm(centered, axis=1, keepdims=True)
        vectors = (centered / np.where(norms > 1e-6, norms, 1.0)).astype(np.float32, copy=False)
    scores = np.fromiter((match.score for match, _ in pool), dtype=np.float64, count=len(pool))
    similarities = vectors @ vectors.T
    available = np.ones(len(pool), dtype=bool)
    penalty = np.full(len(pool), -1.0)
    chosen = []
    relevance = (1 - diversity_weight) * scores
    for _ in range(limit):
        value = np.where(available, relevance - diversity_weight * penalty, -np.inf)
        pick = int(np.argmax(value))
        chosen.append(pool[pick][0])
        available[pick] = False
        penalty = np.maximum(penalty, similarities[pick])
    return chosen


def select_discovery(source: Path, source_vector: np.ndarray,
                     candidates: Iterable[tuple[Neighbor, np.ndarray]], *, limit: int = TRACK_LIMIT,
                     fill: bool = False, database: Path | None = None,
                     pending: dict | None = None,
                     thresholds: Thresholds | None = None,
                     mean: np.ndarray | None = None,
                     seed_vectors: Iterable[tuple[Path, np.ndarray]] | None = None) -> list[Neighbor]:
    if not (ffprobe := decoder_binary("ffprobe")):
        raise ValueError("Discovery requires FFprobe to read artist and album tags.")
    if thresholds is None:
        thresholds = load_thresholds(database)
    if mean is None:
        mean = catalog_mean(database)
    read = RecordingReader(lambda path, probe_duration=False: read_recording(path, ffprobe), database, pending)
    try:
        return _select(read, source, source_vector, candidates, limit=limit, fill=fill,
                       thresholds=thresholds, mean=mean, seed_vectors=seed_vectors)
    finally:
        read.close()


def _select(read, source: Path, source_vector: np.ndarray,
            candidates: Iterable[tuple[Neighbor, np.ndarray]], *, limit: int, fill: bool,
            thresholds: Thresholds = DEFAULT_THRESHOLDS,
            mean: np.ndarray | None = None,
            seed_vectors: Iterable[tuple[Path, np.ndarray]] | None = None) -> list[Neighbor]:
    artists, albums = Counter(), Counter()
    pool, reserve, seen = [], [], []
    if seed_vectors is None:
        seed = read(source)
        if seed is not None:
            seen.append((seed, source_vector))
    else:
        for seed_path, seed_vector in seed_vectors:
            seed = read(seed_path)
            if seed is not None:
                seen.append((seed, seed_vector))
    pool_limit = limit + max(limit // 2, EXTRA_CANDIDATES)

    with ThreadPoolExecutor(max_workers=4) as workers:
        for batch in batched(candidates, TAG_BATCH_SIZE):
            records = workers.map(lambda item: read(Path(item[0].path)), batch)
            for (match, vector), record in zip(batch, records):
                if record is None:
                    continue
                album = record.album_key
                capped = ((record.artist and artists[record.artist] >= ARTIST_LIMIT) or
                          (album is not None and albums[album] >= ALBUM_LIMIT))
                if capped and (not fill or len(pool) + len(reserve) >= limit):
                    continue
                if any(same_recording(record, vector, other, other_vector, thresholds=thresholds)
                       for other, other_vector in seen):
                    continue
                seen.append((record, vector))
                if capped:
                    reserve.append(match)
                    continue
                pool.append((match, vector))
                if record.artist:
                    artists[record.artist] += 1
                if album is not None:
                    albums[album] += 1
                if len(pool) >= pool_limit:
                    break
            if len(pool) >= pool_limit:
                break
    result = varied_order(pool, limit, thresholds.diversity_weight, mean=mean)
    return result + reserve[:limit - len(result)]
