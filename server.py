from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import subprocess
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")
DATA = ROOT / "data"
JOBS = DATA / "jobs"
DB = DATA / "recaps.db"
DATA.mkdir(exist_ok=True)
JOBS.mkdir(exist_ok=True)

app = FastAPI(title="AI YouTube Recap", version="1.0.0")
_lock = threading.Lock()
_jobs: dict[str, dict[str, Any]] = {}

LANGS = {
    "vi": {"name": "Tiếng Việt", "voice": "vi-VN-HoaiMyNeural", "yt": "vi"},
    "en": {"name": "English", "voice": "en-US-JennyNeural", "yt": "en"},
    "ja": {"name": "日本語", "voice": "ja-JP-NanamiNeural", "yt": "ja"},
    "ko": {"name": "한국어", "voice": "ko-KR-SunHiNeural", "yt": "ko"},
}


class CreateJob(BaseModel):
    url: str = Field(min_length=8, max_length=500)
    language: str = "vi"
    length_minutes: int = Field(default=3, ge=1, le=10)


def db_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    with db_conn() as c:
        c.execute("""
        CREATE TABLE IF NOT EXISTS recaps (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            source_url TEXT NOT NULL,
            language TEXT NOT NULL,
            length_minutes INTEGER NOT NULL,
            status TEXT NOT NULL,
            created_at TEXT NOT NULL,
            thumbnail TEXT,
            error TEXT
        )""")


init_db()


def update_job(job_id: str, **changes: Any) -> None:
    with _lock:
        _jobs.setdefault(job_id, {}).update(changes)


def run(cmd: list[str], cwd: Path | None = None) -> str:
    proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or proc.stdout or "Command failed")[-3000:])
    return proc.stdout


def ensure_tool(name: str) -> None:
    if shutil.which(name) is None:
        raise RuntimeError(f"Không tìm thấy {name}. Hãy chạy install.bat hoặc cài {name} vào PATH.")


def is_youtube(url: str) -> bool:
    return bool(re.match(r"^https?://(www\.)?(youtube\.com|youtu\.be)/", url.strip(), re.I))


def parse_timestamp(s: str) -> float:
    parts = s.replace(",", ".").split(":")
    try:
        if len(parts) == 3:
            return int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
        if len(parts) == 2:
            return int(parts[0]) * 60 + float(parts[1])
    except ValueError:
        pass
    return 0.0


def parse_vtt(path: Path) -> list[dict[str, Any]]:
    text = path.read_text("utf-8", errors="ignore")
    lines = text.splitlines()
    out: list[dict[str, Any]] = []
    i = 0
    while i < len(lines):
        if "-->" in lines[i]:
            left, right = lines[i].split("-->", 1)
            start = parse_timestamp(left.strip())
            end = parse_timestamp(right.strip().split()[0])
            i += 1
            buf: list[str] = []
            while i < len(lines) and lines[i].strip():
                clean = re.sub(r"<[^>]+>", "", lines[i]).strip()
                if clean and not clean.startswith("NOTE"):
                    buf.append(clean)
                i += 1
            value = re.sub(r"\s+", " ", " ".join(buf)).strip()
            if value and (not out or value != out[-1]["text"]):
                out.append({"start": start, "end": max(end, start + 1), "text": value})
        i += 1
    return out


def transcript_from_whisper(video: Path, language: str) -> list[dict[str, Any]]:
    try:
        from faster_whisper import WhisperModel
    except Exception as exc:
        raise RuntimeError("Video không có phụ đề YouTube. Cài faster-whisper để nhận dạng giọng nói: pip install faster-whisper") from exc
    model_name = os.getenv("WHISPER_MODEL", "small")
    model = WhisperModel(model_name, device="cpu", compute_type="int8")
    segments, _ = model.transcribe(str(video), language=None if language not in LANGS else language, vad_filter=True)
    return [{"start": float(s.start), "end": float(s.end), "text": s.text.strip()} for s in segments if s.text.strip()]


