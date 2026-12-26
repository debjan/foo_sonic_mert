"""Rank a catalogue against several liked seeds with dislike vetoes and MMR variety."""

from itertools import batched
import math
import sqlite3

import numpy as np

from .audio import DIMENSIONS
from .catalog import Calibration, Neighbor, embedding_batches, lookup_calibration
from .discovery import varied_order


RANKINGS = ("rocchio", "multi-seed")
DEFAULT_SEED_TEMPERATURE = 0.05
DEFAULT_DISLIKE_WEIGHT = 0.5
DEFAULT_DIVERSITY_WEIGHT = 0.25
DEFAULT_VETO_THRESHOLD = 0.85
VETO_NN_SCALE = 2.5
VETO_MINIMUM = 0.5
VETO_MAXIMUM = 0.99
POOL_SCALE = 10
MAX_POOL_SIZE = 1000


def calibrated_veto_threshold(calibration: Calibration | None) -> float:
    """Derive a dislike-veto similarity from the catalogue's nearest-neighbour spread."""
    if calibration is None:
        return DEFAULT_VETO_THRESHOLD
    threshold = 1.0 - VETO_NN_SCALE * calibration.nn_distance_median
    return float(np.clip(threshold, VETO_MINIMUM, VETO_MAXIMUM))


def seed_matrix(vectors, label: str = "Liked") -> np.ndarray:
    """Return a contiguous L2-normalized float32 matrix of seed vectors."""
    array = np.asarray(vectors, dtype=np.float32)
    if array.size == 0:
        return np.empty((0, DIMENSIONS), dtype=np.float32)
    if array.ndim == 1:
        array = array[None, :]
    if array.ndim != 2 or array.shape[1] != DIMENSIONS:
        raise ValueError(f"{label} seed vectors must have {DIMENSIONS} dimensions.")
    if not np.isfinite(array).all():
        raise ValueError(f"{label} seed vectors must contain finite values.")
    norms = np.linalg.norm(array, axis=1, keepdims=True)
    if np.any(norms <= 1e-12):
        raise ValueError(f"{label} seed tracks do not have a comparable sound.")
    return (array / norms).astype(np.float32, copy=False)


def batch_scores(matrix: np.ndarray, liked: np.ndarray, disliked: np.ndarray, *,
                 temperature: float, dislike_weight: float, veto_threshold: float) -> np.ndarray:
    """Score normalized catalogue rows against liked and disliked seed matrices."""
    similarities = matrix @ liked.T
    best = np.max(similarities, axis=1)
    attraction = best + temperature * np.log(
        np.sum(np.exp((similarities - best[:, None]) / temperature), axis=1)
    )
    if len(disliked):
        dislike_similarity = np.max(matrix @ disliked.T, axis=1)
        vetoed = dislike_similarity >= veto_threshold
        scores = attraction - dislike_weight * dislike_similarity
    else:
        vetoed = np.zeros(len(matrix), dtype=bool)
        scores = attraction
    scores = np.asarray(scores, dtype=np.float32)
    scores[vetoed] = -np.inf
    return scores


def _validate(temperature: float, dislike_weight: float, diversity: float, veto_threshold: float) -> None:
    if not math.isfinite(temperature) or temperature <= 0:
        raise ValueError("Seed temperature must be a positive number.")
    if not math.isfinite(dislike_weight) or dislike_weight < 0:
        raise ValueError("Dislike weight must be a non-negative number.")
    if not math.isfinite(diversity) or not 0 <= diversity <= 1:
        raise ValueError("Diversity weight must be between 0 and 1.")
    if not math.isfinite(veto_threshold) or not -1 <= veto_threshold <= 1:
        raise ValueError("Veto threshold must be between -1 and 1.")


def _normalized_batch(rows):
    ids = np.fromiter((row[0] for row in rows), dtype=np.int64, count=len(rows))
    matrix = np.frombuffer(b"".join(row[1] for row in rows), dtype="<f4").reshape(-1, DIMENSIONS)
    matrix = matrix.astype(np.float32, copy=True)
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    valid = np.isfinite(matrix).all(axis=1) & (norms[:, 0] > 1e-12)
    if not valid.all():
        ids, matrix, norms = ids[valid], matrix[valid], norms[valid]
    if len(ids):
        matrix /= norms
    return ids, matrix


