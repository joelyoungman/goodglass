# GoodGlass

Find the good shots, in one shoot or a whole lifetime of photos. On your own computer, with your originals left
exactly as they were.

- **Cull a shoot.** Choose any folder. GoodGlass groups the bursts, suggests the best of each moment and says why, and
  flags the blurry and eyes-closed frames. Pick, reject and star with Lightroom's keys, then copy your picks to a Selects
  folder. RAW and JPEG stay together, and videos are in there too.
- **Search your library.** Type "band on stage with lights" and find it, in photos and videos. Name people once and find
  every photo of them. Track down duplicates, blurry shots and files that no longer open.
- **Get better.** Short tips say what made a photo work and what its settings did. They never mark you wrong.
- **Use any AI, or none.** Switch on the MCP server and Claude, Cursor, LM Studio or another AI app can search your photos.

Everything runs on your computer and nothing is uploaded. Your photos are only ever read, unless you ask GoodGlass to
tidy them, and then they go to the Recycle Bin or a folder you can put them back from. What it learns is kept in one
[open database](docs/INDEX-FORMAT.md) that any tool can read.

## Install

Get it from the [latest release](https://github.com/joelyoungman/goodglass/releases/latest). It needs the internet the
first time. GoodGlass tells you when there's a newer version, and **Update** installs it.

**Windows 10 or 11 (64-bit):** run `GoodGlassSetup.exe`. Windows may say it protected your PC, because the installer
isn't signed yet: click **More info**, then **Run anyway**. (If Smart App Control is on, Windows won't offer that.) A recent
NVIDIA card (GTX 16 or RTX series) makes indexing much faster; without one it uses the processor.

**Mac (M1 or later, macOS 15 or later):** unzip `GoodGlass-mac.zip` and double-click **Install GoodGlass**. The first time,
macOS can't check it: click **Done**, then go to System Settings > Privacy & Security and click **Open Anyway**.

The first time it reads photos, GoodGlass downloads its image model once (4.3 GB). Keep about 10 GB free.

## Using it

Open GoodGlass, choose a shoot folder and start culling; press **?** for the keys. To search everything, turn on **Photo
library** in Settings and add your photo folders. The [guide](docs/GUIDE.md) covers the rest, including
[uninstalling](docs/GUIDE.md#uninstalling).

## Help

Something wrong, or an idea? [Open an issue](https://github.com/joelyoungman/goodglass/issues). If an install failed,
attach `setup-log.txt` from the install folder (`%LOCALAPPDATA%\GoodGlass`, or `~/Library/Application Support/GoodGlass`).
Issues are public, so check a log or screenshot for anything private first.

## Licence

Copyright Joel Young. [PolyForm Small Business 1.0.0](LICENSE.md): free for personal use and for small businesses,
which includes most working photographers. The licence has the exact limits. The code is here to read and change under
those terms; it isn't an open source licence. [Third-party parts](THIRD-PARTY.md) keep their own licences.

## Running from the code

With [uv](https://docs.astral.sh/uv/) and ffmpeg installed (`--extra cuda` for an NVIDIA card on Windows):

```
uv sync --extra cpu
uv run --no-sync python scripts/build_installer.py --models
uv run --no-sync python webui.py
```

Then open http://localhost:8000. A checkout keeps its data beside the code (`MEDIA_INDEX_DATA` changes that).
`python scripts/build_installer.py` builds this computer's installer into `dist/` (Windows needs
[Inno Setup 6](https://jrsoftware.org/isinfo.php)). GitHub Actions builds and tests both, including updating from an
older copy, and a `v*` tag makes a draft release. Platform differences live in `desktop.py`; what GoodGlass is aiming for
is in the [north star](docs/NORTH-STAR.md).
