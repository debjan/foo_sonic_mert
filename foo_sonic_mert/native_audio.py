"""Exchange bounded PCM with the foobar2000 decoder during an index operation."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep

import numpy as np

from .audio import CLIP_SECONDS, SilentTrack, TrackError, audible_clips, read_pcm, strongest_channel


def _opus_output_gain(path: Path) -> float:
    with path.open("rb") as source:
        page = source.read(27)
        if len(page) != 27 or page[:5] != b"OggS\x00" or page[5] & 3 != 2 or not page[26]:
            return 1.0
        segments = source.read(page[26])
        if len(segments) != page[26] or segments[0] < 19:
            return 1.0
        header = source.read(19)
    if len(header) != 19 or not header.startswith(b"OpusHead"):
        return 1.0
    # RFC 7845 stores the signed output gain in units of 1/256 dB.
    gain = int.from_bytes(header[16:18], "little", signed=True)
    return 10 ** (gain / (20 * 256))


class NativeDecoder:
    def __init__(self, directory: Path) -> None:
        self.directory = directory

    def clips(self, path: Path, ffmpeg: str) -> list[np.ndarray]:
        gain = _opus_output_gain(path)
        with TemporaryDirectory(prefix="decode-", dir=self.directory, ignore_cleanup_errors=True) as temporary:
            request = Path(temporary)
            pending = request / "pending.txt"
            pending.write_text(f"{path.absolute()}\n{gain:.17g}\n", encoding="utf-8", newline="\n")
            os.replace(pending, request / "request.txt")
            response = request / "response.txt"
            # At most four Python workers queue requests, served one at a time.
            deadline = monotonic() + 600
            while not response.is_file():
                if monotonic() >= deadline:
                    raise TrackError("Timed out waiting for the foobar2000 decoder.")
                sleep(0.05)

            state, _, detail = response.read_text(encoding="utf-8", errors="replace").partition(" ")
            if state == "silent":
                raise SilentTrack("Silent on all channels throughout the track.")
            if state == "error":
                raise TrackError(detail)
            if state != "audio":
                raise TrackError("Invalid reply from the foobar2000 decoder.")
            try:
                rate, channels = map(int, detail.split())
            except ValueError as exc:
                raise TrackError("Invalid format from the foobar2000 decoder.") from exc
            if not (1 <= rate <= 1_536_000 and 1 <= channels <= 32):
                raise TrackError("Unsupported PCM format from the foobar2000 decoder.")
            pcm = request / "pcm.f32"
            if not 0 < pcm.stat().st_size <= 4 * rate * channels * 3 * CLIP_SECONDS:
                raise TrackError("Invalid PCM size from the foobar2000 decoder.")
            # FFmpeg only converts already decoded PCM to the model's format.
            command = [
                ffmpeg, "-hide_banner", "-v", "error", "-nostdin", "-f", "f32le",
                "-ar", str(rate), "-ac", str(channels), "-i", str(pcm),
            ]
            clips = [read_pcm(command)]
            if channels > 1 and not audible_clips(clips):
                return strongest_channel([read_pcm(command, channels)], channels)
            return clips
