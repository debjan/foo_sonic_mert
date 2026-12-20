import tempfile
import unittest
from pathlib import Path

import numpy as np

from tools import eval_quantized, quantize_mert


def onnx_available():
    try:
        import onnx  # noqa: F401
        from onnxruntime.quantization import quantize_dynamic  # noqa: F401
    except ImportError:
        return False
    return True


class EvaluationTests(unittest.TestCase):
    def test_compare_identical_vectors(self):
        vectors = [np.array([1.0, 0.0, 0.0]), np.array([0.0, 1.0, 0.0]),
                   np.array([0.0, 0.0, 1.0])]
        metrics = eval_quantized.compare(vectors, vectors, top_k=2)
        self.assertAlmostEqual(metrics["cosine"]["mean"], 1.0)
        self.assertAlmostEqual(metrics["cosine"]["min"], 1.0)
        self.assertEqual(metrics["below_0_99"], 0)
        self.assertEqual(metrics["top_k"], 2)
        self.assertAlmostEqual(metrics["top_k_overlap"], 1.0)
        self.assertAlmostEqual(metrics["top_1_agreement"], 1.0)

    def test_compare_detects_changed_neighbours(self):
        reference = [np.array([1.0, 0.0, 0.0]), np.array([0.9, 0.1, 0.0]),
                     np.array([0.0, 1.0, 0.0]), np.array([0.0, 0.9, 0.1])]
        variant = [np.array([1.0, 0.0, 0.0]), np.array([0.0, 1.0, 0.0]),
                   np.array([0.9, 0.1, 0.0]), np.array([0.0, 0.9, 0.1])]
        metrics = eval_quantized.compare(reference, variant, top_k=1)
        self.assertEqual(metrics["tracks"], 4)
        self.assertLess(metrics["cosine"]["min"], 0.99)
        self.assertGreater(metrics["below_0_95"], 0)
        self.assertLess(metrics["top_k_overlap"], 1.0)

    def test_compare_with_single_track_skips_ranking(self):
        metrics = eval_quantized.compare([np.array([1.0, 0.0])], [np.array([1.0, 0.0])], top_k=5)
        self.assertNotIn("top_k_overlap", metrics)
        self.assertEqual(metrics["tracks"], 1)

    def test_find_tracks_filters_and_limits(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            (folder / "sub").mkdir()
            for name in ("b.flac", "a.mp3", "c.txt", "sub/d.wav", "e.opus"):
                (folder / name).write_bytes(b"")
            tracks = eval_quantized.find_tracks(folder, limit=3)
            self.assertEqual([path.name for path in tracks], ["a.mp3", "b.flac", "e.opus"])
            tracks = eval_quantized.find_tracks(folder, limit=10)
            self.assertEqual([path.name for path in tracks],
                             ["a.mp3", "b.flac", "e.opus", "d.wav"])
            self.assertEqual(eval_quantized.find_tracks(folder / "c.txt", limit=10),
                             [folder / "c.txt"])
            with self.assertRaisesRegex(ValueError, "does not exist"):
                eval_quantized.find_tracks(folder / "missing", limit=1)

    def test_find_models_lists_sibling_variants(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            for name in ("mert_v1_95m.onnx", "mert_v1_95m.int8.onnx",
                         "mert_v1_95m.fp16.onnx", "other.onnx"):
                (folder / name).write_bytes(b"")
            models = eval_quantized.find_models(folder / "mert_v1_95m.onnx", None)
            self.assertEqual([path.name for path in models],
                             ["mert_v1_95m.onnx", "mert_v1_95m.fp16.onnx",
                              "mert_v1_95m.int8.onnx"])
            selected = [folder / "mert_v1_95m.onnx"]
            self.assertEqual(eval_quantized.find_models(folder / "mert_v1_95m.onnx", selected),
                             selected)

    def test_run_clips_normalizes_and_batches(self):
        calls = []

        class Session:
            def run(self, output_names, feed):
                values = feed["input_values"]
                calls.append(values.shape)
                output = np.ones((values.shape[0], 12, 768), dtype=np.float32)
                output[:, :, 0] = 2.0
                return [output]

        values = np.zeros((3, 100), dtype=np.float32)
        mask = np.ones_like(values)
        vector = eval_quantized.run_clips(Session(), "CPUExecutionProvider", values, mask)
        self.assertEqual(calls, [(3, 100)])
        expected = np.array([2.0] + [1.0] * 767)
        expected /= np.linalg.norm(expected)
        np.testing.assert_allclose(vector, expected, atol=1e-6)
        self.assertAlmostEqual(float(np.linalg.norm(vector)), 1.0, places=6)

    def test_run_clips_rejects_invalid_output(self):
        class Session:
            def run(self, output_names, feed):
                return [np.zeros((1, 12, 768), dtype=np.float32)]

        values = np.zeros((1, 100), dtype=np.float32)
        with self.assertRaisesRegex(ValueError, "invalid embedding"):
            eval_quantized.run_clips(Session(), "CPUExecutionProvider", values, values)


@unittest.skipUnless(onnx_available(), "The quantization tests require onnx.")
class QuantizationTests(unittest.TestCase):
    def make_tiny_model(self, folder: Path) -> Path:
        import onnx
        from onnx import TensorProto, helper, numpy_helper

        rng = np.random.default_rng(0)
        weight = numpy_helper.from_array(
            rng.standard_normal((64, 64)).astype(np.float32), name="weight",
        )
        node = helper.make_node("MatMul", ["input_values", "weight"], ["layer_embeddings"])
        graph = helper.make_graph(
            [node], "tiny",
            [helper.make_tensor_value_info("input_values", TensorProto.FLOAT, [1, 64])],
            [helper.make_tensor_value_info("layer_embeddings", TensorProto.FLOAT, [1, 64])],
            [weight],
        )
        model = helper.make_model(graph, opset_imports=[helper.make_opsetid("", 17)])
        model.ir_version = 8
        path = folder / "tiny.onnx"
        onnx.save(model, str(path))
        return path

    def run_model(self, path: Path):
        import onnxruntime as ort

        session = ort.InferenceSession(str(path), providers=["CPUExecutionProvider"])
        values = np.arange(64, dtype=np.float32).reshape(1, 64) / 64
        return session.run(None, {"input_values": values})[0]

    def test_int8_variant_loads_and_tracks_reference(self):
        import onnx

        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            source = self.make_tiny_model(folder)
            target = folder / "tiny.int8.onnx"
            quantize_mert.build_int8(source, target)
            self.assertLess(target.stat().st_size, source.stat().st_size)
            model = onnx.load(str(target))
            self.assertTrue(any(node.op_type == "MatMulInteger" for node in model.graph.node))
            initializer_types = {item.data_type for item in model.graph.initializer}
            self.assertIn(onnx.TensorProto.INT8, initializer_types)
            expected = self.run_model(source)
            actual = self.run_model(target)
            self.assertEqual(actual.shape, expected.shape)
            self.assertGreater(float(np.corrcoef(expected.ravel(), actual.ravel())[0, 1]), 0.99)

    def test_fp16_variant_keeps_io_types_and_tracks_reference(self):
        import onnx

        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            source = self.make_tiny_model(folder)
            target = folder / "tiny.fp16.onnx"
            quantize_mert.build_fp16(source, target)
            self.assertLess(target.stat().st_size, source.stat().st_size)
            model = onnx.load(str(target))
            initializer_types = {item.data_type for item in model.graph.initializer}
            self.assertIn(onnx.TensorProto.FLOAT16, initializer_types)
            expected = self.run_model(source)
            actual = self.run_model(target)
            self.assertEqual(actual.shape, expected.shape)
            np.testing.assert_allclose(actual, expected, atol=1e-2)

    def test_sha256_and_output_names(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sample.bin"
            path.write_bytes(b"abc")
            self.assertEqual(
                quantize_mert.sha256(path),
                "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",
            )


if __name__ == "__main__":
    unittest.main()
