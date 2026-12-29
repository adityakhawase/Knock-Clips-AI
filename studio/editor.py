"""Video editor projects: save/load projects and render an editor timeline to a finished video.

Projects are stored per user. Media can come from uploaded editor assets or from existing
Knock Clips job clips/source videos. Export is done with ffmpeg so the result is a real video file.
"""
import json
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
from pathlib import Path

from . import config, ctx, media

# --------------------------------------------------------------------------- storage

def _uid() -> str:
    return ctx.uid()


def root(uid: str | None = None) -> Path:
    d = config.USERS_DIR / (uid or _uid()) / "editor"
    d.mkdir(parents=True, exist_ok=True)
    return d


def projects_dir(uid: str | None = None) -> Path:
    d = root(uid) / "projects"
    d.mkdir(parents=True, exist_ok=True)
    return d


def assets_dir(uid: str | None = None) -> Path:
    d = root(uid) / "assets"
    d.mkdir(parents=True, exist_ok=True)
    return d


def exports_dir(uid: str | None = None) -> Path:
    d = root(uid) / "exports"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _safe_name(name: str, default: str) -> str:
    name = re.sub(r"[^\w.\- ]+", "_", Path(str(name or "")).name).strip(" .") or default
    return name[:120]


def _project_path(pid: str, uid: str | None = None) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9_\-]{6,80}", pid or ""):
        raise ValueError("Invalid project id.")
    return projects_dir(uid) / f"{pid}.json"


def _now() -> float:
    return time.time()


def _load(pid: str, uid: str | None = None) -> dict:
    p = _project_path(pid, uid)
    if not p.is_file():
        raise FileNotFoundError("Project not found.")
    return json.loads(p.read_text(encoding="utf-8"))


