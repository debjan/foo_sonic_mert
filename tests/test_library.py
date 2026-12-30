from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np

from foo_sonic.audio import DIMENSIONS
from foo_sonic.catalog import Track, open_catalog, save_results
from foo_sonic.discovery import (
    Recording, TAG_MANIFEST_MIN_MISSING, missing_tag_count, save_recordings, save_tag_manifest,
    seed_tag_manifest,
)
from foo_sonic.foobar_bridge import main as bridge_main
from foo_sonic.library import (
    group_summary, kmeans, one_per_cluster, plan_group_journey, similar_groups, strange_tracks,
    strangeness_scores,
)


def unit(*coordinates):
    vector = np.zeros(DIMENSIONS, dtype="<f4")
    vector[:len(coordinates)] = coordinates
    return (vector / np.linalg.norm(vector)).astype("<f4")


def save_tracks(database, folder, entries):
    files, results = [], []
    for index, (name, vector) in enumerate(entries):
        path = folder / f"{name}.wav"
        path.write_bytes(b"test")
        files.append(path)
        results.append((Track.read(path), np.asarray(vector, dtype="<f4").tobytes(), None))
    with open_catalog(database, write=True) as conn:
        save_results(conn, results)
    return files


def cache_tags(database, records):
    pending = {}
    for path, record in records.items():
        track = Track.read(path)
        pending[track.key] = (track.mtime_ns, track.size, record)
    save_recordings(database, pending)


