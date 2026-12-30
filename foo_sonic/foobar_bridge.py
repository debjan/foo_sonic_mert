"""Run a search or update for the windowless foobar2000 component."""

import argparse
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
import sqlite3
import sys
import traceback


DEFAULT_INDEX_WORKERS = 4
PROVIDER_LABELS = {
    "CUDAExecutionProvider": "CUDA",
    "CPUExecutionProvider": "CPU",
}


def report_analysis_device(embedder) -> None:
    provider = getattr(embedder, "provider", "CPUExecutionProvider")
    print("Analysis device", PROVIDER_LABELS.get(provider, "CPU"), flush=True)


def index_library(database: Path, manifest: Path, output: Path, *,
                  create=False, fallback=None, workers=DEFAULT_INDEX_WORKERS, device=None,
                  boundaries=False) -> None:
    from .audio import DEFAULT_MODEL, Embedder, model_pipeline_id
    from .catalog import AUDIO_EXTENSIONS, index_paths, open_catalog

    if not create and not database.is_file():
        raise ValueError(f"The existing SQLite index could not be found: {database}")
    skipped = 0

    def audio_paths(stream):
        nonlocal skipped
        for line in stream:
            path = Path(line.rstrip("\n"))
            if path.is_absolute() and path.suffix.lower() in AUDIO_EXTENSIONS:
                yield path
            else:
                skipped += 1

    embedder = Embedder(DEFAULT_MODEL, fallback=fallback, device=device)
    report_analysis_device(embedder)
    with manifest.open(encoding="utf-8-sig") as stream, open_catalog(
        database, write=True, create=create, pipeline_id=model_pipeline_id(DEFAULT_MODEL),
    ) as connection:
        totals = index_paths(connection, audio_paths(stream), embedder, workers=workers, retry_errors=False,
                             boundaries=boundaries)
    fields = ("examined", "indexed", "unchanged", "failed", "known_errors", "deferred")
    with output.open("x", encoding="ascii") as summary:
        print(*(totals[field] for field in fields), skipped, totals["silent"], file=summary)


def index_status(database: Path, manifest: Path, output: Path, *, include_unindexed=False) -> None:
    from contextlib import closing
    from itertools import batched
    from .catalog import (
        AUDIO_EXTENSIONS, boundary_counts, catalogue_counts, has_silence_table, open_catalog, path_key,
    )

    skipped = 0

    def library_keys(stream):
        nonlocal skipped
        for line in stream:
            path = Path(line.rstrip("\n"))
            if not path.is_absolute() or path.suffix.lower() not in AUDIO_EXTENSIONS:
                skipped += 1
                continue
            yield path_key(path), str(path) if include_unindexed else None

    exists = database.is_file()
    connection = open_catalog(database) if exists else closing(sqlite3.connect(":memory:"))
    with connection as conn, manifest.open(encoding="utf-8-sig") as stream:
        conn.execute("BEGIN")
        conn.execute("CREATE TEMP TABLE library_paths (key TEXT PRIMARY KEY, path TEXT) WITHOUT ROWID")
        for batch in batched(library_keys(stream), 4096):
            conn.executemany("INSERT OR IGNORE INTO library_paths VALUES (?, ?)", batch)
        silent = library_silent = boundaries = boundaries_missing = 0
        has_silence = exists and has_silence_table(conn)
        if exists:
            # Count and list within the same snapshot while other batches may be committed.
            indexed, failed, silent = catalogue_counts(conn)
            boundaries, boundaries_missing = boundary_counts(conn)
            library_indexed, library_failed, pending = conn.execute("""
                SELECT count(t.id) - count(t.error), count(t.error), count(*) - count(t.id)
                FROM library_paths l LEFT JOIN tracks t ON t.path_key = l.key
            """).fetchone()
            if has_silence:
                library_silent, = conn.execute("""
                    SELECT count(*) FROM library_paths l JOIN silent_tracks s ON s.path_key = l.key
                    WHERE NOT EXISTS (SELECT 1 FROM tracks t WHERE t.path_key = l.key)
                """).fetchone()
                pending -= library_silent
            errors = conn.execute(
                "SELECT path, error FROM tracks WHERE error IS NOT NULL ORDER BY id LIMIT 500"
            ).fetchall()
        else:
            indexed = failed = library_indexed = library_failed = 0
            pending, = conn.execute("SELECT count(*) FROM library_paths").fetchone()
            errors = []

        with output.open("x", encoding="utf-8", newline="\n") as summary:
            print(int(exists), indexed, failed, library_indexed, library_failed, pending, skipped, len(errors),
                  silent, library_silent, boundaries, boundaries_missing, file=summary)
            for filename, reason in errors:
                path = Path(filename)
                try:
                    available = path.is_file()
                except OSError:
                    available = False
                # A single line per error keeps this protocol independent of the original decoder log format.
                safe_path = filename.replace("\t", " ").replace("\n", " ").replace("\r", " ")
                safe_reason = " ".join(reason.split())
                print(int(available), safe_path, safe_reason, sep="\t", file=summary)
            if include_unindexed:
                query = "SELECT l.path FROM library_paths l"
                if exists:
                    query += " WHERE NOT EXISTS (SELECT 1 FROM tracks t WHERE t.path_key = l.key)"
                    if has_silence:
                        query += " AND NOT EXISTS (SELECT 1 FROM silent_tracks s WHERE s.path_key = l.key)"
                summary.writelines(path + "\n" for path, in conn.execute(query + " ORDER BY l.key"))