def _save_doc(doc: dict, uid: str | None = None) -> dict:
    doc["updated"] = _now()
    p = _project_path(doc["id"], uid)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(doc, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(p)
    return doc


def new_project(name: str = "Untitled project", data: dict | None = None) -> dict:
    pid = "p_" + uuid.uuid4().hex[:12]
    doc = {
        "id": pid,
        "name": (str(name or "Untitled project").strip() or "Untitled project")[:120],
        "created": _now(),
        "updated": _now(),
        "version": 1,
        "timeline": {
            "fps": 30,
            "width": 1920,
            "height": 1080,
            "duration": 0,
            "tracks": [
                {"id": "v1", "type": "video", "name": "Video 1", "items": [], "muted": False, "locked": False, "hidden": False},
                {"id": "v2", "type": "video", "name": "Video 2", "items": [], "muted": False, "locked": False, "hidden": False},
                {"id": "a1", "type": "audio", "name": "Audio 1", "items": [], "muted": False, "locked": False, "hidden": False},
                {"id": "t1", "type": "text", "name": "Text", "items": [], "muted": False, "locked": False, "hidden": False},
            ],
        },
        "assets": [],  # {id, kind, name, src, duration, width, height, thumb}
        "meta": {},
    }
    if isinstance(data, dict):
        # allow importing a prepared timeline/assets payload
        for k in ("timeline", "assets", "meta", "name"):
            if k in data:
                doc[k] = data[k]
        doc["name"] = (str(doc.get("name") or name).strip() or "Untitled project")[:120]
    return _save_doc(doc)


def list_projects() -> list:
    out = []
    for p in projects_dir().glob("*.json"):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            out.append({
                "id": d.get("id"),
                "name": d.get("name", "Untitled project"),
                "created": d.get("created", 0),
                "updated": d.get("updated", 0),
                "duration": (d.get("timeline") or {}).get("duration", 0),
                "assetCount": len(d.get("assets") or []),
            })
        except Exception:
            continue
    out.sort(key=lambda x: -float(x.get("updated") or 0))
    return out


def get_project(pid: str) -> dict:
    return _load(pid)


def save_project(pid: str, payload: dict) -> dict:
    doc = _load(pid)
    if not isinstance(payload, dict):
        raise ValueError("Invalid project payload.")
    if "name" in payload:
        doc["name"] = (str(payload.get("name") or doc["name"]).strip() or doc["name"])[:120]
    if "timeline" in payload and isinstance(payload["timeline"], dict):
        doc["timeline"] = sanitize_timeline(payload["timeline"], doc.get("timeline") or {})
    if "assets" in payload and isinstance(payload["assets"], list):
        doc["assets"] = sanitize_assets(payload["assets"])
    if "meta" in payload and isinstance(payload["meta"], dict):
        doc["meta"] = {str(k)[:60]: v for k, v in list(payload["meta"].items())[:200]}
    return _save_doc(doc)


def delete_project(pid: str):
    p = _project_path(pid)
    p.unlink(missing_ok=True)
    # remove exports for this project
    for f in exports_dir().glob(f"{pid}*"):
        try: f.unlink()
        except OSError: pass


def duplicate_project(pid: str) -> dict:
    doc = _load(pid)
    doc2 = json.loads(json.dumps(doc))
    doc2["id"] = "p_" + uuid.uuid4().hex[:12]
    doc2["name"] = (str(doc.get("name") or "Untitled project") + " copy")[:120]
    doc2["created"] = _now()
    doc2["updated"] = _now()
    # point exported file refs to same asset ids; assets themselves are referenced by path/url
    return _save_doc(doc2)


# --------------------------------------------------------------------------- sanitizing

def _f(v, default=0.0, lo=None, hi=None):
    try:
        n = float(v)
    except Exception:
        n = float(default)
    if n != n or n in (float("inf"), float("-inf")):
        n = float(default)
    if lo is not None: n = max(lo, n)
    if hi is not None: n = min(hi, n)
    return n


def _i(v, default=0, lo=None, hi=None):
    try:
        n = int(round(float(v)))
    except Exception:
        n = int(default)
    if lo is not None: n = max(lo, n)
    if hi is not None: n = min(hi, n)
    return n


def sanitize_assets(assets: list) -> list:
    out = []
    for a in assets[:500]:
        if not isinstance(a, dict): continue
        aid = str(a.get("id") or ("a_" + uuid.uuid4().hex[:10]))[:80]
        kind = a.get("kind") if a.get("kind") in ("video", "audio", "image") else "video"
        src = str(a.get("src") or "")[:1000]
        if not src: continue
        out.append({
            "id": aid,
            "kind": kind,
            "name": str(a.get("name") or "Asset")[:160],
            "src": src,
            "duration": _f(a.get("duration"), 0, 0, 24 * 3600),
            "width": _i(a.get("width"), 0, 0, 20000),
            "height": _i(a.get("height"), 0, 0, 20000),
            "thumb": str(a.get("thumb") or "")[:1000],
            "origin": str(a.get("origin") or "")[:300],  # e.g. job:jid:cid
        })
    return out


def sanitize_item(it: dict, track_type: str) -> dict | None:
    if not isinstance(it, dict): return None
    iid = str(it.get("id") or ("i_" + uuid.uuid4().hex[:10]))[:80]
    base = {
        "id": iid,
        "type": track_type,
        "assetId": str(it.get("assetId") or "")[:80],
        "start": _f(it.get("start"), 0, 0, 24 * 3600),
        "duration": _f(it.get("duration"), 1, 0.05, 24 * 3600),
        "offset": _f(it.get("offset"), 0, 0, 24 * 3600),  # source in-point
        "name": str(it.get("name") or "")[:160],
    }
    if track_type in ("video", "image"):
        base.update({
            "x": _f(it.get("x"), 0, -10000, 10000),
            "y": _f(it.get("y"), 0, -10000, 10000),
            "scale": _f(it.get("scale"), 1, 0.05, 20),
            "rotation": _f(it.get("rotation"), 0, -3600, 3600),
            "opacity": _f(it.get("opacity"), 1, 0, 1),
            "volume": _f(it.get("volume"), 1, 0, 4),
            "speed": _f(it.get("speed"), 1, 0.1, 10),
            "fadeIn": _f(it.get("fadeIn"), 0, 0, 30),
            "fadeOut": _f(it.get("fadeOut"), 0, 0, 30),
            "flipX": bool(it.get("flipX")),
            "flipY": bool(it.get("flipY")),
            "crop": {k: _f((it.get("crop") or {}).get(k), 0, 0, 1) for k in ("left", "right", "top", "bottom")},
            "filters": {
                "brightness": _f((it.get("filters") or {}).get("brightness"), 1, 0, 3),
                "contrast": _f((it.get("filters") or {}).get("contrast"), 1, 0, 3),
                "saturation": _f((it.get("filters") or {}).get("saturation"), 1, 0, 3),
                "temperature": _f((it.get("filters") or {}).get("temperature"), 0, -1, 1),
                "tint": _f((it.get("filters") or {}).get("tint"), 0, -1, 1),
                "blur": _f((it.get("filters") or {}).get("blur"), 0, 0, 50),
                "sharpness": _f((it.get("filters") or {}).get("sharpness"), 0, 0, 5),
                "vignette": _f((it.get("filters") or {}).get("vignette"), 0, 0, 1),
                "grayscale": _f((it.get("filters") or {}).get("grayscale"), 0, 0, 1),
                "sepia": _f((it.get("filters") or {}).get("sepia"), 0, 0, 1),
            },
            "transitionIn": sanitize_transition(it.get("transitionIn")),
            "transitionOut": sanitize_transition(it.get("transitionOut")),
        })
        if track_type == "image":
            base["volume"] = 0
    elif track_type == "audio":
        base.update({
            "volume": _f(it.get("volume"), 1, 0, 4),
            "speed": _f(it.get("speed"), 1, 0.1, 10),
            "fadeIn": _f(it.get("fadeIn"), 0, 0, 30),
            "fadeOut": _f(it.get("fadeOut"), 0, 0, 30),
        })
    elif track_type == "text":
        base.update({
            "text": str(it.get("text") or "Text")[:2000],
            "fontFamily": str(it.get("fontFamily") or "Inter")[:80],
            "fontSize": _i(it.get("fontSize"), 64, 8, 400),
            "fontWeight": _i(it.get("fontWeight"), 700, 100, 900),
            "color": str(it.get("color") or "#ffffff")[:20],
            "background": str(it.get("background") or "transparent")[:40],
            "align": it.get("align") if it.get("align") in ("left", "center", "right") else "center",
            "x": _f(it.get("x"), 0.5, 0, 1),
            "y": _f(it.get("y"), 0.5, 0, 1),
            "rotation": _f(it.get("rotation"), 0, -3600, 3600),
            "opacity": _f(it.get("opacity"), 1, 0, 1),
            "stroke": str(it.get("stroke") or "#000000")[:20],
            "strokeWidth": _f(it.get("strokeWidth"), 0, 0, 20),
            "shadow": _f(it.get("shadow"), 0, 0, 50),
            "animationIn": it.get("animationIn") if it.get("animationIn") in ("none", "fade", "slide-up", "slide-down", "pop") else "none",
            "animationOut": it.get("animationOut") if it.get("animationOut") in ("none", "fade", "slide-up", "slide-down", "pop") else "none",
        })
    else:
        return None
    return base


def sanitize_transition(t) -> dict:
    if not isinstance(t, dict): return {"type": "none", "duration": 0.4}
    typ = t.get("type") if t.get("type") in ("none", "fade", "crossfade", "slide", "wipe", "zoom") else "none"
    return {"type": typ, "duration": _f(t.get("duration"), 0.4, 0, 5)}


def sanitize_timeline(tl: dict, prev: dict) -> dict:
    out = {
        "fps": _i(tl.get("fps"), 30, 12, 60),
        "width": _i(tl.get("width"), prev.get("width", 1920), 64, 4096),
        "height": _i(tl.get("height"), prev.get("height", 1080), 64, 4096),
        "duration": _f(tl.get("duration"), 0, 0, 24 * 3600),
        "tracks": [],
    }
    tracks = tl.get("tracks") if isinstance(tl.get("tracks"), list) else prev.get("tracks", [])
    seen = set()
    for tr in tracks[:20]:
        if not isinstance(tr, dict): continue
        tid = str(tr.get("id") or ("tr_" + uuid.uuid4().hex[:8]))[:40]
        if tid in seen: tid = tid + "_" + uuid.uuid4().hex[:4]
        seen.add(tid)
        ttype = tr.get("type") if tr.get("type") in ("video", "audio", "text") else "video"
        items = []
        for it in (tr.get("items") or [])[:400]:
            si = sanitize_item(it, ttype)
            if si: items.append(si)
        out["tracks"].append({
            "id": tid,
            "type": ttype,
            "name": str(tr.get("name") or ttype.title())[:60],
            "items": items,
            "muted": bool(tr.get("muted")),
            "locked": bool(tr.get("locked")),
            "hidden": bool(tr.get("hidden")),
        })
    if not out["tracks"]:
        out["tracks"] = prev.get("tracks") or []
    # recompute duration from items
    end = 0.0
    for tr in out["tracks"]:
        for it in tr.get("items", []):
            end = max(end, float(it.get("start", 0)) + float(it.get("duration", 0)))
    out["duration"] = max(out["duration"], end)
    return out


# --------------------------------------------------------------------------- assets

VIDEO_EXT = {".mp4", ".mov", ".mkv", ".webm", ".m4v"}
AUDIO_EXT = {".mp3", ".wav", ".m4a", ".aac", ".ogg"}
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".gif"}


