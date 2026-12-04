"""
أدوات ffmpeg/ffprobe.

نستخدم ffprobe لقراءة مدة وأبعاد الملف قبل إرساله (حتى يعرضه تيليجرام
بشكل صحيح وكفيديو قابل للتشغيل)، ونستخدم ffmpeg لصنع صورة مصغرة
(thumbnail) للفيديو. كل الدوال هنا "أفضل جهد": إذا لم يكن ffmpeg مثبتًا
يكمل البوت عمله بشكل طبيعي دون هذه التحسينات.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import shutil
from dataclasses import dataclass
from pathlib import Path

from config import Settings

log = logging.getLogger(__name__)

_PROBE_TIMEOUT = 20
_THUMBNAIL_TIMEOUT = 25


@dataclass(slots=True)
class MediaInfo:
    """معلومات مختصرة عن ملف وسائط."""

    duration: float | None = None
    width: int | None = None
    height: int | None = None
    has_video: bool = False
    has_audio: bool = False


def resolve_tool(name: str, settings: Settings | None) -> str | None:
    """
    إيجاد مسار ffmpeg/ffprobe.

    الأولوية: FFMPEG_LOCATION من الإعدادات (ملف أو مجلد)، ثم PATH.
    """
    location = settings.ffmpeg_location if settings else None
    if location:
        path = Path(location).expanduser()
        if path.is_file() and name == "ffmpeg":
            return str(path)
        directory = path if path.is_dir() else path.parent
        for candidate in (directory / f"{name}.exe", directory / name):
            if candidate.is_file():
                return str(candidate)

    found = shutil.which(name) or shutil.which(f"{name}.exe")
    return found


async def _run(command: list[str], timeout: int) -> tuple[int, bytes, bytes]:
    """تشغيل أمر خارجي مع مهلة، وإنهاء العملية عند انتهاء المهلة."""
    process = await asyncio.create_subprocess_exec(
        *command,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )

    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            process.kill()
        with contextlib.suppress(Exception):
            await process.wait()
        raise

    return process.returncode or 0, stdout, stderr


async def probe(path: Path, settings: Settings) -> MediaInfo | None:
    """قراءة مدة/أبعاد الملف عبر ffprobe، وإرجاع None عند أي فشل."""
    ffprobe = resolve_tool("ffprobe", settings)
    if not ffprobe:
        log.debug("ffprobe غير متوفر، سيتم الإرسال بدون بيانات وصفية.")
        return None

    command = [
        ffprobe,
        "-v", "error",
        "-print_format", "json",
        "-show_format",
        "-show_streams",
        str(path),
    ]

    try:
        code, stdout, stderr = await _run(command, _PROBE_TIMEOUT)
    except Exception:  # noqa: BLE001
        log.debug("ffprobe failed", exc_info=True)
        return None

    if code != 0:
        log.debug("ffprobe exited with %s: %s", code, stderr[-300:])
        return None

    try:
        data = json.loads(stdout.decode("utf-8", "replace") or "{}")
    except json.JSONDecodeError:
        return None

    streams = data.get("streams") or []
    video_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)

    duration = _to_float((data.get("format") or {}).get("duration"))
    if duration is None and video_stream:
        duration = _to_float(video_stream.get("duration"))

    return MediaInfo(
        duration=duration,
        width=int(video_stream["width"]) if video_stream and video_stream.get("width") else None,
        height=int(video_stream["height"]) if video_stream and video_stream.get("height") else None,
        has_video=video_stream is not None,
        has_audio=audio_stream is not None,
    )


async def make_thumbnail(path: Path, settings: Settings, duration: float | None) -> Path | None:
    """
    استخراج صورة مصغرة jpg من الفيديو لاستخدامها مع send_video.

    نختار لقطة قريبة من الثانية الأولى (أو المنتصف في المقاطع القصيرة).
    """
    ffmpeg = resolve_tool("ffmpeg", settings)
    if not ffmpeg:
        return None

    output = path.parent / "thumbnail.jpg"

    if duration and duration > 6:
        seek = "2"
    elif duration and duration > 2:
        seek = "1"
    else:
        seek = "0"

    command = [
        ffmpeg,
        "-hide_banner",
        "-loglevel", "error",
        "-y",
        "-ss", seek,
        "-i", str(path),
        "-frames:v", "1",
        "-vf", "scale=320:-2",
        "-q:v", "5",
        str(output),
    ]

    try:
        code, _stdout, _stderr = await _run(command, _THUMBNAIL_TIMEOUT)
    except Exception:  # noqa: BLE001
        log.debug("thumbnail generation failed", exc_info=True)
        return None

    if code != 0 or not output.exists() or output.stat().st_size == 0:
        return None

    # تيليجرام يرفض الصور المصغرة الأكبر من 200 ك.ب.
    if output.stat().st_size > 200 * 1024:
        with contextlib.suppress(OSError):
            output.unlink()
        return None

    return output


def _to_float(value: object) -> float | None:
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None
