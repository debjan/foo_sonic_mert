# Foo Sonic MERT

Foo Sonic MERT is a local audio-similarity component for foobar2000 x64 on Windows. It indexes a music library and can find similar tracks, create varied discovery playlists and build sonic journeys.

This is a modified version of [Foo Sonic](https://github.com/thomasandro/foo_sonic) that uses MERT-v1-95M model ([paper](https://arxiv.org/abs/2306.00107)) instead MusiCNN ([paper](https://arxiv.org/abs/1909.06654)), and both can coexist.

The main difference is that **MusiCNN is a small, supervised music tagger model**, while **MERT-v1-95M is a large, self-supervised music representation model**.

| Point                  | MusiCNN                                                                | MERT-v1-95M                                                                    |
| ---------------------- | ---------------------------------------------------------------------- | ------------------------------------------------------------------------------ |
| **Architecture**       | Musically motivated CNN with convolutional layers and temporal pooling | Convolutional audio frontend followed by a 12-layer Transformer                |
| **Size**               | About 792k parameters                                                  | About 95M parameters                                                           |
| **Training objective** | Supervised multilabel classification                                   | Self-supervised masked prediction of acoustic and musical representations      |
| **Training data**      | MagnaTagATune or Million Song Dataset                                  | About 20,000 hours of music                                                    |
| **Format**             | ONNX, 3 MB, `onnxruntime` only                                         | `pytorch_model.bin`, 377 MB custom `MERTModel`, needs `torch` + `transformers` |
| **Input**              | 16 kHz log-mel patches                                                 | 24 kHz raw waveform, zero-mean / unit-variance normalized                      |
| **Embedding**          | 200-d                                                                  | 768-d (12 layers)                                                              |
| **Catalog size**       | ~305 MiB for 400k tracks                                               | ~1.17 GiB for 400k tracks                                                      |

## Install

1. Download the Windows x64 `.fb2k-component` archive from GitHub Releases.
2. In foobar2000, open **Preferences -> Components -> Install**, select the archive and restart foobar2000.
3. Download the engine archive (`foo_sonic_mert-<version>-x64-engine.zip`) and set **Preferences -> Advanced -> Tools -> Foo Sonic MERT -> Folder containing foo_sonic_mert engine** to the extracted engine folder.
4. Use **Library -> Foo Sonic MERT -> Index new or changed tracks** to build the catalog.

The engine archive contains Python, FFmpeg, FFprobe and the MERT model.
The component and engine are kept separate.

## Usage

- After indexing, right-click tracks and choose **Foo Sonic MERT -> Find 20 similar tracks**. Selecting several tracks searches for their combined sound.
- Choose **More like this, less like that…** to mark selected tracks as Like or Dislike and steer the search away from unwanted sounds. In the dialog you can keep the default **Balanced blend (Rocchio)** ranking or choose **Match each liked sound (with variety)** to follow each liked track individually while avoiding disliked tracks and adding variety.
- Choose **Discover similar tracks** for a more varied set of results (also works with several selected tracks).
- Select two or more tracks and choose **Create sonic journey** to build a route between them.
- Use **Playback -> Foo Sonic MERT -> DJ Stretch** to add automatic transitions during playback.
- Use **Playback -> Foo Sonic MERT -> Continue the queue** to keep playing when the playlist ends by queueing the closest sounding track that has not played recently.
- Use **Library -> Foo Sonic MERT -> One from each sound cluster** or **Strangest tracks** for library-wide discovery, and right-click a single track for **Albums like this one**.
- Open **Library -> Foo Sonic MERT -> Index status** to review coverage, retry failed files or clean up unavailable paths.

After indexing, use **Index new or changed tracks** again to process new or changed files. The default analysis concurrency is 4; it can be set under **Library -> Foo Sonic MERT -> Parallel analyses**.

Enable **Calculate boundary vectors** under **Preferences -> Advanced -> Tools -> Foo Sonic MERT** to compute start/end journey vectors during indexing; otherwise they can be computed on demand from **Index status**. (They help journeys choose tracks that connect naturally at the actual transition point)

[More details and overview](docs/overview.md)

## Command line

From a development checkout:

```powershell
uv run python -m foo_sonic --help
uv run python -m foo_sonic status
uv run python -m foo_sonic --db {db-path} index 'D:\Music' --workers 4
uv run python -m foo_sonic --db {db-path} backfill-boundaries --workers 4
uv run python -m foo_sonic --db {db-path} similar 'D:\Music\track.flac' --limit 5 --json
uv run python -m foo_sonic --db {db-path} similar 'D:\Music\like1.flac' 'D:\Music\like2.flac' --dislike 'D:\Music\avoid.flac'
uv run python -m foo_sonic --db {db-path} similar 'D:\Music\like1.flac' 'D:\Music\like2.flac' --dislike 'D:\Music\avoid.flac' --ranking multi-seed --diversity 0.25
uv run python -m foo_sonic --db {db-path} clusters --count 20 --m3u8 clusters.m3u8
uv run python -m foo_sonic --db {db-path} strange --limit 20
uv run python -m foo_sonic --db {db-path} albums 'D:\Music\track.flac' --group album --json
uv run python -m foo_sonic --db {db-path} bridge --from 'D:\Music\a1.flac' 'D:\Music\a2.flac' --to 'D:\Music\b1.flac' --count 3
```

`index` scans files and directories recursively; pass `--boundaries` to compute journey boundary vectors during the same pass. `backfill-boundaries` computes missing start/end vectors for already indexed tracks without re-embedding them. `status` reports catalog coverage, errors and boundary backfill progress. `similar` returns the nearest indexed tracks; pass several seed tracks to match their combined sound, add `--dislike` to steer away from a track, or use `--discover` for results varied across artists, albums and sound. `--ranking multi-seed` scores each liked seed separately, penalizes and vetoes disliked similarity, and applies MMR variety (`--diversity`, default `0.25`); `--veto-threshold` overrides the calibrated dislike veto threshold.

## Optional GPU acceleration

CPU analysis is the default. A CUDA add-on is available as a separate engine archive:

- **CUDA:** `foo_sonic_mert-<version>-x64-engine-gpu-cuda.zip` uses CUDA 13 on an NVIDIA GPU with compute capability 7.5 or newer (Turing or later) and a CUDA 13 driver (580 or newer). It includes the CUDA 13 and cuDNN 9 runtime libraries.

Extract it over the CPU engine folder; GPU and CPU embeddings remain interchangeable, so the catalog does not need to be rebuilt.

Pass `--device cpu|auto|cuda` to the CLI. In foobar2000, choose the analysis device under **Library -> Foo Sonic MERT -> Analysis device**.