def import_asset(file_path: Path, original_name: str) -> dict:
    ext = Path(original_name).suffix.lower()
    if ext in VIDEO_EXT:
        kind = "video"
    elif ext in AUDIO_EXT:
        kind = "audio"
    elif ext in IMAGE_EXT:
        kind = "image"
    else:
        raise ValueError("Unsupported file type. Use a video, audio, or image file.")
    aid = "a_" + uuid.uuid4().hex[:12]
    safe = _safe_name(original_name, f"asset{ext or '.bin'}")
    dest = assets_dir() / f"{aid}_{safe}"
    shutil.copy2(str(file_path), str(dest))
    meta = probe_asset(dest, kind)
    return {
        "id": aid,
        "kind": kind,
        "name": safe,
        "src": f"/api/editor/assets/{dest.name}",
        "duration": meta.get("duration", 0),
        "width": meta.get("width", 0),
        "height": meta.get("height", 0),
        "thumb": meta.get("thumb", ""),
        "origin": "upload",
    }


def probe_asset(path: Path, kind: str) -> dict:
    out = {"duration": 0, "width": 0, "height": 0, "thumb": ""}
    if kind == "image":
        try:
            from PIL import Image
            with Image.open(path) as im:
                out["width"], out["height"] = im.size
            out["duration"] = 5
        except Exception:
            out["duration"] = 5
        return out
    try:
        info = media.probe(str(path))
        out["duration"] = float(info.get("duration") or 0)
        out["width"] = int(info.get("width") or 0)
        out["height"] = int(info.get("height") or 0)
    except Exception:
        pass
    if kind == "video":
        # make a small thumb
        try:
            thumb_name = path.stem + "_thumb.jpg"
            thumb_path = path.parent / thumb_name
            cmd = ["ffmpeg", "-y", "-i", str(path), "-ss", "0.2", "-frames:v", "1", "-vf", "scale=320:-2", str(thumb_path)]
            subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20, check=False, **media.NO_WINDOW)
            if thumb_path.exists():
                out["thumb"] = f"/api/editor/assets/{thumb_name}"
        except Exception:
            pass
    if kind == "audio" and not out["duration"]:
        out["duration"] = 0
    return out


