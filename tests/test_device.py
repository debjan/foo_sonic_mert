import contextlib
import io
import shutil
import sys
import unittest
import wave
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from foo_sonic_mert import audio
from foo_sonic_mert.__main__ import parser
from foo_sonic_mert.audio import (
    DEFAULT_MODEL,
    DEVICES,
    SAMPLE_RATE,
    Embedder,
    preload_cuda_libraries,
    resolve_device,
    session_providers,
)


def fake_onnxruntime(available, active=None, preload=None):
    calls = {"providers": [], "preload": [], "options": []}

    class SessionOptions:
        def __init__(self):
            self.intra_op_num_threads = None
            self.inter_op_num_threads = None

    class Session:
        def __init__(self, path, sess_options=None, providers=None):
            calls["options"].append(sess_options)
            calls["providers"].append(list(providers))
            self._providers = list(active if active is not None else providers)

        def get_providers(self):
            return list(self._providers)

        def get_inputs(self):
            return [SimpleNamespace(name="input_values", type="tensor(float)"),
                    SimpleNamespace(name="attention_mask", type="tensor(float)")]

        def get_outputs(self):
            return [SimpleNamespace(name="layer_embeddings", shape=[None, 12, 768])]

    module = SimpleNamespace(
        get_available_providers=lambda: list(available),
        SessionOptions=SessionOptions,
        InferenceSession=Session,
    )
    if preload is not None:
        module.preload_dlls = preload
    return module, calls


