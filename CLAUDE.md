# GoodGlass: notes for AI coding agents

Local photo and video search and culling. Python 3.12, one web page, SQLite. Windows and Mac.
What it's for: `docs/NORTH-STAR.md`. Index format: `docs/INDEX-FORMAT.md`. API: `docs/API.md`.

## Where things are
- `webui.py`: the app's server, updater, settings, Cull. `webui.html`: the whole page.
- `mediaindex.py`: indexing, search, faces, database. `aesthetics.py`: photo tips.
- `desktop.py`: everything that differs between Windows and Mac. `movedata.py`, `migrate.py`: moving a library.
- `mcp_server.py`: search for AI apps. `getffmpeg.py`: fetches ffmpeg at install.
- `installer/`, `scripts/build_installer.py`, `.github/workflows/installers.yml`: installers and releases.

## Must not break
- Never modify, move or hard-delete someone's original photos, except a move they asked for that can be undone.
- Everything stays on the computer. No photo or path is sent anywhere.
- Keep `MEDIA_INDEX_*`, `media-index.db`, the `X-Media-Index` header, `"app": "media-index"` and the bundle id: installed
  copies depend on them.
- This repo is public: no real names, private folders, emails or keys, in code, tests or commit messages.
- Tests stay in temp folders. Never use ports 8000 or 8767, or a real library, on a developer's computer.

## Work cheaply
- `webui.py`, `webui.html` and `mediaindex.py` are huge. Search, then read only the lines you need. Never read them whole.
- One agent, no sub-agents, unless the user asks. No audits of the whole repo: review the diff.
- Run only the test that covers the change: `tests/index_check.py` (index, faces), `tests/app_check.py` (app, updates,
  moving), `tests/disk_space_check.py` (model download), `tests/coach_check.py`, `tests/shoot_tip_check.py` (tips).
  Show only the end of the output.
- Let GitHub do the slow testing. Save up changes and push once: each push that touches code runs about 15 minutes of
  install, update and failed-update tests on both systems. Wait with one background `gh run watch`, then read only the
  failed lines.

## Release
Raise `VERSION` in `webui.py` and the version in `pyproject.toml` and `uv.lock`, push, then tag `vX.Y.Z`. The tag tests it
and makes a draft release. Publishing the draft offers it to every installed copy, so a person decides that.
