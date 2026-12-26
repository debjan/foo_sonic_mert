import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np

from foo_sonic.__main__ import find_similar
from foo_sonic.audio import DEFAULT_MODEL, DIMENSIONS
from foo_sonic.catalog import Calibration, Track, open_catalog, save_results
from foo_sonic.ranking import (
    DEFAULT_VETO_THRESHOLD, batch_scores, calibrated_veto_threshold, rank_multiseed, seed_matrix,
)


MODEL = DEFAULT_MODEL.absolute()


def unit_vector(*components):
    vector = np.zeros(DIMENSIONS, dtype="<f4")
    vector[:len(components)] = components
    vector /= np.linalg.norm(vector)
    return vector.astype("<f4")


class Sample:
    def __init__(self, track, vector):
        self.track = track
        self.vector = vector

    @property
    def path(self):
        return self.track.path

    def __iter__(self):
        return iter((self.track, self.vector))


class RankingTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.database = self.folder / "test.sqlite3"

    def track(self, name, vector):
        path = self.folder / name
        path.write_bytes(b"audio")
        return Sample(Track.read(path), vector)

    def save(self, entries):
        with open_catalog(self.database, write=True) as conn:
            saved, failed, deferred, silent = save_results(
                conn, [(track, vector.tobytes(), None) for track, vector in entries],
            )
        self.assertEqual((saved, failed, deferred, silent), (len(entries), 0, 0, 0))

    def test_calibrated_veto_threshold_tracks_catalog_spread(self):
        self.assertEqual(calibrated_veto_threshold(None), DEFAULT_VETO_THRESHOLD)
        self.assertAlmostEqual(calibrated_veto_threshold(Calibration(512, 0.05, 0.3, 0.05, 0.6)), 0.875)
        self.assertEqual(calibrated_veto_threshold(Calibration(512, 0.5, 0.3, 0.05, 0.6)), 0.5)
        self.assertAlmostEqual(calibrated_veto_threshold(Calibration(512, 0.001, 0.3, 0.05, 0.6)), 0.99)

    def test_batch_scores_pools_individual_likes_and_vetoes_dislikes(self):
        liked = seed_matrix([unit_vector(1, 0), unit_vector(0, 1)])
        disliked = seed_matrix([unit_vector(0, 0, 1)])
        candidates = seed_matrix([
            unit_vector(1, 0), unit_vector(1, 1), unit_vector(0, 1), unit_vector(0.2, 0, 0.98),
        ])
        scores = batch_scores(candidates, liked, disliked, temperature=0.05, dislike_weight=0.5,
                              veto_threshold=0.9)
        self.assertAlmostEqual(float(scores[0]), 1.0, places=5)
        self.assertAlmostEqual(float(scores[1]), 1 / np.sqrt(2) + 0.05 * np.log(2), places=5)
        self.assertAlmostEqual(float(scores[2]), 1.0, places=5)
        self.assertLess(scores[1], scores[0])
        self.assertTrue(np.isneginf(scores[3]))
        unvetoed = batch_scores(candidates, liked, disliked, temperature=0.05, dislike_weight=0.5,
                                veto_threshold=0.99)
        self.assertLess(float(unvetoed[3]), 0.2 - 0.49 + 0.001)

    def test_multiseed_scores_individual_seeds_unlike_centroid(self):
        first_seed, second_seed, pure, bridge = [
            self.track("first seed.wav", unit_vector(1, 0)),
            self.track("second seed.wav", unit_vector(0, 1)),
            self.track("pure.wav", unit_vector(1, 0)),
            self.track("bridge.wav", unit_vector(1, 1)),
        ]
        self.save([first_seed, second_seed, pure, bridge])
        centroid = find_similar(self.database, [first_seed.path, second_seed.path], MODEL, 2)
        individual = find_similar(self.database, [first_seed.path, second_seed.path], MODEL, 2,
                                  ranking="multi-seed", diversity=0)
        self.assertEqual([Path(match.path) for match in centroid], [bridge.path, pure.path])
        self.assertEqual([Path(match.path) for match in individual], [pure.path, bridge.path])
        self.assertGreater(individual[0].score, 0.999)
        self.assertAlmostEqual(individual[1].score, 1 / np.sqrt(2) + 0.05 * np.log(2), places=5)

    def test_multiseed_mmr_spreads_across_liked_seeds(self):
        first_seed, second_seed = [
            self.track("first seed.wav", unit_vector(1, 0)),
            self.track("second seed.wav", unit_vector(0, 1)),
        ]
        near_first = [self.track(f"first {index}.wav", unit_vector(0.99, 0, 0.14))
                      for index in range(4)]
        near_second = [self.track(f"second {index}.wav", unit_vector(0, 0.98, 0, 0.199))
                       for index in range(2)]
        self.save([first_seed, second_seed, *near_first, *near_second])
        ranked = find_similar(self.database, [first_seed.path, second_seed.path], MODEL, 2,
                              ranking="multi-seed", diversity=0)
        varied = find_similar(self.database, [first_seed.path, second_seed.path], MODEL, 2,
                              ranking="multi-seed", diversity=0.25)
        self.assertEqual([Path(match.path) for match in ranked],
                         [near_first[0].path, near_first[1].path])
        self.assertEqual([Path(match.path) for match in varied],
                         [near_first[0].path, near_second[0].path])
        self.assertAlmostEqual(varied[0].score, 0.99, places=3)
        self.assertAlmostEqual(varied[1].score, 0.98, places=3)

    def test_multiseed_excludes_seeds_disliked_and_vetoes_close_tracks(self):
        liked, disliked = [
            self.track("liked.wav", unit_vector(1, 0)),
            self.track("disliked.wav", unit_vector(0, 1)),
        ]
        good = self.track("good.wav", unit_vector(1, 0.05, 0))
        middle = self.track("middle.wav", unit_vector(0.8, 0.6))
        close = self.track("close.wav", unit_vector(0.2, 0.98))
        self.save([liked, disliked, good, middle, close])
        vetoed = find_similar(self.database, liked.path, MODEL, 3, dislikes=[disliked.path],
                              ranking="multi-seed", diversity=0, veto_threshold=0.9)
        allowed = find_similar(self.database, liked.path, MODEL, 3, dislikes=[disliked.path],
                               ranking="multi-seed", diversity=0, veto_threshold=0.99)
        self.assertEqual([Path(match.path) for match in vetoed], [good.path, middle.path])
        self.assertEqual([Path(match.path) for match in allowed],
                         [good.path, middle.path, close.path])
        self.assertAlmostEqual(vetoed[1].score, 0.8 - 0.5 * 0.6, places=5)
        self.assertNotIn(liked.path, [Path(match.path) for match in allowed])
        self.assertNotIn(disliked.path, [Path(match.path) for match in allowed])

    def test_multiseed_reads_calibrated_veto_and_accepts_an_override(self):
        liked, disliked = [
            self.track("liked.wav", unit_vector(1, 0)),
            self.track("disliked.wav", unit_vector(0, 1)),
        ]
        target = self.track("target.wav", unit_vector(0.99, 0.141))
        close = self.track("close.wav", unit_vector(0.4, 0.9165))
        self.save([liked, disliked, target, close])
        with open_catalog(self.database, write=True) as conn:
            pipeline_id, = conn.execute("SELECT id FROM pipeline").fetchone()
            conn.execute("INSERT OR REPLACE INTO catalog_stats VALUES (?, ?, ?, ?, ?, ?)",
                         (pipeline_id, 4, 0.02, 0.3, 0.05, 0.6))
            conn.commit()
        calibrated = find_similar(self.database, liked.path, MODEL, 2, dislikes=[disliked.path],
                                  ranking="multi-seed", diversity=0)
        overridden = find_similar(self.database, liked.path, MODEL, 2, dislikes=[disliked.path],
                                  ranking="multi-seed", diversity=0, veto_threshold=0.85)
        self.assertEqual([Path(match.path) for match in calibrated], [target.path, close.path])
        self.assertEqual([Path(match.path) for match in overridden], [target.path])

    def test_multiseed_respects_candidate_paths(self):
        seed, first, second = [
            self.track("seed.wav", unit_vector(1, 0)),
            self.track("first.wav", unit_vector(1, 0.02, 0)),
            self.track("second.wav", unit_vector(0.8, 0.6)),
        ]
        self.save([seed, first, second])
        manifest = self.folder / "allowed.txt"
        manifest.write_text(str(second.path), encoding="utf-8")
        matches = find_similar(self.database, seed.path, MODEL, 2, ranking="multi-seed", diversity=0,
                               candidate_paths=manifest)
        self.assertEqual([Path(match.path) for match in matches], [second.path])

    def test_multiseed_validation_and_discovery_conflict(self):
        with self.assertRaisesRegex(ValueError, "cannot be combined with discovery"):
            find_similar(self.database, "seed.wav", MODEL, 2, discover=True, ranking="multi-seed")
        with self.assertRaisesRegex(ValueError, "comparable sound"):
            seed_matrix([np.zeros(DIMENSIONS, dtype=np.float32)])
        with self.assertRaisesRegex(ValueError, "temperature"):
            with open_catalog(self.database, write=True) as conn:
                rank_multiseed(conn, [unit_vector(1)], temperature=0)

    def test_bridge_passes_the_multiseed_ranking(self):
        first_seed, second_seed, pure, bridge = [
            self.track("first seed.wav", unit_vector(1, 0)),
            self.track("second seed.wav", unit_vector(0, 1)),
            self.track("pure.wav", unit_vector(1, 0)),
            self.track("bridge.wav", unit_vector(1, 1)),
        ]
        self.save([first_seed, second_seed, pure, bridge])
        manifest = self.folder / "seeds.txt"
        manifest.write_text(f"+\t{first_seed.path}\n+\t{second_seed.path}\n", encoding="utf-8")
        output, log = self.folder / "result.m3u8", self.folder / "bridge.log"
        result = subprocess.run(
            [sys.executable, "-X", "utf8", "-m", "foo_sonic.foobar_bridge", "--seeds",
             "--ranking", "multi-seed", "--limit", "2", *map(str, (self.database, manifest, output, log))],
            capture_output=True, timeout=60,
        )
        self.assertEqual(result.returncode, 0,
                         log.read_text(encoding="utf-8") if log.exists() else result.stderr)
        self.assertEqual(output.read_text(encoding="utf-8-sig").splitlines(),
                         ["#EXTM3U", str(pure.path), str(bridge.path)])


if __name__ == "__main__":
    unittest.main()
