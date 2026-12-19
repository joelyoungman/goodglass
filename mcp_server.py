"""MCP server over media-index.db: photo search and filters (date, camera, colour, people), similarity,
duplicates, blur, unreadable files.

Every tool returns file paths on this machine. Originals are never modified.
Run by an AI app (stdio): .venv\\Scripts\\python.exe mcp_server.py
Shared service (one process for every AI app): .venv\\Scripts\\pythonw.exe mcp_server.py --http
  then AI apps connect to http://127.0.0.1:8767/mcp (Settings > MCP server for AI apps starts it).
"""
import json
import os
import sys
import threading
import time

# Some MCP hosts (RepoQL's bridge) start servers with an empty environment. Without SYSTEMROOT, Windows
# can't load its network stack and asyncio fails on import, so put it back before anything imports asyncio.
if sys.platform == "win32":
    os.environ.setdefault("SYSTEMROOT", r"C:\Windows")

from urllib.parse import urlencode

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from starlette.responses import JSONResponse

import desktop
import mediaindex as mi

if __name__ == "__main__":  # before anything opens the library
    if desktop.DATA_MISSING:  # its drive isn't connected: say so rather than start on an empty library
        sys.exit(desktop.data_missing_message())
    if desktop.moved_to():  # this old copy's library was copied into GoodGlass: two copies mustn't share one library
        sys.exit(f"Your library has moved to {desktop.APP_NAME} ({desktop.moved_to()}). Point your AI app at "
                 f"{desktop.APP_NAME}'s mcp_server.py instead, or set MEDIA_INDEX_DATA for development.")
    if desktop.data_moving():
        sys.exit(desktop.data_moving_message())

_open_db, _folder_path = mi.open_db, mi.folder_path


def _open_library():
    """mi.open_db, unless the library is being moved to another folder (a copy an AI app started may still be running)."""
    if desktop.data_moving():
        raise ToolError(desktop.data_moving_message())
    try:
        return _open_db()
    except mi.LibraryProblem as e:
        raise ToolError(str(e)) from e


def _photo_folder(folder):
    """mi.folder_path for a `folder` an AI app gave, which may come from text it read somewhere: never one on a stranger's
    server, as just looking for it makes Windows sign in there."""
    if desktop.network_path(folder) and mi.indexed_root(str(folder).strip().strip('"')) is None:
        raise ToolError(f"{folder} isn't in one of the user's photo folders")
    return _folder_path(folder)


mi.open_db, mi.folder_path = _open_library, _photo_folder  # every tool goes through these


def _where():
    """What's indexed, for the instructions: the locations (GoodGlass's Locations tab) and how much is in the index."""
    folders = [str(p) for p in [*mi.locations(), *mi.shoots()]]
    try:
        db = mi.open_db()
        photos = db.execute("SELECT COUNT(*) FROM photos").fetchone()[0]
        videos = db.execute("SELECT COUNT(*) FROM videos WHERE error IS NULL").fetchone()[0]
    except Exception:  # no index yet
        photos = videos = 0
    return f"{'; '.join(folders) or 'no folders yet'}; {photos:,} photos and {videos:,} videos indexed"


UI_PORT = int(os.environ.get("MEDIA_INDEX_PORT", 8000))  # where GoodGlass's own window is, for ui_link

mcp = MCPServer(
    "goodglass",
    instructions=(
        f"Search the user's local photo and video library ({_where()}) by description, date taken, "
        "camera, main colour and the people in them (faces the user has named), plus visual similarity, duplicates, "
        "blur and unreadable files. Videos are found by what their frames show (media 'videos' or 'all'). "
        "Results are file paths. Describe what is visible in the photo, in plain "
        "English; put dates, cameras, colours and names in the filters, not the description. "
        "Use `folder` to limit to a subfolder (a relative name starts in the first location) or give a full path. "
        "Each result has a `ui_link` to the same view in GoodGlass, the user's local photo app (if it's running): "
        "give it to them so they can look, pick and tidy up there without spending tokens. Everything stays on "
        "this computer: the tools only read the photos and the index."
    ),
)


# Every tool only reads photos and the index, so RepoQL and other MCP clients may call them freely.
READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=False)


def ui_link(folder=None, **params):
    """Link to the same view in GoodGlass (webui.py)."""
    params = {k: v for k, v in {**params, "folder": folder}.items() if v}
    return f"http://localhost:{UI_PORT}/?" + urlencode(params)


FILTERS_DOC = """
    Filters (all optional, combined with AND):
      date_from / date_to: 'YYYY', 'YYYY-MM' or 'YYYY-MM-DD', inclusive, on the EXIF date taken
        (photos without a date are left out when a date filter is used).
      camera: part of the camera or lens name, e.g. 'E-M10', 'ILCE-7M3', 'iPhone', 'DJI', '28-75'.
      color: a main colour covering at least 15% of the photo: red, orange, yellow, green, teal, blue,
        purple, pink, brown, black, grey, white.
      person: a name from list_people (photos where the user named that face, plus "likely" ones).
      min_faces: at least this many faces, e.g. 1 for photos of people, 8 for group photos."""


