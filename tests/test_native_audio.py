import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from foo_sonic_mert.native_audio import NativeDecoder, _opus_output_gain


def ogg_page(packet: bytes) -> bytes:
    return b"OggS\x00\x02" + bytes(20) + bytes((1, len(packet))) + packet


def opus_header(gain: int) -> bytes:
    return b"OpusHead\x01\x01" + bytes(6) + gain.to_bytes(2, "little", signed=True) + b"\x00"


class NativeAudioTests(unittest.TestCase):
    def test_reads_signed_gain_from_the_ogg_identification_packet(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "audio.ogg"
            for gain in (-2697, 0, 1536):
                with self.subTest(gain=gain):
                    path.write_bytes(ogg_page(opus_header(gain)))
                    self.assertAlmostEqual(_opus_output_gain(path), 10 ** (gain / 5120))

    def test_ignores_non_opus_and_truncated_headers(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "audio.opus"
            header = opus_header(1536)
            for data in (b"other" + header, ogg_page(b"\x01vorbis" + header), ogg_page(header)[:-1]):
                path.write_bytes(data)
                self.assertEqual(_opus_output_gain(path), 1.0)

    def test_sends_gain_with_the_native_pcm_request(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = root / "audio.opus"
            path.write_bytes(ogg_page(opus_header(-2697)))

            def reply(_):
                request = next(root.glob("decode-*/request.txt"))
                filename, gain = request.read_bytes().decode("utf-8").split("\n")[:2]
                self.assertEqual(filename, str(path.absolute()))
                self.assertAlmostEqual(float(gain), 10 ** (-2697 / 5120))
                (request.parent / "pcm.f32").write_bytes(bytes(4))
                (request.parent / "response.txt").write_text("audio 48000 1", encoding="utf-8")

            clip = np.ones(10, dtype=np.float32)
            with patch("foo_sonic_mert.native_audio.sleep", side_effect=reply), patch(
                "foo_sonic_mert.native_audio.read_pcm", return_value=clip
            ):
                result, = NativeDecoder(root).clips(path, "ffmpeg")
            self.assertIs(result, clip)
