# How Similarity Works

Foo Sonic MERT finds songs that **sound alike** by listening directly to the audio files on your computer. It does not look at genres you typed in, streaming history, or internet databases-and it never uploads your music anywhere. Everything runs locally and offline.

## The big picture

Imagine trying to organize thousands of songs on a giant table so that songs with a similar feel-similar instruments, tempo, vocal tone, energy, and production style-sit near each other.

To do that automatically, Foo Sonic MERT turns every song into a compact **musical fingerprint** (also called an *embedding*). Once every track has a fingerprint stored in a local database, finding similar tracks is simply a matter of asking: *"Which songs sit closest to this one?"*

## Step 1: Listening to the right parts of a song

Decoding an entire 10-minute track would be slow, and intros or fade-outs do not always represent what a song sounds like. Instead, FFmpeg decodes small, representative slices of mono audio at **24 kHz**:

- **Normal tracks (longer than 15 seconds):** three **5-second excerpts** centered at **20%**, **50%**, and **80%** of the track's length.
- **Short tracks (15 seconds or less):** up to the first **15 seconds** in one slice.

Before analyzing the slices, Foo Sonic MERT handles a few real-world audio quirks automatically:

- **Fair volume comparison:** Each excerpt is centered and scaled so a quiet vintage recording and a loudly mastered track are judged by their musical sound, not just volume.
- **Silence detection:** If the excerpts sound silent, the engine scans the entire track across all channels. Truly silent files are remembered separately so they are not re-analyzed on every update. If a multi-channel recording only has audio on certain channels, it picks the strongest channel.
- **Decoder fallback:** If FFmpeg struggles with an unusual file (or a quirky MP3 header), it retries with a forced MP3 mode-and inside foobar2000, it can fall back to foobar2000's own audio decoder.

### Optional boundary fingerprints (start and end)

If you enable **Calculate boundary vectors** (or run the backfill tool later), the engine also listens to the **first 5 seconds** and **last 5 seconds** of each track. These extra snapshots are not used for basic similarity searches, but they help [Sonic Journeys](journey.md) choose tracks whose endings and beginnings flow naturally together.

## Step 2: Turning sound into a musical fingerprint

Each audio excerpt is fed into **MERT-v1-95M**, an open music-understanding model trained on roughly 20,000 hours of music without relying on human text labels. Because it learned directly from raw sound, it picks up nuances like:

- Timbre and instrumentation (warm acoustic guitar vs. distorted synth)
- Rhythm, groove, and density
- Harmonic texture and vocal character
- Overall mood and production style

Internally, the model examines the sound across **12 layers** of detail, producing **768 numbers per layer** for each excerpt. Foo Sonic MERT averages those layers and excerpts together and scales the result to a consistent length. The final output is a single list of **768 numbers** representing the track's overall sound.

## Step 3: Saving fingerprints in a local catalog

Fingerprints are saved in a local **SQLite database** (`sonic.sqlite3`) on your computer:

- **Compact storage:** Each main fingerprint takes **3 KB** (3,072 bytes). Even a huge library of 400,000 tracks fits in roughly 1.2 GB. Optional start/end boundary fingerprints are stored at half precision (**1.5 KB each**).
- **Incremental updates:** Each entry records the file path, last-modified timestamp, and file size. Re-running the indexer only analyzes new or changed files.
- **Built-in safety checks:** Every catalog stores a unique ID tied to the exact model file. Variants of the model (`fp32`, `int8`, `fp16`) each get their own ID so fingerprints from different model builds are never accidentally mixed.
- **Automatic calibration:** After indexing finishes (or when you run `calibrate`), Foo Sonic MERT samples up to **512 tracks** to measure how tightly or loosely clustered *your* library is. Other features like [Discovery](discovery.md) and [Sonic Journeys](journey.md) use this measurement to adapt their thresholds automatically.

## Step 4: Scoring similarity

When you ask for tracks similar to a reference song:

1. **Look up the reference fingerprint.** If the song is already indexed and unchanged, Foo Sonic MERT reads its fingerprint straight from the database. Otherwise, it analyzes the file on the fly.
2. **Compare against every indexed track.** It scans the catalog in memory-friendly batches of **4,096 tracks** at a time. There are no approximate shortcuts-every track in the catalog (or in your active **Similarity filter**) is checked directly.
3. **Measure cosine similarity.** For each pair of fingerprints, it calculates **cosine similarity**-a number measuring how closely the two directions align:

| Score           | What it means                                                             |
| --------------- | ------------------------------------------------------------------------- |
| **1.00**        | Virtually identical sound (or another copy/edition of the same recording) |
| **High**        | Very similar instrumentation, mood, texture, or style                     |
| **Around 0.00** | Unrelated sound                                                           |
| **Negative**    | Strongly contrasting musical characteristics                              |

4. **Return the top matches.** The reference track itself is excluded, and the highest-scoring tracks are returned (up to 100 tracks; **20 by default**).

### Several seeds and "more like this, less like that"

- **Selection centroid:** When you select several tracks, Foo Sonic MERT averages their fingerprints into one direction and finds tracks closest to that combined sound. All selected reference tracks are excluded from the results.
- **Likes and dislikes:** Choose **More like this, less like that…** to mark selected tracks as **Like** or **Dislike**. At least one track must stay set to Like. The **Balanced blend (Rocchio)** ranking (the default) forms the search direction from the centroid of the liked tracks minus the centroid of the disliked tracks, so results lean toward the liked sound and away from the disliked one.
- **Match each liked sound (with variety):** The alternative ranking scores every track against each liked seed individually using a low-temperature soft-max attraction, then subtracts a penalty for similarity to the nearest disliked track. Tracks close to a disliked seed are vetoed outright; the veto threshold is calibrated from the catalog and can be overridden on the command line. All liked and disliked seed tracks are excluded, and the best candidates are reordered with maximal marginal relevance (MMR) on centered fingerprints so several liked sounds and varied directions are represented. The catalog is still scanned in bounded batches and only a small candidate pool is kept in memory.

On the command line the default stays `--ranking rocchio`; pass `--ranking multi-seed` to use individual seed matching. For that mode `--diversity` sets the MMR variety weight (default `0.25`, `0` disables variety) and `--veto-threshold` overrides the calibrated dislike veto.

> Because the exact meaning of a score like `0.85` depends on the AI model and how varied your library is, relative order matters more than the raw number. A score of `0.85` in a jazz-only collection means something different than `0.85` in a mix of classical, metal, and techno.

## Hardware and privacy

- **CPU or GPU:** Analysis runs on your CPU by default. An optional NVIDIA CUDA add-on speeds up indexing on supported GPUs, and GPU and CPU fingerprints are interchangeable so you never have to rebuild your catalog when switching.
- **Read-only and offline:** Your audio files are never modified, and no track data is sent over the network after setup.

## Where to go next

Pure similarity is great for finding the absolute closest sonic twins-which sometimes means several tracks from the same album or alternate takes of the same song.

- To explore a **more varied** mix of artists, albums, and sounds around your seed track, see [How Discovery Works](discovery.md).
- To build a **smooth musical bridge** from one song to another, see [How Sonic Journey Works](journey.md).