def retry_failed(database: Path, output: Path, *, fallback=None, workers=DEFAULT_INDEX_WORKERS,
                 device=None) -> None:
    from .audio import DEFAULT_MODEL, Embedder
    from .catalog import index_paths, open_catalog, require_model_pipeline

    with open_catalog(database, write=True, create=False) as conn:
        conn.execute("CREATE TEMP TABLE retry_queue AS SELECT path FROM tracks WHERE error IS NOT NULL")
        total, = conn.execute("SELECT count(*) FROM retry_queue").fetchone()
        print("Retry progress", total, 0, 0, flush=True)
        indexed = failed = deferred = unchanged = silent = 0
        if total:
            embedder = Embedder(DEFAULT_MODEL, fallback=fallback, device=device)
            require_model_pipeline(conn, DEFAULT_MODEL)
            report_analysis_device(embedder)
            paths = (Path(path) for path, in conn.execute("SELECT path FROM retry_queue"))
            stats = index_paths(
                conn, paths, embedder,
                workers=workers, retry_errors=True,
                only_errors=True, on_progress=lambda examined, indexed: print(
                    "Retry progress", total, examined, indexed, flush=True
                ),
            )
            indexed, failed, deferred, unchanged, silent = (
                stats[key] for key in ("indexed", "failed", "deferred", "unchanged", "silent")
            )
    with output.open("x", encoding="ascii") as summary:
        print(total, indexed, failed, deferred, unchanged, silent, file=summary)


def backfill_boundaries(database: Path, output: Path, *, fallback=None, workers=DEFAULT_INDEX_WORKERS,
                        device=None) -> None:
    from .audio import DEFAULT_MODEL, Embedder
    from .catalog import backfill_boundaries, boundary_counts, open_catalog, require_model_pipeline

    if not database.is_file():
        raise ValueError(f"The existing SQLite index could not be found: {database}")
    with open_catalog(database, write=True, create=False) as conn:
        require_model_pipeline(conn, DEFAULT_MODEL)
        _, missing = boundary_counts(conn)
        print("Backfill progress", 0, missing, 0, flush=True)
        if missing:
            embedder = Embedder(DEFAULT_MODEL, fallback=fallback, device=device)
            report_analysis_device(embedder)
            stats = backfill_boundaries(
                conn, embedder, workers,
                on_progress=lambda examined, total, saved: print(
                    "Backfill progress", examined, total, saved, flush=True
                ),
            )
        else:
            stats = {"candidates": 0, "backfilled": 0, "failed": 0}
    with output.open("x", encoding="ascii") as summary:
        print(stats["candidates"], stats["backfilled"], stats["failed"], file=summary)


