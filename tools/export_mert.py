# /// script
# requires-python = ">=3.13"
# dependencies = [
#   "torch",
#   "transformers",
#   "onnxruntime",
# ]
# ///

"""Export the pinned MERT-v1-95M encoder to a pooled-embedding ONNX model.

Development-only tool. The runtime needs only onnxruntime; reproducing the
artifact requires torch and transformers (tested with torch 2.16.0+cpu and
transformers 4.46.3):

    python tools/export_mert.py --output data/mert_v1_95m.onnx

The script downloads the pinned Hugging Face revision if needed, verifies the
weights, builds the built-in HuBERT architecture that matches the MERT state
dict exactly, exports masked mean pooling over all 12 transformer layers, and
checks ONNX Runtime output against PyTorch before printing the SHA-256.
"""

import argparse
import hashlib
import json
import sys
import urllib.request
from pathlib import Path

import numpy as np

REVISION = "12af15fef9d0ac838c3f475bfbbf26d2060dd4f5"
BASE_URL = f"https://huggingface.co/m-a-p/MERT-v1-95M/resolve/{REVISION}/"
WEIGHTS_NAME = "pytorch_model.bin"
WEIGHTS_SHA256 = "a2b8b747f72c06e0595aeae41ae5473f4364938c6b39b2c58be38c48e6bd3fcd"
SAMPLE_RATE = 24_000
LAYERS = 12
HIDDEN_SIZE = 768


def download(url: str, path: Path, expected: str | None = None) -> Path:
    if path.is_file() and (expected is None or sha256(path) == expected):
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    print(f"Downloading {url}", flush=True)
    with urllib.request.urlopen(url, timeout=120) as response, temporary.open("wb") as output:
        while chunk := response.read(1 << 20):
            output.write(chunk)
    if expected is not None and sha256(temporary) != expected:
        temporary.unlink(missing_ok=True)
        raise ValueError(f"SHA-256 mismatch for {path.name}")
    temporary.replace(path)
    return path


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def build_model(weights: Path, config_data: dict):
    import torch
    from transformers import HubertConfig, HubertModel

    config = HubertConfig(
        hidden_size=config_data["hidden_size"],
        num_hidden_layers=config_data["num_hidden_layers"],
        num_attention_heads=config_data["num_attention_heads"],
        intermediate_size=config_data["intermediate_size"],
        hidden_act=config_data["hidden_act"],
        hidden_dropout=config_data["hidden_dropout"],
        activation_dropout=config_data["activation_dropout"],
        attention_dropout=config_data["attention_dropout"],
        feat_proj_layer_norm=config_data["feat_proj_layer_norm"],
        feat_proj_dropout=config_data["feat_proj_dropout"],
        final_dropout=config_data["final_dropout"],
        layerdrop=config_data["layerdrop"],
        layer_norm_eps=config_data["layer_norm_eps"],
        feat_extract_norm=config_data["feat_extract_norm"],
        feat_extract_activation=config_data["feat_extract_activation"],
        conv_dim=config_data["conv_dim"],
        conv_stride=config_data["conv_stride"],
        conv_kernel=config_data["conv_kernel"],
        conv_bias=config_data["conv_bias"],
        num_conv_pos_embeddings=config_data["num_conv_pos_embeddings"],
        num_conv_pos_embedding_groups=config_data["num_conv_pos_embedding_groups"],
        do_stable_layer_norm=config_data["do_stable_layer_norm"],
        mask_time_prob=config_data["mask_time_prob"],
        mask_time_length=config_data["mask_time_length"],
        mask_time_min_masks=config_data["mask_time_min_masks"],
        mask_feature_prob=config_data["mask_feature_prob"],
        mask_feature_length=config_data["mask_feature_length"],
        mask_feature_min_masks=config_data["mask_feature_min_masks"],
        use_weighted_layer_sum=config_data["use_weighted_layer_sum"],
        classifier_proj_size=config_data["classifier_proj_size"],
    )
    model = HubertModel(config)
    state = torch.load(weights, map_location="cpu", weights_only=True)
    missing, unexpected = model.load_state_dict(state, strict=False)
    if missing or unexpected:
        raise ValueError(f"Unexpected state dict mismatch: {missing=} {unexpected=}")
    return model.eval().requires_grad_(False)


