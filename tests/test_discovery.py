from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, patch

import numpy as np

from foo_sonic.__main__ import find_similar
from foo_sonic.audio import DIMENSIONS
from foo_sonic.catalog import (
    Neighbor, Track, lookup_calibration, open_catalog, refresh_calibration, save_results,
)
from foo_sonic.discovery import (
    DEFAULT_THRESHOLDS, Recording, RecordingReader, Thresholds, canonical_title, catalog_mean, load_thresholds,
    recording_from_probe, same_recording, save_recordings, select_discovery, shortlist_depth, song_key,
    stratified_shortlist, thresholds_from, varied_order,
)


class DiscoveryTests(unittest.TestCase):
    def test_deduplication_and_caps_keep_distinct_versions_eligible(self):
        seed = Recording("alpha", "song", "debut", duration=180)
        files = {
            "seed": seed,
            "copy": Recording("alpha", "song", "compilation", duration=181),
            "live": Recording("alpha", "song (live)", "live", duration=181),
            "remix": Recording("alpha", "song (remix)", "remixes", duration=181),
            "third_alpha": Recording("alpha", "other", "later", duration=220),
            "beta": Recording("beta", "one", "anthology", "various artists"),
            "gamma": Recording("gamma", "two", "anthology", "various artists"),
            "different_album": Recording("gamma", "three", "anthology"),
            "missing": None,
            "unlabelled_one": Recording(),
            "unlabelled_two": Recording(),
        }
        vector = np.array([1.0, 0.0])
        candidates = [(Neighbor(name, 1.0), vector) for name in files if name != "seed"]
        with (patch("foo_sonic.discovery.decoder_binary", return_value="ffprobe"),
              patch("foo_sonic.discovery.read_recording", side_effect=lambda path, _: files[path.name])):
            actual = select_discovery(Path("seed"), vector, candidates)
        self.assertEqual([match.path for match in actual],
                         ["live", "remix", "beta", "different_album", "unlabelled_one", "unlabelled_two"])

    def test_probe_reads_common_tag_spellings_and_preserves_version_titles(self):
        recording = recording_from_probe({
            "format": {"duration": "180.4", "tags": {"ARTIST": "  Écho ", "ALBUM": "Disque"}},
            "streams": [{"tags": {"title": "Morceau (Live)", "ALBUM ARTIST": "Écho",
                                  "MusicBrainz Track Id": "45ae7584-793d-4636-8a0b-3d66f095927d"}}],
        })
        self.assertEqual(recording.artist, "écho")
        self.assertEqual(recording.title, "morceau (live)")
        self.assertEqual(recording.album_key, ("écho", "disque"))
        self.assertEqual(recording.duration, 180.4)
        self.assertEqual(str(recording.musicbrainz_id), "45ae7584-793d-4636-8a0b-3d66f095927d")

    def test_stratified_shortlist_spans_rank_bands_within_the_pool_budget(self):
        ranked = [Neighbor(f"rank {rank}", 1 - rank / 10000) for rank in range(2500)]
        shortlist = stratified_shortlist(iter(ranked))
        self.assertEqual(shortlist, stratified_shortlist(ranked))
        ranks = [int(match.path.split()[1]) for match in shortlist]
        self.assertEqual(len(ranks), 200)
        self.assertEqual(len(set(ranks)), 200)
        self.assertEqual((sum(rank < 40 for rank in ranks),
                          sum(40 <= rank < 400 for rank in ranks),
                          sum(400 <= rank < 2000 for rank in ranks)), (40, 60, 100))
        self.assertEqual(sorted(rank for rank in ranks if rank < 40), list(range(40)))
        first_pool = ranks[:32]
        self.assertEqual((sum(rank < 40 for rank in first_pool),
                          sum(40 <= rank < 400 for rank in first_pool),
                          sum(400 <= rank < 2000 for rank in first_pool)), (8, 9, 15))
        self.assertLess(min(rank for rank in first_pool if rank >= 400), 450)
        self.assertGreater(max(first_pool), 1800)
        self.assertEqual(shortlist_depth(), 2000)

    def test_stratified_shortlist_scales_with_limit_and_tolerates_short_rankings(self):
        ranked = [Neighbor(f"rank {rank}", 1 - rank / 20000) for rank in range(11000)]
        ranks = [int(match.path.split()[1]) for match in stratified_shortlist(ranked, limit=100)]
        self.assertEqual(len(ranks), 1000)
        self.assertEqual((sum(rank < 200 for rank in ranks),
                          sum(200 <= rank < 2000 for rank in ranks),
                          sum(2000 <= rank < 10000 for rank in ranks)), (200, 300, 500))
        self.assertEqual(sorted(rank for rank in ranks if rank < 200), list(range(200)))
        self.assertEqual(shortlist_depth(100), 10000)
        available = [Neighbor(f"only {rank}", 1.0) for rank in range(25)]
        self.assertEqual(stratified_shortlist(available), available)
        self.assertEqual(stratified_shortlist([]), [])

    def test_discover_search_wires_stratified_shortlist_in_both_branches(self):
        ranked = [Neighbor(f"rank {rank}", 1 - rank / 3000) for rank in range(2500)]
        vector = np.array([1.0, 0.0])
        with TemporaryDirectory() as folder:
            source = Path(folder) / "seed.wav"
            source.write_bytes(b"seed")
            seed = Track.read(source.absolute())
            cached = (seed.mtime_ns, seed.size, vector.tobytes(), None)
            connection = MagicMock()
            for branch in ("ranked", "filtered"):
                captured = []
                with (
                    patch("foo_sonic.__main__.open_catalog", return_value=nullcontext(connection)),
                    patch("foo_sonic.__main__.lookup", return_value=cached),
                    patch("foo_sonic.__main__.neighbors", return_value=ranked) as near,
                    patch("foo_sonic.__main__.load_similarity_paths"),
                    patch("foo_sonic.__main__.ranked_neighbors", return_value=iter(ranked)),
                    patch("foo_sonic.__main__.with_embeddings",
                          side_effect=lambda conn, matches: ((match, vector) for match in matches)),
                    patch("foo_sonic.__main__.select_discovery",
                          side_effect=lambda _source, _query, candidates, **kwargs: [
                              captured.append(match) or match for match, _ in candidates
                          ]),
                ):
                    matches = find_similar(
                        Path("unused.sqlite3"), source, Path("unused.onnx"), 20, discover=True,
                        candidate_paths=Path("manifest.txt") if branch == "filtered" else None,
                    )
                shortlist = [int(match.path.split()[1]) for match in captured]
                self.assertEqual(len(shortlist), 200)
                self.assertEqual(shortlist[:32], [
                    int(match.path.split()[1]) for match in stratified_shortlist(ranked)[:32]
                ])
                self.assertIn(max(shortlist), range(1800, 2000))
                self.assertEqual([match.path for match in matches], [match.path for match in captured])
                if branch == "ranked":
                    self.assertEqual(near.call_args.args[3], shortlist_depth(20))

    def test_results_respect_the_requested_limit_in_score_order(self):
        vector = np.array([1.0, 0.0])
        candidates = [(Neighbor(f"track {i}", 1 - i / 100), vector) for i in range(35)]
        with (patch("foo_sonic.discovery.decoder_binary", return_value="ffprobe"),
              patch("foo_sonic.discovery.read_recording", return_value=Recording())):
            actual = select_discovery(Path("seed"), vector, candidates)
            fewer = select_discovery(Path("seed"), vector, candidates, limit=3)
            more = select_discovery(Path("seed"), vector, candidates, limit=30)
        self.assertEqual(actual, [match for match, _ in candidates[:20]])
        self.assertEqual(fewer, [match for match, _ in candidates[:3]])
        self.assertEqual(more, [match for match, _ in candidates[:30]])

    def test_sonic_diversity_spreads_results_beyond_near_duplicates(self):
        near = np.array([1.0, 0.0, 0.0])
        far = [np.array([0.85, 0.527 * np.cos(angle), 0.527 * np.sin(angle)])
               for angle in np.arange(6) * 0.6]
        pool = [(Neighbor(f"near{index}", 0.97), near) for index in range(3)]
        pool += [(Neighbor(f"far{index}", 0.94 - 0.001 * index), vector)
                 for index, vector in enumerate(far)]
        self.assertEqual([match.path for match in varied_order(pool, 4)],
                         ["near0", "far0", "far2", "far4"])
        self.assertEqual([match.path for match in varied_order(pool, 9)],
                         ["near0", "near1", "near2", "far0", "far1", "far2", "far3", "far4", "far5"])

    def test_varied_order_centers_diversity_without_changing_relevance(self):
        mean = np.array([0.95, 0.0, 0.0], dtype=np.float32)
        vectors = []
        for residual in ((0.20, 0.0), (0.19, 0.0), (0.0, 0.20), (0.0, 0.19)):
            vector = np.array([0.95, residual[0], residual[1]], dtype=np.float32)
            vectors.append(vector / np.linalg.norm(vector))
        pool = [(Neighbor(f"track{index}", float(vectors[0] @ vector)), vector)
                for index, vector in enumerate(vectors)]
        self.assertEqual([match.path for match in varied_order(pool, 2)],
                         ["track0", "track1"])
        self.assertEqual([match.path for match in varied_order(pool, 2, mean=mean)],
                         ["track0", "track2"])

    def test_catalog_mean_separates_clusters_in_discovery(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        database = folder / "centered.sqlite3"
        results = []
        angles = np.linspace(-0.6, 0.6, 64)
        for index, angle in enumerate(angles):
            path = folder / f"catalog_{index:03d}.wav"
            path.write_bytes(b"audio")
            vector = np.zeros(DIMENSIONS, dtype="<f4")
            vector[0] = 0.95
            vector[1] = 0.30 * np.cos(angle)
            vector[2] = 0.30 * np.sin(angle)
            vector /= np.linalg.norm(vector)
            results.append((Track.read(path), vector.tobytes(), None))
        with open_catalog(database, write=True) as conn:
            save_results(conn, results)
        mean = catalog_mean(database)
        self.assertIsNotNone(mean)
        self.assertGreater(float(mean[0]), 0.8)
        self.assertIsNone(catalog_mean(None))
        self.assertIsNone(catalog_mean(folder / "missing.sqlite3"))

        vectors = []
        for residual in ((0.20, 0.0), (0.19, 0.0), (0.0, 0.20), (0.0, 0.19)):
            vector = np.zeros(DIMENSIONS, dtype=np.float32)
            vector[:3] = [0.95, residual[0], residual[1]]
            vectors.append(vector / np.linalg.norm(vector))
        candidates = [(Neighbor(f"track{index}", float(vectors[0] @ vector)), vector)
                      for index, vector in enumerate(vectors)]
        records = {f"track{index}": Recording(f"artist{index}", f"title{index}", f"album{index}", duration=180)
                   for index in range(len(vectors))}
        records["seed"] = Recording(title="seed")
        with (patch("foo_sonic.discovery.decoder_binary", return_value="ffprobe"),
              patch("foo_sonic.discovery.read_recording",
                    side_effect=lambda path, _: records[path.name])):
            raw = select_discovery(Path("seed"), vectors[0], candidates, limit=2)
            centered = select_discovery(Path("seed"), vectors[0], candidates, limit=2, database=database)
        self.assertEqual([match.path for match in raw], ["track0", "track1"])
        self.assertEqual([match.path for match in centered], ["track0", "track2"])

    def test_recording_reader_reuses_cached_tags_and_refreshes_changed_files(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        database = folder / "tags.sqlite3"
        track = folder / "track.wav"
        track.write_bytes(b"first")
        with open_catalog(database, write=True):
            pass
        probes = []

        def probe(path, probe_duration=False):
            probes.append(path)
            return Recording("artist", "title", "album", "", None, 180.0)

        pending = {}
        reader = RecordingReader(probe, database, pending)
        first = reader(track)
        self.assertEqual(reader(track), first)
        reader.close()
        self.assertEqual(len(probes), 1)
        save_recordings(database, pending)
        cached_reader = RecordingReader(probe, database)
        self.assertEqual(cached_reader(track), first)
        cached_reader.close()
        self.assertEqual(len(probes), 1)
        track.write_bytes(b"changed content")
        fresh_reader = RecordingReader(probe, database)
        self.assertEqual(fresh_reader(track), first)
        fresh_reader.close()
        self.assertEqual(len(probes), 2)

    def test_save_recordings_leaves_a_missing_catalogue_untouched(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        database = folder / "missing.sqlite3"
        save_recordings(database, {"/missing": (1, 2, Recording("artist", "title"))})
        self.assertFalse(database.exists())

    def test_remastered_editions_are_duplicates_but_other_versions_stay_distinct(self):
        vector = np.array([1.0, 0.0])
        plain = Recording("artist", "song", duration=180)
        remaster = Recording("artist", "song (2010 remaster)", duration=181)
        remastered = Recording("artist", "song (remastered 2011)", duration=180)
        live = Recording("artist", "song (live)", duration=181)
        acoustic = Recording("artist", "song (acoustic version)", duration=181)
        self.assertTrue(same_recording(plain, vector, remaster, vector))
        self.assertTrue(same_recording(plain, vector, remastered, vector))
        self.assertFalse(same_recording(plain, vector, live, vector))
        self.assertFalse(same_recording(plain, vector, acoustic, vector))
        self.assertEqual(canonical_title("Song (2010 Remaster)", edition_only=True), "song")
        self.assertEqual(song_key({"artist": "Artist", "title": "Song (Live)"}, Path()),
                         ("artist", "song"))

    def test_discovery_uses_custom_duplicate_thresholds(self):
        vector = np.array([1.0, 0.0])
        close = np.array([0.995, np.sqrt(1 - 0.995**2)])
        plain = Recording("artist", "song", duration=180)
        copy = Recording("artist", "song", "album", duration=180)
        self.assertTrue(same_recording(plain, vector, copy, close))
        self.assertFalse(same_recording(plain, vector, copy, close,
                                        thresholds=Thresholds(duplicate_score=0.999)))

    def test_remastered_version_is_not_returned_as_a_separate_match(self):
        files = {
            "seed": Recording("alpha", "song", "debut", duration=180),
            "copy": Recording("alpha", "song", "compilation", duration=181),
            "remaster": Recording("alpha", "song (2010 remaster)", "remastered", duration=180),
            "other": Recording("beta", "other", "debut", duration=200),
        }
        vector = np.array([1.0, 0.0])
        candidates = [(Neighbor(name, 1.0), vector) for name in files if name != "seed"]
        with (patch("foo_sonic.discovery.decoder_binary", return_value="ffprobe"),
              patch("foo_sonic.discovery.read_recording", side_effect=lambda path, _: files[path.name])):
            actual = select_discovery(Path("seed"), vector, candidates)
        self.assertEqual([match.path for match in actual], ["other"])

    def test_calibration_stats_are_stored_and_used_for_thresholds(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        database = folder / "calibration.sqlite3"
        files = []
        angles = np.linspace(0, np.pi / 6, 4)
        with open_catalog(database, write=True) as conn:
            results = []
            for index, radians in enumerate(angles):
                path = folder / f"track{index}.wav"
                path.write_bytes(b"audio")
                vector = np.zeros(DIMENSIONS, dtype="<f4")
                vector[:2] = [np.cos(radians), np.sin(radians)]
                results.append((Track.read(path), vector.tobytes(), None))
                files.append(path)
            save_results(conn, results)
            self.assertIsNone(lookup_calibration(conn))
            self.assertEqual(load_thresholds(database), DEFAULT_THRESHOLDS)
            stats = refresh_calibration(conn)
            self.assertIsNotNone(stats)
            self.assertEqual(stats.samples, 4)
            stored = lookup_calibration(conn)
            self.assertEqual(stored, stats)
        thresholds = load_thresholds(database)
        self.assertNotEqual(thresholds, DEFAULT_THRESHOLDS)
        self.assertAlmostEqual(thresholds.duplicate_score, 1 - 0.2 * stats.nn_distance_median)
        self.assertAlmostEqual(thresholds.untagged_duplicate_score, 1 - 0.01 * stats.nn_distance_median)
        self.assertAlmostEqual(thresholds.auto_comfort_distance, stats.nn_distance_median)
        self.assertEqual(thresholds_from(None), DEFAULT_THRESHOLDS)

    def test_calibration_reads_leave_missing_or_unrelated_catalogues_untouched(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.assertEqual(load_thresholds(folder / "missing.sqlite3"), DEFAULT_THRESHOLDS)
        database = folder / "empty.sqlite3"
        with open_catalog(database, write=True):
            pass
        self.assertEqual(load_thresholds(database), DEFAULT_THRESHOLDS)

    def test_filtered_discovery_refills_from_the_same_artist_without_duplicate_recordings(self):
        records = {
            "seed": Recording(title="seed"),
            "first": Recording("artist", "track 1", "album", duration=180),
            "copy": Recording("artist", "track 1", "other album", duration=181),
            "second": Recording("artist", "track 2", "album"),
            "third": Recording("artist", "track 3", "album"),
            "diverse": Recording("another artist", "track 4", "new album"),
        }
        vector = np.array([1.0, 0.0])
        ranked = ((Neighbor(name, 1.0), vector) for name in records if name != "seed")
        with (patch("foo_sonic.discovery.decoder_binary", return_value="ffprobe"),
              patch("foo_sonic.discovery.read_recording", side_effect=lambda path, _: records[path.name])):
            matches = select_discovery(Path("seed"), vector, ranked, limit=4, fill=True)
        self.assertEqual([match.path for match in matches], ["first", "diverse", "second", "third"])
