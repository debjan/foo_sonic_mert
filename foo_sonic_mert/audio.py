"""Bounded decoding and the MERT audio front end."""

import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import NamedTemporaryFile
from urllib.error import URLError
from urllib.request import urlopen

import numpy as np


MODEL_URL = (
    "https://huggingface.co/debjan/foo-sonic-mert-v1-95m/resolve/"
    "424bb0f46f0befb0c3186f7716344e7cfc6cc559/mert_v1_95m.onnx"
)
MODEL_NAME = "mert_v1_95m.onnx"
MODEL_SHA256 = "f3101b8b93a1d4b2a75dd4621589216465de1ef788348b403d3cf9835c74a08b"
MODEL_VARIANTS = {
    MODEL_SHA256: "fp32",
    "d2837d4bde41f672b0b80aede64b865bada3e1fe417d56970ca593e280e52f78": "int8",
    "3d05ca96bbf55f281d0cbbe765ab682eb1748ae9b836108cafe19177de0603b9": "fp16",
}
MODEL_LIMIT = 384 * 1024 * 1024
DEFAULT_MODEL = Path("data") / MODEL_NAME
DIMENSIONS = 768
MODEL_LAYERS = 12
PIPELINE_PREFIX = "mert-v1-95m-layers1-12-v1"
PIPELINE_ID = f"{PIPELINE_PREFIX}:{MODEL_SHA256}"
KNOWN_PIPELINE_IDS = frozenset(f"{PIPELINE_PREFIX}:{digest}" for digest in MODEL_VARIANTS)
_DIGESTS: dict[tuple[str, int, int], str] = {}
SAMPLE_RATE = 24_000
CLIP_SECONDS = 5
MIN_SAMPLES = 400
AUDIBLE_PEAK = 1e-5
SILENCE_PEAK_DB = -140
DEVICES = ("auto", "cpu", "cuda")
PROVIDER_NAMES = {
    "cuda": "CUDAExecutionProvider",
}
PROVIDER_LABELS = {"cuda": "CUDA"}
DEVICE_ENV = "FOO_SONIC_MERT_DEVICE"
CUDA_DIR_ENV = "FOO_SONIC_MERT_CUDA_DIR"
CUDA_MIN_COMPUTE_CAPABILITY = (7, 5)
CUDA_ERROR_MESSAGE = (
    "The CUDA execution provider could not be activated. CUDA requires an NVIDIA GPU "
    "with compute capability 7.5 or newer (Turing or later) and a CUDA 13 driver (580 or newer)."
)
PROVIDER_ERROR_MESSAGES = {
    "CUDAExecutionProvider": CUDA_ERROR_MESSAGE,
}
PROVIDER_FALLBACK_MESSAGES = {
    "CUDAExecutionProvider": "CUDA is unavailable; using the CPU execution provider.",
}


class TrackError(Exception):
    """A file could not yield an embedding."""


class SilentTrack(TrackError):
    """A complete decode confirmed silence on every channel."""


def model_digest(path: Path) -> str:
    try:
        stat = path.stat()
        if stat.st_size > MODEL_LIMIT:
            raise ValueError(f"Unexpected SHA-256 for model at {path}.")
        key = (str(path.resolve()), stat.st_mtime_ns, stat.st_size)
        cached = _DIGESTS.get(key)
        if cached is not None:
            return cached
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
    except FileNotFoundError as exc:
        raise ValueError(f"Model missing at {path}. Run 'python -m foo_sonic_mert model'.") from exc
    if digest not in MODEL_VARIANTS:
        raise ValueError(f"Unexpected SHA-256 for model at {path}.")
    _DIGESTS[key] = digest
    return digest


def verify_model(path: Path) -> Path:
    model_digest(path)
    return path


def model_pipeline_id(path: Path) -> str:
    return f"{PIPELINE_PREFIX}:{model_digest(path)}"