def _with_info(rows):
    for r in rows:
        info = mi.photo_info(r["path"]) or {}
        r.update({k: info[k] for k in ("taken", "camera", "people") if k in info})
    return rows


def search_photos(
    query: str, limit: int = 20, folder: str | None = None, date_from: str | None = None,
    date_to: str | None = None, camera: str | None = None, color: str | None = None,
    person: str | None = None, min_faces: int | None = None, media: str = "all",
) -> dict:
    """Find photos and videos matching a description of what's in them, e.g. 'band on stage with purple lights',
    'red car in a field', 'kids on the beach at sunset'. Scores are relative: compare within one search.
    media: "all" (default), "photos" or "videos". A video is ranked by its best-matching frame: its result has
    media="video", t (seconds into the video of that frame) and duration. camera, color, person and min_faces
    only apply to photos, so they leave videos out."""
    filters = dict(date_from=date_from, date_to=date_to, camera=camera, color=color, person=person, min_faces=min_faces)
    rows = _with_info(mi.search(query, limit, folder, media, **filters))
    return {"results": rows, "ui_link": ui_link(folder, q=query, media=None if media == "all" else media)}


search_photos.__doc__ += FILTERS_DOC
mcp.tool(annotations=READ_ONLY)(search_photos)


def filter_photos(
    limit: int = 50, folder: str | None = None, date_from: str | None = None, date_to: str | None = None,
    camera: str | None = None, color: str | None = None, person: str | None = None, min_faces: int | None = None,
) -> dict:
    """List photos by date, camera, colour or person without describing them, newest first,
    e.g. everything from December 2017, or every photo of Sam."""
    filters = dict(date_from=date_from, date_to=date_to, camera=camera, color=color, person=person, min_faces=min_faces)
    rows = mi.filter_photos(limit, folder, **filters)
    link = ui_link(view="person", name=person) if person and not any(v for k, v in filters.items() if k != "person") else None
    return {"results": _with_info(rows), **({"ui_link": link} if link else {})}


filter_photos.__doc__ += FILTERS_DOC
mcp.tool(annotations=READ_ONLY)(filter_photos)


@mcp.tool(annotations=READ_ONLY)
def list_people() -> dict:
    """People the user has named in GoodGlass's People tab, with how many photos each is in.
    Use a name as the `person` filter of search_photos / filter_photos."""
    groups = mi.face_groups(limit=1_000_000)
    return {
        "people": mi.people(),
        "unnamed_face_groups": len(groups),
        "ui_link": ui_link(view="people"),
    }


@mcp.tool(annotations=READ_ONLY)
def photo_details(path: str) -> dict:
    """Date taken, camera, lens, exposure, GPS, main colours, face count and named people for one photo."""
    info = mi.photo_info(path)
    if info is None:
        raise ValueError(f"not in the index: {path}")
    return info


@mcp.tool(annotations=READ_ONLY)
def similar_photos(path: str, limit: int = 20, folder: str | None = None) -> dict:
    """Find photos that look like the given photo: one that's indexed, or any image inside an indexed folder."""
    try:
        rows = mi.similar(path, limit, folder)
    except ValueError as e:  # not one of the user's photos: say so in plain words
        raise ToolError(str(e)) from e
    return {"results": rows, "ui_link": ui_link(folder, similar=path)}


@mcp.tool(annotations=READ_ONLY)
def find_duplicates(kind: str = "exact", folder: str | None = None, max_groups: int = 100) -> dict:
    """Groups of duplicate photos, biggest first.
    kind="exact": byte-identical files (safe to keep one).
    kind="copies": the same photo resized or re-saved (usually safe to keep the largest).
    kind="videos": copies of one video (same size and bytes, or same name, length and picture).
    kind="bursts": shots of the same moment a second apart (pick the best, not true duplicates). For bursts,
    best_shots[i] is the suggested best of shown[i] with plain reasons (sharpest faces, eyes open, smiling,
    well exposed), and problems lists shots that are blurry, have eyes closed or are badly exposed.
    A RAW file and its JPEG twin are never counted as duplicates. renamed lists files in the shown groups that have
    a name the user gave them rather than a camera's: usually their own edit of a favourite, so keep those."""
    if kind not in ("exact", "videos", *mi.LOOKALIKE):
        raise ValueError(f"kind must be exact, videos, copies or bursts, not {kind!r}")
    groups = (mi.exact_duplicates(folder) if kind == "exact" else mi.video_duplicates(folder) if kind == "videos"
              else mi.near_duplicates(folder, kind))
    out = {
        "groups": len(groups),
        "redundant_files": sum(len(g) - 1 for g in groups),
        "shown": groups[:max_groups],
        "ui_link": ui_link(folder, view="dupes", kind=kind),
    }
    out["renamed"] = [p for g in out["shown"] for p in g if mi.renamed(p)]
    if kind == "bursts":
        quality = mi._quality([p for g in out["shown"] for p in g])
        out["best_shots"] = [dict(zip(("path", "reasons"), mi.judge_group(g, quality)[:2])) for g in out["shown"]]
        out["problems"] = {p: mi.problems(q) for p, q in quality.items() if mi.problems(q)}
    return out


