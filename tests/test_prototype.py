import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
import wave
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from foo_sonic import audio
from foo_sonic.__main__ import find_similar, seed_query
from foo_sonic.foobar_bridge import read_seed_manifest
from foo_sonic.audio import (
    CLIP_SECONDS, DEFAULT_MODEL, DIMENSIONS, MIN_SAMPLES, SAMPLE_RATE, Decoder, TrackError,
    analysis_ranges, audible_clips, boundary_ranges, clip_ranges, normalize_waveform, read_pcm,
    SilentTrack, verify_model, wave_batch,
)
from foo_sonic.catalog import (
    Track, embedding_batches, index, lookup, neighbors, open_catalog, require_model_pipeline,
    sample_embedding_rows, save_results,
)


MODEL = DEFAULT_MODEL.absolute()


def unit_vector(dimension=0):
    vector = np.zeros(DIMENSIONS, dtype="<f4")
    vector[dimension] = 1
    return vector


def axis_vector(*components):
    vector = np.zeros(DIMENSIONS, dtype="<f4")
    vector[:len(components)] = components
    return vector


def create_wav(path, pitch, seconds=4):
    time = np.arange(seconds * SAMPLE_RATE, dtype=np.float64) / SAMPLE_RATE
    samples = np.sin(2 * np.pi * pitch * time) + 0.3 * np.sin(4 * np.pi * pitch * time)
    samples *= 0.4 * (0.8 + 0.2 * np.cos(2 * np.pi * 2 * time))
    with wave.open(str(path), "wb") as output:
        output.setparams((1, 2, SAMPLE_RATE, 0, "NONE", ""))
        output.writeframes((samples * 32767).astype("<i2").tobytes())