def report_search_progress(message):
    print("Search progress", message, flush=True)


def read_seed_manifest(manifest: Path) -> tuple[list[Path], list[Path]]:
    """Read '+' liked and '-' disliked absolute seed paths from the component manifest."""
    likes, dislikes = [], []
    with manifest.open(encoding="utf-8-sig") as stream:
        for row in stream:
            line = row.rstrip("\r\n")
            marker, separator, filename = line.partition("\t")
            path = Path(filename)
            if (not separator or marker not in {"+", "-"} or not filename or "\t" in filename
                    or not path.is_absolute()):
                raise ValueError("Foo Sonic MERT received an invalid seed list.")
            (likes if marker == "+" else dislikes).append(path)
    if not likes:
        raise ValueError("Foo Sonic MERT received no tracks to find similarity for.")
    return likes, dislikes


def read_played_track(fields: str) -> tuple[Path, str, str]:
    parts = fields.split("\t")
    if len(parts) != 3 or not Path(parts[0]).is_absolute():
        raise ValueError("Foo Sonic MERT received an invalid previously played track.")
    return Path(parts[0]), parts[1], parts[2]


def journey_plan(database: Path, manifest: Path, model: Path, *,
                 minimum=None, maximum=None, duration_file=None, auto_max=None, report=None,
                 allow_repeated_stops=False, device=None, no_boundaries=False,
                 boundary_weight=None) -> list[Path]:
    from .journey import BOUNDARY_WEIGHT, plan_journey

    tracks, counts, played = [], [], []
    with manifest.open(encoding="utf-8-sig") as stream:
        for row in stream:
            count, _, path = row.rstrip("\n").partition("\t")
            if count == "played":
                played.append(read_played_track(path))
                continue
            if not count.isascii() or not count.isdecimal() or not Path(path).is_absolute():
                raise ValueError("Foo Sonic MERT received an invalid journey plan.")
            tracks.append(Path(path))
            counts.append(int(count))
    if len(tracks) < 2 or counts[-1] != 0:
        raise ValueError("Foo Sonic MERT received an invalid journey plan.")
    return plan_journey(
        database, tracks, counts[:-1], model,
        on_segment=lambda done: print("Journey segment", done, flush=True),
        bounds=(minimum, maximum), duration_file=duration_file, auto_max=auto_max, played=played,
        report=report, allow_repeated_stops=allow_repeated_stops, device=device,
        use_boundaries=not no_boundaries,
        boundary_weight=BOUNDARY_WEIGHT if boundary_weight is None else boundary_weight,
    )