class DeviceTests(unittest.TestCase):
    def test_session_providers(self):
        cuda = "CUDAExecutionProvider"
        self.assertEqual(session_providers("auto", [cuda, "CPUExecutionProvider"]),
                         [cuda, "CPUExecutionProvider"])
        self.assertEqual(session_providers("auto", ["CPUExecutionProvider"]),
                         ["CPUExecutionProvider"])
        self.assertEqual(session_providers("cpu", [cuda, "CPUExecutionProvider"]),
                         ["CPUExecutionProvider"])
        self.assertEqual(session_providers("cuda", [cuda, "CPUExecutionProvider"]),
                         [cuda, "CPUExecutionProvider"])
        with self.assertRaisesRegex(ValueError, "not available"):
            session_providers("cuda", ["CPUExecutionProvider"])

    def test_resolve_device(self):
        self.assertEqual(DEVICES, ("auto", "cpu", "cuda"))
        with patch.dict(audio.os.environ, {}, clear=False):
            audio.os.environ.pop(audio.DEVICE_ENV, None)
            self.assertEqual(resolve_device(), "auto")
            self.assertEqual(resolve_device("CPU"), "cpu")
        with patch.dict(audio.os.environ, {audio.DEVICE_ENV: "cuda"}):
            self.assertEqual(resolve_device(), "cuda")
            self.assertEqual(resolve_device("cpu"), "cpu")
        with patch.dict(audio.os.environ, {audio.DEVICE_ENV: "metal"}):
            with self.assertRaisesRegex(ValueError, "Unknown analysis device"):
                resolve_device()
        self.assertEqual(resolve_device(" "), "auto")

    def test_preload_cuda_libraries_uses_environment_folder(self):
        calls = []
        ort = SimpleNamespace(preload_dlls=lambda **options: calls.append(options))
        with TemporaryDirectory() as directory:
            with patch.dict(audio.os.environ, {audio.CUDA_DIR_ENV: directory}):
                with patch.object(audio.os, "add_dll_directory", create=True,
                                  return_value="handle") as add_directory:
                    handles = preload_cuda_libraries(ort)
            add_directory.assert_called_once_with(directory)
            self.assertEqual(handles, ["handle"])
            self.assertEqual(calls, [{"directory": str(Path(directory).resolve())}])
        with patch.dict(audio.os.environ, {audio.CUDA_DIR_ENV: str(Path("absent-folder"))}):
            with self.assertRaisesRegex(ValueError, "does not exist"):
                preload_cuda_libraries(ort)

    def test_embedder_uses_cuda_when_available(self):
        preloads = []
        module, calls = fake_onnxruntime(
            ["CUDAExecutionProvider", "CPUExecutionProvider"],
            preload=lambda **options: preloads.append(options),
        )
        with patch.dict(audio.os.environ, {}, clear=False), \
                patch.object(audio, "cuda_compute_capability", return_value=(8, 6)):
            audio.os.environ.pop(audio.CUDA_DIR_ENV, None)
            with patch.dict(sys.modules, {"onnxruntime": module}), \
                    patch.object(audio, "verify_model", side_effect=lambda path: path), \
                    patch.object(audio, "Decoder"):
                embedder = Embedder(Path("model.onnx"))
        self.assertEqual(embedder.provider, "CUDAExecutionProvider")
        self.assertEqual(calls["providers"], [["CUDAExecutionProvider", "CPUExecutionProvider"]])
        self.assertEqual(preloads, [{}])
        self.assertEqual(calls["options"][0].intra_op_num_threads, 1)

    def test_embedder_reports_cpu_fallback_in_auto_mode(self):
        module, calls = fake_onnxruntime(
            ["CUDAExecutionProvider", "CPUExecutionProvider"],
            active=["CPUExecutionProvider"],
            preload=lambda **options: None,
        )
        error = io.StringIO()
        with patch.dict(sys.modules, {"onnxruntime": module}), \
                patch.object(audio, "cuda_compute_capability", return_value=(8, 6)), \
                patch.object(audio, "verify_model", side_effect=lambda path: path), \
                patch.object(audio, "Decoder"), contextlib.redirect_stderr(error):
            embedder = Embedder(Path("model.onnx"))
        self.assertEqual(embedder.provider, "CPUExecutionProvider")
        self.assertEqual(calls["providers"], [["CUDAExecutionProvider", "CPUExecutionProvider"]])
        self.assertIn("CUDA is unavailable", error.getvalue())

    def test_embedder_rejects_inactive_cuda(self):
        module, _ = fake_onnxruntime(
            ["CUDAExecutionProvider", "CPUExecutionProvider"],
            active=["CPUExecutionProvider"],
            preload=lambda **options: None,
        )
        with patch.dict(sys.modules, {"onnxruntime": module}), \
                patch.object(audio, "cuda_compute_capability", return_value=(8, 6)), \
                patch.object(audio, "verify_model", side_effect=lambda path: path), \
                patch.object(audio, "Decoder"):
            with self.assertRaisesRegex(ValueError, "could not be activated"):
                Embedder(Path("model.onnx"), device="cuda")

    def test_embedder_falls_back_when_gpu_is_unsupported(self):
        preloads = []
        module, calls = fake_onnxruntime(
            ["CUDAExecutionProvider", "CPUExecutionProvider"],
            preload=lambda **options: preloads.append(options),
        )
        error = io.StringIO()
        with patch.dict(sys.modules, {"onnxruntime": module}), \
                patch.object(audio, "cuda_compute_capability", return_value=(5, 0)), \
                patch.object(audio, "verify_model", side_effect=lambda path: path), \
                patch.object(audio, "Decoder"), contextlib.redirect_stderr(error):
            embedder = Embedder(Path("model.onnx"))
        self.assertEqual(embedder.provider, "CPUExecutionProvider")
        self.assertEqual(calls["providers"], [["CPUExecutionProvider"]])
        self.assertEqual(preloads, [])
        self.assertIn("CUDA is unavailable", error.getvalue())

    def test_embedder_rejects_unsupported_gpu_in_cuda_mode(self):
        module, calls = fake_onnxruntime(["CUDAExecutionProvider", "CPUExecutionProvider"])
        with patch.dict(sys.modules, {"onnxruntime": module}), \
                patch.object(audio, "cuda_compute_capability", return_value=(5, 0)), \
                patch.object(audio, "verify_model", side_effect=lambda path: path), \
                patch.object(audio, "Decoder"):
            with self.assertRaisesRegex(ValueError, "could not be activated"):
                Embedder(Path("model.onnx"), device="cuda")
        self.assertEqual(calls["providers"], [])

    def test_embedder_falls_back_when_cuda_session_fails(self):
        preloads = []
        module, calls = fake_onnxruntime(
            ["CUDAExecutionProvider", "CPUExecutionProvider"],
            preload=lambda **options: preloads.append(options),
        )
        original = module.InferenceSession

        class FailingSession(original):
            def __init__(self, path, sess_options=None, providers=None):
                if "CUDAExecutionProvider" in (providers or []):
                    raise RuntimeError("CUDA failure")
                super().__init__(path, sess_options=sess_options, providers=providers)

        module.InferenceSession = FailingSession
        error = io.StringIO()
        with patch.dict(sys.modules, {"onnxruntime": module}), \
                patch.object(audio, "cuda_compute_capability", return_value=(8, 6)), \
                patch.object(audio, "verify_model", side_effect=lambda path: path), \
                patch.object(audio, "Decoder"), contextlib.redirect_stderr(error):
            embedder = Embedder(Path("model.onnx"))
        self.assertEqual(embedder.provider, "CPUExecutionProvider")
        self.assertEqual(calls["providers"], [["CPUExecutionProvider"]])
        self.assertIn("CUDA is unavailable", error.getvalue())

    def test_embedder_rejects_cuda_session_failure(self):
        module, _ = fake_onnxruntime(
            ["CUDAExecutionProvider", "CPUExecutionProvider"],
            preload=lambda **options: None,
        )

        class FailingSession(module.InferenceSession):
            def __init__(self, path, sess_options=None, providers=None):
                raise RuntimeError("CUDA failure")

        module.InferenceSession = FailingSession
        with patch.dict(sys.modules, {"onnxruntime": module}), \
                patch.object(audio, "cuda_compute_capability", return_value=(8, 6)), \
                patch.object(audio, "verify_model", side_effect=lambda path: path), \
                patch.object(audio, "Decoder"):
            with self.assertRaisesRegex(ValueError, "could not be activated"):
                Embedder(Path("model.onnx"), device="cuda")

    def test_embedder_rejects_cuda_without_provider(self):
        module, _ = fake_onnxruntime(["CPUExecutionProvider"])
        with patch.dict(sys.modules, {"onnxruntime": module}), \
                patch.object(audio, "verify_model", side_effect=lambda path: path), \
                patch.object(audio, "Decoder"):
            with self.assertRaisesRegex(ValueError, "not available"):
                Embedder(Path("model.onnx"), device="cuda")

    def test_cpu_device_skips_cuda_preload(self):
        preloads = []
        module, calls = fake_onnxruntime(
            ["CUDAExecutionProvider", "CPUExecutionProvider"],
            preload=lambda **options: preloads.append(options),
        )
        with patch.dict(sys.modules, {"onnxruntime": module}), \
                patch.object(audio, "verify_model", side_effect=lambda path: path), \
                patch.object(audio, "Decoder"):
            embedder = Embedder(Path("model.onnx"), device="cpu")
        self.assertEqual(embedder.provider, "CPUExecutionProvider")
        self.assertEqual(calls["providers"], [["CPUExecutionProvider"]])
        self.assertEqual(preloads, [])

    def test_cli_device_option(self):
        self.assertIsNone(parser().parse_args(["status"]).device)
        self.assertEqual(parser().parse_args(["--device", "cuda", "status"]).device, "cuda")
        with self.assertRaises(SystemExit):
            parser().parse_args(["--device", "metal", "status"])


