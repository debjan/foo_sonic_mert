"""Compare quantized MERT ONNX models against the fp32 reference.

Runs with the repository virtualenv (or a bundled engine folder), so it uses
the same ONNX Runtime build and execution provider as the component:

    python tools/eval_quantized.py --music D:\\Music --limit 30 --json report.json

Every audio file is decoded once through the runtime front end, then each
model (the reference and every `mert_v1_95m.*.onnx` variant next to it) embeds
the same clips. The report shows per-track cosine similarity, top-k neighbour
overlap, embedding time and model size against the reference.
"""

import argparse
import hashlib
import json
import platform
import statistics
import sys
import time
from datetime import datetime, UTC
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from foo_sonic_mert.audio import (
    CUDA_ERROR_MESSAGE,
    CUDA_MIN_COMPUTE_CAPABILITY,
    DEVICES,
    DIMENSIONS,
    MODEL_LAYERS,
    PROVIDER_ERROR_MESSAGES,
    PROVIDER_FALLBACK_MESSAGES,
    PROVIDER_NAMES,
    Decoder,
    TrackError,
    audible_clips,
    cuda_compute_capability,
    preload_cuda_libraries,
    resolve_device,
    session_providers,
    wave_batch,
)

AUDIO_SUFFIXES = {
    ".aac", ".aif", ".aiff", ".ape", ".flac", ".m4a", ".mp3", ".ogg",
    ".opus", ".wav", ".wma", ".wv",
}
DEFAULT_REFERENCE = Path("data/mert_v1_95m.onnx")


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def find_models(reference: Path, selected: list[Path] | None) -> list[Path]:
    if selected:
        return selected
    reference = reference.resolve()
    variants = sorted(reference.parent.glob(f"{reference.stem}.*.onnx"))
    return [reference, *(path for path in variants if path != reference)]


def find_tracks(music: Path, limit: int) -> list[Path]:
    if music.is_file():
        return [music]
    if not music.is_dir():
        raise ValueError(f"Music path does not exist: {music}.")
    tracks = sorted(
        (path for path in music.rglob("*")
         if path.is_file() and path.suffix.lower() in AUDIO_SUFFIXES),
        key=lambda path: str(path).lower(),
    )
    return tracks[:limit]


def open_session(path: Path, device: str, ort):
    """Create a session like Embedder, without the pinned fp32 hash check."""
    available = ort.get_available_providers()
    providers = session_providers(device, available)
    if providers[0] == "CUDAExecutionProvider":
        capability = cuda_compute_capability()
        cuda_ready = capability is not None and capability >= CUDA_MIN_COMPUTE_CAPABILITY
        if device == "cuda" and not cuda_ready:
            raise ValueError(CUDA_ERROR_MESSAGE)
        if cuda_ready:
            preload_cuda_libraries(ort)
        else:
            providers = ["CPUExecutionProvider"]
            print(PROVIDER_FALLBACK_MESSAGES["CUDAExecutionProvider"], file=sys.stderr, flush=True)
    options = ort.SessionOptions()
    options.intra_op_num_threads = 1
    options.inter_op_num_threads = 1
    try:
        session = ort.InferenceSession(str(path), sess_options=options, providers=providers)
    except Exception as error:
        if device == "auto" and providers[0] != "CPUExecutionProvider":
            print(PROVIDER_FALLBACK_MESSAGES[providers[0]], file=sys.stderr, flush=True)
            session = ort.InferenceSession(
                str(path), sess_options=options, providers=["CPUExecutionProvider"],
            )
        elif device in PROVIDER_NAMES:
            raise ValueError(PROVIDER_ERROR_MESSAGES[PROVIDER_NAMES[device]]) from error
        else:
            raise
    active = session.get_providers()
    provider = active[0] if active else "CPUExecutionProvider"
    if device in PROVIDER_NAMES and provider != PROVIDER_NAMES[device]:
        raise ValueError(PROVIDER_ERROR_MESSAGES[PROVIDER_NAMES[device]])
    if (device == "auto" and providers[0] != "CPUExecutionProvider"
            and provider != providers[0]):
        print(PROVIDER_FALLBACK_MESSAGES[providers[0]], file=sys.stderr, flush=True)
    return session, provider


