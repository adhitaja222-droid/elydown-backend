import os
import re
import tempfile
import subprocess
from urllib.parse import quote
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse, FileResponse
from starlette.background import BackgroundTask
from pydantic import BaseModel
import yt_dlp
import httpx

app = FastAPI(title="ElyDown Media Resolver")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


class ResolveBody(BaseModel):
    url: str


def detect_platform(url: str) -> str:
    if re.search(r"(youtube\.com|youtu\.be)", url, re.I):
        return "youtube"
    if re.search(r"instagram\.com", url, re.I):
        return "instagram"
    if re.search(r"tiktok\.com", url, re.I):
        return "tiktok"
    return "unknown"


def safe_filename(name: str, ext: str) -> str:
    clean = re.sub(r'[\\/:*?"<>|\r\n]+', "", name or "elydown_media").strip()
    clean = re.sub(r"\s+", " ", clean)[:80] or "elydown_media"
    return f"{clean}.{ext}"


@app.get("/")
@app.get("/health")
def health():
    return {"ok": True, "service": "elydown-ytdlp-backend"}


@app.post("/api/resolve")
def resolve_media(body: ResolveBody, request: Request):
    url = (body.url or "").strip()
    platform = detect_platform(url)
    if platform not in ("youtube", "instagram"):
        raise HTTPException(status_code=400, detail="URL harus berupa tautan YouTube atau Instagram yang valid.")

    ydl_opts = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "noplaylist": True,
    }

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=False)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Gagal mengambil media ({platform}): {str(exc)[:220]}")

    if not info:
        raise HTTPException(status_code=404, detail="Media tidak ditemukan atau bersifat privat.")

    base_url = str(request.base_url).rstrip("/")
    title = (info.get("title") or f"{platform.title()} Media").strip()
    author = info.get("uploader") or info.get("channel") or f"{platform.title()} Creator"
    handle = info.get("uploader_id") or ""
    cover = info.get("thumbnail") or ""
    duration = int(info.get("duration") or 0)

    formats = info.get("formats") or []
    progressive_mp4 = [
        f for f in formats
        if f.get("url")
        and f.get("ext") == "mp4"
        and f.get("vcodec") not in (None, "none")
        and f.get("acodec") not in (None, "none")
    ]
    progressive_mp4.sort(key=lambda f: (f.get("height") or 0, f.get("tbr") or 0), reverse=True)

    audio_only = [
        f for f in formats
        if f.get("url")
        and f.get("vcodec") in (None, "none")
        and f.get("acodec") not in (None, "none")
    ]
    audio_only.sort(key=lambda f: (f.get("abr") or 0), reverse=True)

    direct_video = progressive_mp4[0]["url"] if progressive_mp4 else info.get("url")
    hd_url = (
        f"{base_url}/api/stream?url={quote(url, safe='')}&mode=hd&title={quote(title, safe='')}"
        if platform == "youtube"
        else direct_video
    )
    normal_url = direct_video
    mp3_url = f"{base_url}/api/stream?url={quote(url, safe='')}&mode=mp3&title={quote(title, safe='')}"

    return {
        "ok": True,
        "data": {
            "platform": platform,
            "id": str(info.get("id") or ""),
            "title": title,
            "author": author,
            "username": f"@{handle.lstrip('@')}" if handle else "",
            "avatar": "",
            "playCount": int(info.get("view_count") or 0),
            "diggCount": int(info.get("like_count") or 0),
            "cover": cover,
            "duration": duration,
            "hdSize": 0,
            "normalSize": 0,
            "hdUrl": hd_url,
            "normalUrl": normal_url,
            "mp3Url": mp3_url,
            "photos": [],
            "sourceUrl": url,
        },
    }


@app.get("/api/stream")
def stream_media(
    url: str = Query(...),
    mode: str = Query("hd"),
    title: str = Query("elydown_media"),
):
    tmp_dir = tempfile.mkdtemp(prefix="elydown_")
    out_tpl = os.path.join(tmp_dir, "media.%(ext)s")

    if mode == "mp3":
        cmd = [
            "yt-dlp",
            "--no-playlist",
            "-x",
            "--audio-format", "mp3",
            "--audio-quality", "192K",
            "-o", out_tpl,
            url,
        ]
        ext = "mp3"
        media_type = "audio/mpeg"
    else:
        cmd = [
            "yt-dlp",
            "--no-playlist",
            "-f", "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best",
            "--merge-output-format", "mp4",
            "-o", out_tpl,
            url,
        ]
        ext = "mp4"
        media_type = "video/mp4"

    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
    files = [os.path.join(tmp_dir, f) for f in os.listdir(tmp_dir) if not f.endswith(".part")]
    if proc.returncode != 0 or not files:
        for f in files:
            try:
                os.remove(f)
            except OSError:
                pass
        try:
            os.rmdir(tmp_dir)
        except OSError:
            pass
        raise HTTPException(status_code=500, detail=f"Gagal memproses media: {proc.stderr[-250:]}")

    file_path = files[0]
    dl_name = safe_filename(title, ext)

    def cleanup():
        for f in os.listdir(tmp_dir):
            try:
                os.remove(os.path.join(tmp_dir, f))
            except OSError:
                pass
        try:
            os.rmdir(tmp_dir)
        except OSError:
            pass

    return FileResponse(
        path=file_path,
        media_type=media_type,
        filename=dl_name,
        background=BackgroundTask(cleanup),
    )
