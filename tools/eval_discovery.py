"""Evaluate discovery thresholds and MERT layer/clip representations on a catalogue.

Runs with the repository virtualenv and needs no network:

    python tools/eval_discovery.py data/sonic.sqlite3 --samples 4000
    python tools/eval_discovery.py data/sonic.sqlite3 --samples 200 --layer-probe

The stored-vector mode reads the catalogue and derives weak labels from tags:
tracks sharing an artist and canonical title (after edition/version labels are
stripped) are duplicates, tracks from different artist/title groups are not.
It reports calibration statistics, the current threshold, the best F1
threshold, and diversity metrics for several MMR weights.

The optional --layer-probe mode decodes a bounded sample through the pinned
model, compares layer bands and clip prototypes, and is intended to decide
whether a pooling change is worth bumping PIPELINE_ID and reindexing.
"""

import argparse
from collections import defaultdict
import json
from pathlib import Path
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from foo_sonic_mert.audio import DEFAULT_MODEL, Embedder, MODEL_LAYERS, unit_vector
from foo_sonic_mert.catalog import open_catalog, sample_embeddings
from foo_sonic_mert.discovery import (
    ALBUM_LIMIT, ARTIST_LIMIT, DEFAULT_THRESHOLDS, canonical_title, recording_from_row, song_key,
    thresholds_from,
)