def run_clips(session, provider: str, values: np.ndarray, mask: np.ndarray) -> np.ndarray:
    feed = {"input_values": values, "attention_mask": mask}
    output, = session.run(None, feed)
    if output.shape != (values.shape[0], MODEL_LAYERS, DIMENSIONS):
        raise ValueError(f"Unexpected model output shape: {output.shape}.")
    vector = output.mean(axis=(0, 1))
    norm = float(np.linalg.norm(vector))
    if not np.isfinite(norm) or norm <= 0:
        raise ValueError("Model returned an invalid embedding.")
    return vector / norm


def rank_neighbors(vectors: np.ndarray) -> list[list[int]]:
    count = len(vectors)
    rankings = []
    for index in range(count):
        scores = vectors @ vectors[index]
        scores[index] = -np.inf
        rankings.append([int(other) for other in np.argsort(-scores, kind="stable")])
    return rankings


def compare(reference: list[np.ndarray], variant: list[np.ndarray], top_k: int) -> dict:
    reference_matrix = np.stack(reference)
    variant_matrix = np.stack(variant)
    cosines = np.einsum("ij,ij->i", reference_matrix, variant_matrix)
    result = {
        "cosine": {
            "mean": float(cosines.mean()),
            "min": float(cosines.min()),
            "p5": float(np.percentile(cosines, 5)),
        },
        "below_0_99": int((cosines < 0.99).sum()),
        "below_0_95": int((cosines < 0.95).sum()),
        "tracks": len(cosines),
    }
    if len(cosines) < 2:
        return result
    effective_k = min(top_k, len(cosines) - 1)
    reference_ranks = rank_neighbors(reference_matrix)
    variant_ranks = rank_neighbors(variant_matrix)
    overlaps = [
        len(set(expected[:effective_k]) & set(actual[:effective_k])) / effective_k
        for expected, actual in zip(reference_ranks, variant_ranks)
    ]
    top1 = [expected[0] == actual[0] for expected, actual in zip(reference_ranks, variant_ranks)]
    result.update({
        "top_k": effective_k,
        "top_k_overlap": float(np.mean(overlaps)),
        "top_1_agreement": float(np.mean(top1)),
    })
    return result


def evaluate(models: list[Path], reference: Path, tracks: list[Path], decoder: Decoder,
             device: str, top_k: int, ort) -> dict:
    clips = []
    skipped = []
    for path in tracks:
        try:
            if not (audible := audible_clips(decoder.clips(path))):
                raise TrackError("No audible audio was found in the FFmpeg excerpts.")
            clips.append((path, wave_batch(audible)))
        except (TrackError, OSError) as error:
            skipped.append({"track": path.name, "error": str(error)})
            print(f"Skipping {path.name}: {error}", file=sys.stderr, flush=True)
    if not clips:
        raise ValueError("No track could be decoded for evaluation.")

    print(f"Tracks: {len(clips)} decoded, {len(skipped)} skipped; device: {device}.", flush=True)
    results = {}
    embeddings = {}
    for model in models:
        load_start = time.perf_counter()
        session, provider = open_session(model, device, ort)
        load_ms = (time.perf_counter() - load_start) * 1000
        print(f"Embedding {len(clips)} tracks with {model.name} on {provider}...", flush=True)
        # Warm up graph optimization and caches on the first track.
        run_clips(session, provider, *clips[0][1])
        timings = []
        vectors = []
        failed = None
        for _, (values, mask) in clips:
            start = time.perf_counter()
            try:
                vector = run_clips(session, provider, values, mask)
            except Exception as error:
                failed = str(error)
                break
            timings.append((time.perf_counter() - start) * 1000)
            vectors.append(vector)
        entry = {
            "path": str(model),
            "sha256": sha256(model),
            "size_bytes": model.stat().st_size,
            "provider": provider,
            "load_ms": round(load_ms, 1),
        }
        if failed is not None:
            entry["error"] = failed
            print(f"  failed: {failed}", file=sys.stderr, flush=True)
        else:
            entry.update({
                "median_ms": round(statistics.median(timings), 1),
                "min_ms": round(min(timings), 1),
                "max_ms": round(max(timings), 1),
            })
            embeddings[model.name] = vectors
            print(f"  {entry['median_ms']:.0f} ms/track median, loaded in {load_ms:.0f} ms.", flush=True)
        results[model.name] = entry

    reference_name = reference.name
    comparisons = {}
    if reference_name in embeddings:
        for name, vectors in embeddings.items():
            if name != reference_name:
                comparisons[name] = compare(embeddings[reference_name], vectors, top_k)
    return {"models": results, "comparisons": comparisons, "skipped": skipped}


