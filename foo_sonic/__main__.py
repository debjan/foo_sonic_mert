"""Command-line entry point."""

import argparse
from dataclasses import asdict
from itertools import islice
import json
from os.path import isfile
from pathlib import Path
import sqlite3
import sys

import numpy as np

from .audio import DEFAULT_MODEL, DEVICES, Embedder, TrackError, download_model, model_pipeline_id
from .catalog import (
    Track, backfill_boundaries, boundary_counts, catalogue_counts, index, load_similarity_paths, log,
    lookup, neighbors, open_catalog, path_key, ranked_neighbors, refresh_calibration,
    require_model_pipeline, write_playlist,
)
from .discovery import (
    MAX_TRACK_LIMIT, TRACK_LIMIT, catalog_mean, save_recordings, select_discovery, shortlist_depth,
    stratified_shortlist,
)
from .library import (
    DEFAULT_CLUSTERS, DEFAULT_STRANGE_NEIGHBORS, DEFAULT_STRANGE_REFERENCE, DEFAULT_STRANGE_TRACKS, group_discovery,
    one_per_cluster, plan_group_journey, strange_tracks,
)
from .ranking import DEFAULT_DIVERSITY_WEIGHT, RANKINGS, rank_multiseed


def parser() -> argparse.ArgumentParser:
    cli = argparse.ArgumentParser(prog="foo_sonic_mert", description="Local music similarity for foobar2000.")
    cli.add_argument("--db", type=Path, default=Path("data/sonic.sqlite3"))
    cli.add_argument("--model", type=Path, default=DEFAULT_MODEL)
    cli.add_argument("--device", choices=DEVICES, default=None,
                     help="analysis device: auto, cpu or cuda (default: auto)")
    commands = cli.add_subparsers(dest="command", required=True)
    commands.add_parser("model", help="download and verify the pinned MERT model")
    build = commands.add_parser("index", help="index audio files and folders incrementally")
    build.add_argument("roots", type=Path, nargs="+")
    build.add_argument("--workers", type=int, choices=range(1, 9), default=4)
    build.add_argument("--retry-errors", action="store_true")
    build.add_argument("--boundaries", action="store_true",
                       help="also compute start/end journey boundary vectors")
    backfill = commands.add_parser(
        "backfill-boundaries", help="compute missing journey boundary vectors for indexed tracks",
    )
    backfill.add_argument("--workers", type=int, choices=range(1, 9), default=4)
    commands.add_parser("status", help="count indexed tracks and cached errors")
    commands.add_parser("calibrate", help="refresh similarity thresholds from the indexed tracks")
    search = commands.add_parser("similar", help="find the closest indexed tracks")
    search.add_argument("source", type=Path, nargs="+",
                        help="one or more reference tracks whose combined sound is matched")
    search.add_argument("--dislike", type=Path, action="append", metavar="PATH",
                        help="track to avoid; repeat to steer the search away from several tracks")
    search.add_argument("--limit", type=int, choices=range(1, MAX_TRACK_LIMIT + 1), default=TRACK_LIMIT,
                        metavar="N", help=f"number of matches, 1-{MAX_TRACK_LIMIT} (default: {TRACK_LIMIT})")
    search.add_argument("--discover", action="store_true",
                         help="vary artists, albums and sound among similar tracks")
    search.add_argument("--ranking", choices=RANKINGS, default="rocchio",
                        help="seed ranking: balanced Rocchio blend (default) or per-seed matching")
    search.add_argument("--diversity", type=float,
                        help=f"MMR variety weight for --ranking multi-seed, 0-1 (default: {DEFAULT_DIVERSITY_WEIGHT})")
    search.add_argument("--veto-threshold", type=float,
                        help="dislike cosine veto threshold for --ranking multi-seed (default: calibrated)")
    search.add_argument("--json", action="store_true", help="emit JSON rather than text")
    search.add_argument("--m3u8", type=Path, help="create a playlist for foobar2000")
    clusters = commands.add_parser("clusters", help="pick one representative track from each sound cluster")
    clusters.add_argument("--count", type=int, choices=range(1, 201), default=DEFAULT_CLUSTERS,
                          metavar="N", help=f"number of sound clusters (default: {DEFAULT_CLUSTERS})")
    clusters.add_argument("--samples", type=int, default=20_000,
                          help="maximum tracks used to fit the clusters")
    clusters.add_argument("--json", action="store_true", help="emit JSON rather than text")
    clusters.add_argument("--m3u8", type=Path, help="create a playlist for foobar2000")
    strange = commands.add_parser("strange", help="rank the least typical tracks in the library")
    strange.add_argument("--limit", type=int, choices=range(1, MAX_TRACK_LIMIT + 1),
                         default=DEFAULT_STRANGE_TRACKS, metavar="N",
                         help=f"number of tracks to show (default: {DEFAULT_STRANGE_TRACKS})")
    strange.add_argument("--reference", type=int, default=DEFAULT_STRANGE_REFERENCE,
                         help="number of reference tracks used to measure typicality")
    strange.add_argument("--neighbors", type=int, default=DEFAULT_STRANGE_NEIGHBORS,
                         help="nearest neighbors averaged for each track")
    strange.add_argument("--json", action="store_true", help="emit JSON rather than text")
    strange.add_argument("--m3u8", type=Path, help="create a playlist for foobar2000")
    albums = commands.add_parser("albums", help="find albums or artists similar to a source track")
    albums.add_argument("source", type=Path)
    albums.add_argument("--group", choices=("album", "artist"), default="album",
                        help="rank albums (default) or artists")
    albums.add_argument("--limit", type=int, choices=range(1, MAX_TRACK_LIMIT + 1), default=TRACK_LIMIT,
                        metavar="N")
    albums.add_argument("--cached-tags-only", action="store_true",
                        help="do not probe missing tags with FFprobe")
    albums.add_argument("--json", action="store_true", help="emit JSON rather than text")
    albums.add_argument("--m3u8", type=Path, help="create a playlist for foobar2000")
    bridge = commands.add_parser("bridge", help="plan a bridge between two groups of tracks")
    bridge.add_argument("--from", dest="source", type=Path, nargs="+", required=True, metavar="TRACK")
    bridge.add_argument("--to", dest="destination", type=Path, nargs="+", required=True, metavar="TRACK")
    bridge.add_argument("--count", type=int, choices=range(0, 21), default=9, metavar="N",
                        help="number of intermediate bridge tracks (default: 9)")
    bridge.add_argument("--json", action="store_true", help="emit JSON rather than text")
    bridge.add_argument("--m3u8", type=Path, help="create a playlist for foobar2000")
    return cli


