"""Build the int8 dynamic and fp16 variants of the pinned MERT ONNX model.

Development-only tool. The runtime keeps loading the fp32 model; the variants
are for size, speed and embedding-fidelity comparison:

    python tools/quantize_mert.py
    python tools/quantize_mert.py --variants int8
    python tools/quantize_mert.py --variants fp16

Writes `mert_v1_95m.int8.onnx` (~117 MiB) and `mert_v1_95m.fp16.onnx`
(~180 MiB) next to the source and prints their SHA-256. The int8 variant
quantizes MatMul/Gemm weights to QInt8 with per-channel scales and 7-bit
(reduce_range) weights so it stays accurate on non-VNNI x86-64 CPUs; the fp16
variant keeps float32 inputs and outputs so it is a drop-in for the runtime
session. fp16 only speeds up GPU execution providers; on CPU it runs but is
slower than fp32.
"""

import argparse
import hashlib
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from foo_sonic_mert.audio import DIMENSIONS, MODEL_LAYERS, SAMPLE_RATE, verify_model

VARIANTS = ("int8", "fp16")


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def build_int8(source: Path, target: Path) -> None:
    from onnxruntime.quantization import QuantType, quantize_dynamic

    temporary = target.with_suffix(".onnx.tmp")
    try:
        quantize_dynamic(
            str(source), str(temporary),
            op_types_to_quantize=["MatMul", "Gemm"],
            per_channel=True,
            reduce_range=True,
            weight_type=QuantType.QInt8,
        )
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


def build_fp16(source: Path, target: Path) -> None:
    import onnx
    from onnxruntime.transformers.float16 import convert_float_to_float16

    temporary = target.with_suffix(".onnx.tmp")
    try:
        model = onnx.load(str(source))
        converted = convert_float_to_float16(model, keep_io_types=True, disable_shape_infer=True)
        onnx.save(converted, str(temporary))
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


def verify(reference: Path, variant: Path) -> None:
    import onnxruntime as ort

    options = ort.SessionOptions()
    options.intra_op_num_threads = 1
    options.inter_op_num_threads = 1
    rng = np.random.default_rng(42)
    samples = 2 * SAMPLE_RATE
    values = rng.standard_normal((2, samples)).astype("float32")
    mask = np.ones((2, samples), dtype="float32")
    inputs = {"input_values": values, "attention_mask": mask}

    expected_session = ort.InferenceSession(
        str(reference), sess_options=options, providers=["CPUExecutionProvider"],
    )
    actual_session = ort.InferenceSession(
        str(variant), sess_options=options, providers=["CPUExecutionProvider"],
    )
    inputs_expected = [item.name for item in expected_session.get_inputs()]
    inputs_actual = [item.name for item in actual_session.get_inputs()]
    outputs_actual = actual_session.get_outputs()
    if inputs_actual != inputs_expected or len(outputs_actual) != 1:
        raise ValueError(f"Unexpected {variant.name} inputs or outputs: {inputs_actual}.")
    expected, = expected_session.run(None, inputs)
    actual, = actual_session.run(None, inputs)
    if actual.shape != (2, MODEL_LAYERS, DIMENSIONS) or not np.isfinite(actual).all():
        raise ValueError(f"Unexpected {variant.name} output: {actual.shape}.")
    reference_vector = expected.mean(axis=(0, 1))
    variant_vector = actual.mean(axis=(0, 1))
    cosine = float(np.dot(reference_vector, variant_vector) / (
        np.linalg.norm(reference_vector) * np.linalg.norm(variant_vector)
    ))
    difference = float(np.max(np.abs(actual - expected)))
    print(f"Parity {variant.name}: cosine {cosine:.5f}, max abs difference {difference:.5f}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path("data/mert_v1_95m.onnx"))
    parser.add_argument("--output-dir", type=Path, default=Path("data"))
    parser.add_argument("--variants", nargs="+", choices=VARIANTS, default=list(VARIANTS))
    args = parser.parse_args()
    source = verify_model(args.source)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    for variant in dict.fromkeys(args.variants):
        target = args.output_dir / f"{source.stem}.{variant}.onnx"
        {"int8": build_int8, "fp16": build_fp16}[variant](source, target)
        verify(source, target)
        size = target.stat().st_size
        print(f"{target}: {size / 1024**2:.1f} MiB, SHA-256 {sha256(target)}", flush=True)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError) as error:
        print(error, file=sys.stderr)
        raise SystemExit(1) from None