def seconds_to_srt(t: float) -> str:
    ms = int(round(t * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02}:{m:02}:{s:02},{ms:03}"


def make_srt(items: list[dict[str, Any]], path: Path) -> None:
    blocks = []
    for idx, item in enumerate(items, 1):
        blocks.append(f"{idx}\n{seconds_to_srt(item['start'])} --> {seconds_to_srt(item['end'])}\n{item['text']}\n")
    path.write_text("\n".join(blocks), "utf-8")


def openai_script(transcript: str, language: str, minutes: int) -> str | None:
    key = os.getenv("OPENAI_API_KEY", "").strip()
    if not key:
        return None
    try:
        from openai import OpenAI
        client = OpenAI(api_key=key)
        prompt = f"""Bạn là biên tập viên video. Hãy viết lời thuyết minh tóm tắt video sau bằng {LANGS[language]['name']}.
Mục tiêu khoảng {minutes} phút đọc, mạch lạc, trung thực, không bịa thêm chi tiết. Chỉ trả về lời thuyết minh, không tiêu đề, không markdown.

TRANSCRIPT:\n{transcript[:120000]}"""
        res = client.chat.completions.create(
            model=os.getenv("OPENAI_MODEL", "gpt-4o-mini"),
            messages=[{"role": "user", "content": prompt}],
            temperature=0.3,
        )
        return (res.choices[0].message.content or "").strip()
    except Exception:
        return None


def heuristic_script(segments: list[dict[str, Any]], minutes: int) -> str:
    # Extract evenly distributed, information-dense lines. This is the no-API fallback.
    target_words = max(130, minutes * 135)
    useful = [s["text"] for s in segments if len(s["text"].split()) >= 5]
    if not useful:
        return "Không thể tạo bản tóm tắt vì transcript trống."
    n = min(len(useful), max(8, minutes * 12))
    picks = []
    for i in range(n):
        idx = round(i * (len(useful) - 1) / max(1, n - 1))
        picks.append(useful[idx])
    words: list[str] = []
    for line in picks:
        for w in line.split():
            words.append(w)
            if len(words) >= target_words:
                break
        if len(words) >= target_words:
            break
    return " ".join(words)


def split_script(script: str, duration: float) -> list[dict[str, Any]]:
    sentences = [s.strip() for s in re.split(r"(?<=[.!?。！？])\s+", script) if s.strip()]
    if not sentences:
        sentences = [script]
    weights = [max(1, len(s.split())) for s in sentences]
    total = sum(weights)
    cursor = 0.0
    out = []
    for s, w in zip(sentences, weights):
        d = max(1.2, duration * w / total)
        out.append({"start": cursor, "end": min(duration, cursor + d), "text": s})
        cursor += d
    if out:
        out[-1]["end"] = duration
    return out


def choose_clips(segments: list[dict[str, Any]], source_duration: float, target: float) -> list[tuple[float, float]]:
    if source_duration <= target + 2:
        return [(0.0, source_duration)]
    clip_len = 7.5
    count = max(1, int(target / clip_len))
    clips = []
    for i in range(count):
        center = ((i + 0.5) / count) * source_duration
        # Snap to nearby spoken segment when possible.
        nearby = min(segments, key=lambda s: abs(float(s["start"]) - center)) if segments else None
        start = float(nearby["start"]) if nearby else center - clip_len / 2
        start = max(0.0, min(start, source_duration - clip_len))
        clips.append((start, min(clip_len, source_duration - start)))
    return clips


def create_tts(script: str, language: str, out: Path) -> bool:
    try:
        import asyncio
        import edge_tts

        async def go() -> None:
            communicate = edge_tts.Communicate(script, LANGS[language]["voice"], rate="+0%")
            await communicate.save(str(out))

        asyncio.run(go())
        return out.exists() and out.stat().st_size > 1000
    except Exception:
        return False


def media_duration(path: Path) -> float:
    out = run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nk=1:nw=1", str(path)])
    return float(out.strip())


def render_video(source: Path, clips: list[tuple[float, float]], voice: Path | None, out: Path, work: Path) -> float:
    parts: list[Path] = []
    for i, (start, duration) in enumerate(clips):
        part = work / f"part_{i:03}.mp4"
        run([
            "ffmpeg", "-y", "-ss", f"{start:.3f}", "-i", str(source), "-t", f"{duration:.3f}",
            "-vf", "scale=1280:720:force_original_aspect_ratio=decrease,pad=1280:720:(ow-iw)/2:(oh-ih)/2,fps=30",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(part)
        ])
        parts.append(part)
    concat = work / "concat.txt"
    concat.write_text("\n".join(f"file '{p.as_posix()}'" for p in parts), "utf-8")
    joined = work / "joined.mp4"
    run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat), "-c", "copy", str(joined)])
    if voice and voice.exists():
        run([
            "ffmpeg", "-y", "-i", str(joined), "-i", str(voice),
            "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "aac", "-b:a", "160k",
            "-shortest", "-movflags", "+faststart", str(out)
        ])
    else:
        shutil.copy2(joined, out)
    return media_duration(out)