def seed_query(likes: list[np.ndarray], dislikes=()) -> np.ndarray:
    """Normalize a seed centroid, subtracting the centroid of disliked tracks if any."""
    if not likes:
        raise ValueError("Select at least one seed track.")
    if len(likes) == 1 and not dislikes:
        return np.asarray(likes[0], dtype="<f4")
    centroids = []
    for vectors in (likes, dislikes):
        if not vectors:
            continue
        mean = np.mean(np.asarray(vectors, dtype=np.float64), axis=0)
        norm = float(np.linalg.norm(mean))
        if not np.isfinite(norm) or norm <= 1e-12:
            raise ValueError("The seed tracks do not have a comparable sound.")
        centroids.append(mean / norm)
    query = centroids[0] if len(centroids) == 1 else centroids[0] - centroids[1]
    norm = float(np.linalg.norm(query))
    if not np.isfinite(norm) or norm <= 1e-12:
        raise ValueError("The liked and disliked tracks cancel each other out.")
    return (query / norm).astype("<f4", copy=False)


def find_similar(database, source, model, limit, *, discover=False, report=None, candidate_paths=None,
                 device=None, dislikes=(), ranking="rocchio", diversity=None, veto_threshold=None):
    if ranking not in RANKINGS:
        raise ValueError(f"Unknown ranking mode: {ranking}")
    if ranking == "multi-seed" and discover:
        raise ValueError("Multi-seed ranking cannot be combined with discovery.")
    sources = [source] if isinstance(source, (str, Path)) else list(source)
    if not sources:
        raise ValueError("Select at least one seed track.")
    likes = []
    for path in sources:
        absolute = Path(path).absolute()
        if not absolute.is_file():
            raise ValueError(f"Seed is not an accessible file: {absolute}")
        likes.append(absolute)
    disliked = []
    for path in dislikes:
        absolute = Path(path).absolute()
        if not absolute.is_file():
            raise ValueError(f"Disliked seed is not an accessible file: {absolute}")
        disliked.append(absolute)
    seed_tracks = [Track.read(path) for path in likes]
    dislike_tracks = [Track.read(path) for path in disliked]
    pending = {}
    with open_catalog(database) as conn:
        conn.execute("BEGIN")
        embedder = None

        def vector_for(track):
            nonlocal embedder
            cached = lookup(conn, track.key)
            if cached and cached[:2] == (track.mtime_ns, track.size) and cached[2] is not None:
                return np.frombuffer(cached[2], dtype="<f4")
            if report is not None:
                report("Analyzing the reference track." if len(seed_tracks) + len(dislike_tracks) == 1
                       else "Analyzing the selected tracks.")
            if embedder is None:
                embedder = Embedder(model, device=device)
                require_model_pipeline(conn, model)
            return embedder.embed(track.path)

        like_vectors = [np.asarray(vector_for(track), dtype=np.float32) for track in seed_tracks]
        dislike_vectors = [np.asarray(vector_for(track), dtype=np.float32) for track in dislike_tracks]
        omitted_keys = {track.key for track in (*seed_tracks, *dislike_tracks)}
        if ranking == "multi-seed":
            if candidate_paths is not None:
                load_similarity_paths(conn, candidate_paths)
            variety = DEFAULT_DIVERSITY_WEIGHT if diversity is None else diversity
            mean = catalog_mean(database) if variety > 0 else None
            return rank_multiseed(
                conn, like_vectors, dislike_vectors, omitted_keys, limit,
                diversity=variety, veto_threshold=veto_threshold,
                filtered=candidate_paths is not None, mean=mean, report=report,
            )
        query = seed_query(like_vectors, dislike_vectors)
        omit = next(iter(omitted_keys)) if len(omitted_keys) == 1 else omitted_keys
        discovery_seeds = None
        if len(seed_tracks) > 1 or dislike_tracks:
            discovery_seeds = list(zip(likes, like_vectors))
        if candidate_paths is not None:
            load_similarity_paths(conn, candidate_paths)
            ranked = ranked_neighbors(conn, query, omit, None, filtered=True, report=report)
            if not discover:
                accessible = (match for match in ranked if isfile(match.path))
                matches = list(islice(accessible, limit))
            else:
                if report is not None:
                    report("Applying variety filters to the ranked candidates.")
                shortlist = stratified_shortlist(ranked, limit)
                matches = select_discovery(likes[0], query, with_embeddings(conn, shortlist), limit=limit,
                                           fill=True, database=database, pending=pending,
                                           seed_vectors=discovery_seeds)
        else:
            if discover:
                ranked = neighbors(conn, query, omit, shortlist_depth(limit), report=report)
                candidates = list(with_embeddings(conn, stratified_shortlist(ranked, limit)))
                if report is not None:
                    report(f"Applying variety filters to a shortlist of {len(candidates)} candidates.")
                matches = select_discovery(likes[0], query, candidates, limit=limit,
                                           database=database, pending=pending,
                                           seed_vectors=discovery_seeds)
            else:
                matches = neighbors(conn, query, omit, limit, report=report)
    save_recordings(database, pending)
    return matches