def pooled_model(model):
    import torch

    class PooledHubert(torch.nn.Module):
        def __init__(self, encoder):
            super().__init__()
            self.encoder = encoder

        def forward(self, input_values, attention_mask):
            outputs = self.encoder(
                input_values, attention_mask=attention_mask, output_hidden_states=True
            )
            states = outputs.hidden_states[1:]
            feature_len = states[0].shape[1]
            mask = self.encoder._get_feature_vector_attention_mask(feature_len, attention_mask)
            mask = (mask > 0).to(states[0].dtype).unsqueeze(1).unsqueeze(-1)
            stacked = torch.stack(states, dim=1)
            return (stacked * mask).sum(dim=2) / mask.sum(dim=2).clamp(min=1.0)

    return PooledHubert(model).eval().requires_grad_(False)


def export(model, output: Path, opset: int) -> None:
    import torch

    output.parent.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(0)
    samples = SAMPLE_RATE * 3
    values = rng.standard_normal((2, samples)).astype("float32")
    mask = np.ones((2, samples), dtype="float32")
    mask[1, SAMPLE_RATE * 2:] = 0
    inputs = (torch.from_numpy(values), torch.from_numpy(mask))
    temporary = output.with_suffix(output.suffix + ".tmp")
    with torch.no_grad():
        torch.onnx.export(
            model, inputs, temporary,
            input_names=["input_values", "attention_mask"],
            output_names=["layer_embeddings"],
            dynamic_axes={
                "input_values": {0: "batch", 1: "samples"},
                "attention_mask": {0: "batch", 1: "samples"},
                "layer_embeddings": {0: "batch"},
            },
            opset_version=opset,
            do_constant_folding=True,
            dynamo=False,
        )
    temporary.replace(output)


def verify(model, path: Path) -> None:
    import onnxruntime as ort
    import torch

    rng = np.random.default_rng(42)
    for seconds, mask_seconds in ((3.0, 2.0), (5.0, 5.0)):
        samples = int(SAMPLE_RATE * seconds)
        values = rng.standard_normal((2, samples)).astype("float32")
        mask = np.ones((2, samples), dtype="float32")
        if mask_seconds < seconds:
            mask[1, int(mask_seconds * SAMPLE_RATE):] = 0
        with torch.no_grad():
            expected = model(torch.from_numpy(values), torch.from_numpy(mask)).numpy()
        session = ort.InferenceSession(str(path), providers=["CPUExecutionProvider"])
        actual = session.run(None, {"input_values": values, "attention_mask": mask})[0]
        if actual.shape != (2, LAYERS, HIDDEN_SIZE):
            raise ValueError(f"Unexpected ONNX output shape: {actual.shape}")
        difference = float(np.max(np.abs(actual - expected)))
        print(f"Parity {seconds:.0f}s clip: max abs difference {difference:.2e}", flush=True)
        if difference > 1e-3:
            raise ValueError(f"ONNX output differs from PyTorch by {difference}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=Path("data/mert-download"))
    parser.add_argument("--output", type=Path, default=Path("data/mert_v1_95m.onnx"))
    parser.add_argument("--opset", type=int, default=17)
    args = parser.parse_args()
    config_path = download(BASE_URL + "config.json", args.cache / "config.json")
    weights = download(BASE_URL + WEIGHTS_NAME, args.cache / WEIGHTS_NAME, WEIGHTS_SHA256)
    config_data = json.loads(config_path.read_text(encoding="utf-8"))
    model = pooled_model(build_model(weights, config_data))
    export(model, args.output, args.opset)
    verify(model, args.output)
    size = args.output.stat().st_size
    print(f"{args.output}: {size / 1024**2:.1f} MiB, SHA-256 {sha256(args.output)}")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError) as error:
        print(error, file=sys.stderr)
        raise SystemExit(1) from None
