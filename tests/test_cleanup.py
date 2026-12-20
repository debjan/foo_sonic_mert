from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np

from foo_sonic_mert.audio import DIMENSIONS, SilentTrack
from foo_sonic_mert.catalog import Track, catalogue_counts, lookup, open_catalog, save_results
from foo_sonic_mert.cleanup import apply_cleanup, preview_cleanup


class CleanupTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.database = self.root / "index.sqlite3"
        self.album = self.root / "Album"
        self.album.mkdir()
        self.vector = np.ones(DIMENSIONS, dtype="<f4").tobytes()
        self.plan = self.root / "plan.txt"
        self.summary = self.root / "preview.txt"
        self.result = self.root / "result.txt"

    def add(self, folder, name, state=None):
        path = folder / name
        path.write_bytes(b"fixture")
        track = Track.read(path)
        with open_catalog(self.database, write=True) as db:
            save_results(db, [(track, self.vector if state is None else None, state)])
        return track

    def test_only_confirmed_missing_paths_are_removed(self):
        witness = self.add(self.album, "01. Présent.opus")
        stale = [
            self.add(self.album, "Présent.mp3", "previous error"),
            self.add(self.album, "Old silent.wav", SilentTrack()),
            self.add(self.album, "Old sound.wav"),
        ]
        for track in stale:
            track.path.unlink()
        keep = self.add(self.album, "Unreadable.mp3", "present error")
        detached = self.root / "Offline"
        detached.mkdir()
        self.add(detached, "Track.wav")
        detached.rename(self.root / "Disconnected")
        unverified = self.root / "Unverified"
        unverified.mkdir()
        self.add(unverified, "No sibling.wav").path.unlink()

        with open_catalog(self.database) as db:
            original = catalogue_counts(db)
        preview_cleanup(self.database, self.summary, self.plan)
        self.assertEqual(self.summary.read_text().split(), ["7", "3", "2"])
        self.assertCountEqual(
            [line.split("\t")[0] for line in self.plan.read_text(encoding="utf-8").splitlines()],
            [str(track.path) for track in stale],
        )
        with open_catalog(self.database) as db:
            self.assertEqual(catalogue_counts(db), original)
        apply_cleanup(self.database, self.result, self.plan)
        self.assertEqual(self.result.read_text().split(), ["3", "0"])
        with open_catalog(self.database) as db:
            self.assertEqual(catalogue_counts(db), (3, 1, 0))
            self.assertEqual(lookup(db, witness.key)[2], self.vector)
            self.assertEqual(lookup(db, keep.key)[3], "present error")

    def test_disconnect_between_preview_and_confirmation_keeps_entries(self):
        self.add(self.album, "Witness.wav")
        lost = self.add(self.album, "Missing.wav")
        lost.path.unlink()
        preview_cleanup(self.database, self.summary, self.plan)
        self.assertEqual(self.summary.read_text().split(), ["2", "1", "0"])
        with patch("foo_sonic_mert.cleanup.local_drive", return_value=False):
            apply_cleanup(self.database, self.result, self.plan)
        self.assertEqual(self.result.read_text().split(), ["0", "1"])
        with open_catalog(self.database) as db:
            self.assertEqual(catalogue_counts(db), (2, 0, 0))

    def test_reappearing_file_changed_row_and_replaced_directory_are_kept(self):
        witness = self.add(self.album, "Witness.wav")
        lost = self.add(self.album, "Missing.wav")
        changed = self.add(self.album, "Changed.wav")
        for track in (lost, changed):
            track.path.unlink()
        elsewhere = self.root / "Other"
        elsewhere.mkdir()
        self.add(elsewhere, "Witness.wav")
        replaced = self.add(elsewhere, "Missing.wav")
        replaced.path.unlink()
        preview_cleanup(self.database, self.summary, self.plan)
        self.assertEqual(self.summary.read_text().split(), ["5", "3", "0"])
        lost.path.write_bytes(b"back on disk")
        elsewhere.rename(self.root / "Other moved")
        elsewhere.mkdir()
        other_witness = self.root / "Other moved" / "Witness.wav"
        other_witness.rename(elsewhere / "Witness.wav")
        with open_catalog(self.database, write=True) as db, db:
            db.execute("UPDATE tracks SET mtime_ns = mtime_ns + 1 WHERE path_key = ?", (changed.key,))
        apply_cleanup(self.database, self.result, self.plan)
        self.assertEqual(self.result.read_text().split(), ["0", "3"])
        with open_catalog(self.database) as db:
            self.assertEqual(catalogue_counts(db), (5, 0, 0))
            self.assertEqual(lookup(db, witness.key)[2], self.vector)