def _merge_pool(pool, ids, scores, vectors, limit):
    if len(ids) == 0:
        return pool
    if pool is None:
        combined = (ids, scores, vectors)
    else:
        combined = (np.concatenate((ids, pool[0])), np.concatenate((scores, pool[1])),
                    np.concatenate((vectors, pool[2])))
    order = np.lexsort((combined[0], -combined[1]))[:limit]
    return combined[0][order], combined[1][order], combined[2][order]


def _install_omissions(conn: sqlite3.Connection, keys) -> None:
    conn.execute("DROP TABLE IF EXISTS temp.ranking_seed_keys")
    conn.execute("CREATE TEMP TABLE ranking_seed_keys (path_key TEXT PRIMARY KEY) WITHOUT ROWID")
    conn.executemany("INSERT OR IGNORE INTO ranking_seed_keys VALUES (?)",
                     ((key,) for key in dict.fromkeys(keys)))


def _fetch_paths(conn: sqlite3.Connection, ids) -> dict[int, str]:
    paths = {}
    for batch in batched((int(item) for item in ids), 500):
        placeholders = ",".join("?" * len(batch))
        paths.update(conn.execute(f"SELECT id, path FROM tracks WHERE id IN ({placeholders})", batch))
    return paths


def rank_multiseed(conn: sqlite3.Connection, liked, disliked=(), omitted_keys=(), limit: int = 20, *,
                   temperature: float = DEFAULT_SEED_TEMPERATURE,
                   dislike_weight: float = DEFAULT_DISLIKE_WEIGHT,
                   diversity: float = DEFAULT_DIVERSITY_WEIGHT,
                   veto_threshold: float | None = None,
                   filtered: bool = False, mean: np.ndarray | None = None,
                   report=None) -> list[Neighbor]:
    """Scan the catalogue in bounded batches and select a diverse multi-seed playlist."""
    if limit < 1:
        raise ValueError("The number of similar tracks must be positive.")
    liked_matrix = seed_matrix(liked, "Liked")
    if len(liked_matrix) == 0:
        raise ValueError("Select at least one liked seed track.")
    disliked_matrix = seed_matrix(disliked, "Disliked")
    if veto_threshold is None:
        veto_threshold = calibrated_veto_threshold(lookup_calibration(conn))
    _validate(temperature, dislike_weight, diversity, veto_threshold)

    _install_omissions(conn, omitted_keys)
    selection = """
        FROM tracks t
        WHERE t.embedding IS NOT NULL
          AND t.path_key NOT IN (SELECT path_key FROM ranking_seed_keys)
    """
    if filtered:
        selection += """
          AND t.id IN (
              SELECT ix.id FROM similarity_paths p
              CROSS JOIN tracks ix ON ix.path_key = p.path_key
          )
        """
    pool_limit = max(limit, min(limit * POOL_SCALE, MAX_POOL_SIZE))
    pool = None
    for rows in embedding_batches(conn, selection, report=report):
        ids, matrix = _normalized_batch(rows)
        if len(ids) == 0:
            continue
        scores = batch_scores(matrix, liked_matrix, disliked_matrix, temperature=temperature,
                              dislike_weight=dislike_weight, veto_threshold=veto_threshold)
        valid = np.isfinite(scores)
        if not valid.any():
            continue
        pool = _merge_pool(pool, ids[valid], scores[valid], matrix[valid], pool_limit)
    if pool is None:
        return []

    pool_ids, pool_scores, pool_vectors = pool
    paths = _fetch_paths(conn, pool_ids)
    entries = []
    for track_id, score, vector in zip(pool_ids, pool_scores, pool_vectors):
        path = paths.get(int(track_id))
        if path is not None:
            entries.append((Neighbor(path, float(score)), vector))
    if not entries:
        return []
    if diversity > 0 and len(entries) > limit:
        return varied_order(entries, limit, diversity, mean=mean)
    return [match for match, _ in entries[:limit]]