def cuda_provider_available():
    try:
        import onnxruntime
    except ImportError:
        return False
    return "CUDAExecutionProvider" in onnxruntime.get_available_providers()


@unittest.skipUnless(
    DEFAULT_MODEL.is_file() and shutil.which("ffmpeg") and shutil.which("ffprobe"),
    "The integration test requires the pinned model, FFmpeg and FFprobe.",
)
class ProviderIntegrationTests(unittest.TestCase):
    def test_cpu_device_is_reported(self):
        self.assertEqual(Embedder(DEFAULT_MODEL, device="cpu").provider, "CPUExecutionProvider")

    @unittest.skipUnless(cuda_provider_available(), "CUDA execution provider is not available.")
    def test_cuda_matches_cpu(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        path = folder / "reference.wav"
        time = np.arange(4 * SAMPLE_RATE, dtype=np.float64) / SAMPLE_RATE
        samples = (np.sin(2 * np.pi * 440 * time) + 0.3 * np.sin(4 * np.pi * 440 * time)) * 0.4
        with wave.open(str(path), "wb") as output:
            output.setparams((1, 2, SAMPLE_RATE, 0, "NONE", ""))
            output.writeframes((samples * 32767).astype("<i2").tobytes())
        cpu = Embedder(DEFAULT_MODEL, device="cpu")
        cuda = Embedder(DEFAULT_MODEL, device="cuda")
        self.assertEqual(cuda.provider, "CUDAExecutionProvider")
        self.assertGreater(float(cpu.embed(path) @ cuda.embed(path)), 0.99999)
