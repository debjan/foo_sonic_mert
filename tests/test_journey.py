from pathlib import Path
from subprocess import CompletedProcess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np

from foo_sonic.audio import DIMENSIONS
from foo_sonic.catalog import (
    Track, backfill_boundaries, encode_boundaries, index_paths, lookup_boundaries, open_catalog,
    save_results,
)
from foo_sonic.foobar_bridge import journey_plan, radio_next
from foo_sonic.journey import (
    MIN_CENTER_SAMPLES, audio_tags, auto_route, center_vectors, decode_boundaries, estimate_centering,
    find_journey, next_radio_track, plan_journey, save_boundaries, song_key,
)


class JourneyTests(unittest.TestCase):
    def indexed_tracks(self, count):
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.database = folder / "journey.sqlite3"
        files, results = [], []
        for number, radians in enumerate(np.linspace(0, np.pi / 2, count)):
            path = folder / f"étape {number}.wav"
            path.write_bytes(b"test")
            vector = np.zeros(DIMENSIONS, dtype="<f4")
            vector[:2] = [np.cos(radians), np.sin(radians)]
            files.append(path)
            results.append((Track.read(path), vector.tobytes(), None))
        with open_catalog(self.database, write=True) as conn:
            save_results(conn, results)
        self.enterContext(patch("foo_sonic.journey.decoder_binary", return_value=None))
        return files

    def test_journey_in_both_directions(self):
        files = self.indexed_tracks(11)
        self.assertEqual(find_journey(self.database, files[0], files[-1], Path()), files)
        self.assertEqual(find_journey(self.database, files[-1], files[0], Path()), files[::-1])

    def test_sparse_journey_skips_a_missing_file(self):
        start, missing, stop, finish = self.indexed_tracks(4)
        missing.unlink()
        self.assertEqual(find_journey(self.database, start, finish, Path()), [start, stop, finish])

    def test_plan_replaces_an_intermediate_that_disappears_after_tag_read(self):
        files = self.indexed_tracks(5)
        missing = files[2]

        def read_tags(path, *_):
            if path == missing:
                path.unlink()
            return {}

        with patch("foo_sonic.journey.audio_tags", side_effect=read_tags):
            route = plan_journey(self.database, [files[0], files[-1]], [1], Path())
        self.assertFalse(missing.exists())
        self.assertEqual(route[::2], [files[0], files[-1]])
        self.assertIn(route[1], (files[1], files[3]))

    def test_invalid_selection_and_no_intermediate_track(self):
        start, finish = self.indexed_tracks(2)
        with self.assertRaisesRegex(ValueError, "different tracks"):
            find_journey(self.database, start, start, Path())
        with self.assertRaisesRegex(ValueError, "not contain enough accessible tracks"):
            find_journey(self.database, start, finish, Path())

    def test_plan_keeps_track_order_and_different_counts(self):
        files = self.indexed_tracks(11)
        stops = [files[10], files[7], files[4], files[0]]
        progress = []
        result = plan_journey(self.database, stops, [1, 0, 2], Path(), on_segment=progress.append)
        self.assertEqual(len(result), 7)
        self.assertEqual([result[0], result[2], result[3], result[-1]], stops)
        self.assertEqual(len(set(result)), len(result))
        self.assertEqual(progress, [0, 1, 2])

    def test_plan_reports_a_gap_that_cannot_be_filled(self):
        first, _, last = self.indexed_tracks(3)
        with self.assertRaisesRegex(ValueError, "only 1 of 2 requested tracks"):
            plan_journey(self.database, [first, last], [2], Path())

    def test_song_keys_group_takes_live_versions_and_keep_distinct_titles(self):
        takes = (
            "Reel 4: Loose [take 13]", "Reel 4 - Loose [take 14]", "Reel 3: Loose [take 5]",
            "Loose (Take 1) [I'm Loose - False Start]", "Loose (Live at the Whisky)", "Loose (2010 Remaster)",
        )
        self.assertEqual(
            {song_key({"artist": "The Stooges", "title": title}, Path()) for title in takes},
            {("thestooges", "loose")},
        )
        self.assertEqual(
            song_key({"artist": "The Stooges"}, Path("2.21. Reel 4- Loose [take 13].mp3")),
            ("thestooges", "loose"),
        )
        self.assertEqual(song_key({"artist": "The Stooges", "title": "Loose (Part II)"}, Path()),
                         ("thestooges", "loosepartii"))
        self.assertEqual(song_key({"artist": "Different Artist", "title": "Loose"}, Path()),
                         ("differentartist", "loose"))
        self.assertEqual(
            song_key({"artist": "The Stooges", "title": "Loose - Part II [Take 2]"}, Path()),
            ("thestooges", "loosepartii"),
        )

    def test_legacy_and_utf8_tags_identify_the_same_song(self):
        legacy, utf8 = self.indexed_tracks(2)
        first = b'{"format":{"tags":{"artist":"Blue \xd6yster Cult","title":"Dominance And Submission"}}}'
        second = '{"format":{"tags":{"artist":"Blue Öyster Cult","title":"Dominance And Submission"}}}'.encode()
        with patch("foo_sonic.discovery.subprocess.run", side_effect=[
                CompletedProcess([], 0, stdout=first), CompletedProcess([], 0, stdout=second)]) as probe:
            left = audio_tags(legacy, "ffprobe")
            right = audio_tags(utf8, "ffprobe")
        self.assertIn("json=string_validation=ignore", probe.call_args.args[0])
        self.assertEqual(left, right)
        self.assertEqual(song_key(left, legacy), ("blueöystercult", "dominanceandsubmission"))
        with patch("foo_sonic.journey.audio_tags", side_effect=[left, right]):
            with self.assertRaisesRegex(ValueError, "Choose one version of each song"):
                plan_journey(self.database, [legacy, utf8], [0], Path())

    def test_multiple_takes_in_one_gap_are_replaced(self):
        files = self.indexed_tracks(13)
        first, repeated, replacement = files[3], files[8], files[9]
        metadata = {
            first: {"artist": "The Stooges", "title": "Reel 4: Loose [take 13]"},
            repeated: {"artist": "The Stooges", "title": "Reel 4: Loose [take 14]"},
            replacement: {"artist": "The Stooges", "title": "T.V. Eye"},
        }
        duration_file = self.database.with_name("durations.txt")
        duration_file.write_text("".join(f"{60 if track in metadata else 90}\t{track}\n" for track in files),
                                 encoding="utf-8")
        with patch("foo_sonic.journey.audio_tags", side_effect=lambda path, *_: metadata.get(path, {})):
            route = plan_journey(self.database, [files[0], files[-1]], [2], Path(),
                                 bounds=(60, 60), duration_file=duration_file)
        self.assertEqual(route, [files[0], first, replacement, files[-1]])

    def test_a_song_occurs_once_across_the_whole_journey_in_fixed_and_auto_modes(self):
        files = self.indexed_tracks(13)
        stops = [files[0], files[6], files[12]]
        first, repeated, replacement = files[3], files[9], files[10]
        metadata = {
            first: {"artist": "The Stooges", "title": "Reel 4: Loose [take 13]"},
            repeated: {"artist": "The Stooges", "title": "Reel 3: Loose [take 5]"},
            replacement: {"artist": "Another Artist", "title": "Loose"},
        }
        duration_file = self.database.with_name("durations.txt")
        duration_file.write_text("".join(f"{60 if track in metadata else 90}\t{track}\n" for track in files),
                                 encoding="utf-8")
        with patch("foo_sonic.journey.audio_tags", side_effect=lambda path, *_: metadata.get(path, {})):
            for auto_max in (None, 1):
                with self.subTest(auto_max=auto_max):
                    route = plan_journey(self.database, stops, [1, 1], Path(), auto_max=auto_max,
                                         bounds=(60, 60), duration_file=duration_file)
                    self.assertEqual(route, [stops[0], first, stops[1], replacement, stops[2]])

    def test_future_stop_versions_are_excluded_and_duplicate_stops_are_reported(self):
        files = self.indexed_tracks(13)
        stops = [files[0], files[6], files[12]]
        repeated, replacement, later_stop = files[3], files[4], stops[2]
        metadata = {
            repeated: {"artist": "The Stooges", "title": "Loose (Take 4)"},
            later_stop: {"artist": "The Stooges", "title": "Loose"},
        }
        duration_file = self.database.with_name("durations.txt")
        duration_file.write_text(
            "".join(f"{60 if track in (repeated, replacement) else 90}\t{track}\n" for track in files),
            encoding="utf-8",
        )
        with patch("foo_sonic.journey.audio_tags", side_effect=lambda path, *_: metadata.get(path, {})):
            route = plan_journey(self.database, stops, [1, 0], Path(), bounds=(60, 60), duration_file=duration_file)
            self.assertEqual(route, [stops[0], replacement, *stops[1:]])
            with self.assertRaisesRegex(ValueError, "Choose one version of each song"):
                plan_journey(self.database, [repeated, later_stop], [0], Path())

    def test_plan_journey_reuses_cached_tags(self):
        files = self.indexed_tracks(13)
        probes = []

        def read_tags(path, *args):
            probes.append(path)
            return {"artist": path.stem, "title": path.stem}

        with patch("foo_sonic.journey.audio_tags", side_effect=read_tags):
            route = plan_journey(self.database, [files[0], files[-1]], [2], Path())
            first_round = len(probes)
            again = plan_journey(self.database, [files[0], files[-1]], [2], Path())
        self.assertEqual(route, again)
        self.assertGreater(first_round, 2)
        self.assertEqual(len(probes), first_round)

    def test_plan_bridge_handles_unicode_and_zero_length_gaps(self):
        files = self.indexed_tracks(3)
        playlist_order = [files[2], files[0], files[1]]
        manifest = self.database.with_name("manifest.txt")
        manifest.write_text("".join(f"0\t{track}\n" for track in playlist_order), encoding="utf-8")
        self.assertEqual(journey_plan(self.database, manifest, Path()), playlist_order)

    def test_playlist_keeps_repeated_source_entries_and_excludes_their_versions(self):
        files = self.indexed_tracks(13)
        source = [files[0], files[6], files[0], files[12]]
        versions = {
            files[0]: {"artist": "The Stooges", "title": "Loose"},
            files[3]: {"artist": "The Stooges", "title": "Loose (Take 4)"},
            files[12]: {"artist": "The Stooges", "title": "Loose (Live)"},
        }
        manifest = self.database.with_name("playlist-plan.txt")
        manifest.write_text("".join(f"{int(i < len(source) - 1)}\t{path}\n"
                                    for i, path in enumerate(source)), encoding="utf-8")
        with patch("foo_sonic.journey.audio_tags", side_effect=lambda path, *_: versions.get(path, {})):
            route = journey_plan(self.database, manifest, Path(), allow_repeated_stops=True)

        self.assertEqual(route[::2], source)
        self.assertEqual(len(route), 7)
        intermediate = route[1::2]
        self.assertEqual(len(set(intermediate)), len(intermediate))
        self.assertTrue(set(intermediate).isdisjoint(set(source) | versions.keys()))

    def test_plan_bridge_skips_played_intermediates_and_recognized_versions(self):
        files = self.indexed_tracks(13)
        first, finish = files[0], files[-1]
        played, version, replacement = files[6], files[5], files[9]
        prior_recording = files[1]
        manifest = self.database.with_name("manifest.txt")
        duration_file = self.database.with_name("durations.txt")
        duration_file.write_text(
            "".join(f"{60 if track in (played, version, replacement) else 90}\t{track}\n" for track in files),
            encoding="utf-8",
        )
        plan = f"1\t{first}\n0\t{finish}\n"
        history = f"played\t{played}\t\t\n"
        tags = {version: {"artist": "The Stooges", "title": "Loose [Take 2]"}}
        with patch("foo_sonic.journey.audio_tags", side_effect=lambda path, *_: tags.get(path, {})):
            for auto_max in (None, 1):
                with self.subTest(auto_max=auto_max):
                    options = {"auto_max": auto_max, "maximum": 60, "duration_file": duration_file}
                    for excluded, wanted in (
                        ("", played),
                        (history, version),
                        (history + f"played\t{prior_recording}\tThe Stooges\tLoose\n", replacement),
                    ):
                        manifest.write_text(plan + excluded, encoding="utf-8")
                        route = journey_plan(self.database, manifest, Path(), **options)
                        self.assertEqual(route, [first, wanted, finish])

    def test_duration_filter_is_global_and_keeps_selected_tracks(self):
        files = self.indexed_tracks(11)
        stops = [files[0], files[5], files[10]]
        eligible = {files[2]: 50, files[8]: 60}
        manifest = self.database.with_name("durations.txt")
        manifest.write_text(
            "".join(f"{eligible.get(track, 70)}\t{track}\n" for track in files), encoding="utf-8",
        )
        result = plan_journey(
            self.database, stops, [1, 1], Path(), bounds=(50, 60), duration_file=manifest,
        )
        self.assertEqual(result[::2], stops)
        self.assertEqual(set(result[1::2]), set(eligible))

    def test_duration_filter_probes_uncached_candidates_and_rejects_unknown_lengths(self):
        first, long, candidate, _unknown, last = self.indexed_tracks(5)
        lengths = {long: 100, candidate: 40}

        def inspect(path, _, probe_duration=False):
            return {"duration": lengths.get(path)} if probe_duration else {}

        with patch("foo_sonic.journey.audio_tags", side_effect=inspect):
            result = plan_journey(self.database, [first, last], [1], Path(), bounds=(None, 45))
            self.assertEqual(result, [first, candidate, last])
            with self.assertRaisesRegex(ValueError, "chosen duration range"):
                plan_journey(self.database, [first, last], [1], Path(), bounds=(110, None))

    def test_duration_filter_validates_the_bounds(self):
        first, last = self.indexed_tracks(2)
        with self.assertRaisesRegex(ValueError, "minimum track duration must not exceed"):
            plan_journey(self.database, [first, last], [0], Path(), bounds=(80, 70))
        with self.assertRaisesRegex(ValueError, "non-negative"):
            plan_journey(self.database, [first, last], [0], Path(), bounds=(-1, None))

    def test_auto_keeps_a_close_pair_direct(self):
        first, second, *_ = self.indexed_tracks(8)
        progress = []
        with patch("foo_sonic.journey.candidate_layers") as shortlist:
            result = plan_journey(self.database, [first, second], [9], Path(), auto_max=20, report=progress.append)
        self.assertEqual(result, [first, second])
        self.assertEqual(progress, [
            "Endpoint cosine similarity 0.974928. Direct transition threshold 0.935000.",
            "The endpoints are already close enough for a direct transition.",
        ])
        shortlist.assert_not_called()

    def test_auto_reports_when_no_route_improves_the_direct_transition(self):
        first, middle, last = self.indexed_tracks(3)
        with open_catalog(self.database, write=True) as conn, conn:
            vector, = conn.execute("SELECT embedding FROM tracks WHERE path = ?", (str(first),)).fetchone()
            conn.execute("UPDATE tracks SET embedding = ? WHERE path = ?", (vector, str(middle)))
        progress = []
        result = plan_journey(self.database, [first, last], [2], Path(), auto_max=3, report=progress.append)
        self.assertEqual(result, [first, last])
        self.assertEqual(progress[0], "Endpoint cosine similarity 0.000000. Direct transition threshold 0.935000.")
        self.assertIn("Evaluating transitions across a shortlist of 1 candidates.", progress)
        self.assertEqual(progress[-1], "No eligible route reached the required cosine similarity 0.200000 "
                                       "on every step (20% less distance than going direct).")

    def test_auto_adds_intermediates_until_every_hop_is_comfortable(self):
        files = self.indexed_tracks(13)
        route = plan_journey(self.database, [files[0], files[-1]], [9], Path(), auto_max=9)
        self.assertEqual(route, files[::2])

    def test_boundaries_prefer_a_match_at_the_transition_edges(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.database = folder / "boundary.sqlite3"
        names = ("source", "mean_match", "edge_match", "destination")
        files = []
        with open_catalog(self.database, write=True) as conn:
            results = []
            for name in names:
                path = folder / f"{name}.wav"
                path.write_bytes(b"test")
                files.append(path)
            vectors = {}
            vectors[files[0]] = np.array([1.0, 0.0, 0.0])
            vectors[files[3]] = np.array([0.0, 1.0, 0.0])
            vectors[files[1]] = np.array([np.sqrt(0.5), np.sqrt(0.5), 0.0])
            vectors[files[2]] = np.array([0.5, 0.5, np.sqrt(0.5)])
            for path, base in vectors.items():
                vector = np.zeros(DIMENSIONS, dtype="<f4")
                vector[:len(base)] = base
                results.append((Track.read(path), vector.tobytes(), None))
            save_results(conn, results)
        self.enterContext(patch("foo_sonic.journey.decoder_binary", return_value=None))
        self.assertEqual(plan_journey(self.database, [files[0], files[3]], [1], Path()),
                         [files[0], files[1], files[3]])

        def direction(index):
            vector = np.zeros(DIMENSIONS, dtype="<f4")
            vector[index] = 1.0
            return vector

        x, y, z, w = (direction(index) for index in range(2, 6))
        boundary_rows = {
            files[0]: (z, x),
            files[1]: (z, w),
            files[2]: (x, y),
            files[3]: (y, z),
        }
        with open_catalog(self.database, write=True) as conn:
            for path, (start, end) in boundary_rows.items():
                track = Track.read(path)
                encoded = encode_boundaries(start, end)
                conn.execute(
                    "INSERT OR REPLACE INTO track_boundaries VALUES (?, ?, ?, ?, ?)",
                    (track.key, track.mtime_ns, track.size, *encoded),
                )
            conn.commit()
            self.assertEqual(lookup_boundaries(conn, track.key, track.mtime_ns, track.size + 1), None)
        self.assertEqual(plan_journey(self.database, [files[0], files[3]], [1], Path()),
                         [files[0], files[2], files[3]])
        self.assertEqual(plan_journey(self.database, [files[0], files[3]], [1], Path(),
                                      use_boundaries=False),
                         [files[0], files[1], files[3]])
        self.assertEqual(plan_journey(self.database, [files[0], files[3]], [1], Path(),
                                      boundary_weight=0.0),
                         [files[0], files[1], files[3]])
        self.assertEqual(plan_journey(self.database, [files[0], files[3]], [1], Path(),
                                      boundary_weight=1.0),
                         [files[0], files[2], files[3]])
        for weight in (-0.01, 1.01, float("nan")):
            with self.assertRaisesRegex(ValueError, "Boundary weight must be between 0 and 1"):
                plan_journey(self.database, [files[0], files[3]], [1], Path(), boundary_weight=weight)
        manifest = self.database.with_name("boundary-manifest.txt")
        manifest.write_text(f"1\t{files[0]}\n0\t{files[3]}\n", encoding="utf-8")
        self.assertEqual(journey_plan(self.database, manifest, Path(), boundary_weight=0.0),
                         [files[0], files[1], files[3]])
        self.assertIsNone(decode_boundaries((b"short", b"short")))

    def test_boundaries_do_not_override_overall_similarity(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.database = folder / "boundary-weight.sqlite3"
        names = ("source", "mean_match", "edge_match", "destination")
        files = []
        with open_catalog(self.database, write=True) as conn:
            results = []
            for name in names:
                path = folder / f"{name}.wav"
                path.write_bytes(b"test")
                files.append(path)
            vectors = {
                files[0]: np.array([1.0, 0.0, 0.0]),
                files[3]: np.array([0.0, 1.0, 0.0]),
                files[1]: np.array([np.sqrt(0.5), np.sqrt(0.5), 0.0]),
                # Sonically unrelated to both endpoints, but its edges match perfectly.
                files[2]: np.array([0.0, 0.0, 1.0]),
            }
            for path, base in vectors.items():
                vector = np.zeros(DIMENSIONS, dtype="<f4")
                vector[:len(base)] = base
                results.append((Track.read(path), vector.tobytes(), None))
            save_results(conn, results)
        self.enterContext(patch("foo_sonic.journey.decoder_binary", return_value=None))

        def direction(index):
            vector = np.zeros(DIMENSIONS, dtype="<f4")
            vector[index] = 1.0
            return vector

        x, y, z, w = (direction(index) for index in range(2, 6))
        boundary_rows = {
            files[0]: (z, x),
            files[1]: (z, w),
            files[2]: (x, y),
            files[3]: (y, z),
        }
        with open_catalog(self.database, write=True) as conn:
            for path, (start, end) in boundary_rows.items():
                track = Track.read(path)
                encoded = encode_boundaries(start, end)
                conn.execute(
                    "INSERT OR REPLACE INTO track_boundaries VALUES (?, ?, ?, ?, ?)",
                    (track.key, track.mtime_ns, track.size, *encoded),
                )
            conn.commit()
        self.assertEqual(plan_journey(self.database, [files[0], files[3]], [1], Path()),
                         [files[0], files[1], files[3]])

    def test_boundaries_are_cached_at_index_time_and_backfilled_without_embedding(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        database = folder / "backfill.sqlite3"
        path = folder / "track.wav"
        path.write_bytes(b"audio")
        vector = np.zeros(DIMENSIONS, dtype="<f4")
        vector[0] = 1.0
        edge = np.zeros(DIMENSIONS, dtype="<f4")
        edge[1] = 1.0
        calls = []

        class FakeEmbedder:
            def embed(self, path):
                calls.append("embed")
                return vector

            def embed_boundaries(self, path):
                calls.append("boundaries")
                return edge, edge

        with open_catalog(database, write=True) as conn:
            created = index_paths(conn, [path], FakeEmbedder(), 1, False, boundaries=True)
            self.assertEqual((created["indexed"], created["boundaries"]), (1, 0))
            expected = encode_boundaries(edge, edge)
            track = Track.read(path)
            self.assertEqual(lookup_boundaries(conn, track.key, track.mtime_ns, track.size), expected)
            self.assertEqual(calls, ["embed", "boundaries"])
            calls.clear()
            repeated = index_paths(conn, [path], FakeEmbedder(), 1, False, boundaries=True)
            self.assertEqual((repeated["indexed"], repeated["unchanged"], repeated["boundaries"]), (0, 1, 0))
            self.assertEqual(calls, [])
            conn.execute("DELETE FROM track_boundaries")
            conn.commit()
            calls.clear()
            backfilled = index_paths(conn, [path], FakeEmbedder(), 1, False, boundaries=True)
            self.assertEqual((backfilled["indexed"], backfilled["unchanged"], backfilled["boundaries"]), (0, 1, 1))
            self.assertEqual(calls, ["boundaries"])
            self.assertEqual(lookup_boundaries(conn, track.key, track.mtime_ns, track.size), expected)

    def test_dedicated_backfill_populates_missing_boundaries_without_reembedding(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        database = folder / "backfill.sqlite3"
        path = folder / "track.wav"
        path.write_bytes(b"audio")
        vector = np.zeros(DIMENSIONS, dtype="<f4")
        vector[0] = 1.0
        edge = np.zeros(DIMENSIONS, dtype="<f4")
        edge[1] = 1.0
        calls = []

        class FakeEmbedder:
            def embed(self, path):
                calls.append("embed")
                return vector

            def embed_boundaries(self, path):
                calls.append("boundaries")
                return edge, edge

        track = Track.read(path)
        expected = encode_boundaries(edge, edge)
        with open_catalog(database, write=True) as conn:
            indexed = index_paths(conn, [path], FakeEmbedder(), 1, False)
            self.assertEqual((indexed["indexed"], indexed["boundaries"]), (1, 0))
            self.assertEqual(calls, ["embed"])
            self.assertIsNone(lookup_boundaries(conn, track.key, track.mtime_ns, track.size))
            calls.clear()
            backfilled = backfill_boundaries(conn, FakeEmbedder(), 1)
            self.assertEqual((backfilled["candidates"], backfilled["backfilled"], backfilled["failed"]),
                             (1, 1, 0))
            self.assertEqual(calls, ["boundaries"])
            self.assertEqual(lookup_boundaries(conn, track.key, track.mtime_ns, track.size), expected)
            calls.clear()
            empty = backfill_boundaries(conn, FakeEmbedder(), 1)
            self.assertEqual((empty["candidates"], empty["backfilled"]), (0, 0))
            self.assertEqual(calls, [])

    def test_backfill_command_checks_database_and_pipeline(self):
        from contextlib import redirect_stdout
        import io
        import json
        from foo_sonic.__main__ import main

        folder = Path(self.enterContext(TemporaryDirectory()))
        missing = folder / "missing.sqlite3"
        with patch("sys.argv", ["foo_sonic_mert", "--db", str(missing), "backfill-boundaries"]):
            self.assertEqual(main(), 1)
        database = folder / "catalog.sqlite3"
        path = folder / "track.wav"
        path.write_bytes(b"audio")
        vector = np.zeros(DIMENSIONS, dtype="<f4")
        vector[0] = 1.0
        edge = np.zeros(DIMENSIONS, dtype="<f4")
        edge[1] = 1.0

        class FakeEmbedder:
            def embed_boundaries(self, path):
                return edge, edge

        with open_catalog(database, write=True) as conn:
            save_results(conn, [(Track.read(path), vector.tobytes(), None)])
        output = io.StringIO()
        with (patch("foo_sonic.__main__.Embedder", return_value=FakeEmbedder()),
              patch("foo_sonic.__main__.require_model_pipeline"),
              patch("sys.argv", ["foo_sonic_mert", "--db", str(database), "backfill-boundaries",
                                 "--workers", "1"]),
              redirect_stdout(output)):
            self.assertEqual(main(), 0)
        self.assertEqual(json.loads(output.getvalue())["backfilled"], 1)

    def test_save_boundaries_ignores_missing_catalogues_and_changed_files(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        save_boundaries(folder / "missing.sqlite3", {"/missing": (1, 2, b"a" * 1536, b"b" * 1536)})
        self.assertFalse((folder / "missing.sqlite3").exists())
        path = folder / "changed.wav"
        path.write_bytes(b"first")
        track = Track.read(path)
        with open_catalog(folder / "catalog.sqlite3", write=True) as conn:
            conn.execute("INSERT INTO tracks (path_key, path, mtime_ns, size, embedding, error) "
                         "VALUES (?, ?, ?, ?, ?, NULL)",
                         (track.key, str(path), track.mtime_ns, track.size, np.zeros(DIMENSIONS, dtype="<f4").tobytes()))
            conn.commit()
        path.write_bytes(b"changed content")
        encoded = encode_boundaries(np.zeros(DIMENSIONS), np.ones(DIMENSIONS))
        save_boundaries(folder / "catalog.sqlite3",
                        {track.key: (track.mtime_ns, track.size, encoded[0], encoded[1])})
        current = Track.read(path)
        with open_catalog(folder / "catalog.sqlite3") as conn:
            self.assertIsNone(lookup_boundaries(conn, current.key, current.mtime_ns, current.size))

    def test_auto_honors_each_gap_cap_and_duration_range(self):
        files = self.indexed_tracks(13)
        stops = [files[0], files[1], files[-1]]
        duration_file = self.database.with_name("durations.txt")
        duration_file.write_text(
            "".join(f"{40 if track == files[6] else 80}\t{track}\n" for track in files),
            encoding="utf-8",
        )
        manifest = self.database.with_name("manifest.txt")
        manifest.write_text("".join(f"0\t{track}\n" for track in stops), encoding="utf-8")
        self.assertEqual(journey_plan(self.database, manifest, Path(), auto_max=0), stops)
        self.assertEqual(
            journey_plan(self.database, manifest, Path(), auto_max=1, maximum=60, duration_file=duration_file),
            [files[0], files[1], files[6], files[-1]],
        )
        progress = []
        self.assertEqual(
            journey_plan(self.database, manifest, Path(), auto_max=5, maximum=30, duration_file=duration_file,
                         report=progress.append),
            stops,
        )
        self.assertEqual(progress[-1], "The index search found no intermediate candidates.")
        with self.assertRaisesRegex(ValueError, "Auto maximum"):
            journey_plan(self.database, manifest, Path(), auto_max=21)

    def test_auto_route_handles_identical_endpoint_embeddings(self):
        start = np.zeros(DIMENSIONS, dtype="<f4")
        start[0] = 1.0
        middle = np.zeros(DIMENSIONS, dtype="<f4")
        middle[1] = 1.0
        layer = [(np.array([1], dtype=np.int64), middle[None, :], np.array([0.0], dtype=np.float32))]
        with np.errstate(all="raise"):
            route = auto_route({1: Path("mid.wav")}, start, start.copy(), layer, [], 1, 0.0,
                               lambda stops, reserve, *, smoothest=False: [1])
        self.assertEqual(route, [])

    def test_radio_picks_the_closest_unplayed_track(self):
        files = self.indexed_tracks(6)
        self.assertEqual(next_radio_track(self.database, files[-1], Path()), files[-2])
        self.assertEqual(next_radio_track(self.database, files[0], Path()), files[1])
        self.assertEqual(
            next_radio_track(self.database, files[-1], Path(), played=[(files[-2], "", "")]),
            files[-3],
        )
        self.assertIsNone(next_radio_track(self.database, files[0], Path(),
                                           played=[(track, "", "") for track in files]))

    def test_radio_skips_played_songs_and_their_versions(self):
        files = self.indexed_tracks(5)
        metadata = {
            files[4]: {"artist": "Seed Artist", "title": "Seed"},
            files[3]: {"artist": "Played Artist", "title": "Song"},
            files[2]: {"artist": "Played Artist", "title": "Song (Live)"},
            files[1]: {"artist": "Other Artist", "title": "Next"},
            files[0]: {"artist": "Third Artist", "title": "Far"},
        }
        with patch("foo_sonic.journey.audio_tags", side_effect=lambda path, *_: metadata.get(path, {})):
            result = next_radio_track(
                self.database, files[4], Path(),
                played=[(files[3], "Played Artist", "Song")],
            )
        self.assertEqual(result, files[1])

    def test_radio_uses_boundary_vectors_and_missing_files(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        database = folder / "radio-boundary.sqlite3"
        files = []
        with open_catalog(database, write=True) as conn:
            results = []
            for name in ("seed", "near", "edge", "far"):
                path = folder / f"{name}.wav"
                path.write_bytes(b"test")
                files.append(path)
            bases = {
                files[0]: [1.0, 0.0, 0.0],
                files[1]: [np.cos(0.1), np.sin(0.1), 0.0],
                files[2]: [np.cos(0.5), np.sin(0.5), 0.0],
                files[3]: [0.0, 1.0, 0.0],
            }
            for path, base in bases.items():
                vector = np.zeros(DIMENSIONS, dtype="<f4")
                vector[:len(base)] = base
                results.append((Track.read(path), vector.tobytes(), None))
            save_results(conn, results)

            def axis(index):
                vector = np.zeros(DIMENSIONS, dtype="<f4")
                vector[index] = 1.0
                return vector

            x, y, z = axis(3), axis(4), axis(5)
            boundary_rows = {
                files[0]: (z, x),
                files[1]: (y, y),
                files[2]: (x, y),
                files[3]: (z, z),
            }
            for path, (start, end) in boundary_rows.items():
                track = Track.read(path)
                conn.execute(
                    "INSERT OR REPLACE INTO track_boundaries VALUES (?, ?, ?, ?, ?)",
                    (track.key, track.mtime_ns, track.size, *encode_boundaries(start, end)),
                )
            conn.commit()
        self.enterContext(patch("foo_sonic.journey.decoder_binary", return_value=None))
        self.assertEqual(next_radio_track(database, files[0], Path()), files[2])
        self.assertEqual(next_radio_track(database, files[0], Path(), use_boundaries=False), files[1])
        self.assertEqual(next_radio_track(database, files[0], Path(), boundary_weight=0.0), files[1])
        files[2].unlink()
        self.assertEqual(next_radio_track(database, files[0], Path(), boundary_weight=0.0), files[1])

    def test_radio_prefers_a_different_artist_when_possible(self):
        files = self.indexed_tracks(4)
        metadata = {
            files[3]: {"artist": "Seed Artist", "title": "Seed"},
            files[2]: {"artist": "Seed Artist", "title": "Same Artist"},
            files[1]: {"artist": "Other Artist", "title": "Other"},
            files[0]: {"artist": "Third Artist", "title": "Far"},
        }
        with patch("foo_sonic.journey.audio_tags", side_effect=lambda path, *_: metadata.get(path, {})):
            self.assertEqual(next_radio_track(self.database, files[3], Path()), files[1])
            metadata[files[1]]["artist"] = "Seed Artist"
            metadata[files[0]]["artist"] = "Seed Artist"
            with open_catalog(self.database, write=True) as conn:
                conn.execute("DELETE FROM track_tags")
                conn.commit()
            self.assertEqual(next_radio_track(self.database, files[3], Path()), files[2])

    def test_radio_skips_boundary_embedding_when_no_candidates_have_boundaries(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        database = folder / "radio-empty-boundaries.sqlite3"
        count = MIN_CENTER_SAMPLES + 4
        files, results = [], []
        for index, radians in enumerate(np.linspace(0, np.pi / 2, count)):
            path = folder / f"track_{index:03d}.wav"
            path.write_bytes(b"test")
            files.append(path)
            vector = np.zeros(DIMENSIONS, dtype="<f4")
            vector[:2] = [np.cos(radians), np.sin(radians)]
            results.append((Track.read(path), vector.tobytes(), None))
        with open_catalog(database, write=True) as conn:
            save_results(conn, results)
        self.enterContext(patch("foo_sonic.journey.decoder_binary", return_value=None))
        with patch("foo_sonic.journey.Embedder", side_effect=AssertionError("should not load model")):
            result = next_radio_track(database, files[-1], Path())
        self.assertEqual(result, files[-2])

    def test_radio_bridge_reads_played_history_and_excludes_versions(self):
        files = self.indexed_tracks(4)
        metadata = {
            files[3]: {"artist": "Artist", "title": "Seed"},
            files[2]: {"artist": "Artist", "title": "Played"},
            files[1]: {"artist": "Artist", "title": "Played (Live)"},
            files[0]: {"artist": "Artist", "title": "Free"},
        }
        manifest = self.database.with_name("radio-manifest.txt")
        manifest.write_text(f"0\t{files[3]}\n", encoding="utf-8")
        with patch("foo_sonic.journey.audio_tags", side_effect=lambda path, *_: metadata.get(path, {})):
            self.assertEqual(radio_next(self.database, manifest, Path()), files[2])
            manifest.write_text(f"0\t{files[3]}\nplayed\t{files[2]}\tArtist\tPlayed\n", encoding="utf-8")
            self.assertEqual(radio_next(self.database, manifest, Path()), files[0])
            manifest.write_text(f"1\t{files[3]}\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "invalid radio plan"):
                radio_next(self.database, manifest, Path())

    def test_auto_route_compares_boundary_blended_direct_distance(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        database = folder / "auto-boundary.sqlite3"
        files = []
        vectors = {
            "source": [1.0, 0.0, 0.0],
            "middle": [0.5, 0.5, float(np.sqrt(0.5))],
            "destination": [0.0, 1.0, 0.0],
        }
        results = []
        for name, base in vectors.items():
            path = folder / f"{name}.wav"
            path.write_bytes(b"test")
            files.append(path)
            vec = np.zeros(DIMENSIONS, dtype="<f4")
            vec[:len(base)] = base
            results.append((Track.read(path), vec.tobytes(), None))

        def axis(index):
            vec = np.zeros(DIMENSIONS, dtype="<f4")
            vec[index] = 1.0
            return vec

        x, y = axis(3), axis(4)
        boundary_rows = {
            files[0]: (y, x),
            files[1]: (y, y),
            files[2]: (x, y),
        }
        with open_catalog(database, write=True) as conn:
            save_results(conn, results)
            for path, (start_b, end_b) in boundary_rows.items():
                track = Track.read(path)
                conn.execute(
                    "INSERT OR REPLACE INTO track_boundaries VALUES (?, ?, ?, ?, ?)",
                    (track.key, track.mtime_ns, track.size, *encode_boundaries(start_b, end_b)),
                )
            conn.commit()
        self.enterContext(patch("foo_sonic.journey.decoder_binary", return_value=None))
        # Direct mean=1.0, blended=0.5; hop mean=0.5, blended=0.75 (worse than direct).
        progress = []
        route = plan_journey(database, [files[0], files[2]], [1], Path(),
                             auto_max=1, boundary_weight=0.5, report=progress.append)
        self.assertEqual(route, [files[0], files[2]])
        self.assertIn("required cosine similarity 0.600000", progress[-1])

    def test_empty_boundary_cache_skips_endpoint_embedding(self):
        files = self.indexed_tracks(3)
        with patch("foo_sonic.journey.Embedder", side_effect=AssertionError("should not load model")):
            route = plan_journey(self.database, [files[0], files[2]], [1], Path())
        self.assertEqual(route, files)

    def test_zero_boundary_weight_skips_endpoint_embedding(self):
        files = self.indexed_tracks(3)
        edge = np.zeros(DIMENSIONS, dtype="<f4")
        edge[2] = 1.0
        with open_catalog(self.database, write=True) as conn:
            track = Track.read(files[1])
            conn.execute(
                "INSERT OR REPLACE INTO track_boundaries VALUES (?, ?, ?, ?, ?)",
                (track.key, track.mtime_ns, track.size, *encode_boundaries(edge, edge)),
            )
            conn.commit()
        with patch("foo_sonic.journey.Embedder", side_effect=AssertionError("should not load model")):
            route = plan_journey(self.database, [files[0], files[2]], [1], Path(), boundary_weight=0.0)
        self.assertEqual(route, files)

    def test_center_vectors_handles_zero_residuals(self):
        mean = np.zeros(DIMENSIONS, dtype=np.float32)
        mean[0] = 0.9
        other = mean.copy()
        other[1] = 0.4
        with np.errstate(all="raise"):
            zero = center_vectors(mean, mean)
            shifted = center_vectors(np.stack([mean, other]), mean)
        self.assertEqual(float(np.linalg.norm(zero)), 0.0)
        self.assertEqual(float(np.linalg.norm(shifted[0])), 0.0)
        self.assertAlmostEqual(float(np.linalg.norm(shifted[1])), 1.0, places=5)
        self.assertAlmostEqual(float(shifted[1, 1]), 1.0, places=5)

    def test_centering_spreads_anisotropic_catalog_and_supports_toggle(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        database = folder / "anisotropic.sqlite3"
        count = MIN_CENTER_SAMPLES + 16
        files, results, b_rows = [], [], []
        angles = np.linspace(-0.8, 0.8, count)
        for index, angle in enumerate(angles):
            path = folder / f"track_{index:03d}.wav"
            path.write_bytes(b"test")
            files.append(path)
            vec = np.zeros(DIMENSIONS, dtype="<f4")
            vec[0] = 0.95
            vec[1] = 0.30 * np.cos(angle)
            vec[2] = 0.30 * np.sin(angle)
            vec /= np.linalg.norm(vec)
            track = Track.read(path)
            results.append((track, vec.tobytes(), None))
            start_b = np.zeros(DIMENSIONS, dtype="<f4")
            start_b[3] = 0.90
            start_b[4] = 0.40 * np.cos(angle)
            start_b /= np.linalg.norm(start_b)
            end_b = np.zeros(DIMENSIONS, dtype="<f4")
            end_b[5] = 0.90
            end_b[6] = 0.40 * np.sin(angle)
            end_b /= np.linalg.norm(end_b)
            b_rows.append((track.key, track.mtime_ns, track.size, *encode_boundaries(start_b, end_b)))
        with open_catalog(database, write=True) as conn:
            save_results(conn, results)
            conn.executemany("INSERT OR REPLACE INTO track_boundaries VALUES (?, ?, ?, ?, ?)", b_rows)
            conn.commit()
            space = estimate_centering(conn, has_boundaries=True)
        self.assertIsNotNone(space)
        self.assertGreater(float(np.linalg.norm(space.mean)), 0.9)
        self.assertIsNotNone(space.start_mean)
        self.assertIsNotNone(space.end_mean)
        self.assertGreater(float(space.start_mean[3]), 0.8)
        self.assertGreater(float(space.end_mean[5]), 0.8)
        self.enterContext(patch("foo_sonic.journey.decoder_binary", return_value=None))
        centered_report, raw_report = [], []
        centered_route = plan_journey(database, [files[0], files[-1]], [3], Path(),
                                      auto_max=3, report=centered_report.append, center=True)
        raw_route = plan_journey(database, [files[0], files[-1]], [3], Path(),
                                 auto_max=3, report=raw_report.append, center=False)
        self.assertGreaterEqual(len(centered_route), 2)
        self.assertEqual([centered_route[0], centered_route[-1]], [files[0], files[-1]])
        self.assertEqual([raw_route[0], raw_route[-1]], [files[0], files[-1]])
        # Centered similarity is far lower than raw anisotropic similarity.
        self.assertNotEqual(centered_report[0], raw_report[0])
        centered_sim = float(centered_report[0].split()[3].rstrip("."))
        raw_sim = float(raw_report[0].split()[3].rstrip("."))
        self.assertLess(centered_sim, raw_sim)
