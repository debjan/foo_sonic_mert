from pathlib import Path
from subprocess import CompletedProcess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np

from foo_sonic.audio import DIMENSIONS
from foo_sonic.catalog import Track, open_catalog, save_results
from foo_sonic.foobar_bridge import journey_plan
from foo_sonic.journey import audio_tags, find_journey, plan_journey, song_key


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
        second = '{"format":{"tags":{"artist":"Blue Öyster Cult","title":"Dominance And Submission"}}}'.encode("utf-8")
        with patch("foo_sonic.journey.subprocess.run", side_effect=[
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
                    options = dict(auto_max=auto_max, maximum=60, duration_file=duration_file)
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
        first, long, candidate, unknown, last = self.indexed_tracks(5)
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