def download_model(path: Path) -> None:
    if path.exists():
        verify_model(path)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    print(f"Downloading model to {path}.", file=sys.stderr, flush=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
    try:
        digest = hashlib.sha256()
        size = 0
        try:
            with urlopen(MODEL_URL, timeout=60) as response, temporary.open("wb") as output:
                while chunk := response.read(1 << 20):
                    size += len(chunk)
                    if size > MODEL_LIMIT:
                        raise ValueError("Downloaded model is larger than expected.")
                    digest.update(chunk)
                    output.write(chunk)
        except (URLError, TimeoutError) as exc:
            raise ValueError(f"Model download failed: {exc}") from exc
        if digest.hexdigest() != MODEL_SHA256:
            raise ValueError("Downloaded model does not match the published SHA-256.")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def run_decoder(args: list[str], *, stderr=False) -> bytes:
    try:
        result = subprocess.run(
            args, capture_output=True, timeout=60, check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired as exc:
        raise TrackError("Decoder timed out after 60 seconds.") from exc
    except subprocess.CalledProcessError as exc:
        message = exc.stderr.decode("utf-8", "replace").strip()
        raise TrackError(message[-1000:] or f"Decoder exited with code {exc.returncode}.") from exc
    return result.stderr if stderr else result.stdout


def clip_ranges(duration: float | None) -> list[tuple[float, int]]:
    if duration is None or duration <= 3 * CLIP_SECONDS:
        return [(0, 3 * CLIP_SECONDS)]
    return [(max(0, duration * fraction - CLIP_SECONDS / 2), CLIP_SECONDS)
            for fraction in (0.20, 0.50, 0.80)]


def boundary_ranges(duration: float | None) -> list[tuple[float, int]]:
    if duration is None or duration <= CLIP_SECONDS:
        return [(0, CLIP_SECONDS)]
    return [(0, CLIP_SECONDS), (max(0.0, duration - CLIP_SECONDS), CLIP_SECONDS)]


def analysis_ranges(duration: float | None) -> tuple[list[tuple[float, int]], int]:
    primary = clip_ranges(duration)
    if len(primary) == 1:
        return primary, len(primary)
    return [*primary, *boundary_ranges(duration)], len(primary)


def duration_from_probe(details: dict) -> float | None:
    for item in [*details.get("streams", []), details.get("format", {})]:
        try:
            duration = float(item.get("duration", "nan"))
        except (ValueError, TypeError):
            continue
        if math.isfinite(duration) and duration > 0:
            return duration
    return None


def decoder_binary(name: str) -> str | None:
    root = Path(__file__).resolve().parent.parent
    bundled = root / "ffmpeg" / "bin" / f"{name}.exe"
    if (root / "python" / "pythonw.exe").is_file():
        return str(bundled) if bundled.is_file() else None
    return shutil.which(name)


def read_pcm(command: list[str], channels=1) -> np.ndarray:
    decoded = run_decoder([
        *command, "-ac", str(channels), "-ar", str(SAMPLE_RATE), "-f", "f32le", "pipe:1",
    ])
    return np.frombuffer(decoded, dtype="<f4")


def strongest_channel(clips: list[np.ndarray], channels: int) -> list[np.ndarray]:
    # Keep one channel across the excerpts so their sound is comparable.
    frames = [clip.reshape(-1, channels) for clip in clips]
    energy = sum((np.einsum("ij,ij->j", clip, clip, dtype=np.float64) for clip in frames),
                 np.zeros(channels))
    channel = np.argmax(np.where(np.isfinite(energy), energy, -np.inf))
    return [clip[:, channel].copy() for clip in frames]


class Decoder:
    def __init__(self) -> None:
        self.ffmpeg = decoder_binary("ffmpeg")
        self.ffprobe = decoder_binary("ffprobe")
        if not self.ffmpeg or not self.ffprobe:
            raise ValueError("FFmpeg and FFprobe must be available on PATH.")

    def probe(self, path: Path, input_options: list[str]) -> dict:
        return json.loads(run_decoder([
            self.ffprobe, "-v", "error", "-protocol_whitelist", "file,pipe",
            "-select_streams", "a:0", "-show_entries", "stream=duration,channels:format=duration",
            "-of", "json", *input_options, str(path),
        ]))

    def clips(self, path: Path) -> list[np.ndarray]:
        return self._clips_with(path, clip_ranges)

    def boundary_clips(self, path: Path) -> list[np.ndarray]:
        return self._clips_with(path, boundary_ranges)

    def analysis_clips(self, path: Path) -> tuple[list[np.ndarray], int]:
        split = 0

        def ranges_for(duration):
            nonlocal split
            ranges, split = analysis_ranges(duration)
            return ranges

        return self._clips_with(path, ranges_for), split

    def _clips_with(self, path: Path, ranges_for) -> list[np.ndarray]:
        try:
            return self._decode_clips(path, ranges_for=ranges_for)
        except SilentTrack:
            raise
        except TrackError as automatic_error:
            if path.suffix.lower() != ".mp3":
                raise
            try:
                return self._decode_clips(path, force_mp3=True, ranges_for=ranges_for)
            except SilentTrack:
                raise
            except TrackError as forced_error:
                raise TrackError(
                    f"Automatic input format: {automatic_error}\n"
                    f"Forced MP3 input format: {forced_error}"
                ) from forced_error

    def _decode_clips(self, path: Path, *, force_mp3: bool = False, ranges_for=clip_ranges) -> list[np.ndarray]:
        input_options = ["-f", "mp3"] if force_mp3 else []
        details = self.probe(path, input_options)
        ranges = ranges_for(duration_from_probe(details))
        commands = [
            [
                self.ffmpeg, "-hide_banner", "-v", "error", "-nostdin",
                "-protocol_whitelist", "file,pipe", "-ss", f"{start:.6f}",
                "-threads", "1", *input_options, "-i", str(path), "-map", "0:a:0", "-t", str(length),
            ]
            for start, length in ranges
        ]
        clips = [read_pcm(command) for command in commands]
        if not any(clip.size for clip in clips):
            raise TrackError("Decoder produced no audio samples.")
        if audible_clips(clips):
            return clips
        if self.is_silent(path, input_options):
            raise SilentTrack("Silent on all channels throughout the track.")
        channels = (details.get("streams") or [{}])[0].get("channels", 0)
        if 1 < channels <= 32:
            return strongest_channel([read_pcm(command, channels) for command in commands], channels)
        return clips

    def is_silent(self, path: Path, input_options: list[str]) -> bool:
        # Measure the original channels through EOF, including gaps between excerpts.
        stats = run_decoder([
            self.ffmpeg, "-hide_banner", "-nostats", "-v", "info", "-xerror", "-nostdin",
            "-protocol_whitelist", "file,pipe", "-threads", "1", *input_options, "-i", str(path),
            "-map", "0:a:0", "-af",
            "aformat=sample_fmts=flt,"
            "astats=measure_perchannel=none:measure_overall=Peak_level+Number_of_samples+Number_of_NaNs+Number_of_Infs",
            "-f", "null", "-",
        ], stderr=True).decode("utf-8", "replace")
        values = dict(re.findall(r"\[Parsed_astats_\d+ @ [^\]]+\] ([^:\r\n]+): (\S+)", stats))
        try:
            return (float(values["Number of samples"]) > 0
                    and float(values["Number of NaNs"]) == float(values["Number of Infs"]) == 0
                    and float(values["Peak level dB"]) <= SILENCE_PEAK_DB)
        except (KeyError, ValueError):
            return False


def audible_clips(clips: list[np.ndarray]) -> list[np.ndarray]:
    return [pcm for pcm in clips if pcm.size and np.isfinite(pcm).all()
            and np.max(np.abs(pcm)) > AUDIBLE_PEAK]


def normalize_waveform(pcm: np.ndarray) -> np.ndarray:
    """Center and scale one clip like Wav2Vec2FeatureExtractor."""
    samples = np.asarray(pcm, dtype=np.float64)
    centered = samples - samples.mean()
    deviation = math.sqrt(float(np.mean(centered * centered)) + 1e-7)
    return (centered / deviation).astype(np.float32)


def wave_batch(clips: list[np.ndarray]) -> tuple[np.ndarray, np.ndarray]:
    normalized = [normalize_waveform(clip) for clip in clips]
    length = max(MIN_SAMPLES, *(clip.size for clip in normalized))
    values = np.zeros((len(normalized), length), dtype=np.float32)
    mask = np.zeros_like(values)
    for index, clip in enumerate(normalized):
        values[index, :clip.size] = clip
        if clip.size < MIN_SAMPLES:
            mask[index] = 1.0
        else:
            mask[index, :clip.size] = 1.0
    return values, mask


def resolve_device(device: str | None = None) -> str:
    """Return the requested analysis device, or the environment override."""
    selected = device if device is not None else os.environ.get(DEVICE_ENV, "auto")
    selected = selected.strip().lower() or "auto"
    if selected not in DEVICES:
        raise ValueError(f"Unknown analysis device '{selected}'. Use auto, cpu or cuda.")
    return selected


def session_providers(device: str, available: list[str]) -> list[str]:
    """Order ONNX Runtime execution providers for the device with CPU fallback."""
    if device == "auto":
        return next(([name, "CPUExecutionProvider"] for name in PROVIDER_NAMES.values()
                     if name in available), ["CPUExecutionProvider"])
    provider = PROVIDER_NAMES.get(device)
    if provider is None:
        return ["CPUExecutionProvider"]
    if provider not in available:
        raise ValueError(
            f"The {PROVIDER_LABELS[device]} execution provider is not available in this ONNX Runtime build."
        )
    return [provider, "CPUExecutionProvider"]


def preload_cuda_libraries(ort) -> list:
    """Make bundled CUDA folders and NVIDIA DLLs visible before session creation."""
    handles = []
    if directory := os.environ.get(CUDA_DIR_ENV):
        path = Path(directory)
        if not path.is_dir():
            raise ValueError(f"The CUDA library folder does not exist: {directory}.")
        if hasattr(os, "add_dll_directory"):
            handles.append(os.add_dll_directory(str(path)))
        else:
            os.environ["LD_LIBRARY_PATH"] = (
                str(path) + os.pathsep + os.environ.get("LD_LIBRARY_PATH", "")
            )
    preload = getattr(ort, "preload_dlls", None)
    if preload is not None:
        try:
            if directory:
                preload(directory=str(Path(directory).resolve()))
            else:
                preload()
        except Exception as error:
            print(f"CUDA libraries could not be preloaded: {error}", file=sys.stderr, flush=True)
    return handles


def cuda_compute_capability() -> tuple[int, int] | None:
    """Return the compute capability of the first NVIDIA CUDA device, if any."""
    import ctypes

    library = "nvcuda.dll" if os.name == "nt" else "libcuda.so.1"
    try:
        driver = ctypes.CDLL(library)
    except OSError:
        return None
    try:
        driver.cuInit.argtypes = [ctypes.c_uint]
        driver.cuInit.restype = ctypes.c_int
        driver.cuDeviceGetCount.argtypes = [ctypes.POINTER(ctypes.c_int)]
        driver.cuDeviceGetCount.restype = ctypes.c_int
        driver.cuDeviceGet.argtypes = [ctypes.POINTER(ctypes.c_int), ctypes.c_int]
        driver.cuDeviceGet.restype = ctypes.c_int
        driver.cuDeviceGetAttribute.argtypes = [
            ctypes.POINTER(ctypes.c_int), ctypes.c_int, ctypes.c_int,
        ]
        driver.cuDeviceGetAttribute.restype = ctypes.c_int
        if driver.cuInit(0) != 0:
            return None
        count = ctypes.c_int()
        if driver.cuDeviceGetCount(ctypes.byref(count)) != 0 or count.value < 1:
            return None
        device = ctypes.c_int()
        if driver.cuDeviceGet(ctypes.byref(device), 0) != 0:
            return None
        major = ctypes.c_int()
        minor = ctypes.c_int()
        if driver.cuDeviceGetAttribute(ctypes.byref(major), 75, device) != 0:
            return None
        if driver.cuDeviceGetAttribute(ctypes.byref(minor), 76, device) != 0:
            return None
        return major.value, minor.value
    except (AttributeError, OSError):
        return None


class Embedder:
    def __init__(self, path: Path, *, fallback=None, device: str | None = None) -> None:
        import onnxruntime as ort

        model = verify_model(path)
        self.device = resolve_device(device)
        available = ort.get_available_providers()
        providers = session_providers(self.device, available)
        self.cuda_directories = []
        if providers[0] == "CUDAExecutionProvider":
            capability = cuda_compute_capability()
            cuda_ready = capability is not None and capability >= CUDA_MIN_COMPUTE_CAPABILITY
            if self.device == "cuda" and not cuda_ready:
                raise ValueError(CUDA_ERROR_MESSAGE)
            if cuda_ready:
                self.cuda_directories = preload_cuda_libraries(ort)
            else:
                providers = ["CPUExecutionProvider"]
                print(PROVIDER_FALLBACK_MESSAGES["CUDAExecutionProvider"],
                      file=sys.stderr, flush=True)
        options = ort.SessionOptions()
        options.intra_op_num_threads = 1
        options.inter_op_num_threads = 1
        try:
            self.session = ort.InferenceSession(
                str(model), sess_options=options, providers=providers,
            )
        except Exception as error:
            if self.device == "auto" and providers[0] != "CPUExecutionProvider":
                print(PROVIDER_FALLBACK_MESSAGES[providers[0]], file=sys.stderr, flush=True)
                self.session = ort.InferenceSession(
                    str(model), sess_options=options, providers=["CPUExecutionProvider"],
                )
            elif self.device in PROVIDER_NAMES:
                provider = PROVIDER_NAMES[self.device]
                raise ValueError(PROVIDER_ERROR_MESSAGES[provider]) from error
            else:
                raise
        active = self.session.get_providers()
        self.provider = active[0] if active else "CPUExecutionProvider"
        if self.device in PROVIDER_NAMES and self.provider != PROVIDER_NAMES[self.device]:
            raise ValueError(PROVIDER_ERROR_MESSAGES[PROVIDER_NAMES[self.device]])
        if (self.device == "auto" and providers[0] != "CPUExecutionProvider"
                and self.provider != providers[0]):
            print(PROVIDER_FALLBACK_MESSAGES[providers[0]], file=sys.stderr, flush=True)
        inputs = self.session.get_inputs()
        outputs = self.session.get_outputs()
        if ([item.name for item in inputs] != ["input_values", "attention_mask"]
                or any(item.type != "tensor(float)" for item in inputs)
                or len(outputs) != 1 or outputs[0].name != "layer_embeddings"
                or list(outputs[0].shape[1:]) != [MODEL_LAYERS, DIMENSIONS]):
            raise ValueError(
                f"Unexpected MERT model inputs or outputs: "
                f"{[item.name for item in inputs]} / {[item.shape for item in outputs]}"
            )
        self.model = model
        self.decoder = Decoder()
        self.fallback = fallback

    def _model_output(self, path: Path, *, boundaries: bool = False) -> np.ndarray:
        native = False
        try:
            clips = audible_clips(
                self.decoder.boundary_clips(path) if boundaries else self.decoder.clips(path)
            )
            if not clips:
                raise TrackError("No audible audio was found in the FFmpeg excerpts.")
        except SilentTrack:
            raise
        except (TrackError, OSError) as primary_error:
            if self.fallback is None:
                raise
            try:
                clips = audible_clips(self.fallback.clips(path, self.decoder.ffmpeg))
                if not clips:
                    raise TrackError("No audible mono audio was decoded.")
            except SilentTrack:
                raise
            except (TrackError, OSError) as fallback_error:
                raise TrackError(f"FFmpeg: {primary_error}\nfoobar2000: {fallback_error}") from fallback_error
            native = True
        output = self._run_clips(clips)
        if native:
            print(f"Recovered with foobar2000 decoder: {path}", file=sys.stderr, flush=True)
        return output

    def embed(self, path: Path) -> np.ndarray:
        return unit_vector(self._model_output(path).mean(axis=(0, 1)))

    def embed_boundaries(self, path: Path) -> tuple[np.ndarray, np.ndarray]:
        output = self._model_output(path, boundaries=True)
        pooled = output.mean(axis=1)
        if len(pooled) == 1:
            pooled = np.repeat(pooled, 2, axis=0)
        return unit_vector(pooled[0]), unit_vector(pooled[1])

    def embed_with_boundaries(self, path: Path) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Embed primary clips and start/end boundaries in one decoder and model pass."""
        try:
            clips, split = self.decoder.analysis_clips(path)
            primary = audible_clips(clips[:split])
            extra = audible_clips(clips[split:])
            if not primary:
                raise TrackError("No audible audio was found in the FFmpeg excerpts.")
        except SilentTrack:
            raise
        except (TrackError, OSError) as primary_error:
            if self.fallback is None:
                raise
            try:
                clips = audible_clips(self.fallback.clips(path, self.decoder.ffmpeg))
                if not clips:
                    raise TrackError("No audible mono audio was decoded.")
            except SilentTrack:
                raise
            except (TrackError, OSError) as fallback_error:
                raise TrackError(f"FFmpeg: {primary_error}\nfoobar2000: {fallback_error}") from fallback_error
            print(f"Recovered with foobar2000 decoder: {path}", file=sys.stderr, flush=True)
            primary, extra = clips, []
        output = self._run_clips(primary + extra)
        vector = unit_vector(output[:len(primary)].mean(axis=(0, 1)))
        if len(extra) == 2:
            pooled = output[len(primary):].mean(axis=1)
            return vector, unit_vector(pooled[0]), unit_vector(pooled[1])
        return vector, vector, vector

    def _run_clips(self, clips: list[np.ndarray]) -> np.ndarray:
        values, mask = wave_batch(clips)
        output, = self.session.run(None, {"input_values": values, "attention_mask": mask})
        if output.shape != (len(clips), MODEL_LAYERS, DIMENSIONS):
            raise ValueError(f"Unexpected MERT output: {output.shape}")
        return output  # ty: ignore[invalid-explicit-return]

    def embed_prototypes(self, path: Path) -> np.ndarray:
        """Return raw per-clip, per-layer embeddings shaped (clips, layers, dimensions)."""
        return self._model_output(path)


def unit_vector(vector: np.ndarray) -> np.ndarray:
    norm = np.linalg.norm(vector)
    if not np.isfinite(norm) or norm <= 0:
        raise TrackError("MERT returned an invalid vector.")
    return vector / norm