def pipeline(job_id: str, req: CreateJob) -> None:
    work = JOBS / job_id
    work.mkdir(parents=True, exist_ok=True)
    created_at = datetime.now(timezone.utc).isoformat()
    try:
        ensure_tool("yt-dlp")
        ensure_tool("ffmpeg")
        ensure_tool("ffprobe")
        update_job(job_id, status="processing", stage="downloading", progress=5)
        lang = req.language if req.language in LANGS else "vi"
        metadata_raw = run(["yt-dlp", "--dump-single-json", "--no-playlist", req.url])
        meta = json.loads(metadata_raw)
        title = meta.get("title") or "YouTube Recap"
        duration = float(meta.get("duration") or 0)
        thumbnail = meta.get("thumbnail") or ""
        update_job(job_id, title=title, thumbnail=thumbnail, source_duration=duration, progress=10)

        video_tpl = str(work / "source.%(ext)s")
        sublangs = f"{LANGS[lang]['yt']},en"
        
        # Tải video trước, không phụ thuộc vào việc tải phụ đề có thành công hay không
        run([
            "yt-dlp",
            "--no-playlist",
            "--js-runtimes", "node",
            "--retries", "10",
            "--fragment-retries", "10",
            "-f", "bv*[height<=720]+ba/b[height<=720]/b",
            "--merge-output-format", "mp4",
            "-o", video_tpl,
            req.url,
        ])

# Thử tải phụ đề riêng. Nếu bị 429 thì tiếp tục dùng Whisper.
        try:
            run([
                "yt-dlp",
                "--no-playlist",
                "--js-runtimes", "node",
                "--skip-download",
                "--write-auto-subs",
                "--write-subs",
                "--sub-langs", sublangs,
                "--sub-format", "vtt",
                "-o", video_tpl,
                req.url,
            ])
        except Exception as subtitle_error:
             print(f"Không tải được phụ đề YouTube, chuyển sang Whisper: {subtitle_error}")
        candidates = list(work.glob("source.*"))
        videos = [p for p in candidates if p.suffix.lower() in {".mp4", ".mkv", ".webm", ".mov"}]
        if not videos:
            raise RuntimeError("Không tải được file video từ YouTube.")
        source = max(videos, key=lambda p: p.stat().st_size)
        if duration <= 0:
            duration = media_duration(source)

        update_job(job_id, stage="analyzing", progress=30)
        vtts = list(work.glob("source*.vtt"))
        segments: list[dict[str, Any]] = []
        if vtts:
            preferred = [p for p in vtts if f".{LANGS[lang]['yt']}." in p.name]
            segments = parse_vtt((preferred or vtts)[0])
        if not segments:
            segments = transcript_from_whisper(source, lang)
        if not segments:
            raise RuntimeError("Không lấy được transcript của video.")
        transcript_txt = "\n".join(f"[{seconds_to_srt(s['start'])[:8]}] {s['text']}" for s in segments)
        (work / "transcript.txt").write_text(transcript_txt, "utf-8")
        make_srt(segments, work / "source_subtitle.srt")

        update_job(job_id, stage="script", progress=50)
        full_text = " ".join(s["text"] for s in segments)
        script = openai_script(full_text, lang, req.length_minutes) or heuristic_script(segments, req.length_minutes)
        (work / "script.txt").write_text(script, "utf-8")

        update_job(job_id, stage="voice", progress=68)
        voice = work / "voice.mp3"
        has_voice = create_tts(script, lang, voice)
        target = min(max(30.0, req.length_minutes * 60.0), max(30.0, duration))
        if has_voice:
            try:
                target = min(max(20.0, media_duration(voice)), max(20.0, duration))
            except Exception:
                pass

        update_job(job_id, stage="rendering", progress=82)
        clips = choose_clips(segments, duration, target)
        output = work / "recap.mp4"
        output_duration = render_video(source, clips, voice if has_voice else None, output, work)
        recap_srt_items = split_script(script, output_duration)
        make_srt(recap_srt_items, work / "recap.srt")
        (work / "result.json").write_text(json.dumps({
            "title": title, "thumbnail": thumbnail, "duration": output_duration,
            "language": lang, "length_minutes": req.length_minutes,
            "transcript": recap_srt_items,
        }, ensure_ascii=False, indent=2), "utf-8")

        with db_conn() as c:
            c.execute("INSERT OR REPLACE INTO recaps VALUES (?,?,?,?,?,?,?,?,?)", (
                job_id, title, req.url, lang, req.length_minutes, "completed", created_at, thumbnail, None
            ))
        update_job(job_id, status="completed", stage="done", progress=100, duration=output_duration,
                   transcript=recap_srt_items, has_voice=has_voice)
    except Exception as exc:
        error = str(exc)
        with db_conn() as c:
            c.execute("INSERT OR REPLACE INTO recaps VALUES (?,?,?,?,?,?,?,?,?)", (
                job_id, "Recap thất bại", req.url, req.language, req.length_minutes, "failed", created_at, "", error
            ))
        update_job(job_id, status="failed", stage="failed", error=error, progress=0)


