# Foo Sonic 1.1.0 for Windows x64

## Install and update

1. Use the bundled Windows x64 `.fb2k-component` package.
   Published versions are available on [GitHub Releases](https://github.com/thomasandro/foo_sonic/releases).
2. In 64-bit foobar2000 on Windows, open **Preferences → Components → Install**
   and select the downloaded file. Apply the change and restart foobar2000.
3. For a fresh install, add your music to the foobar2000 media library, then
   choose **Library → Foo Sonic → Index new or changed tracks**. By default,
   this creates `foo_sonic/sonic.sqlite3` in your foobar2000 profile.

For an update, install the new package the same way. Foo Sonic reuses the existing
index. If you keep the index in a custom location, check **Preferences →
Advanced → Tools → Foo Sonic → SQLite index path**. The bundle ships with Python,
FFmpeg, FFprobe and the audio model. Indexing and playlists work offline.

## Create a DJ Stretch playlist

Select the source playlist and choose **Playback → Foo Sonic → Create DJ Stretch
playlist…**. Choose **Normal** to use the current playlist order or **Random** to
shuffle the source tracks. Set the number of intermediate tracks per transition
from 0 to 20. The results appear in a separate playlist.

If an intermediate file becomes unavailable at the final check, Foo Sonic saves
the other results and reports the skipped path in **View → Console**.

## Use DJ Stretch during playback

1. Set **Playback → Order** to **Default** or **Random** and start playback in a
   playlist.
2. Choose **Playback → Foo Sonic → DJ Stretch** to turn it on. Foo Sonic prepares
   a sonic transition in the background and queues the intermediate tracks before
   returning to the next original title. Your original playlist keeps its tracks
   and order.
3. In **Playback → Foo Sonic → Track counts…**, set a fixed count or select
   **Use Auto mode** and set the maximum. Both settings default to 3 and accept
   0 to 20 tracks. Auto uses the journey planner to choose a useful number of
   tracks and can keep a direct transition. Use 0 to always play directly.
   Use the same **DJ Stretch** menu command again to turn it off.

In **Random**, Foo Sonic picks a destination from the playing playlist and
queues it after the intermediate tracks. For a direct Auto transition, it
queues the destination alone. This works with the native playback queue.

If Queue Viewer is already queuing random tracks, choose **Suspendre
l’anticipation** in Queue Viewer 0.7.4 to let DJ Stretch plan the next
transition when the queue is free. Manually queued tracks keep their priority.

DJ Stretch gives priority to manually queued tracks. Playback follows
foobar2000's selected order if a transition arrives too late or a fixed count
cannot be filled. In both modes, DJ Stretch remembers
played intermediate tracks until playback stops or DJ Stretch is turned off.
It skips those tracks and versions it can identify from artist and title tags.

## Find music and create journeys

- Right-click one track and choose **Foo Sonic → Find 20 similar tracks** or
  **Discover similar tracks**. Choose **Foo Sonic → Similar track count**
  in the same context menu to change the limit for both modes. Pick a preset
  or use **Custom…** for any number from 1 to 100. Foo Sonic remembers the
  selection and shows the limit for both search commands.
  Discovery limits repetitions of tagged artists and albums and removes
  detected duplicates, so it can return fewer tracks.
- Select two or more tracks and choose **Foo Sonic → Create sonic journey**.
  Arrange the selected tracks, choose an exact count or enable **Auto** with a
  maximum, and set optional duration bounds for the intermediate tracks. Select
  **Preview route** to inspect the order, then **Create playlist** to save it.
  Journey tracks are deduplicated across all segments using the artist and
  base song title. Recognized take, reel, live and remaster annotations are
  ignored when comparing titles. Older Windows-1252 tags are read alongside UTF-8.
  Select one version of a song as a journey stop.

## Maintain the index

In **Index status**, choose **Create playlist of unindexed tracks** to turn the
pending Media Library entries into a foobar2000 playlist. Close the dialog to
view it, then select a batch and choose **Foo Sonic → Index current selection**.
Previously recorded errors and silent files keep their existing status.

Use **Library → Foo Sonic → Parallel analyses** to choose 1, 2, or 4
tracks at a time. The default is 4. Foo Sonic remembers the setting and uses
it for the next library update, selection update, or retry of failed files.

- **Library → Foo Sonic → Index new or changed tracks** scans the foobar2000
  media library and reuses completed work. Rerun it after adding or replacing files.
- Select one or more tracks in a playlist, right-click and choose **Foo Sonic →
  Index current selection** to index a smaller batch. This uses the same index,
  reuses unchanged entries and can start a new index on a fresh profile.
- **Library → Foo Sonic → Index status** shows catalogue totals, coverage of the
  current media library and the last error recorded for a listed file. Select
  **Retry failed files** to retry previous errors. Completed batches are kept if
  you stop the retry.
- During indexing and retries, Foo Sonic can use foobar2000's own decoder if
  FFmpeg fails or returns excerpts without usable audio. A full decode must
  confirm silence on every channel before a file is counted as silent and
  excluded from similarity searches. Silent files are checked again if changed.
  When the mono mix cancels audible channels, the engine can analyze one
  original channel instead.
- In **Index status**, choose **Clean up old paths…** to preview stale paths
  and confirm their removal from the index. Foo Sonic requires an accessible
  local folder with an unchanged indexed track in it. Paths on disconnected
  drives, network shares or in folders it cannot verify are kept. Foo Sonic
  checks each proposed path again before removing its index entry.

## Third-party notices and sources

- **foobar2000 SDK and pfc**. The notices are in
  `licenses/foobar2000-SDK.txt` and `licenses/pfc.txt`.
- **CPython 3.13.17**. The Windows embeddable distribution is from
  [Python.org](https://www.python.org/downloads/release/python-31317/).
  Its license is in `engine/python/LICENSE.txt`. The installed `._pth` points
  to the packages and Foo Sonic alongside the runtime.
- **Python packages**. NumPy 2.2.6, ONNX Runtime 1.23.2, and their dependencies are
  the pinned PyPI wheels. Their notices and license files are in their
  respective `.dist-info` directories under `engine/packages/`.
- **MusiCNN**. `engine/data/musicnn_embedding.onnx` is the unchanged embedding
  model from [AudioMuse-AI v5.0.0-model](https://github.com/NeptuneHub/AudioMuse-AI/releases/tag/v5.0.0-model).
  The [AudioMuse-AI notice](https://github.com/NeptuneHub/AudioMuse-AI/blob/main/LICENSE)
  identifies the MusiCNN model as ISC. The original license is included as
  `licenses/MusiCNN-ISC.txt`.
- **FFmpeg and FFprobe**. The executables and shared libraries under
  `engine/ffmpeg/bin/` are the unmodified LGPL shared members of
  `ffmpeg-n8.1.3-41-ga8029b6528-win64-lgpl-shared-8.1.zip` from the
  [FFmpeg-Builds release](https://github.com/FFmpeg-Builds/FFmpeg-Builds/releases/tag/autobuild-2026-11-26-12-56).
  License texts are in `licenses/`. The companion `foo_sonic-1.1.0-ffmpeg-source.zip`
  provides [the upstream FFmpeg revision](https://github.com/FFmpeg/FFmpeg/tree/a8029b6528fecbcb5d99b331cfc76e6467b9bc77)
  and the [build recipes and patches](https://github.com/FFmpeg-Builds/FFmpeg-Builds/tree/d05871a37b5fc80e00714c708edec35c7b9ebfb0).
  The recipes record the sources and build settings of the additional libraries
  compiled into the shared build.
- **Microsoft Visual C++**. The app-local C++ runtime DLLs come from the
  Visual Studio x64 CRT REDIST directory and are subject to the
  [Microsoft redistribution terms](https://learn.microsoft.com/en-us/cpp/windows/redistributing-visual-cpp-files).