def resolve_media_src(src: str, uid: str | None = None) -> Path | None:
    """Resolve an editor/media URL or path to a local file the user owns."""
    u = str(src or "")
    # editor asset
    m = re.match(r"^/api/editor/assets/([A-Za-z0-9._\-]+)$", u)
    if m:
        p = assets_dir(uid) / m.group(1)
        return p if p.is_file() else None
    # existing job media (/media/<jid>/<name>)
    m = re.match(r"^/media/([\w\-]+)/([\w.\-]+)$", u)
    if m:
        jid, name = m.group(1), m.group(2)
        # owner check via jobs
        from . import jobs
        job = jobs._jobs.get(jid)
        if not job or job.get("user") != (uid or _uid()):
            # try normal access path
            job2 = jobs.get(jid)
            if not job2: return None
            job = job2
        base = Path(job["dir"])
        # allow clip files and source
        cand = base / "clips" / name
        if cand.is_file(): return cand
        cand = base / name
        if cand.is_file(): return cand
        # source files
        srcp = job.get("source_path") or (job.get("source") or {}).get("path")
        if srcp and Path(srcp).is_file() and Path(srcp).name == name:
            return Path(srcp)
        return None
    # source by job endpoint
    m = re.match(r"^/api/editor/source/([\w\-]+)$", u)
    if m:
        from . import jobs
        jid = m.group(1)
        job = jobs.get(jid)
        if not job: return None
        srcp = job.get("source_path") or (job.get("source") or {}).get("path")
        if srcp and Path(srcp).is_file(): return Path(srcp)
        return None
    # direct local path under user's editor dir (defensive)
    if u.startswith("/"):
        return None
    return None


# --------------------------------------------------------------------------- export (ffmpeg)

EXPORTS: dict[str, dict] = {}


def _export_status_path(pid: str, uid: str) -> Path:
    return exports_dir(uid) / f"{pid}.export.json"


def get_export_status(pid: str) -> dict:
    uid = _uid()
    p = _export_status_path(pid, uid)
    if p.is_file():
        try: return json.loads(p.read_text(encoding="utf-8"))
        except Exception: pass
    return {"status": "idle"}


