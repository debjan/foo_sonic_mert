"""Measure exact search on a synthetic catalogue without decoding audio."""

import argparse
from itertools import batched
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

import numpy as np

from foo_sonic_mert.audio import DIMENSIONS
from foo_sonic_mert.catalog import neighbors, open_catalog


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tracks", type=int, default=400_000)
    parser.add_argument("--directory", type=Path, default=Path("data"))
    args = parser.parse_args()
    if args.tracks < 21:
        parser.error("--tracks must be at least 21")
    args.directory.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(42)
    query = np.zeros(DIMENSIONS, dtype="<f4")
    query[0] = 1

    with TemporaryDirectory(prefix="benchmark-", dir=args.directory) as folder:
        database = Path(folder) / "synthetic.sqlite3"
        started = perf_counter()
        with open_catalog(database, write=True) as conn:
            for ids in batched(range(args.tracks), 4096):
                vectors = rng.standard_normal((len(ids), DIMENSIONS), dtype=np.float32)
                vectors /= np.linalg.norm(vectors, axis=1, keepdims=True)
                if ids[0] == 0:
                    vectors[:2] = query
                with conn:
                    conn.executemany("""
                        INSERT INTO tracks (path_key, path, mtime_ns, size, embedding)
                        VALUES (?, ?, 0, 0, ?)
                    """, [
                        (f"track-{number}", f"Music/Artist {number // 50}/Album/Track {number}.flac",
                         vector.astype("<f4", copy=False).tobytes())
                        for number, vector in zip(ids, vectors)
                    ])
        build_seconds = perf_counter() - started
        timings = []
        for _ in range(3):
            started = perf_counter()
            with open_catalog(database) as conn:
                conn.execute("BEGIN")
                results = neighbors(conn, query, "track-0", 20)
            timings.append(round(perf_counter() - started, 3))
            assert len(results) == 20 and results[0].path.endswith("/Track 1.flac")
        print(json.dumps({
            "tracks": args.tracks,
            "database_mib": round(database.stat().st_size / 1024**2, 1),
            "synthetic_build_seconds": round(build_seconds, 3),
            "query_seconds": timings,
        }))


if __name__ == "__main__":
    main()