class AudioTests(unittest.TestCase):
    def test_mp3_retry_reprobes_and_discards_partial_automatic_audio(self):
        path = Path("misdetected.MP3")
        samples = np.ones(10, dtype="<f4").tobytes()

        def decode(command):
            if command[0] == "ffprobe":
                if command[-3:-1] == ["-f", "mp3"]:
                    return b'{"format":{"duration":"10"}}'
                return b'{"format":{"duration":"100"}}'
            if command[command.index("-i") - 2:command.index("-i")] == ["-f", "mp3"]:
                self.assertEqual(command[command.index("-ss") + 1], "0.000000")
                return samples
            if "17.500000" in command:
                return bytes(len(samples))
            raise TrackError("Header missing")

        with patch("foo_sonic.audio.shutil.which", side_effect=lambda name: name):
            with patch("foo_sonic.audio.run_decoder", side_effect=decode) as run:
                clips = Decoder().clips(path)
        self.assertEqual(run.call_count, 5)
        self.assertEqual(len(clips), 1)
        np.testing.assert_array_equal(clips[0], np.ones(10, dtype="<f4"))

    def test_clip_ranges(self):
        self.assertEqual(clip_ranges(None), [(0, 15)])
        self.assertEqual(clip_ranges(12), [(0, 15)])
        self.assertEqual(clip_ranges(100), [(17.5, 5), (47.5, 5), (77.5, 5)])
        self.assertEqual(boundary_ranges(None), [(0, 5)])
        self.assertEqual(boundary_ranges(4), [(0, 5)])
        self.assertEqual(boundary_ranges(100), [(0, 5), (95.0, 5)])
        self.assertEqual(analysis_ranges(12), ([(0, 15)], 1))
        self.assertEqual(analysis_ranges(100), ([(17.5, 5), (47.5, 5), (77.5, 5), (0, 5), (95.0, 5)], 3))

    def test_waveform_normalization_and_padding(self):
        first = np.linspace(-1, 1, SAMPLE_RATE * 2, dtype=np.float32)
        second = np.sin(np.arange(SAMPLE_RATE // 2, dtype=np.float32) * 0.1)
        values, mask = wave_batch([first, second])
        self.assertEqual(values.shape, (2, first.size))
        self.assertEqual(values.dtype, np.float32)
        self.assertEqual(mask.shape, values.shape)
        self.assertEqual(mask.dtype, np.float32)
        self.assertAlmostEqual(float(values[0].mean()), 0.0, places=5)
        self.assertAlmostEqual(float(values[0].std()), 1.0, places=5)
        np.testing.assert_array_equal(mask[0], np.ones(first.size, dtype=np.float32))
        self.assertTrue(np.all(mask[1, :second.size] == 1))
        self.assertFalse(np.any(mask[1, second.size:]))
        self.assertFalse(np.any(values[1, second.size:]))
        self.assertAlmostEqual(float(values[1, :second.size].mean()), 0.0, places=5)
        self.assertAlmostEqual(float(values[1, :second.size].std()), 1.0, places=5)

    def test_tiny_clips_are_padded_to_the_model_minimum(self):
        clip = np.arange(10, dtype=np.float32)
        values, mask = wave_batch([clip])
        self.assertEqual(values.shape, (1, MIN_SAMPLES))
        self.assertEqual(mask.shape, (1, MIN_SAMPLES))
        np.testing.assert_array_equal(normalize_waveform(clip), values[0, :10])
        self.assertTrue(np.all(mask[0] == 1))
        self.assertFalse(np.any(values[0, 10:]))

    def test_unverified_weights_are_rejected(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "model.onnx"
            path.write_bytes(b"invalid")
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                verify_model(path)
            with self.assertRaisesRegex(ValueError, "Model missing"):
                verify_model(Path(directory) / "absent.onnx")

    def test_known_model_variants_are_accepted_with_distinct_pipelines(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "model.onnx"
            path.write_bytes(b"variant")
            self.assertEqual(audio.MODEL_VARIANTS[audio.MODEL_SHA256], "fp32")
            self.assertEqual(set(audio.MODEL_VARIANTS.values()), {"fp32", "int8", "fp16"})
            self.assertEqual(len(audio.KNOWN_PIPELINE_IDS), 3)
            try:
                for digest in audio.MODEL_VARIANTS:
                    audio._DIGESTS.clear()
                    fake = SimpleNamespace(hexdigest=lambda digest=digest: digest)
                    with patch.object(audio.hashlib, "file_digest", return_value=fake):
                        self.assertEqual(audio.verify_model(path), path)
                        self.assertEqual(audio.model_pipeline_id(path),
                                         f"{audio.PIPELINE_PREFIX}:{digest}")
                    self.assertEqual(audio.model_pipeline_id(path),
                                     f"{audio.PIPELINE_PREFIX}:{digest}")
            finally:
                audio._DIGESTS.clear()


class CatalogueTests(unittest.TestCase):
    def setUp(self):
        temporary = self.enterContext(TemporaryDirectory())
        self.folder = Path(temporary)
        self.database = self.folder / "test.sqlite3"

    def audio_file(self, name):
        path = self.folder / name
        path.write_bytes(b"test")
        return Track.read(path)

    def test_top_twenty_across_batches(self):
        seed = self.audio_file("référence.wav")
        data = [(seed, unit_vector().tobytes(), None)]
        expected = []
        for number in range(25):
            file = self.audio_file(f"titre {number:02d}.wav")
            radians = (26 - number) / 20
            vector = np.zeros(DIMENSIONS, dtype="<f4")
            vector[:2] = [np.cos(radians), np.sin(radians)]
            data.append((file, vector.tobytes(), None))
            expected.insert(0, str(file.path))
        data.append((self.audio_file("cassé.wav"), None, "invalid audio"))
        with open_catalog(self.database, write=True) as conn:
            self.assertEqual(save_results(conn, data), (26, 1, 0, 0))
        progress = []
        with open_catalog(self.database) as conn, patch("foo_sonic.catalog.SEARCH_BATCH_SIZE", 7):
            conn.execute("BEGIN")
            results = neighbors(conn, unit_vector(), seed.key, 20, report=progress.append)
        self.assertEqual([result.path for result in results], expected[:20])
        self.assertTrue(all(a.score > b.score for a, b in zip(results, results[1:])))
        self.assertEqual(progress, [
            "Index scan 0% (0/25 candidates examined).",
            "Index scan 28% (7/25 candidates examined).",
            "Index scan 56% (14/25 candidates examined).",
            "Index scan 84% (21/25 candidates examined).",
            "Index scan 100% (25/25 candidates examined).",
        ])

    def test_sample_embedding_rows_spreads_across_the_primary_key_range(self):
        entries = [
            (self.audio_file(f"sample {index}.wav"), unit_vector(index % 3).tobytes(), None)
            for index in range(10)
        ]
        with open_catalog(self.database, write=True) as conn:
            save_results(conn, entries)
        with open_catalog(self.database) as conn:
            self.assertEqual([row[0] for row in sample_embedding_rows(conn, 4)], [1, 4, 7, 10])
            self.assertEqual(len(sample_embedding_rows(conn, 20)), 10)
            self.assertEqual(sample_embedding_rows(conn, 0), [])

    def test_embedding_batches_fast_count_reports_complete_scan_with_failed_rows(self):
        entries = [
            (self.audio_file(f"batch {index}.wav"), unit_vector(index).tobytes(), None)
            for index in range(3)
        ]
        entries.append((self.audio_file("batch failed.wav"), None, "invalid audio"))
        with open_catalog(self.database, write=True) as conn:
            self.assertEqual(save_results(conn, entries), (3, 1, 0, 0))
        progress = []
        selection = "FROM tracks t WHERE t.embedding IS NOT NULL ORDER BY t.id"
        with open_catalog(self.database) as conn, patch("foo_sonic.catalog.SEARCH_BATCH_SIZE", 2):
            conn.execute("BEGIN")
            batches = list(embedding_batches(conn, selection, report=progress.append, fast_count=True))
        self.assertEqual(sum(len(batch) for batch in batches), 3)
        self.assertEqual(progress[0], "Index scan 0% (0/4 candidates examined).")
        self.assertEqual(progress[-1], "Index scan 100% (3/3 candidates examined).")

    def test_similarity_filter_ranks_only_allowed_paths_and_refills_unavailable_results(self):
        seed, excluded, missing, first, second, third, unindexed = [
            self.audio_file(name + ".wav")
            for name in ("seed", "outside the filter", "missing", "premier", "deuxième", "troisième", "unindexed")
        ]
        entries = [(track, unit_vector().tobytes(), None)
                   for track in (seed, excluded, missing, first, second, third)]
        with open_catalog(self.database, write=True) as conn:
            save_results(conn, entries)
        missing.path.unlink()
        manifest = self.folder / "matching-library.txt"
        manifest.write_text("\n".join(str(track.path)
                                      for track in (third, first, missing, seed, second, second, unindexed)),
                            encoding="utf-8")
        with patch("foo_sonic.catalog.SEARCH_BATCH_SIZE", 2):
            matches = find_similar(self.database, seed.path, MODEL, 2, candidate_paths=manifest)
        self.assertEqual([Path(match.path) for match in matches], [first.path, second.path])
        manifest.write_text("", encoding="utf-8")
        self.assertEqual(find_similar(self.database, seed.path, MODEL, 2, candidate_paths=manifest), [])

    def test_centroid_query_ranks_combined_seeds_and_excludes_all_seeds(self):
        first_seed, second_seed, near, side = [
            self.audio_file(name) for name in ("first seed.wav", "second seed.wav", "near.wav", "side.wav")
        ]
        near_vec = (axis_vector(1.0, 1.0) / np.sqrt(2)).astype("<f4")
        with open_catalog(self.database, write=True) as conn:
            save_results(conn, [
                (first_seed, axis_vector(1.0, 0.0).tobytes(), None),
                (second_seed, axis_vector(0.0, 1.0).tobytes(), None),
                (near, near_vec.tobytes(), None),
                (side, axis_vector(1.0, 0.0).tobytes(), None),
            ])
        matches = find_similar(self.database, [first_seed.path, second_seed.path], MODEL, 2)
        self.assertEqual([Path(match.path) for match in matches], [near.path, side.path])
        self.assertAlmostEqual(matches[0].score, 1.0, places=5)
        self.assertNotIn(first_seed.path, [Path(match.path) for match in matches])
        self.assertNotIn(second_seed.path, [Path(match.path) for match in matches])

    def test_rocchio_query_subtracts_the_disliked_centroid(self):
        liked, disliked, target, good, bad = [
            self.audio_file(name) for name in ("liked.wav", "disliked.wav", "target.wav", "good.wav", "bad.wav")
        ]
        diagonal = (axis_vector(1.0, -1.0) / np.sqrt(2)).astype("<f4")
        with open_catalog(self.database, write=True) as conn:
            save_results(conn, [
                (liked, axis_vector(1.0, 0.0).tobytes(), None),
                (disliked, axis_vector(0.0, 1.0).tobytes(), None),
                (target, diagonal.tobytes(), None),
                (good, axis_vector(1.0, 0.0).tobytes(), None),
                (bad, axis_vector(0.0, 1.0).tobytes(), None),
            ])
        query = seed_query([axis_vector(1.0, 0.0)], [axis_vector(0.0, 1.0)])
        expected = axis_vector(1 / np.sqrt(2), -1 / np.sqrt(2))
        np.testing.assert_allclose(query, expected, rtol=1e-6, atol=1e-6)
        matches = find_similar(self.database, [liked.path], MODEL, 3, dislikes=[disliked.path])
        self.assertEqual([Path(match.path) for match in matches], [target.path, good.path, bad.path])
        self.assertGreater(matches[0].score, matches[1].score)
        self.assertLess(matches[2].score, 0)
        with self.assertRaisesRegex(ValueError, "cancel each other out"):
            seed_query([axis_vector(1.0, 0.0)], [axis_vector(1.0, 0.0)])

    def test_bridge_reads_like_and_dislike_seed_manifest(self):
        liked, disliked, target, other = [
            self.audio_file(name) for name in ("liked.wav", "disliked.wav", "target.wav", "other.wav")
        ]
        diagonal = (axis_vector(1.0, -1.0) / np.sqrt(2)).astype("<f4")
        with open_catalog(self.database, write=True) as conn:
            save_results(conn, [
                (liked, axis_vector(1.0, 0.0).tobytes(), None),
                (disliked, axis_vector(0.0, 1.0).tobytes(), None),
                (target, diagonal.tobytes(), None),
                (other, axis_vector(0.0, 1.0).tobytes(), None),
            ])
        manifest = self.folder / "seeds.txt"
        manifest.write_text(f"+\t{liked.path}\n-\t{disliked.path}\n", encoding="utf-8")
        self.assertEqual(read_seed_manifest(manifest), ([liked.path], [disliked.path]))
        output, log = self.folder / "seeds.m3u8", self.folder / "bridge.log"
        result = subprocess.run(
            [sys.executable, "-X", "utf8", "-m", "foo_sonic.foobar_bridge", "--seeds", "--limit", "1",
             *map(str, (self.database, manifest, output, log))],
            capture_output=True, timeout=60,
        )
        self.assertEqual(result.returncode, 0, log.read_text(encoding="utf-8") if log.exists() else result.stderr)
        self.assertEqual(output.read_text(encoding="utf-8-sig").splitlines(),
                         ["#EXTM3U", str(target.path)])
        manifest.write_text(f"-\t{liked.path}\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "no tracks"):
            read_seed_manifest(manifest)
        manifest.write_text(f"x\t{liked.path}\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "invalid seed list"):
            read_seed_manifest(manifest)

    def test_incremental_retry_and_modified_file(self):
        good = self.audio_file("good.wav")
        bad = self.audio_file("bad.wav")

        class FakeEmbedder:
            def embed(self, path):
                if path.read_bytes() == b"broken":
                    raise TrackError("broken")
                return unit_vector()

        bad.path.write_bytes(b"broken")
        with open_catalog(self.database, write=True) as conn:
            first = index(conn, [self.folder], FakeEmbedder(), 2, False)
            self.assertEqual((first["indexed"], first["failed"]), (1, 1))
            repeat = index(conn, [self.folder], FakeEmbedder(), 2, False)
            self.assertEqual((repeat["unchanged"], repeat["known_errors"]), (1, 1))
            retry = index(conn, [self.folder], FakeEmbedder(), 2, True)
            self.assertEqual(retry["failed"], 1)
            good.path.write_bytes(b"changed")
            bad.path.write_bytes(b"fixed")
            updated = index(conn, [self.folder], FakeEmbedder(), 2, False)
            self.assertEqual(updated["indexed"], 2)
            self.assertIsNone(lookup(conn, bad.key)[3])

    def test_file_changed_during_analysis_is_deferred(self):
        track = self.audio_file("changing.wav")
        track.path.write_bytes(b"changed")
        with open_catalog(self.database, write=True) as conn:
            self.assertEqual(save_results(conn, [(track, unit_vector().tobytes(), None)]), (0, 0, 1, 0))
            self.assertIsNone(lookup(conn, track.key))

    def test_rejects_an_unrelated_database(self):
        conn = sqlite3.connect(self.database)
        conn.execute("CREATE TABLE data (id INTEGER)")
        conn.close()
        with self.assertRaisesRegex(ValueError, "Incompatible catalogue"):
            with open_catalog(self.database, write=True):
                self.fail("Unrelated database accepted")

    def test_catalogue_tracks_the_model_variant(self):
        int8_digest = next(digest for digest, variant in audio.MODEL_VARIANTS.items()
                           if variant == "int8")
        int8_pipeline = f"{audio.PIPELINE_PREFIX}:{int8_digest}"
        with open_catalog(self.database, write=True, pipeline_id=int8_pipeline) as conn:
            self.assertEqual(conn.execute("SELECT id FROM pipeline").fetchall(), [(int8_pipeline,)])
        with open_catalog(self.database) as conn:
            self.assertEqual(conn.execute("SELECT id FROM pipeline").fetchall(), [(int8_pipeline,)])
        with self.assertRaisesRegex(ValueError, "Incompatible catalogue"):
            with open_catalog(self.database, pipeline_id=audio.PIPELINE_ID):
                self.fail("Catalogue accepted with a different model pipeline.")
        with open_catalog(self.database) as conn:
            with patch("foo_sonic.catalog.model_pipeline_id", return_value=int8_pipeline):
                require_model_pipeline(conn, Path("model.onnx"))
            with patch("foo_sonic.catalog.model_pipeline_id", return_value=audio.PIPELINE_ID):
                with self.assertRaisesRegex(ValueError, "Incompatible catalogue"):
                    require_model_pipeline(conn, Path("model.onnx"))


@unittest.skipUnless(
    MODEL.is_file() and shutil.which("ffmpeg") and shutil.which("ffprobe"),
    "The integration test requires the pinned model, FFmpeg and FFprobe.",
)
class IntegrationTests(unittest.TestCase):
    def test_silence_check_and_channel_fallback_preserve_real_audio(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        seconds = 66
        samples = np.zeros((seconds * SAMPLE_RATE, 2), dtype="<i2")
        decoder = Decoder()

        def write(name):
            path = folder / name
            with wave.open(str(path), "wb") as stream:
                stream.setparams((2, 2, SAMPLE_RATE, 0, "NONE", ""))
                stream.writeframes(samples.tobytes())
            return path

        with self.assertRaises(SilentTrack):
            decoder.clips(write("silence.wav"))
        samples[-SAMPLE_RATE:, :] = 16000
        self.assertFalse(audible_clips(decoder.clips(write("hidden.wav"))))
        samples[:, 0], samples[:, 1] = 16000, -16000
        recovered = audible_clips(decoder.clips(write("out-of-phase.wav")))
        self.assertEqual(len(recovered), 3)
        for clip in recovered:
            np.testing.assert_allclose(clip, 16000 / 32768, atol=1e-5)
        samples[:, 1] = 8000
        normal_file = write("in-phase.wav")
        original_mix = read_pcm([decoder.ffmpeg, "-v", "error", "-i", str(normal_file), "-t", str(CLIP_SECONDS)])
        normal = audible_clips(decoder.clips(normal_file))
        self.assertEqual(len(normal), 3)
        for clip in normal:
            np.testing.assert_array_equal(clip, original_mix)

    def test_library_bridge_can_create_a_new_index(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        database = folder / "Nouveau profil" / "foo_sonic_mert" / "sonic.sqlite3"
        track = folder / "Première piste.wav"
        create_wav(track, 440)
        manifest, summary, log = [folder / name for name in ("library.txt", "summary.txt", "backend.log")]
        manifest.write_text(str(track) + "\n", encoding="utf-8")
        command = [sys.executable, "-X", "utf8", "-m", "foo_sonic.foobar_bridge", "--index"]
        files = list(map(str, (database, manifest, summary, log)))
        failed = subprocess.run([*command, *files], capture_output=True, timeout=120)
        self.assertEqual(failed.returncode, 1)
        self.assertFalse(database.exists())
        result = subprocess.run([*command, "--create-index", *files], capture_output=True, timeout=120)
        self.assertEqual(result.returncode, 0, log.read_text(encoding="utf-8"))
        self.assertEqual(list(map(int, summary.read_text().split())), [1, 1, 0, 0, 0, 0, 0, 0])
        with open_catalog(database) as conn:
            self.assertIsNotNone(lookup(conn, Track.read(track).key)[2])

    def test_library_bridge_updates_the_existing_catalogue_incrementally(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        database = folder / "Index existant.sqlite3"
        existing = folder / "Déjà traité.wav"
        changed = folder / "Modifié.wav"
        new = folder / "Nouveau.wav"
        broken = folder / "Erreur déjà connue.mp3"
        untouched = folder / "Hors médiathèque.wav"
        for number, filename in enumerate((existing, changed, new, untouched)):
            create_wav(filename, 220 + number * 100)
        broken.write_bytes(b"invalid MP3")
        initial = subprocess.run(
            [sys.executable, "-X", "utf8", "-m", "foo_sonic", "--db", str(database),
             "index", *map(str, (existing, changed, broken, untouched))],
            capture_output=True, timeout=120,
        )
        self.assertEqual(initial.returncode, 0, initial.stderr)
        with open_catalog(database) as conn:
            previous = lookup(conn, Track.read(existing).key)
            kept = lookup(conn, Track.read(untouched).key)
            known_error = lookup(conn, Track.read(broken).key)
        create_wav(changed, 640, seconds=5)
        manifest = folder / "Sélection de la médiathèque.txt"
        manifest.write_text("\n".join(map(str, (
            existing, changed, new, broken, folder / "Absent.wav", folder / "Pistes.cue",
        ))) + "\n", encoding="utf-8-sig")
        summary = folder / "summary.txt"
        log = folder / "backend.log"
        result = subprocess.run(
            [sys.executable, "-X", "utf8", "-m", "foo_sonic.foobar_bridge", "--index",
             *map(str, (database, manifest, summary, log))],
            capture_output=True, timeout=120,
        )
        self.assertEqual(result.returncode, 0, log.read_text(encoding="utf-8") if log.exists() else result.stderr)
        self.assertEqual(list(map(int, summary.read_text().split())), [5, 2, 1, 0, 1, 1, 1, 0])
        with open_catalog(database) as conn:
            self.assertEqual(lookup(conn, Track.read(existing).key), previous)
            self.assertEqual(lookup(conn, Track.read(untouched).key), kept)
            self.assertEqual(lookup(conn, Track.read(broken).key), known_error)
            self.assertEqual(lookup(conn, Track.read(changed).key)[:2],
                             (changed.stat().st_mtime_ns, changed.stat().st_size))
            self.assertIsNotNone(lookup(conn, Track.read(new).key)[2])
            self.assertEqual(conn.execute("SELECT count(*) FROM tracks").fetchone(), (5,))

    def test_cli_with_real_audio_and_weights(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        tracks = folder / "Musique éléctro"
        tracks.mkdir()
        seed = tracks / "01. Référence.wav"
        create_wav(seed, 220)
        lossless = tracks / "Même morceau.flac"
        for path in (lossless, tracks / "Même morceau.mp3", tracks / "Même morceau.m4a"):
            subprocess.run(
                ["ffmpeg", "-v", "error", "-nostdin", "-i", str(seed), str(path)],
                check=True, capture_output=True, timeout=30,
            )
        for number in range(21):
            create_wav(tracks / f"Autre {number:02d}.wav", 330 + number * 23, 31 if number == 0 else 4)
        (tracks / "Invalide.mp3").write_bytes(b"not audio")

        def cli(*args, check=True):
            process = subprocess.run(
                [sys.executable, "-m", "foo_sonic", "--db", str(folder / "test.sqlite3"),
                 "--model", str(MODEL), *map(str, args)],
                capture_output=True, encoding="utf-8", errors="replace", timeout=240,
                env={**os.environ, "PYTHONUTF8": "1"},
            )
            if check:
                self.assertEqual(process.returncode, 0, process.stderr)
            return process

        initial = json.loads(cli("index", tracks, "--workers", 2).stdout)
        self.assertEqual((initial["indexed"], initial["failed"]), (25, 1))
        repeat = json.loads(cli("index", tracks).stdout)
        self.assertEqual((repeat["indexed"], repeat["unchanged"], repeat["known_errors"]), (0, 25, 1))
        self.assertEqual(json.loads(cli("status").stdout), {
            "indexed": 25, "failed": 1, "silent": 0, "boundaries": 0, "boundaries_missing": 25,
        })

        playlist = folder / "Voisins.m3u8"
        result = json.loads(cli("similar", seed, "--json", "--m3u8", playlist).stdout)
        self.assertEqual(len(result), 20)
        self.assertEqual(result[0]["path"], str(lossless))
        self.assertAlmostEqual(result[0]["score"], 1.0, places=5)
        self.assertNotIn(str(seed), [match["path"] for match in result])
        self.assertEqual(playlist.read_text(encoding="utf-8-sig").splitlines(),
                         ["#EXTM3U", *(match["path"] for match in result)])
        self.assertEqual(cli("similar", seed, "--m3u8", playlist, check=False).returncode, 1)

        more = json.loads(cli("similar", seed, "--limit", 24, "--json").stdout)
        self.assertEqual(len(more), 24)
        self.assertEqual(more[:20], result)
        for limit in (0, 101):
            self.assertEqual(cli("similar", seed, "--limit", limit, check=False).returncode, 2)

        shorter, log = folder / "Voisins - 3.m3u8", folder / "search.log"
        bridged = subprocess.run(
            [sys.executable, "-X", "utf8", "-m", "foo_sonic.foobar_bridge", "--limit", "3",
             *map(str, (folder / "test.sqlite3", seed, shorter, log))],
            capture_output=True, timeout=120,
        )
        self.assertEqual(bridged.returncode, 0, log.read_text(encoding="utf-8") if log.exists() else bridged.stderr)
        self.assertEqual(shorter.read_text(encoding="utf-8-sig").splitlines(),
                         ["#EXTM3U", *(match["path"] for match in result[:3])])

        external = folder / "Autre référence.wav"
        shutil.copyfile(seed, external)
        external_matches = json.loads(cli("similar", external, "--json").stdout)
        self.assertIn(str(seed), [match["path"] for match in external_matches[:2]])
