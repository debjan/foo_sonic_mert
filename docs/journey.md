# How Sonic Journey Works

Have you ever wanted to go from a calm ambient track to an energetic electronic anthem-or from folk to jazz-without a jarring mood swing?

**Sonic Journey** builds a musical bridge between two or more tracks you choose. It picks intermediate songs from your library so that every step sounds like a natural, gradual move toward the next destination.

The same route planner powers both:

- **Create sonic journey** in foobar2000 (right-click two or more tracks and pick how many songs to place between each pair, from 0 to **20**; single-pair journeys default to **9** intermediate tracks), with optional **minimum/maximum duration** limits.
- **DJ Stretch** (`Playback → Foo Sonic MERT → DJ Stretch`), which automatically weaves transition tracks between what is playing now and what comes next.

## The big picture

```mermaid
flowchart TD
    A["Start track and Destination track"] --> B["Center fingerprints around your library average"]
    B --> C{"Auto mode: already close enough?"}
    C -- "Yes" --> D["Go straight from Start to Destination"]
    C -- "No" --> E["Place evenly spaced stepping stones along the path"]
    E --> F["Keep top candidates for each stop"]
    F --> G["Find the smoothest chain (minimize biggest jump)"]
    G --> H["Blend in outro-to-intro boundary matching (if available)"]
    H --> I["Check files, durations, duplicate songs, and distinct artists"]
    I --> J["Final smooth journey playlist"]
```

## Step 1: Focus on what makes songs different (catalog centering)

Just like in [Discovery](discovery.md), Sonic Journey estimates your library's **average sound** from a sample of up to **512 tracks** (when at least 64 tracks are indexed) and subtracts it from every track's fingerprint.

This pulls the entire music map so that the center represents an "average song" in your collection. Routes then follow real musical contrasts rather than drifting through shared background traits.

## Step 2: Check if a bridge is even needed (Auto mode)

When you use **Auto mode**, you set a *maximum* number of intermediate tracks instead of a fixed count.

First, Sonic Journey measures how far apart your start and end tracks are. If they are already closer than your library's **comfort threshold** (calibrated automatically from how close typical neighboring tracks sit in your collection; `0.065` by default), it skips the detour completely and connects them directly.

## Step 3: Place stepping stones along the way

When bridge tracks are needed, Sonic Journey imagines a straight line in musical space from **Start (0%)** to **Destination (100%)** and places evenly spaced **stops** along it.

For example, if you ask for **3 intermediate tracks**, the stops sit near **25%**, **50%**, and **75%** of the way:

```mermaid
flowchart LR
    S["Start (0%)"] --> T1["Stop 1 (25%)"] --> T2["Stop 2 (50%)"] --> T3["Stop 3 (75%)"] --> D["Destination (100%)"]
```

It then scans your catalog once (filtering by your min/max duration limits if you set any) and keeps:

- Up to **192 closest candidate tracks** for each stop
- A **reserve pool** of up to **384 tracks** near the midpoint, in case a stop turns out sparse or heavily filtered

## Step 4: Find the smoothest route (no awkward jumps)

Picking the single track closest to 25%, then the one closest to 50%, then 75% can still leave one sudden leap between neighbors.

Instead, Sonic Journey evaluates the **entire chain of transitions at once** using shortest-path optimization (dynamic programming). Its default **smoothest** goal is simple:

> **Make the single biggest awkward jump in the whole journey as small as possible.**

If two different routes tie on their biggest jump, it picks the one with smaller, more even steps overall (by minimizing the sum of squared jump distances). Think of it like designing a staircase: one tiny step followed by a giant leap feels terrible, while four even steps feel effortless.

*(If a fallback route needs to be built through a very sparse library, a secondary scoring mode balances total smoothness with staying close to each planned stop.)*

## Step 5: Match how tracks actually end and begin

Two songs can have similar *overall* vibes-based on their 20%, 50%, and 80% excerpts-yet still clash at the exact moment one fades out and the next kicks in.

