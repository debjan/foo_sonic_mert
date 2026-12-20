from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np

from foo_sonic_mert.audio import DIMENSIONS, SilentTrack, TrackError
from foo_sonic_mert.catalog import Track, catalogue_counts, index_paths, lookup, open_catalog, save_results
from foo_sonic_mert.foobar_bridge import index_status, main, retry_failed


class IndexMaintenanceTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.database = self.root / "index.sqlite3"
        self.vector = np.ones(DIMENSIONS, dtype="<f4")

    def track(self, name):
        path = self.root / name
        path.write_bytes(b"audio")
        return Track.read(path)

    def test_foobar_index_and_retry_forward_the_selected_worker_count(self):
        new, failed = self.track("new.wav"), self.track("failed.wav")
        with open_catalog(self.database, write=True) as conn:
            save_results(conn, [(failed, None, "old error")])
        manifest = self.root / "library.txt"
        manifest.write_text(f"{new.path}\n{failed.path}\n", encoding="utf-8")
        log = self.root / "backend.log"
        with patch("foo_sonic_mert.audio.Embedder") as embedder, patch(
            "foo_sonic_mert.catalog.index_paths", wraps=index_paths,
        ) as run:
            embedder.return_value.embed.return_value = self.vector
            embedder.return_value.provider = "CUDAExecutionProvider"
            for action, workers in (("--index", 1), ("--retry-failed", 2)):
                with self.subTest(action=action):
                    output = self.root / f"{action}.txt"
                    args = ["foobar_bridge", action, "--workers", str(workers),
                            str(self.database), str(manifest), str(output), str(log)]
                    with patch("sys.argv", args):
                        main()
                    self.assertEqual(run.call_args.kwargs["workers"], workers)
                    self.assertIn("Analysis device CUDA",
                                  log.read_text(encoding="utf-8").splitlines())
        with open_catalog(self.database) as conn:
            self.assertEqual(catalogue_counts(conn), (2, 0, 0))

    def test_status_matches_unique_library_paths_and_lists_available_errors(self):
        indexed = self.track("déjà.wav")
        unavailable = self.track("unavailable.wav")
        failed = self.track("failed.wav")
        silent = self.track("silent.wav")
        pending = self.track("pending.wav")
        with open_catalog(self.database, write=True) as conn:
            save_results(conn, [(indexed, self.vector.tobytes(), None),
                                (unavailable, None, "bad\tmetadata\ninvalid"),
                                (failed, None, "failed to decode"), (silent, None, SilentTrack())])
        unavailable.path.unlink()
        manifest = self.root / "library.txt"
        manifest.write_text(f"{indexed.path}\n{failed.path}\n{silent.path}\n{pending.path}\n{pending.path}\nstream.url\n",
                            encoding="utf-8")
        output = self.root / "status.txt"
        index_status(self.database, manifest, output)
        self.assertEqual(output.read_text(encoding="utf-8").splitlines(), [
            "1 1 2 1 1 1 1 2 1 1 0 1",
            f"0\t{unavailable.path}\tbad metadata invalid",
            f"1\t{failed.path}\tfailed to decode",
        ])
        exported = self.root / "status-with-unindexed.txt"
        args = ["foobar_bridge", "--index-status", "--include-unindexed", str(self.database), str(manifest),
                str(exported), str(self.root / "status.log")]
        with patch("sys.argv", args):
            main()
        self.assertEqual(exported.read_text(encoding="utf-8").splitlines(),
                         output.read_text(encoding="utf-8").splitlines() + [str(pending.path)])

        missing_db = self.root / "missing.sqlite3"
        empty = self.root / "empty.txt"
        index_status(missing_db, manifest, empty)
        self.assertEqual(empty.read_text(encoding="utf-8").splitlines(), ["0 0 0 0 0 4 1 0 0 0 0 0"])
        all_new = self.root / "status-without-index.txt"
        index_status(missing_db, manifest, all_new, include_unindexed=True)
        header, *paths = all_new.read_text(encoding="utf-8").splitlines()
        self.assertEqual(header, "0 0 0 0 0 4 1 0 0 0 0 0")
        self.assertCountEqual(paths, [str(track.path) for track in (indexed, failed, silent, pending)])
        self.assertFalse(missing_db.exists())

    def test_retry_targets_errors_preserves_successes_and_leaves_missing_paths_for_later(self):
        healthy, repaired, failed, unavailable = (self.track(f"{name}.wav")
                                                   for name in ("healthy", "repaired", "failed", "unavailable"))
        with open_catalog(self.database, write=True) as conn:
            save_results(conn, [(healthy, self.vector.tobytes(), None),
                                (repaired, None, "old error"), (failed, None, "old error"),
                                (unavailable, None, "old error")])
        unavailable.path.unlink()
        healthy.path.write_bytes(b"changed after indexing")

        def embed(path):
            if path == failed.path:
                raise TrackError("new decoder error")
            return self.vector

        output = self.root / "retry.txt"
        with patch("foo_sonic_mert.audio.Embedder") as model:
            model.return_value.embed.side_effect = embed
            retry_failed(self.database, output)
            self.assertCountEqual([call.args[0] for call in model.return_value.embed.call_args_list],
                                  [repaired.path, failed.path])
        self.assertEqual(output.read_text(encoding="ascii").strip(), "3 1 1 1 0 0")
        with open_catalog(self.database) as conn:
            self.assertEqual(lookup(conn, healthy.key), (healthy.mtime_ns, healthy.size, self.vector.tobytes(), None))
            self.assertIsNone(lookup(conn, repaired.key)[3])
            self.assertEqual(lookup(conn, failed.key)[3], "new decoder error")
            self.assertEqual(lookup(conn, unavailable.key)[3], "old error")

    def test_retry_cannot_replace_a_concurrently_recovered_row_or_add_a_new_one(self):
        repaired, unrelated = self.track("recovered.wav"), self.track("other.wav")
        with open_catalog(self.database, write=True) as conn:
            save_results(conn, [(repaired, self.vector.tobytes(), None)])
            repaired.path.write_bytes(b"changed")
            self.assertEqual(save_results(conn, [(Track.read(repaired.path), None, "late result"),
                                                 (unrelated, None, SilentTrack())], only_errors=True), (0, 0, 2, 0))
            self.assertIsNone(lookup(conn, repaired.key)[3])
            self.assertIsNone(lookup(conn, unrelated.key))

    def test_bridge_index_computes_boundaries_when_enabled(self):
        from foo_sonic_mert.catalog import encode_boundaries, lookup_boundaries

        existing = self.track("existing.wav")
        new = self.track("new.wav")
        edge = np.ones(DIMENSIONS, dtype="<f4") / np.sqrt(DIMENSIONS)
        with open_catalog(self.database, write=True) as conn:
            save_results(conn, [(existing, self.vector.tobytes(), None)])
        manifest = self.root / "library.txt"
        manifest.write_text(f"{existing.path}\n{new.path}\n", encoding="utf-8")
        output = self.root / "boundaries-index.txt"
        log = self.root / "boundaries-index.log"
        args = ["foobar_bridge", "--index", "--boundaries", "--workers", "2", str(self.database),
                str(manifest), str(output), str(log)]
        with patch("foo_sonic_mert.audio.Embedder") as model, patch("sys.argv", args):
            model.return_value.embed.return_value = self.vector
            model.return_value.embed_boundaries.return_value = (edge, edge)
            model.return_value.embed_with_boundaries.return_value = (self.vector, edge, edge)
            model.return_value.provider = "CPUExecutionProvider"
            main()
        self.assertEqual(output.read_text(encoding="ascii").strip(), "2 1 1 0 0 0 0 0")
        expected = encode_boundaries(edge, edge)
        with open_catalog(self.database) as conn:
            for track in (existing, new):
                self.assertEqual(lookup_boundaries(conn, track.key, track.mtime_ns, track.size),
                                 expected)

    def test_bridge_backfills_missing_boundaries(self):
        from foo_sonic_mert.catalog import encode_boundaries, lookup_boundaries
        track = self.track("boundary.wav")
        with open_catalog(self.database, write=True) as conn:
            save_results(conn, [(track, self.vector.tobytes(), None)])
        edge = np.ones(DIMENSIONS, dtype="<f4") / np.sqrt(DIMENSIONS)
        output = self.root / "backfill.txt"
        log = self.root / "backfill.log"
        args = ["foobar_bridge", "--backfill-boundaries", str(self.database),
                str(self.root / "unused-input.txt"), str(output), str(log)]
        with (patch("foo_sonic_mert.audio.Embedder") as model,
              patch("foo_sonic_mert.catalog.require_model_pipeline"),
              patch("sys.argv", args)):
            model.return_value.embed_boundaries.return_value = (edge, edge)
            model.return_value.provider = "CPUExecutionProvider"
            main()
        self.assertEqual(output.read_text(encoding="ascii").strip(), "1 1 0")
        with open_catalog(self.database) as conn:
            self.assertEqual(lookup_boundaries(conn, track.key, track.mtime_ns, track.size),
                             encode_boundaries(edge, edge))

    def test_silence_replaces_an_old_error_and_is_reused_until_the_file_changes(self):
        track = self.track("silent.wav")
        with open_catalog(self.database, write=True) as conn:
            save_results(conn, [(track, None, "old error")])
        output = self.root / "retry.txt"
        with patch("foo_sonic_mert.audio.Embedder") as model:
            model.return_value.embed.side_effect = SilentTrack()
            retry_failed(self.database, output)
            self.assertEqual(output.read_text(encoding="ascii").strip(), "1 0 0 0 0 1")
            model.return_value.embed.reset_mock(side_effect=True, return_value=True)
            model.return_value.embed.return_value = self.vector
            with open_catalog(self.database, write=True) as conn:
                self.assertEqual(catalogue_counts(conn), (0, 0, 1))
                cached = index_paths(conn, [track.path], model.return_value, 1, False)
                self.assertEqual(cached["unchanged"], 1)
                model.return_value.embed.assert_not_called()
                track.path.write_bytes(b"edited sound")
                changed = index_paths(conn, [track.path], model.return_value, 1, False)
                self.assertEqual(changed["indexed"], 1)
                self.assertEqual(catalogue_counts(conn), (1, 0, 0))
