# Foo Sonic MERT - Overview

Foo Sonic MERT is a local, offline music-discovery tool for foobar2000. It listens directly to the audio files on your computer, builds a compact map of how every track sounds, and uses that single map to power three ways of exploring your library:

1. **[Similarity](similarity.md)** - find the songs that sound most like a track you pick.
2. **[Discovery](discovery.md)** - find similar songs with more variety across artists, albums, and sound.
3. **[Sonic Journey](journey.md)** - build a smooth musical bridge between two or more tracks (also powering **DJ Stretch** during playback).

Everything happens locally on your PC: your audio files are only ever read, never modified, and nothing is sent to the cloud.

## How the whole system fits together

```mermaid
flowchart TD
    A["Your music library (read-only audio files)"] --> B["FFmpeg decodes short excerpts"]
    B --> C["MERT-v1-95M AI model"]
    C --> D["Local SQLite catalog (768-number fingerprints)"]

    B -. "Optional start/end 5s slices" .-> C
    A -. "Cached via media library or FFprobe" .-> T["Track tags (artist, title, album, duration)"]
    D --> CAL["Automatic library calibration and centering"]

    D --> SIM["Similarity: closest tracks by sound"]
    D --> DISC["Discovery: varied, duplicate-free matches"]
    T --> DISC
    CAL --> DISC

    D --> JRN["Sonic Journey and DJ Stretch: smooth bridges"]
    T --> JRN
    CAL --> JRN
```

First, your library is **indexed once** (and updated incrementally whenever you add or change files). Each track becomes a **768-number musical fingerprint** (~3 KB per track) stored in a local SQLite database. Along the way, optional **boundary fingerprints** (the first and last 5 seconds of each track), cached **tags**, and **calibration stats** tailor the system to your specific collection.

## Choosing the right mode

All three features start from the same musical fingerprints, but they answer different listening questions:

| Feature                         | Question it answers                                          | How it picks tracks                                                                                                                                                                                                        | Best for                                                                              |
| ------------------------------- | ------------------------------------------------------------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------- |
| **[Similarity](similarity.md)** | *"What sounds the most like this song?"*                     | Checks every indexed track and ranks by cosine similarity (exact match order).                                                                                                                                             | Finding sonic twins, closely matching moods, or tracks for a focused playlist.        |
| **[Discovery](discovery.md)**   | *"What else relates to this song without repeating myself?"* | Pulls a wide **close / mid / explorer** shortlist, caps artists (**2**) and albums (**1**), removes duplicate recordings/remasters, and picks a balanced 50/50 mix of closeness and sonic variety.                         | Exploring forgotten corners of your library and building fresh radio-style playlists. |
| **[Sonic Journey](journey.md)** | *"How do I get smoothly from Song A to Song B?"*             | Centers your music map, places evenly spaced stops between the tracks, finds the chain with the smallest worst jump, blends in **20%** outro-to-intro boundary matching when available, and avoids repeated songs/artists. | Seamless mood transitions, curated playlists, and automatic **DJ Stretch** playback.  |

## Quick glossary

- **Musical fingerprint (embedding):** A list of 768 numbers produced by the **MERT-v1-95M** model from short excerpts of a track (usually three 5-second clips at 20%, 50%, and 80%). Tracks with similar instruments, rhythm, harmony, and feel get fingerprints pointing in similar directions.
- **Cosine similarity:** A score from `-1` to `1` measuring how closely two fingerprints point in the same direction. Higher means more alike.
- **Catalog calibration:** An automatic check of up to 512 indexed tracks that measures how spread out *your* music library is, so duplicate-detection and Auto-journey thresholds adapt naturally to your collection.
- **Catalog centering:** Subtracting your library's "average sound" before comparing differences between tracks. This removes shared background similarity so real musical contrasts stand out in Discovery and Sonic Journeys.
- **Boundary vectors:** Optional fingerprints of each track's **first 5 seconds** and **last 5 seconds**, helping Sonic Journeys pick tracks whose endings and beginnings flow naturally together.

## Read the full guides

- [How Similarity Works](similarity.md) - audio sampling, MERT-v1-95M fingerprints, SQLite storage, and exact cosine search.
- [How Discovery Works](discovery.md) - tiered shortlists, artist/album caps, smart duplicate filtering, and variety balancing (MMR).
- [How Sonic Journey Works](journey.md) - stepping stones, smoothest-path routing, outro-to-intro boundary matching, Auto mode, and DJ Stretch.