def radio_next(database: Path, manifest: Path, model: Path, *,
               minimum=None, maximum=None, duration_file=None, report=None,
               device=None, no_boundaries=False, boundary_weight=None) -> Path | None:
    from .journey import BOUNDARY_WEIGHT, next_radio_track

    tracks, played = [], []
    with manifest.open(encoding="utf-8-sig") as stream:
        for row in stream:
            count, _, path = row.rstrip("\n").partition("\t")
            if count == "played":
                played.append(read_played_track(path))
                continue
            if count != "0" or not Path(path).is_absolute():
                raise ValueError("Foo Sonic MERT received an invalid radio plan.")
            tracks.append(Path(path))
    if len(tracks) != 1:
        raise ValueError("Foo Sonic MERT received an invalid radio plan.")
    return next_radio_track(
        database, tracks[0], model, played=played,
        bounds=(minimum, maximum), duration_file=duration_file, report=report,
        device=device, use_boundaries=not no_boundaries,
        boundary_weight=BOUNDARY_WEIGHT if boundary_weight is None else boundary_weight,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--index", action="store_true")
    action.add_argument("--index-status", action="store_true")
    action.add_argument("--backfill-boundaries", action="store_true")
    action.add_argument("--retry-failed", action="store_true")
    action.add_argument("--preview-cleanup", action="store_true")
    action.add_argument("--apply-cleanup", action="store_true")
    action.add_argument("--journey", type=Path, metavar="DESTINATION")
    action.add_argument("--journey-plan", action="store_true")
    action.add_argument("--radio-next", action="store_true")
    action.add_argument("--library-clusters", action="store_true")
    action.add_argument("--library-strange", action="store_true")
    action.add_argument("--library-albums", action="store_true")
    action.add_argument("--discover", action="store_true")
    parser.add_argument("--seeds", action="store_true",
                        help="read a '+'/'-' seed manifest instead of a single seed audio file")
    parser.add_argument("--ranking", choices=("rocchio", "multi-seed"),
                        help="seed ranking: balanced Rocchio blend (default) or per-seed matching")
    parser.add_argument("--create-index", action="store_true")
    parser.add_argument("--boundaries", action="store_true")
    parser.add_argument("--include-unindexed", action="store_true")
    parser.add_argument("--native-decoder", type=Path)
    parser.add_argument("--workers", type=int, choices=(1, 2, DEFAULT_INDEX_WORKERS))
    parser.add_argument("--device", choices=("auto", "cpu", "cuda"))
    parser.add_argument("--limit", type=int)
    parser.add_argument("--report-search", action="store_true")
    parser.add_argument("--candidate-paths", type=Path)
    parser.add_argument("--tags-manifest", type=Path)
    parser.add_argument("--min-duration", type=int)
    parser.add_argument("--max-duration", type=int)
    parser.add_argument("--duration-metadata", type=Path)
    parser.add_argument("--auto-max", type=int)
    parser.add_argument("--allow-repeated-stops", action="store_true")
    parser.add_argument("--no-boundaries", action="store_true")
    parser.add_argument("--boundary-weight", type=float)
    parser.add_argument("database", type=Path)
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("log", type=Path)
    args = parser.parse_args()
    if args.auto_max is not None and not args.journey_plan:
        parser.error("--auto-max requires --journey-plan")
    if args.allow_repeated_stops and not args.journey_plan:
        parser.error("--allow-repeated-stops requires --journey-plan")
    if args.no_boundaries and not (args.journey_plan or args.radio_next):
        parser.error("--no-boundaries requires --journey-plan or --radio-next")
    if args.boundary_weight is not None and not (args.journey_plan or args.radio_next):
        parser.error("--boundary-weight requires --journey-plan or --radio-next")
    if args.workers is not None and not (args.index or args.retry_failed or args.backfill_boundaries):
        parser.error("--workers requires --index, --retry-failed or --backfill-boundaries")
    if args.include_unindexed and not args.index_status:
        parser.error("--include-unindexed requires --index-status")
    if args.boundaries and not args.index:
        parser.error("--boundaries requires --index")
    library_modes = args.library_clusters or args.library_strange or args.library_albums
    if args.seeds and not (args.journey is None and not args.journey_plan and not args.radio_next
                           and not library_modes
                           and not args.index and not args.index_status and not args.backfill_boundaries
                           and not args.retry_failed and not args.preview_cleanup
                           and not args.apply_cleanup):
        parser.error("--seeds requires a similarity or discovery search")
    if args.ranking is not None and not (args.journey is None and not args.journey_plan and not args.radio_next
                                         and not library_modes
                                         and not args.index and not args.index_status
                                         and not args.backfill_boundaries and not args.retry_failed
                                         and not args.preview_cleanup and not args.apply_cleanup):
        parser.error("--ranking requires a similarity or discovery search")
    workers = args.workers if args.workers is not None else DEFAULT_INDEX_WORKERS
    report = report_search_progress if args.report_search else None
    with args.log.open("w", encoding="utf-8", newline="\n") as log, redirect_stdout(log), redirect_stderr(log):
        try:
            if args.tags_manifest is not None and (
                    args.journey is not None or args.journey_plan or args.library_albums or args.discover):
                from .discovery import seed_tag_manifest

                seed_tag_manifest(args.database, args.tags_manifest)
            fallback = None
            if args.native_decoder is not None:
                from .native_audio import NativeDecoder

                fallback = NativeDecoder(args.native_decoder)
            if args.index:
                index_library(args.database, args.input, args.output, create=args.create_index,
                              fallback=fallback, workers=workers, device=args.device,
                              boundaries=args.boundaries)
            elif args.index_status:
                index_status(args.database, args.input, args.output, include_unindexed=args.include_unindexed)
            elif args.backfill_boundaries:
                backfill_boundaries(args.database, args.output, fallback=fallback, workers=workers,
                                    device=args.device)
            elif args.retry_failed:
                retry_failed(args.database, args.output, fallback=fallback, workers=workers,
                             device=args.device)
            elif args.preview_cleanup or args.apply_cleanup:
                from .cleanup import apply_cleanup, preview_cleanup

                cleanup = preview_cleanup if args.preview_cleanup else apply_cleanup
                cleanup(args.database, args.output, args.input)
            else:
                from .audio import DEFAULT_MODEL, TrackError
                from .catalog import write_playlist

                try:
                    model = DEFAULT_MODEL
                    if args.journey_plan:
                        tracks = journey_plan(args.database, args.input, model, minimum=args.min_duration,
                                              maximum=args.max_duration, duration_file=args.duration_metadata,
                                              auto_max=args.auto_max, report=report,
                                              allow_repeated_stops=args.allow_repeated_stops,
                                              no_boundaries=args.no_boundaries,
                                              boundary_weight=args.boundary_weight,
                                              device=args.device)
                    elif args.radio_next:
                        track = radio_next(args.database, args.input, model, minimum=args.min_duration,
                                           maximum=args.max_duration, duration_file=args.duration_metadata,
                                           report=report, no_boundaries=args.no_boundaries,
                                           boundary_weight=args.boundary_weight, device=args.device)
                        tracks = [] if track is None else [track]
                    elif args.library_clusters or args.library_strange or args.library_albums:
                        from .discovery import MAX_TRACK_LIMIT, TRACK_LIMIT
                        from .library import group_discovery, one_per_cluster, strange_tracks

                        limit = TRACK_LIMIT if args.limit is None else args.limit
                        if not 1 <= limit <= MAX_TRACK_LIMIT:
                            raise ValueError(f"The number of results must be between 1 and {MAX_TRACK_LIMIT}.")
                        if args.library_clusters:
                            tracks = [pick.path for pick in one_per_cluster(
                                args.database, limit, report=report)]
                        elif args.library_strange:
                            tracks = [match.path for match in strange_tracks(
                                args.database, limit, report=report)]
                        else:
                            _, matches = group_discovery(
                                args.database, args.input, limit, group_by="album", report=report)
                            tracks = [match.path for match in matches]
                    elif args.journey:
                        from .journey import find_journey

                        tracks = find_journey(args.database, args.input, args.journey, model,
                                              device=args.device)
                    else:
                        from .__main__ import find_similar
                        from .discovery import MAX_TRACK_LIMIT, TRACK_LIMIT

                        limit = TRACK_LIMIT if args.limit is None else args.limit
                        if not 1 <= limit <= MAX_TRACK_LIMIT:
                            raise ValueError(f"The number of similar tracks must be between 1 and {MAX_TRACK_LIMIT}.")
                        dislikes = ()
                        source = args.input
                        if args.seeds:
                            source, dislikes = read_seed_manifest(args.input)
                        matches = find_similar(args.database, source, model, limit,
                                               discover=args.discover, report=report,
                                               candidate_paths=args.candidate_paths, device=args.device,
                                               dislikes=dislikes, ranking=args.ranking or "rocchio")
                        tracks = (match.path for match in matches)
                    write_playlist(args.output, map(str, tracks))
                except (TrackError, OSError, ValueError, sqlite3.Error) as exc:
                    print(exc, file=sys.stderr)
                    raise SystemExit(1) from None
        except Exception:
            traceback.print_exc()
            raise SystemExit(1) from None


if __name__ == "__main__":
    main()