def start_export(pid: str, options: dict | None = None) -> dict:
    uid = _uid()
    doc = _load(pid)
    options = options or {}
    status = {"status": "queued", "progress": 0, "message": "Starting export...", "pid": pid, "started": _now(), "file": None, "error": None}
    _export_status_path(pid, uid).write_text(json.dumps(status), encoding="utf-8")

    def run():
        try:
            _render_project(doc, uid, options, status)
        except Exception as e:
            status.update({"status": "error", "error": str(e)[:500], "message": "Export failed."})
            try: _export_status_path(pid, uid).write_text(json.dumps(status), encoding="utf-8")
            except Exception: pass
    threading.Thread(target=run, daemon=True).start()
    return status


def _update(status: dict, uid: str, **kw):
    status.update(kw)
    try:
        (_export_status_path(status["pid"], uid)).write_text(json.dumps(status), encoding="utf-8")
    except Exception:
        pass


def _ffprobe_duration(path: Path) -> float:
    try:
        info = media.probe(str(path))
        return float(info.get("duration") or 0)
    except Exception:
        return 0.0


def _render_project(doc: dict, uid: str, options: dict, status: dict):
    tl = sanitize_timeline(doc.get("timeline") or {}, {})
    assets = {a["id"]: a for a in sanitize_assets(doc.get("assets") or [])}
    # output settings
    aspect = str(options.get("aspect") or "16:9")
    aspect_map = {"16:9": (1920, 1080), "9:16": (1080, 1920), "1:1": (1080, 1080), "4:5": (1080, 1350)}
    out_w, out_h = aspect_map.get(aspect, (tl.get("width", 1920), tl.get("height", 1080)))
    res = str(options.get("resolution") or "1080p")
    if res == "480p":
        scale = 480 / min(out_w, out_h)
    elif res == "720p":
        scale = 720 / min(out_w, out_h)
    elif res == "4k":
        scale = 2160 / min(out_w, out_h)
    else:
        scale = 1080 / min(out_w, out_h)
    # for 16:9/9:16 keep standard sizes
    if aspect == "16:9":
        out_w, out_h = {"480p": (854, 480), "720p": (1280, 720), "1080p": (1920, 1080), "4k": (3840, 2160)}.get(res, (1920, 1080))
    elif aspect == "9:16":
        out_w, out_h = {"480p": (480, 854), "720p": (720, 1280), "1080p": (1080, 1920), "4k": (2160, 3840)}.get(res, (1080, 1920))
    elif aspect == "1:1":
        s = {"480p": 480, "720p": 720, "1080p": 1080, "4k": 2160}.get(res, 1080)
        out_w = out_h = s
    elif aspect == "4:5":
        out_w, out_h = {"480p": (480, 600), "720p": (720, 900), "1080p": (1080, 1350), "4k": (2160, 2700)}.get(res, (1080, 1350))
    fps = _i(options.get("fps"), tl.get("fps", 30), 12, 60)
    quality = str(options.get("quality") or "high")
    crf = {"low": 28, "medium": 23, "high": 18, "ultra": 16}.get(quality, 18)

    # Collect visual items (video/image) and audio items in timeline order
    visual_items = []
    audio_items = []
    text_items = []
    for tr in tl.get("tracks", []):
        if tr.get("hidden"):
            continue
        for it in tr.get("items", []):
            item = dict(it)
            item["_trackMuted"] = bool(tr.get("muted"))
            item["_trackLocked"] = bool(tr.get("locked"))
            if tr.get("type") == "text":
                text_items.append(item)
            elif tr.get("type") == "audio":
                if not tr.get("muted"): audio_items.append(item)
            elif tr.get("type") == "video":
                visual_items.append(item)
    visual_items.sort(key=lambda x: (x.get("start", 0), 0))
    audio_items.sort(key=lambda x: x.get("start", 0))
    text_items.sort(key=lambda x: x.get("start", 0))

    total_dur = float(tl.get("duration") or 0)
    if total_dur <= 0:
        for it in visual_items + audio_items + text_items:
            total_dur = max(total_dur, float(it.get("start", 0)) + float(it.get("duration", 0)))
    if total_dur <= 0:
        total_dur = 5.0
    total_dur = min(total_dur, 3600)

    _update(status, uid, status="running", progress=2, message="Preparing media...", totalDuration=total_dur)

    tmp = config.TMP_DIR / "editor_exports"
    tmp.mkdir(parents=True, exist_ok=True)
    work = tmp / f"{doc['id']}_{uuid.uuid4().hex[:8]}"
    work.mkdir(parents=True, exist_ok=True)
    try:
        # Build ffmpeg command.
        # Strategy: create a base black canvas, overlay visual items in order, mix audio.
        inputs = []
        filter_parts = []
        # base canvas
        filter_parts.append(f"color=c=black:s={out_w}x{out_h}:r={fps}:d={total_dur:.3f}[base]")
        vlabel = "base"
        input_index = 0

        def add_input(path: Path, extra=None):
            nonlocal input_index
            args = []
            if extra: args.extend(extra)
            args.extend(["-i", str(path)])
            inputs.extend(args)
            idx = input_index
            input_index += 1
            return idx

        # Pre-resolve asset files
        def asset_path(asset_id):
            a = assets.get(asset_id)
            if not a: return None
            return resolve_media_src(a.get("src", ""), uid)

        # Visual layers
        overlay_count = 0
        for it in visual_items:
            src = asset_path(it.get("assetId"))
            if not src or not src.exists():
                continue
            a = assets.get(it.get("assetId"), {})
            kind = a.get("kind", "video")
            offset = max(0.0, float(it.get("offset") or 0))
            dur = max(0.05, float(it.get("duration") or 1))
            start = max(0.0, float(it.get("start") or 0))
            speed = max(0.1, min(10.0, float(it.get("speed") or 1)))
            volume = max(0.0, min(4.0, float(it.get("volume") or 1)))
            opacity = max(0.0, min(1.0, float(it.get("opacity") or 1)))
            scale = max(0.05, min(20.0, float(it.get("scale") or 1)))
            rot = float(it.get("rotation") or 0)
            x = float(it.get("x") or 0)
            y = float(it.get("y") or 0)
            fade_in = max(0.0, float(it.get("fadeIn") or 0))
            fade_out = max(0.0, float(it.get("fadeOut") or 0))
            crop = it.get("crop") or {}
            flt = it.get("filters") or {}

            if kind == "image":
                idx = add_input(src, ["-loop", "1", "-t", f"{dur:.3f}"])
                in_label = f"[{idx}:v]"
                trim_label = f"v{overlay_count}src"
                filter_parts.append(f"{in_label}setpts=PTS-STARTPTS,scale={out_w}:{out_h}:force_original_aspect_ratio=decrease,pad={out_w}:{out_h}:(ow-iw)/2:(oh-ih)/2,format=rgba[{trim_label}]")
            else:
                idx = add_input(src)
                in_label = f"[{idx}:v]"
                trim_label = f"v{overlay_count}src"
                vf = [f"trim=start={offset:.3f}:duration={dur * speed:.3f}", "setpts=PTS-STARTPTS"]
                if abs(speed - 1.0) > 0.01:
                    # setpts for speed
                    vf[1] = f"setpts={1/speed:.6f}*(PTS-STARTPTS)"
                # crop
                cl = max(0, min(0.9, float(crop.get("left") or 0)))
                cr = max(0, min(0.9, float(crop.get("right") or 0)))
                ct = max(0, min(0.9, float(crop.get("top") or 0)))
                cb = max(0, min(0.9, float(crop.get("bottom") or 0)))
                if cl+cr < 0.95 and ct+cb < 0.95:
                    vf.append(f"crop=iw*{1-cl-cr:.6f}:ih*{1-ct-cb:.6f}:iw*{cl:.6f}:ih*{ct:.6f}")
                # scale to fit canvas then apply user scale
                vf.append(f"scale={out_w}:{out_h}:force_original_aspect_ratio=decrease")
                vf.append(f"pad={out_w}:{out_h}:(ow-iw)/2:(oh-ih)/2:black")
                # user scale/position via scale+pad+overlay offset is easier through overlay; apply scale here
                if abs(scale - 1.0) > 0.01:
                    vf.append(f"scale=iw*{scale:.4f}:ih*{scale:.4f}")
                # flips
                if it.get("flipX"): vf.append("hflip")
                if it.get("flipY"): vf.append("vflip")
                # rotation
                if abs(rot) > 0.1:
                    vf.append(f"rotate={rot*3.14159265/180:.6f}:fillcolor=black@0")
                # filters
                eq_parts = []
                b = float(flt.get("brightness") or 1)
                c = float(flt.get("contrast") or 1)
                s = float(flt.get("saturation") or 1)
                if abs(b-1)>0.01 or abs(c-1)>0.01 or abs(s-1)>0.01:
                    eq_parts.append(f"eq=brightness={b-1:.3f}:contrast={c:.3f}:saturation={s:.3f}")
                if float(flt.get("blur") or 0) > 0.1:
                    eq_parts.append(f"boxblur={min(20,float(flt.get('blur'))):.2f}:1")
                if float(flt.get("grayscale") or 0) > 0.01:
                    eq_parts.append(f"hue=s={1-float(flt.get('grayscale')):.3f}")
                if float(flt.get("sepia") or 0) > 0.01:
                    # simple sepia approximation
                    eq_parts.append(f"colorchannelmixer=.393:.769:.189:0:.349:.686:.168:0:.272:.534:.131")
                if float(flt.get("vignette") or 0) > 0.01:
                    eq_parts.append("vignette")
                vf.extend(eq_parts)
                vf.append("format=rgba")
                # opacity
                if opacity < 0.999:
                    vf.append(f"colorchannelmixer=aa={opacity:.3f}")
                # fades
                if fade_in > 0: vf.append(f"fade=t=in:st=0:d={min(fade_in,dur):.3f}:alpha=1")
                if fade_out > 0: vf.append(f"fade=t=out:st={max(0,dur-fade_out):.3f}:d={min(fade_out,dur):.3f}:alpha=1")
                filter_parts.append(f"{in_label}{','.join(vf)}[{trim_label}]")

            out_label = f"v{overlay_count}out"
            # overlay position: center + x/y offset
            ox = f"(W-w)/2+{int(x)}"
            oy = f"(H-h)/2+{int(y)}"
            enable = f"between(t,{start:.3f},{start+dur:.3f})"
            filter_parts.append(f"[{vlabel}][{trim_label}]overlay=x={ox}:y={oy}:enable='{enable}'[{out_label}]")
            vlabel = out_label
            overlay_count += 1

        # Text overlays via drawtext
        for ti, it in enumerate(text_items):
            text = str(it.get("text") or "").replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'").replace("%", "\\%").replace("\n", "\\n")
            if not text: continue
            start = max(0.0, float(it.get("start") or 0))
            dur = max(0.05, float(it.get("duration") or 2))
            fontsize = _i(it.get("fontSize"), 64, 8, 400)
            fontcolor = str(it.get("color") or "white")
            if not re.match(r"^#[0-9a-fA-F]{3,8}$|^[a-zA-Z]+$", fontcolor): fontcolor = "white"
            x = float(it.get("x") or 0.5)
            y = float(it.get("y") or 0.5)
            # position as expression
            if abs(x-0.5)<0.01: xp = "(w-text_w)/2"
            else: xp = f"{max(0,min(1,x)):.4f}*w-text_w/2"
            if abs(y-0.5)<0.01: yp = "(h-text_h)/2"
            else: yp = f"{max(0,min(1,y)):.4f}*h-text_h/2"
            alpha = max(0.0, min(1.0, float(it.get("opacity") or 1)))
            out_label = f"vt{ti}"
            border = max(0, int(float(it.get("strokeWidth") or 0)))
            shadow = max(0, int(float(it.get("shadow") or 0)))
            draw = f"drawtext=text='{text}':fontsize={fontsize}:fontcolor={fontcolor}@{alpha:.2f}:x={xp}:y={yp}:borderw={border}:bordercolor=black@0.8:shadowx={min(shadow,4)}:shadowy={min(shadow,4)}:shadowcolor=black@0.6:enable='between(t,{start:.3f},{start+dur:.3f})'"
            filter_parts.append(f"[{vlabel}]{draw}[{out_label}]")
            vlabel = out_label

        # Audio mixing
        audio_labels = []
        for ai_idx, it in enumerate(audio_items):
            src = asset_path(it.get("assetId"))
            if not src or not src.exists():
                continue
            offset = max(0.0, float(it.get("offset") or 0))
            dur = max(0.05, float(it.get("duration") or 1))
            start = max(0.0, float(it.get("start") or 0))
            speed = max(0.1, min(10.0, float(it.get("speed") or 1)))
            volume = max(0.0, min(4.0, float(it.get("volume") or 1)))
            fade_in = max(0.0, float(it.get("fadeIn") or 0))
            fade_out = max(0.0, float(it.get("fadeOut") or 0))
            idx = add_input(src)
            al = f"a{ai_idx}"
            af = [f"atrim=start={offset:.3f}:duration={dur*speed:.3f}", "asetpts=PTS-STARTPTS"]
            # speed
            if abs(speed - 1.0) > 0.01:
                # atempo supports 0.5-2.0; chain if needed
                sp = speed
                chain = []
                while sp > 2.0: chain.append("atempo=2.0"); sp /= 2.0
                while sp < 0.5: chain.append("atempo=0.5"); sp /= 0.5
                chain.append(f"atempo={sp:.5f}")
                af.extend(chain)
            if abs(volume - 1.0) > 0.01:
                af.append(f"volume={volume:.3f}")
            if fade_in > 0: af.append(f"afade=t=in:st=0:d={min(fade_in,dur):.3f}")
            if fade_out > 0: af.append(f"afade=t=out:st={max(0,dur-fade_out):.3f}:d={min(fade_out,dur):.3f}")
            # delay to start position (ms)
            delay_ms = int(start * 1000)
            af.append(f"adelay={delay_ms}|{delay_ms}")
            af.append(f"apad=whole_dur={total_dur:.3f}")
            filter_parts.append(f"[{idx}:a]{','.join(af)}[{al}]")
            audio_labels.append(f"[{al}]")

        # Also include audio from video items if not muted
        for vi_idx, it in enumerate(visual_items):
            if it.get("_trackMuted"): continue
            src = asset_path(it.get("assetId"))
            if not src or not src.exists(): continue
            a = assets.get(it.get("assetId"), {})
            if a.get("kind") != "video": continue
            # only include if source has audio
            has_audio = False
            try:
                info = media.probe(str(src))
                has_audio = bool(info.get("has_audio"))
            except Exception:
                has_audio = True
            if not has_audio:
                continue
            offset = max(0.0, float(it.get("offset") or 0))
            dur = max(0.05, float(it.get("duration") or 1))
            start = max(0.0, float(it.get("start") or 0))
            volume = max(0.0, min(4.0, float(it.get("volume") or 1)))
            if volume <= 0: continue
            idx = add_input(src)
            al = f"av{vi_idx}"
            delay_ms = int(start * 1000)
            af = [f"atrim=start={offset:.3f}:duration={dur:.3f}", "asetpts=PTS-STARTPTS", f"volume={volume:.3f}",
                  f"adelay={delay_ms}|{delay_ms}", f"apad=whole_dur={total_dur:.3f}"]
            filter_parts.append(f"[{idx}:a]{','.join(af)}[{al}]")
            audio_labels.append(f"[{al}]")

        if audio_labels:
            filter_parts.append(f"{''.join(audio_labels)}amix=inputs={len(audio_labels)}:duration=first:dropout_transition=2,volume=1[aout]")
            map_audio = ["-map", "[aout]"]
        else:
            # silent audio generated as a filter source
            filter_parts.append(f"anullsrc=r=48000:cl=stereo:d={total_dur:.3f}[aout]")
            map_audio = ["-map", "[aout]"]

        filter_complex = ";".join(filter_parts)
        out_name = f"{doc['id']}_{int(time.time())}.mp4"
        out_path = exports_dir(uid) / out_name

        cmd = ["ffmpeg", "-y"] + inputs + [
            "-filter_complex", filter_complex,
            "-map", f"[{vlabel}]",
        ] + map_audio + [
            "-t", f"{total_dur:.3f}",
            "-c:v", "libx264",
            "-preset", "veryfast",
            "-crf", str(crf),
            "-pix_fmt", "yuv420p",
            "-c:a", "aac",
            "-b:a", "192k",
            "-movflags", "+faststart",
            "-r", str(fps),
            str(out_path),
        ]

        _update(status, uid, progress=10, message="Rendering video...")
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, **media.NO_WINDOW)
        stderr_lines = []
        # parse progress
        while True:
            line = proc.stderr.readline()
            if not line and proc.poll() is not None:
                break
            if line:
                stderr_lines.append(line[-300:])
                if len(stderr_lines) > 200: stderr_lines = stderr_lines[-100:]
                m = re.search(r"time=(\d+):(\d+):(\d+\.?\d*)", line)
                if m and total_dur > 0:
                    cur = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
                    pct = min(95, 10 + (cur / total_dur) * 85)
                    _update(status, uid, progress=round(pct, 1), message=f"Rendering... {int(pct)}%")
        rc = proc.wait()
        if rc != 0 or not out_path.exists() or out_path.stat().st_size < 1000:
            err = "".join(stderr_lines[-20:])
            # Try a simpler fallback render (concatenate/scale single source) if complex filter failed
            raise RuntimeError("ffmpeg export failed. " + _friendly_ffmpeg_error(err))

        _update(status, uid, status="done", progress=100, message="Export complete.", file=f"/api/editor/exports/{out_name}", filename=out_name, size=out_path.stat().st_size)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _friendly_ffmpeg_error(err: str) -> str:
    low = err.lower()
    if "no such file" in low: return "A media file used in the timeline could not be found."
    if "invalid data" in low or "moov atom not found" in low: return "One of the media files is damaged or incomplete."
    if "drawtext" in low and "not found" in low: return "Text rendering is not available in this ffmpeg build."
    # keep it short
    lines = [l.strip() for l in err.splitlines() if l.strip()]
    return (lines[-1] if lines else "Unknown ffmpeg error")[:300]