def print_report(report: dict, top_k: int) -> None:
    print("\nModel summary:")
    reference = report["models"][report["reference"]]
    for name, entry in report["models"].items():
        size = entry["size_bytes"] / 1024**2
        if "error" in entry:
            print(f"  {name:28s} {size:7.1f} MiB  {entry['provider']:24s} failed: {entry['error']}")
            continue
        speed = ""
        if "median_ms" in entry and "median_ms" in reference and entry["median_ms"] > 0:
            speed = f"  ({reference['median_ms'] / entry['median_ms']:.2f}x)"
        print(f"  {name:28s} {size:7.1f} MiB  {entry['provider']:24s} "
              f"{entry['median_ms']:8.0f} ms/track{speed}")
    if not report["comparisons"]:
        print("\nNo variant produced embeddings to compare.")
        return
    print(f"\nComparison against {report['reference']} (top-{top_k} neighbours):")
    for name, metrics in report["comparisons"].items():
        cosine = metrics["cosine"]
        line = (f"  {name:28s} cosine mean {cosine['mean']:.4f}, min {cosine['min']:.4f}, "
                f"p5 {cosine['p5']:.4f}; <0.99: {metrics['below_0_99']}/{metrics['tracks']}")
        if "top_k_overlap" in metrics:
            line += (f"; top-{metrics['top_k']} overlap {metrics['top_k_overlap'] * 100:.1f}%, "
                     f"top-1 {metrics['top_1_agreement'] * 100:.1f}%")
        print(line)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--music", type=Path, required=True,
                        help="Audio file or folder of tracks to evaluate.")
    parser.add_argument("--limit", type=int, default=30, help="Maximum tracks to evaluate.")
    parser.add_argument("--reference", type=Path, default=DEFAULT_REFERENCE)
    parser.add_argument("--models", type=Path, nargs="+",
                        help="Models to compare (default: reference plus sibling variants).")
    parser.add_argument("--device", choices=DEVICES, default=None,
                        help="Execution device; defaults to FOO_SONIC_MERT_DEVICE or auto.")
    parser.add_argument("--top-k", type=int, default=5)
    parser.add_argument("--json", type=Path, help="Write the full report as JSON.")
    args = parser.parse_args()
    if args.limit < 1:
        raise ValueError("--limit must be at least 1.")
    if args.top_k < 1:
        raise ValueError("--top-k must be at least 1.")

    import onnxruntime as ort

    reference = args.reference.resolve()
    if not reference.is_file():
        raise ValueError(f"Reference model not found: {args.reference}.")
    models = find_models(args.reference, args.models)
    for model in models:
        if not model.is_file():
            raise ValueError(f"Model not found: {model}.")
    device = resolve_device(args.device)
    if not (tracks := find_tracks(args.music, args.limit)):
        raise ValueError(f"No supported audio files found in {args.music}.")
    decoder = Decoder()
    results = evaluate(models, reference, tracks, decoder, device, args.top_k, ort)
    report = {
        "created": datetime.now(UTC).isoformat(timespec="seconds"),
        "platform": platform.platform(),
        "processor": platform.processor() or platform.machine(),
        "python": platform.python_version(),
        "onnxruntime": ort.__version__,
        "available_providers": ort.get_available_providers(),
        "device": device,
        "reference": reference.name,
        "tracks": [path.name for path in tracks],
        **results,
    }
    print_report(report, args.top_k)
    if args.json:
        args.json.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(f"\nReport written to {args.json}.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError) as error:
        print(error, file=sys.stderr)
        raise SystemExit(1) from None