def load_tagged_tracks(conn, limit):
    total = conn.execute("""
        SELECT count(*) FROM tracks t JOIN track_tags g ON g.path_key = t.path_key
            AND g.mtime_ns = t.mtime_ns AND g.size = t.size
        WHERE t.embedding IS NOT NULL
    """).fetchone()[0]
    if total == 0:
        return []
    stride = max(1, total // limit)
    rows = conn.execute("""
        SELECT t.path, t.embedding, g.artist, g.title, g.album, g.album_artist,
               g.musicbrainz_id, g.duration
        FROM tracks t JOIN track_tags g ON g.path_key = t.path_key
            AND g.mtime_ns = t.mtime_ns AND g.size = t.size
        WHERE t.embedding IS NOT NULL AND t.id % ? = 0
        ORDER BY t.id LIMIT ?
    """, (stride, limit)).fetchall()
    tracks = []
    for path, embedding, *tags in rows:
        record = recording_from_row(tags)
        key = song_key({"artist": record.artist, "title": record.title}, Path(path))
        if key is None:
            key = (record.artist, canonical_title(record.title)) if record.artist and record.title else None
        if key is None:
            continue
        vector = np.frombuffer(embedding, dtype="<f4").astype(np.float64)
        norm = np.linalg.norm(vector)
        if norm > 0:
            tracks.append((path, vector / norm, record, key))
    return tracks


def paired_scores(tracks, limit=200000, seed=0):
    groups = defaultdict(list)
    for index, (_, _, _, key) in enumerate(tracks):
        groups[key].append(index)
    positives = []
    for members in groups.values():
        for first in range(len(members)):
            for second in range(first + 1, len(members)):
                positives.append((members[first], members[second]))
    if not positives:
        positives = []
    vectors = np.stack([vector for _, vector, _, _ in tracks])
    keys = [key for _, _, _, key in tracks]
    rng = np.random.default_rng(seed)
    negatives = []
    while len(negatives) < min(limit, max(len(positives) * 4, 2000)):
        left, right = int(rng.integers(len(tracks))), int(rng.integers(len(tracks)))
        if left != right and keys[left] != keys[right]:
            negatives.append((left, right))
    def scores(pairs):
        if not pairs:
            return np.empty(0)
        index = np.asarray(pairs, dtype=np.int64)
        return np.einsum("ij,ij->i", vectors[index[:, 0]], vectors[index[:, 1]])
    return scores(positives), scores(negatives)


def best_threshold(positive, negative):
    if not len(positive) or not len(negative):
        return None
    candidates = np.unique(np.concatenate((positive, negative)))
    if len(candidates) > 1000:
        candidates = candidates[np.linspace(0, len(candidates) - 1, 1000).astype(int)]
    best = {"threshold": 1.0, "f1": 0.0, "precision": 0.0, "recall": 0.0}
    for threshold in candidates:
        true_positive = int(np.sum(positive >= threshold))
        false_positive = int(np.sum(negative >= threshold))
        precision = true_positive / max(true_positive + false_positive, 1)
        recall = true_positive / len(positive)
        f1 = 2 * precision * recall / max(precision + recall, 1e-12)
        if f1 > best["f1"]:
            best = {"threshold": float(threshold), "f1": f1, "precision": precision, "recall": recall}
    return best


def at_threshold(positive, negative, threshold):
    true_positive = int(np.sum(positive >= threshold))
    false_positive = int(np.sum(negative >= threshold))
    precision = true_positive / max(true_positive + false_positive, 1)
    recall = true_positive / max(len(positive), 1)
    f1 = 2 * precision * recall / max(precision + recall, 1e-12)
    return {"threshold": float(threshold), "f1": f1, "precision": precision, "recall": recall}


def diversity_report(tracks, seed_limit=20, cutoffs=(0.0, 0.25, 0.5, 0.75, 1.0)):
    from foo_sonic_mert.discovery import varied_order
    from foo_sonic_mert.catalog import Neighbor

    vectors = np.stack([vector for _, vector, _, _ in tracks])
    seeds = range(min(seed_limit, len(tracks)))
    result = {}
    for weight in cutoffs:
        artists = albums = 0
        for seed in seeds:
            scores = vectors @ vectors[seed]
            scores[seed] = -np.inf
            order = np.lexsort((np.arange(len(tracks)), -scores))[:50]
            candidates = [(Neighbor(str(index), float(scores[index])), vectors[index]) for index in order]
            pool = []
            counts_artist, counts_album = defaultdict(int), defaultdict(int)
            for match, vector in candidates:
                record = tracks[int(match.path)][2]
                album = record.album_key
                if ((record.artist and counts_artist[record.artist] >= ARTIST_LIMIT) or
                        (album is not None and counts_album[album] >= ALBUM_LIMIT)):
                    continue
                pool.append((match, vector))
                if record.artist:
                    counts_artist[record.artist] += 1
                if album is not None:
                    counts_album[album] += 1
                if len(pool) >= 48:
                    break
            chosen = varied_order(pool, 10, weight)
            artists += len({tracks[int(match.path)][2].artist for match in chosen})
            albums += len({tracks[int(match.path)][2].album_key for match in chosen})
        result[str(weight)] = {
            "mean_distinct_artists": artists / max(len(seeds), 1),
            "mean_distinct_albums": albums / max(len(seeds), 1),
        }
    return result


def layer_report(tracks, model, device, limit):
    embedder = Embedder(model, device=device)
    selected = tracks[:limit]
    band_vectors = defaultdict(list)
    clips = []
    kept = []
    for path, _, record, key in selected:
        try:
            output = embedder.embed_prototypes(Path(path))
        except Exception as error:
            print(f"Skipped {path}: {error}", file=sys.stderr)
            continue
        kept.append((path, None, record, key))
        clips.append(output.astype(np.float64))
        for name, layers in (("all", slice(0, MODEL_LAYERS)), ("early", slice(0, 4)),
                             ("middle", slice(4, 8)), ("late", slice(8, 12))):
            vector = output[:, layers, :].mean(axis=(0, 1))
            band_vectors[name].append(unit_vector(vector))
    if len(kept) < 2:
        return {}
    report = {}
    for name, vectors in band_vectors.items():
        tracks_view = [(track[0], vector, track[2], track[3])
                       for track, vector in zip(kept, vectors)]
        positive, negative = paired_scores(tracks_view, limit=20000)
        report[name] = {
            "samples": len(tracks_view),
            "positive_pairs": len(positive),
            "best": best_threshold(positive, negative),
            "mean_positive": float(np.mean(positive)) if len(positive) else None,
            "mean_negative": float(np.mean(negative)) if len(negative) else None,
        }
    clip_array = np.stack([np.stack([unit_vector(clip.mean(axis=1)[i]) for i in range(clip.shape[0])])
                           for clip in clips])
    groups = defaultdict(list)
    for index, track in enumerate(kept):
        groups[track[3]].append(index)
    positive, negative = [], []
    rng = np.random.default_rng(0)
    for members in groups.values():
        for first in range(len(members)):
            for second in range(first + 1, len(members)):
                positive.append((members[first], members[second]))
    keys = [track[3] for track in kept]
    while len(negative) < min(20000, max(len(positive) * 4, 2000)):
        left, right = int(rng.integers(len(kept))), int(rng.integers(len(kept)))
        if left != right and keys[left] != keys[right]:
            negative.append((left, right))
    def clip_scores(pairs):
        if not pairs:
            return np.empty(0)
        return np.array([
            float(np.max(clip_array[left] @ clip_array[right].T)) for left, right in pairs
        ])
    positive_scores, negative_scores = clip_scores(positive), clip_scores(negative)
    report["clip_max"] = {
        "samples": len(kept),
        "best": best_threshold(positive_scores, negative_scores),
        "mean_positive": float(np.mean(positive_scores)) if len(positive_scores) else None,
        "mean_negative": float(np.mean(negative_scores)) if len(negative_scores) else None,
    }
    return report


def evaluate(database, samples, layer_probe=False, model=DEFAULT_MODEL, device=None,
             layer_limit=200, json_path=None):
    with open_catalog(database) as conn:
        stats = sample_embeddings(conn)
        tracks = load_tagged_tracks(conn, samples)
        thresholds = thresholds_from(stats)
        positive, negative = paired_scores(tracks)
        report = {
            "database": str(database),
            "tagged_samples": len(tracks),
            "calibration": None if stats is None else {
                "samples": stats.samples,
                "nn_distance_median": stats.nn_distance_median,
                "pair_distance_median": stats.pair_distance_median,
                "pair_distance_p05": stats.pair_distance_p05,
                "pair_distance_p95": stats.pair_distance_p95,
            },
            "thresholds": {
                "duplicate_score": thresholds.duplicate_score,
                "untagged_duplicate_score": thresholds.untagged_duplicate_score,
                "auto_comfort_distance": thresholds.auto_comfort_distance,
                "diversity_weight": thresholds.diversity_weight,
            },
            "duplicate_pairs": {
                "positive_pairs": len(positive),
                "negative_pairs": len(negative),
                "best_f1": best_threshold(positive, negative),
                "current": at_threshold(positive, negative, thresholds.duplicate_score),
                "default": at_threshold(positive, negative, DEFAULT_THRESHOLDS.duplicate_score),
            },
            "diversity": diversity_report(tracks) if len(tracks) >= 2 else {},
        }
    if layer_probe:
        report["layers"] = layer_report(tracks, model, device, layer_limit)
    text = json.dumps(report, indent=2, ensure_ascii=False)
    if json_path is not None:
        json_path.write_text(text + "\n", encoding="utf-8")
    print(text)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument("--samples", type=int, default=4000)
    parser.add_argument("--layer-probe", action="store_true")
    parser.add_argument("--layer-limit", type=int, default=200)
    parser.add_argument("--model", type=Path, default=DEFAULT_MODEL)
    parser.add_argument("--device", default=None)
    parser.add_argument("--json", type=Path, default=None)
    args = parser.parse_args()
    evaluate(args.database, args.samples, args.layer_probe, args.model, args.device,
             args.layer_limit, args.json)


if __name__ == "__main__":
    main()