@mcp.tool(annotations=READ_ONLY)
def blurry_photos(limit: int = 50, folder: str | None = None) -> dict:
    """Blurriest photos first, for review. sharpness is measured on the sharpest part of each photo,
    so a sharp subject on a soft background is not counted as blurry, and photos with an in-focus face
    are left out altogether. Below about 60 is usually blurry, but plain scenes (fog, open water,
    night sky) also score low: check before removing."""
    return {"results": mi.blurry(limit, folder), "ui_link": ui_link(folder, view="blurry")}


@mcp.tool(annotations=READ_ONLY)
def unreadable_photos(folder: str | None = None) -> dict:
    """Image files that could not be decoded (corrupt, truncated, or unsupported), with the error."""
    return {"results": mi.corrupt(folder), "ui_link": ui_link(folder, view="unreadable")}


@mcp.tool(annotations=READ_ONLY)
def index_status() -> dict:
    """How many photos and videos are indexed, quality-checked and unreadable, and which locations are indexed."""
    db = mi.open_db()
    photos, checked, detailed, dated = db.execute(
        "SELECT COUNT(*), COUNT(sharpness), COUNT(details_v), COUNT(taken) FROM photos"
    ).fetchone()
    faces, named = db.execute("SELECT COUNT(*), COUNT(person) FROM faces").fetchone()
    return {
        "photos_indexed": photos,
        "photos_with_quality_checks": checked,
        "photos_with_exif_colours_faces": detailed,
        "photos_with_date_taken": dated,
        "faces_found": faces,
        "faces_named": named,
        "unreadable": db.execute("SELECT COUNT(*) FROM errors").fetchone()[0],
        "videos_indexed": db.execute("SELECT COUNT(*) FROM videos WHERE error IS NULL").fetchone()[0],
        "video_frames": db.execute("SELECT COUNT(*) FROM video_frames").fetchone()[0],
        "videos_unreadable": db.execute("SELECT COUNT(*) FROM videos WHERE error IS NOT NULL").fetchone()[0],
        "locations": [{"path": str(l), "connected": l.is_dir()} for l in mi.locations()],
        "database": str(mi.DB_PATH),
    }


# ---------- shared service ----------

HTTP_PORT = int(os.environ.get("MEDIA_INDEX_MCP_PORT", 8767))  # another port only for trying out a second copy
MODEL_IDLE_SECONDS = 1800  # release the search model (about 1.5 GB of graphics memory) after 30 idle minutes; reloading takes ~40 s
_model_lock = threading.Lock()
_last_use = [time.time()]
_load_model = mi.model


def _model():
    """mi.model with a lock (two sessions searching at once load it once) and a last-used time."""
    with _model_lock:
        _last_use[0] = time.time()
        return _load_model()


def _release_idle_model():
    while True:
        time.sleep(60)
        with _model_lock:
            if mi._model is not None and time.time() - _last_use[0] > MODEL_IDLE_SECONDS:
                mi._model = None
                import gc

                gc.collect()
                try:
                    import torch

                    torch.cuda.empty_cache()
                except Exception:
                    pass


@mcp.custom_route("/ping", methods=["GET"])
async def ping(request):
    """For GoodGlass's Settings: is it this service on the port, and for which library (a fingerprint, not its path)?"""
    if request.headers.get("host") not in (f"127.0.0.1:{HTTP_PORT}", f"localhost:{HTTP_PORT}"):
        return JSONResponse({"error": "bad host"}, 403)
    return JSONResponse({"app": "media-index-mcp", "library": desktop.data_id()})


def serve_http():
    """One shared copy for every AI app, on this computer only. A second copy exits quietly."""
    from mcp.server.transport_security import TransportSecuritySettings

    there = desktop.who_answers(HTTP_PORT, "/ping")
    if there is not None:
        if there.get("library") == desktop.data_id():
            return
        sys.exit(f"Port {HTTP_PORT} is used by another program, so {desktop.APP_NAME}'s MCP server can't start.")
    if sys.stderr is None:  # pythonw (no window) has nowhere to print: the web server's log goes to a file
        sys.stdout = sys.stderr = open(mi.DATA / "mcp-service-log.txt", "a", encoding="utf-8", buffering=1)
    # so GoodGlass's Settings can stop this service (any copy can: it's the one on this port)
    (mi.DATA / "mcp-service.pid").write_text(json.dumps({"pid": os.getpid(), "port": HTTP_PORT}), "utf-8")
    mi.model = _model  # embed_text/embed_images look mi.model up at call time
    threading.Thread(target=_release_idle_model, daemon=True).start()
    hosts = [f"127.0.0.1:{HTTP_PORT}", f"localhost:{HTTP_PORT}"]
    mcp.run(
        "streamable-http",
        host="127.0.0.1",
        port=HTTP_PORT,
        # refuse requests whose Host isn't this PC (DNS rebinding) and any browser page's cross-site calls
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True, allowed_hosts=hosts, allowed_origins=[f"http://{h}" for h in hosts]
        ),
    )


if __name__ == "__main__":
    if "--http" in sys.argv:
        serve_http()
    else:
        mcp.run()