@app.get("/api/health")
def health() -> dict[str, Any]:
    return {
        "ok": True,
        "yt_dlp": shutil.which("yt-dlp") is not None,
        "ffmpeg": shutil.which("ffmpeg") is not None,
        "openai_configured": bool(os.getenv("OPENAI_API_KEY")),
    }


@app.post("/api/jobs")
def create_job(req: CreateJob) -> dict[str, str]:
    if not is_youtube(req.url):
        raise HTTPException(400, "Vui lòng nhập URL YouTube hợp lệ.")
    job_id = uuid.uuid4().hex[:16]
    _jobs[job_id] = {
        "id": job_id, "status": "queued", "stage": "queued", "progress": 0,
        "url": req.url, "language": req.language, "length_minutes": req.length_minutes,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    threading.Thread(target=pipeline, args=(job_id, req), daemon=True).start()
    return {"id": job_id}


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str) -> dict[str, Any]:
    if job_id in _jobs:
        return _jobs[job_id]
    result = JOBS / job_id / "result.json"
    if result.exists():
        data = json.loads(result.read_text("utf-8"))
        return {"id": job_id, "status": "completed", "stage": "done", "progress": 100, **data}
    raise HTTPException(404, "Không tìm thấy tác vụ.")


@app.get("/api/history")
def history() -> list[dict[str, Any]]:
    with db_conn() as c:
        rows = c.execute("SELECT * FROM recaps ORDER BY created_at DESC LIMIT 100").fetchall()
    return [dict(r) for r in rows]


@app.delete("/api/history/{job_id}")
def delete_history(job_id: str) -> dict[str, bool]:
    with db_conn() as c:
        c.execute("DELETE FROM recaps WHERE id=?", (job_id,))
    shutil.rmtree(JOBS / job_id, ignore_errors=True)
    _jobs.pop(job_id, None)
    return {"ok": True}


@app.get("/api/jobs/{job_id}/video")
def get_video(job_id: str):
    path = JOBS / job_id / "recap.mp4"
    if not path.exists():
        raise HTTPException(404, "Video chưa sẵn sàng.")
    return FileResponse(path, media_type="video/mp4", filename=f"recap-{job_id}.mp4")


@app.get("/api/jobs/{job_id}/transcript")
def get_transcript(job_id: str):
    path = JOBS / job_id / "transcript.txt"
    if not path.exists():
        raise HTTPException(404, "Transcript chưa sẵn sàng.")
    return FileResponse(path, media_type="text/plain", filename=f"transcript-{job_id}.txt")


@app.get("/api/jobs/{job_id}/subtitle")
def get_subtitle(job_id: str):
    path = JOBS / job_id / "recap.srt"
    if not path.exists():
        raise HTTPException(404, "Phụ đề chưa sẵn sàng.")
    return FileResponse(path, media_type="application/x-subrip", filename=f"subtitle-{job_id}.srt")


app.mount("/", StaticFiles(directory=ROOT, html=True), name="static")

if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "server:app",
        host="127.0.0.1",
        port=8000,
        reload=False
    )