def with_embeddings(conn, matches):
    for match in matches:
        yield match, np.frombuffer(lookup(conn, path_key(Path(match.path)))[2], dtype="<f4")


def search_catalog(args: argparse.Namespace) -> None:
    if args.ranking != "multi-seed" and (args.diversity is not None or args.veto_threshold is not None):
        raise ValueError("--diversity and --veto-threshold require --ranking multi-seed.")
    matches = find_similar(args.db, args.source, args.model, args.limit, discover=args.discover,
                           device=args.device, dislikes=args.dislike or (), ranking=args.ranking,
                           diversity=args.diversity, veto_threshold=args.veto_threshold)
    if args.m3u8:
        write_playlist(args.m3u8, (match.path for match in matches))
    if args.json:
        print(json.dumps([asdict(match) for match in matches], ensure_ascii=False))
    else:
        for rank, match in enumerate(matches, start=1):
            print(f"{rank:2d}. {match.score:.4f}  {match.path}")
        if not matches:
            log("No indexed neighbors found.")


def cluster_catalog(args: argparse.Namespace) -> None:
    picks = one_per_cluster(args.db, args.count, samples=args.samples)
    if args.m3u8:
        write_playlist(args.m3u8, (pick.path for pick in picks))
    if args.json:
        print(json.dumps([asdict(pick) for pick in picks], ensure_ascii=False))
    else:
        for rank, pick in enumerate(picks, start=1):
            print(f"{rank:2d}. {pick.similarity:.4f}  [{pick.size:5d} tracks]  {pick.path}")
        if not picks:
            log("No sound clusters found.")


