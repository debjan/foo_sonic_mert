# How Discovery Works

If you ask for the 20 most similar songs to a favorite track using raw [similarity](similarity.md), the answer is accurate-but it can also be repetitive. You might get five tracks from the same album, three different remasters of the same song, and a tight cluster of tracks that all feel nearly identical.

**Discovery** (`Discover similar tracks` in foobar2000, or `--discover` on the `similar` command, e.g. `python -m foo_sonic similar <track> --discover`) solves that problem. It starts from the same similarity ranking, then widens the net, filters out duplicates and artist/album overload, and picks a playlist that balances **relevance** with **fresh variety**.

## The big picture

```mermaid
flowchart TD
    A["Ranked similarity list"] --> B["Build a tiered shortlist (close, mid, explorer)"]
    B --> C["Read cached tags (artist, title, album, album artist, MusicBrainz ID, duration)"]
    C --> D["Remove duplicates and enforce artist/album caps"]
    D --> E["Collect a slightly larger candidate pool"]
    E --> F["Pick final list balancing closeness and variety (MMR)"]
```

## Step 1: Widen the search with a tiered shortlist

Instead of looking only at the very closest 20 tracks, Discovery reaches much deeper into the similarity ranking and pulls candidates from **three bands**. Requests up to 20 use these default sizes; larger requests scale the bands proportionally.

For the default **20-track** discovery list, it looks as far out as rank **2,000**:

| Band         | Where it looks (for 20 tracks) | How many it pulls        | Role                                         |
| ------------ | ------------------------------ | ------------------------ | -------------------------------------------- |
| **Close**    | Ranks 1-40                     | 40 tracks (all of them)  | Safe, unmistakably similar matches           |
| **Mid**      | Ranks 41-400                   | 60 evenly spaced tracks  | Familiar feel from slightly wider corners    |
| **Explorer** | Ranks 401-2,000                | 100 evenly spaced tracks | Surprising finds that still relate musically |

The **mid** and **explorer** bands are ordered in a spread-out pattern and woven together with the **close** band in a repeating **2 close : 3 mid : 5 explorer** rhythm. That way, Discovery never gets stuck looking only at the top of the list.

```mermaid
flowchart LR
    C["Close band (40 tracks)"] --> M["Interleaved shortlist (2 close : 3 mid : 5 explorer)"]
    D["Mid band (60 sampled)"] --> M
    E["Explorer band (100 sampled)"] --> M
```

*(If you run Discovery with a **Similarity filter** active, it ranks the whole filtered subset first, applies the same tiered shortlist, and keeps extra tracks in reserve so you can still get a full playlist if strict rules thin out a small subset.)*

## Step 2: Check tags quickly (without slowing down searches)

Discovery needs basic track metadata-**artist**, **title**, **album**, **album artist**, **MusicBrainz recording ID**, and **duration**-to recognize duplicates and group songs by artist or album.

- It reads candidates in small parallel batches (**24 at a time**).
- It caches tags inside the SQLite catalog (`track_tags`) tied to each file's path, modification time, and size. Once a track's tags have been read, future discovery searches reuse them instantly.
- In foobar2000, Discovery seeds that cache from the media library's own tags first, so indexed tracks already in the media library do not need a per-file FFprobe scan. FFprobe only runs for indexed tracks outside the media library (or when very few tracks lack cached tags).
- Older audio tags with mixed text encodings (like legacy Windows-1252 ID3 tags) are handled cleanly.

## Step 3: Prevent duplicates and repetition

As Discovery walks through the shortlist, it enforces two kinds of variety rules:

### Artist and album limits

- **Max 2 tracks per artist**
- **Max 1 track per album** (using *album artist* when available so compilations are handled cleanly)

This stops one great album-or one prolific artist-from taking over the entire playlist.

### Smart duplicate detection

Your library might contain the same recording twice: on a studio album, a greatest-hits compilation, a stereo/mono reissue, or a 2009 remaster. Discovery flags two files as the **same recording** (including duplicates of the seed song itself) using this check:

```mermaid
flowchart TD
    Q1{"Both have MusicBrainz recording IDs?"}
    Q1 -- "Yes" --> MB{"Do the IDs match?"}
    MB -- "Yes" --> DUP["Duplicate (skip)"]
    MB -- "No" --> OK["Different recordings"]
    Q1 -- "No" --> Q2{"Same base title and compatible artist?"}
    Q2 -- "No" --> OK
    Q2 -- "Yes" --> Q3{"Duration within 2 seconds?"}
    Q3 -- "No" --> OK
    Q3 -- "Yes" --> Q4{"Audio similarity above threshold?"}
    Q4 -- "Yes" --> DUP
    Q4 -- "No" --> OK
```

When comparing titles, harmless edition suffixes like *(Remastered 2011)*, *(Mono)*, *(Stereo)*, or *(Album Version)* are ignored-while distinct versions like live recordings, acoustic versions, or remixes are treated differently.

The similarity cutoff adapts to your library's calibration:

- **With complete artist and title tags:** defaults to **0.99** (adjusted automatically from your catalog's typical nearest-neighbor spacing).
- **With incomplete tags:** requires an even stricter match (**0.9995** by default) so two different untagged tracks are rarely mistaken for each other.

## Step 4: Pick for both closeness and sonic variety

Discovery collects a bit more than you asked for-for example, up to **32 eligible tracks** when you want a **20-track** list. Now it picks the final 20 one by one using a technique called **Maximal Marginal Relevance (MMR)**:

1. Every remaining candidate gets a **relevance bonus** for being similar to your starting song.
2. Every remaining candidate gets a **variety penalty** for sounding too much like any song *already* placed in the playlist.
3. Both sides carry equal **50/50 weight**.

In plain terms, the playlist builds like this:

- **Pick 1:** The strongest overall match.
- **Pick 2:** A great match to the seed song that *doesn't* sound like a clone of Pick 1.
- **Pick 3:** A great match to the seed song that brings something distinct from Picks 1 and 2-and so on.

### Making hidden differences stand out (catalog centering)

All tracks in a music collection-and all fingerprints from an AI model-tend to share a common baseline "average sound." If you compare two songs directly without accounting for that shared baseline, they can look more alike than they really feel to a human ear.

When your catalog has at least **64 embedded tracks**, Discovery samples up to **512** tracks to estimate that shared average direction. During MMR, it subtracts the average from each candidate in the pool, re-scales the centered vectors, and measures the **variety penalty** using those centered similarities. Relevance to the seed still uses the original raw similarity score, so displayed match scores keep their usual meaning. On smaller catalogs, Discovery falls back to raw embeddings.

## What happens when a filter limits the pool?

In a normal full-library search, Discovery only picks tracks that pass the artist and album caps. When you restrict the search using a **Similarity filter** (say, a single playlist or folder), capped tracks are not thrown away-they are held in a **reserve list** and used at the end *only if* needed to reach the number of tracks you asked for.

## Library-level discovery modes

The same cached fingerprints and tags also power whole-library modes that do not need a seed track:

- **One from each sound cluster** (`Library -> Foo Sonic MERT -> One from each sound cluster`, or `clusters` on the CLI) fits deterministic spherical k-means to a bounded sample of up to 20,000 centered fingerprints, then scans the full catalog and picks the accessible track closest to each cluster centroid. It creates one playlist covering every major sound in the collection; the number of clusters uses the configured **Similar tracks per search** count, and the foobar2000 progress dialog shows clustering passes and index-scan progress.
- **Strangest tracks** (`Library -> Foo Sonic MERT -> Strangest tracks`, or `strange`) measures each track's typicality as its mean similarity to its five nearest neighbors in a deterministic reference sample of up to 2,048 tracks, excluding the track itself. Tracks with the lowest typicality are the most isolated or unusual sounds in the library.
- **Albums and artists** (right-click a single track -> **Albums like this one**, or `albums --group album|artist`) group centered track vectors into album or artist centroids. Each group gets a **cohesion** score (mean pairwise similarity of its centered tracks; single-track groups have no cohesion), groups are ranked by centroid similarity to the source track's group, and the playlist uses each matched group's most representative track. In foobar2000, albums use the media library's own tags first and only fall back to FFprobe for indexed tracks outside the library; missing tags are cached in `track_tags`, with progress reported and batches saved as they finish so an interrupted scan resumes where it stopped.
- **Group bridges** (`bridge --from ... --to ...`) generalize Sonic Journey to groups of tracks such as artists, albums, or playlists: the start and end are the groups' centroids, intermediate tracks follow the same centered stepping-stone planner and boundary matching as a normal journey, and the result starts and ends with each group's most representative track.