When **boundary fingerprints** are available (the first 5 seconds and last 5 seconds of each track; see [How Similarity Works](similarity.md)), Sonic Journey blends both views when scoring every transition from Track A to Track B:

- **80% overall track similarity** (keeps the musical mood and style coherent)
- **20% outro-to-intro similarity** (compares Track A's ending to Track B's beginning)

Keeping boundary matching at **20%** gives it a helpful tie-breaking nudge: an intro with a matching drum beat cannot trick the planner into jumping into an unrelated genre, yet tracks whose endings and beginnings flow naturally together win out over awkward cuts.

## Step 6: Keep the playlist clean, varied, and playable

Before accepting a route, Sonic Journey checks every selected intermediate track against real-world rules:

- **Accessible on disk:** Missing files are skipped.
- **Duration limits:** Tracks outside your chosen min/max duration range are rejected.
- **No repeated songs:** Different versions of the same song are recognized and excluded by normalizing titles-stripping labels like *(Live at...)*, *(Take 3)*, *(Acoustic)*, *(Remix)*, *(Remastered 2009)*, or *Reel 1 - ...*. That prevents getting both the studio take and a live version of the same song in one journey.
- **Distinct artists:** For the first **8 routing attempts**, the planner forbids repeating any artist already used in the journey (including your start and end tracks). If your library simply cannot meet that rule, it relaxes the distinct-artist requirement for up to **4 more attempts** while still forbidding missing files, wrong durations, and repeated songs.
- **Sparse-library fallback:** If the main stop pools run out of eligible tracks, it switches to the reserve midpoint pool-and can even shorten the route past exhausted stops rather than failing immediately.

## Step 7: How Auto mode chooses the ideal length

In **Auto mode**, you might say *"use up to 5 tracks if helpful."* Sonic Journey does **not** re-scan the database five times-it tests **1, 2, 3, 4, and 5 tracks** on the same candidate shortlist already in memory.

It only accepts a bridge if the bridge genuinely helps:

- The bridge's **worst single jump** must be at least **20% smaller** than jumping straight from start to finish. (No filler tracks that fail to smooth the transition!)
- As soon as it finds a route whose worst jump is at or below your library's **comfort threshold**, it stops early and returns that shortest comfortable bridge.

## Tag checks and caching

Sonic Journey checks cached artist, title, album, album artist, and duration tags to detect repeated songs and apply duration limits. Tags are cached in the SQLite catalog (`track_tags`). Interactive journeys created from foobar2000 seed that cache from the media library's own tags first and only fall back to FFprobe for indexed tracks outside the media library (or when very few tracks lack cached tags). DJ Stretch and Sonic Radio reuse the same cache and fall back to FFprobe when a track has not been read yet.

## Multi-stop journeys and DJ Stretch

If you select **three or more tracks** (for example, `Track A → Track B → Track C`), Sonic Journey plans each leg in order and stitches them together into one seamless playlist. Tracks and songs chosen for earlier legs are reserved so later legs do not repeat them.

When **DJ Stretch** runs during playback, it feeds the current track, upcoming track, and previously played tracks into this exact same planner-keeping live transitions smooth without repeating songs you already heard.

## Continue the queue (sonic radio)

Turn on **Playback -> Foo Sonic MERT -> Continue the queue** to keep playback going when the playlist ends. While a track is playing at the end of the active playlist-or when a standalone track is playing with nothing else queued-the radio picks the closest eligible unplayed track to the current song and adds it to the playback queue.

It reuses the same centered fingerprints and outro-to-intro boundary matching as Sonic Journey, but only needs a single step: it shortlists the closest indexed tracks, blends in boundary cost when boundary vectors are available, and skips the current track, missing files, recently played tracks, and different versions of already played songs. If the nearest track shares the current artist, the radio prefers a different artist when one is available.

The recent-played memory keeps the last 100 tracks and resets when you turn the radio off. A track you add to the queue yourself takes priority, **Stop after current** is respected, and the radio works in Default and Random playback order. If no eligible track is left, playback stops normally.