def strange_catalog(args: argparse.Namespace) -> None:
    matches = strange_tracks(args.db, args.limit, reference=args.reference, neighbors=args.neighbors)
    if args.m3u8:
        write_playlist(args.m3u8, (match.path for match in matches))
    if args.json:
        print(json.dumps([asdict(match) for match in matches], ensure_ascii=False))
    else:
        for rank, match in enumerate(matches, start=1):
            print(f"{rank:2d}. {match.strangeness:.4f}  {match.path}")
        if not matches:
            log("No strange tracks found.")


def album_catalog(args: argparse.Namespace) -> None:
    source, matches = group_discovery(
        args.db, args.source, args.limit, group_by=args.group,
        probe_missing=not args.cached_tags_only,
    )
    if args.m3u8:
        write_playlist(args.m3u8, (match.path for match in matches))
    if args.json:
        print(json.dumps({"source": asdict(source), "matches": [asdict(match) for match in matches]},
                         ensure_ascii=False))
    else:
        noun = "Album" if args.group == "album" else "Artist"
        cohesion = "n/a" if source.cohesion is None else f"{source.cohesion:.4f}"
        print(f"Source {noun}: {source.artist} - {source.album} ({source.tracks} tracks, cohesion {cohesion})")
        for rank, match in enumerate(matches, start=1):
            cohesion = "n/a" if match.cohesion is None else f"{match.cohesion:.4f}"
            print(f"{rank:2d}. {match.score:.4f}  {match.artist} - {match.album} "
                  f"({match.tracks} tracks, cohesion {cohesion})  {match.path}")
        if not matches:
            log("No similar albums or artists found.")


def bridge_catalog(args: argparse.Namespace) -> None:
    tracks = plan_group_journey(args.db, args.source, args.destination, args.count)
    if args.m3u8:
        write_playlist(args.m3u8, map(str, tracks))
    if args.json:
        print(json.dumps([str(path) for path in tracks], ensure_ascii=False))
    else:
        for rank, path in enumerate(tracks, start=1):
            print(f"{rank:2d}. {path}")


def main() -> int:
    args = parser().parse_args()
    try:
        if args.command == "model":
            download_model(args.model)
            print(f"Verified model: {args.model}")
        elif args.command == "index":
            roots = [path.absolute() for path in args.roots]
            for root in roots:
                if not (root.is_dir() or root.is_file()):
                    raise ValueError(f"Source is not an accessible file or folder: {root}")
            embedder = Embedder(args.model, device=args.device)
            with open_catalog(args.db, write=True,
                              pipeline_id=model_pipeline_id(args.model)) as conn:
                results = index(conn, roots, embedder, args.workers, args.retry_errors,
                                boundaries=args.boundaries)
            print(json.dumps(results))
        elif args.command == "backfill-boundaries":
            if not args.db.is_file():
                raise ValueError(f"The existing catalogue could not be found: {args.db}")
            embedder = Embedder(args.model, device=args.device)
            with open_catalog(args.db, write=True, create=False) as conn:
                require_model_pipeline(conn, args.model)
                results = backfill_boundaries(conn, embedder, args.workers)
            print(json.dumps(results))
        elif args.command == "status":
            with open_catalog(args.db) as conn:
                indexed, failed, silent = catalogue_counts(conn)
                boundaries, boundaries_missing = boundary_counts(conn)
            print(json.dumps({"indexed": indexed, "failed": failed, "silent": silent,
                              "boundaries": boundaries, "boundaries_missing": boundaries_missing}))
        elif args.command == "calibrate":
            with open_catalog(args.db, write=True, create=False) as conn:
                stats = refresh_calibration(conn)
            if stats is None:
                log("The catalogue has no indexed tracks to calibrate.")
                return 1
            print(json.dumps(asdict(stats)))
        elif args.command == "similar":
            search_catalog(args)
        elif args.command == "clusters":
            cluster_catalog(args)
        elif args.command == "strange":
            strange_catalog(args)
        elif args.command == "albums":
            album_catalog(args)
        elif args.command == "bridge":
            bridge_catalog(args)
    except KeyboardInterrupt:
        log("Interrupted. Committed batches are available on the next run.")
        return 130
    except (TrackError, OSError, ValueError, sqlite3.Error, ImportError) as exc:
        log(f"foo_sonic_mert: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