class LibraryDiscoveryTests(unittest.TestCase):
    def test_kmeans_is_deterministic_and_separates_synthetic_clusters(self):
        rng = np.random.default_rng(7)
        centers = np.eye(4, 16, dtype=np.float32)
        points, truth = [], []
        for cluster, center in enumerate(centers):
            for _ in range(20):
                points.append(center + 0.05 * rng.normal(size=16).astype(np.float32))
                truth.append(cluster)
        points = np.stack(points)
        truth = np.asarray(truth)
        centers_a, labels_a = kmeans(points, 4)
        centers_b, labels_b = kmeans(points, 4)
        np.testing.assert_array_equal(centers_a, centers_b)
        np.testing.assert_array_equal(labels_a, labels_b)
        for cluster in range(4):
            self.assertEqual(len(set(labels_a[truth == cluster])), 1)
        self.assertEqual(len(set(labels_a)), 4)

    def test_one_per_cluster_picks_a_representative_from_each_cluster(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        database = folder / "clusters.sqlite3"
        entries, ideal_paths = [], []
        for cluster in range(4):
            base = np.zeros(DIMENSIONS, dtype="<f4")
            base[cluster] = 1.0
            entries.append((f"c{cluster}_ideal", base))
            for offset in (0.15, -0.15, 0.15, -0.15):
                other = np.zeros(DIMENSIONS, dtype="<f4")
                other[(cluster + 1) % 4] = offset
                entries.append((f"c{cluster}_{len(entries)}", base + other))
        files = save_tracks(database, folder, entries)
        ideal_paths = [str(files[index]) for index in range(0, len(files), 5)]
        picks = one_per_cluster(database, 4, center=False)
        self.assertEqual(len(picks), 4)
        self.assertEqual({pick.path for pick in picks}, set(ideal_paths))
        self.assertEqual([pick.size for pick in picks], [5, 5, 5, 5])
        self.assertEqual(picks, one_per_cluster(database, 4, center=False))
        progress = []
        one_per_cluster(database, 4, center=False, report=progress.append)
        self.assertTrue(progress[0].endswith("(0%)."))
        self.assertTrue(progress[-1].startswith("Index scan 100%"))
        self.assertTrue(any("Clustering" in message and "%" in message for message in progress[1:]))

    def test_strange_scores_rank_an_isolated_track_first(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        database = folder / "strange.sqlite3"
        entries = []
        for axis in range(3):
            base = np.zeros(DIMENSIONS, dtype="<f4")
            base[axis] = 1.0
            for offset in np.linspace(-0.03, 0.03, 8):
                vector = base.copy()
                vector[(axis + 1) % 3] = offset
                entries.append((f"dense_{axis}_{len(entries)}", vector))
        entries.append(("outlier", unit(1.0, 1.0, 1.0)))
        files = save_tracks(database, folder, entries)
        results = strange_tracks(database, 5, reference=100, neighbors=5, center=False)
        self.assertEqual(results[0].path, str(files[-1]))
        self.assertGreater(results[0].strangeness, results[-1].strangeness)
        self.assertLess(results[0].typicality, 0.8)
        self.assertGreater(results[-1].typicality, 0.95)
        self.assertEqual(results, strange_tracks(database, 5, reference=100, neighbors=5, center=False))

    def test_strangeness_scores_compare_against_a_reference_sample(self):
        vectors = np.stack([unit(1.0, 0.0, 0.0), unit(0.99, 0.1, 0.0), unit(0.0, 0.0, 1.0)])
        scores = strangeness_scores(vectors, neighbors=1)
        self.assertEqual(int(np.argmax(scores)), 2)
        reference = np.stack([unit(1.0, 0.0, 0.0)])
        reference_scores = strangeness_scores(vectors, reference, neighbors=1)
        self.assertGreater(reference_scores[2], reference_scores[0])

    def test_album_similarity_and_cohesion_use_cached_tags(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        database = folder / "albums.sqlite3"
        a1, a2, b1, b2, c1, c2 = save_tracks(database, folder, [
            ("a1", unit(1.0, 0.0, 0.0)), ("a2", unit(1.0, 0.0, 0.0)),
            ("b1", unit(0.98, 0.2, 0.0)), ("b2", unit(0.98, 0.2, 0.0)),
            ("c1", unit(0.0, 0.0, 1.0)), ("c2", unit(0.0, 0.0, 1.0)),
        ])
        cache_tags(database, {
            a1: Recording("artist a", "song a1", "album a", duration=180),
            a2: Recording("artist a", "song a2", "album a", duration=180),
            b1: Recording("artist b", "song b1", "album b", duration=180),
            b2: Recording("artist b", "song b2", "album b", duration=180),
            c1: Recording("artist c", "song c1", "album c", duration=180),
            c2: Recording("artist c", "song c2", "album c", duration=180),
        })
        summary = group_summary(database, a1, group_by="album", probe_missing=False)
        self.assertEqual((summary.kind, summary.artist, summary.album, summary.tracks),
                         ("album", "artist a", "album a", 2))
        self.assertAlmostEqual(summary.cohesion, 1.0, places=5)
        matches = similar_groups(database, a1, 5, group_by="album", probe_missing=False)
        self.assertEqual([match.album for match in matches], ["album b", "album c"])
        self.assertGreater(matches[0].score, 0.9)
        self.assertIn(matches[0].path, {str(b1), str(b2)})
        artist_matches = similar_groups(database, a1, 5, group_by="artist", probe_missing=False)
        self.assertEqual([match.artist for match in artist_matches], ["artist b", "artist c"])

    def test_album_search_probes_missing_tags_and_caches_them(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        database = folder / "probe-albums.sqlite3"
        a, b = save_tracks(database, folder, [
            ("a", unit(1.0, 0.0, 0.0)), ("b", unit(0.9, 0.3, 0.0)),
        ])
        records = {
            a: Recording("artist a", "song a", "album a", duration=180),
            b: Recording("artist b", "song b", "album b", duration=180),
        }
        with (patch("foo_sonic.library.decoder_binary", return_value="ffprobe"),
              patch("foo_sonic.discovery.read_recording", side_effect=lambda path, _: records[Path(path)])):
            matches = similar_groups(database, a, 5, probe_missing=True)
        self.assertEqual([match.album for match in matches], ["album b"])
        cached = similar_groups(database, a, 5, probe_missing=False)
        self.assertEqual([match.album for match in cached], ["album b"])

    def test_tag_manifest_seeds_album_discovery_without_probing(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        database = folder / "manifest-albums.sqlite3"
        a, b = save_tracks(database, folder, [
            ("a", unit(1.0, 0.0, 0.0)), ("b", unit(0.9, 0.3, 0.0)),
        ])
        manifest = folder / "tags.txt"
        manifest.write_text(
            "Artist A\tSong A\tAlbum A\t\t\t180\t" + str(a) + "\n"
            "Artist B\tSong B\tAlbum B\t\t\t180\t" + str(b) + "\n"
            "malformed line without fields\n",
            encoding="utf-8",
        )
        self.assertEqual(save_tag_manifest(database, manifest), 2)
        playlist = folder / "albums.m3u8"
        with (patch("foo_sonic.library.decoder_binary", return_value=None),
              patch("foo_sonic.discovery.read_recording", side_effect=AssertionError("probed tags"))):
            with patch("sys.argv", ["foo_sonic.foobar_bridge", "--library-albums",
                                    "--tags-manifest", str(manifest),
                                    str(database), str(a), str(playlist),
                                    str(folder / "albums.log")]):
                bridge_main()
            matches = similar_groups(database, a, 5, probe_missing=True)
        self.assertEqual([match.album for match in matches], ["album b"])
        lines = playlist.read_text(encoding="utf-8-sig").splitlines()
        self.assertEqual(lines, ["#EXTM3U", str(b)])

    def test_tag_manifest_seeding_respects_missing_tag_threshold(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        database = folder / "manifest-threshold.sqlite3"
        few = save_tracks(database, folder, [
            ("a", unit(1.0, 0.0, 0.0)), ("b", unit(0.9, 0.3, 0.0)),
        ])
        manifest = folder / "tags.txt"
        manifest.write_text("".join(
            f"Artist {index}\tSong {index}\tAlbum {index}\t\t\t180\t{path}\n"
            for index, path in enumerate(few)
        ), encoding="utf-8")
        self.assertEqual(missing_tag_count(database), 2)
        self.assertEqual(seed_tag_manifest(database, manifest), 0)
        with open_catalog(database) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM track_tags").fetchone()[0], 0)

        many = save_tracks(database, folder, [
            (f"track{index}", unit(1.0, index * 0.01, 0.0))
            for index in range(TAG_MANIFEST_MIN_MISSING + 1)
        ])
        paths = [*few, *many]
        manifest.write_text("".join(
            f"Artist {index}\tSong {index}\tAlbum {index}\t\t\t180\t{path}\n"
            for index, path in enumerate(paths)
        ), encoding="utf-8")
        self.assertGreater(missing_tag_count(database), TAG_MANIFEST_MIN_MISSING)
        self.assertEqual(seed_tag_manifest(database, manifest), len(paths))
        self.assertEqual(seed_tag_manifest(database, manifest), 0)
        self.assertEqual(save_tag_manifest(database, manifest), 0)
        with open_catalog(database) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM track_tags").fetchone()[0], len(paths))

    def _manifest_tracks(self, folder, database):
        count = TAG_MANIFEST_MIN_MISSING + 1
        files = save_tracks(database, folder, [
            (f"track{index}", unit(np.cos(index * 0.02), np.sin(index * 0.02)))
            for index in range(count)
        ])
        manifest = folder / "tags.txt"
        manifest.write_text("".join(
            f"Artist {index}\tSong {index}\tAlbum {index}\t\t\t180\t{path}\n"
            for index, path in enumerate(files)
        ), encoding="utf-8")
        return files, manifest

    def test_bridge_discovery_uses_media_library_tags(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        database = folder / "manifest-discovery.sqlite3"
        files, manifest = self._manifest_tracks(folder, database)
        playlist = folder / "discovery.m3u8"
        with (patch("foo_sonic.discovery.decoder_binary", return_value="ffprobe"),
              patch("foo_sonic.discovery.read_recording", side_effect=AssertionError("probed tags")),
              patch("sys.argv", ["foo_sonic.foobar_bridge", "--discover",
                                 "--tags-manifest", str(manifest),
                                 str(database), str(files[0]), str(playlist),
                                 str(folder / "discovery.log")])):
            bridge_main()
        lines = playlist.read_text(encoding="utf-8-sig").splitlines()
        self.assertEqual(lines[0], "#EXTM3U")
        self.assertEqual(len(lines) - 1, 20)
        self.assertTrue(set(lines[1:]).issubset({str(path) for path in files}))

    def test_bridge_discovery_probes_tracks_missing_from_manifest(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        database = folder / "manifest-fallback.sqlite3"
        files, manifest = self._manifest_tracks(folder, database)
        manifest.write_text("".join(manifest.read_text(encoding="utf-8").splitlines(keepends=True)[:-1]),
                            encoding="utf-8")
        probed = []
        missing = files[-1]

        def probe(path, ffprobe):
            probed.append(Path(path))
            return Recording("Artist missing", "Song missing", "Album missing", duration=180)

        playlist = folder / "fallback.m3u8"
        with (patch("foo_sonic.discovery.decoder_binary", return_value="ffprobe"),
              patch("foo_sonic.discovery.read_recording", side_effect=probe),
              patch("sys.argv", ["foo_sonic.foobar_bridge", "--discover",
                                 "--tags-manifest", str(manifest),
                                 str(database), str(files[0]), str(playlist),
                                 str(folder / "fallback.log")])):
            bridge_main()
        self.assertIn(missing, probed)
        lines = playlist.read_text(encoding="utf-8-sig").splitlines()
        self.assertEqual(lines[0], "#EXTM3U")
        self.assertGreater(len(lines), 1)

    def test_bridge_journey_uses_media_library_tags(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        database = folder / "manifest-journey.sqlite3"
        files, manifest = self._manifest_tracks(folder, database)
        plan = folder / "journey.txt"
        plan.write_text(f"1\t{files[0]}\n0\t{files[-1]}\n", encoding="utf-8")
        playlist = folder / "journey.m3u8"
        with (patch("foo_sonic.journey.audio_tags", side_effect=AssertionError("probed tags")),
              patch("sys.argv", ["foo_sonic.foobar_bridge", "--journey-plan",
                                 "--tags-manifest", str(manifest),
                                 str(database), str(plan), str(playlist),
                                 str(folder / "journey.log")])):
            bridge_main()
        lines = playlist.read_text(encoding="utf-8-sig").splitlines()
        self.assertEqual(lines[0], "#EXTM3U")
        self.assertEqual(len(lines), 4)
        self.assertEqual(lines[1], str(files[0]))
        self.assertEqual(lines[-1], str(files[-1]))

    def test_library_bridge_actions_write_playlists(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        database = folder / "bridge-actions.sqlite3"
        files = save_tracks(database, folder, [
            ("c0", unit(1.0, 0.0, 0.0)), ("c0b", unit(0.99, 0.1, 0.0)),
            ("c1", unit(0.0, 1.0, 0.0)), ("c1b", unit(0.1, 0.99, 0.0)),
            ("c2", unit(0.0, 0.0, 1.0)), ("outlier", unit(1.0, 1.0, 1.0)),
        ])
        clusters = folder / "clusters.m3u8"
        strange = folder / "strange.m3u8"
        with patch("sys.argv", ["foo_sonic.foobar_bridge", "--library-clusters", "--limit", "3",
                                str(database), str(folder / "unused.txt"), str(clusters),
                                str(folder / "clusters.log")]):
            bridge_main()
        lines = clusters.read_text(encoding="utf-8-sig").splitlines()
        self.assertEqual(lines[0], "#EXTM3U")
        self.assertEqual(len(lines[1:]), 3)
        self.assertTrue(set(lines[1:]).issubset({str(path) for path in files}))
        with patch("sys.argv", ["foo_sonic.foobar_bridge", "--library-strange", "--limit", "1",
                                str(database), str(folder / "unused.txt"), str(strange),
                                str(folder / "strange.log")]):
            bridge_main()
        lines = strange.read_text(encoding="utf-8-sig").splitlines()
        self.assertEqual(lines[0], "#EXTM3U")
        self.assertEqual(len(lines[1:]), 1)
        self.assertIn(lines[1], {str(path) for path in files})

    def test_group_journey_bridges_two_groups_with_intermediate_tracks(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        database = folder / "bridge.sqlite3"
        angles = [0.02, 0.0, 0.4, 0.7, 1.0, 1.55, np.pi / 2]
        files = save_tracks(database, folder, [
            (f"track_{index}", unit(np.cos(angle), np.sin(angle)))
            for index, angle in enumerate(angles)
        ])
        source, destination = files[:2], files[-2:]
        middle = set(files[2:-2])
        self.enterContext(patch("foo_sonic.library.decoder_binary", return_value=None))
        self.enterContext(patch("foo_sonic.journey.decoder_binary", return_value=None))
        route = plan_group_journey(database, source, destination, 2, center=False, use_boundaries=False)
        self.assertEqual(len(route), 4)
        self.assertIn(route[0], source)
        self.assertIn(route[-1], destination)
        self.assertTrue(set(route[1:-1]).issubset(middle))
        self.assertNotEqual(route[1], route[2])
        direct = plan_group_journey(database, source, destination, 0, center=False)
        self.assertEqual(len(direct), 2)
        self.assertIn(direct[0], source)
        self.assertIn(direct[1], destination)
        with self.assertRaisesRegex(ValueError, "Choose at least one track"):
            plan_group_journey(database, [], destination, 1, center=False)
