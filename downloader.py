"""
طبقة التحميل المتكاملة.
"""

from __future__ import annotations

import asyncio
import logging
import re
import shutil
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import requests
import yt_dlp
from yt_dlp.utils import DownloadError

from config import DEFAULT_USER_AGENT, Settings
from utils import AUDIO_EXTS, IMAGE_EXTS, VIDEO_EXTS, human_size

log = logging.getLogger(__name__)

ProgressCallback = Callable[[dict[str, Any]], None]

_SKIP_EXTS = {"mhtml", "json", "html", "txt", "xml", "vtt", "srt", "ttml", "dfxp"}
_SKIP_PROTOCOLS = {"mhtml"}
_MIN_HEIGHT = 144
_MAX_VIDEO_OPTIONS = 6


class ProbeError(Exception):
    """فشل فحص الرابط أو لا توجد صيغ قابلة للتحميل."""


class DownloadFailed(Exception):
    """فشل التحميل لأي سبب."""


class FileTooLarge(DownloadFailed):
    def __init__(self, size: int | None = None, message: str = "") -> None:
        super().__init__(message or "حجم الملف أكبر من الحد المسموح.")
        self.size = size


class DownloadTimeout(Exception):
    """استغرق التحميل وقتًا أطول من المهلة المحددة."""


class DownloadCancelled(Exception):
    """ألغى المستخدم التحميل."""


@dataclass(slots=True)
class MediaOption:
    id: str
    label: str
    selector: str
    kind: str
    ext: str
    height: int | None = None
    filesize: int | None = None
    needs_merge: bool = False


@dataclass(slots=True)
class ProbeResult:
    title: str
    url: str
    options: list[MediaOption] = field(default_factory=list)
    duration: int | None = None
    uploader: str | None = None
    thumbnail: str | None = None
    playlist_count: int | None = None
    source: str = "yt-dlp"


class _YdlLogger:
    def debug(self, message: str) -> None:
        if message.startswith("[debug] "):
            log.debug(message)

    def info(self, message: str) -> None:
        log.debug(message)

    def warning(self, message: str) -> None:
        log.debug("yt-dlp warning: %s", message)

    def error(self, message: str) -> None:
        log.error("yt-dlp error: %s", message)


def _base_opts(settings: Settings) -> dict[str, Any]:
    opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "no_color": True,
        "cachedir": False,
        "noplaylist": True,
        "playlist_items": "1",
        "socket_timeout": 30,
        "retries": 5,
        "fragment_retries": 5,
        "extractor_retries": 5,
        "windowsfilenames": True,
        "logger": _YdlLogger(),
        "http_headers": {
            "User-Agent": DEFAULT_USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
            "Sec-Ch-Ua": '"Chromium";v="122", "Not(A:Brand";v="24", "Google Chrome";v="122"',
            "Sec-Ch-Ua-Mobile": "?0",
            "Sec-Ch-Ua-Platform": '"Windows"',
        },
    }
    if settings.proxy:
        opts["proxy"] = settings.proxy
    if settings.cookies_file:
        opts["cookiefile"] = str(settings.cookies_file)
    if settings.ffmpeg_location:
        opts["ffmpeg_location"] = settings.ffmpeg_location
    return opts


def _num(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _size(fmt: dict[str, Any] | None) -> int:
    if not fmt:
        return 0
    number = _num(fmt.get("filesize") or fmt.get("filesize_approx"))
    return int(number) if number > 0 else 0


def _format_score(fmt: dict[str, Any]) -> tuple[float, int, int]:
    return (
        _num(fmt.get("tbr")),
        _size(fmt),
        1 if str(fmt.get("ext") or "").lower() == "mp4" else 0,
    )


def _audio_score(fmt: dict[str, Any]) -> tuple[float, float, int]:
    return (_num(fmt.get("abr")), _num(fmt.get("tbr")), _size(fmt))


def _video_label(height: int, ext: str, size: int, fps: Any = None) -> str:
    label = f"🎬 {height}p"
    fps_value = _num(fps)
    if fps_value >= 50:
        label += f" {int(fps_value)}fps"
    if ext:
        label += f" · {ext.upper()}"
    if size:
        label += f" · ~{human_size(size)}"
    return label


def _build_options(info: dict[str, Any]) -> list[MediaOption]:
    formats = [
        fmt for fmt in (info.get("formats") or [])
        if isinstance(fmt, dict) and fmt.get("url")
    ]

    by_height: dict[int, list[dict[str, Any]]] = {}
    audio_formats: list[dict[str, Any]] = []
    loose_video: list[dict[str, Any]] = []
    image_formats: list[dict[str, Any]] = []

    for fmt in formats:
        ext = str(fmt.get("ext") or "").lower()
        protocol = str(fmt.get("protocol") or "").lower()
        if ext in _SKIP_EXTS or protocol in _SKIP_PROTOCOLS:
            continue

        vcodec = fmt.get("vcodec")
        acodec = fmt.get("acodec")

        if vcodec is None and acodec is None:
            if ext in VIDEO_EXTS:
                vcodec = "unknown"
            elif ext in AUDIO_EXTS:
                acodec = "unknown"
            else:
                if ext in IMAGE_EXTS:
                    image_formats.append(fmt)
                continue

        has_video = vcodec not in (None, "none")
        has_audio = acodec not in (None, "none")

        if not has_video and not has_audio:
            if ext in IMAGE_EXTS:
                image_formats.append(fmt)
            continue

        height = _num(fmt.get("height"))
        if has_video:
            if height >= _MIN_HEIGHT:
                by_height.setdefault(int(height), []).append(fmt)
            else:
                loose_video.append(fmt)
        else:
            audio_formats.append(fmt)

    best_audio = max(audio_formats, key=_audio_score) if audio_formats else None
    audio_id = str(best_audio["format_id"]) if best_audio and best_audio.get("format_id") else None

    options: list[MediaOption] = []
    has_video = bool(by_height or loose_video)

    if has_video:
        options.append(
            MediaOption(
                id="best",
                label="⭐ أفضل جودة متاحة",
                selector="bestvideo*+bestaudio/best",
                kind="video",
                ext="mp4",
                height=max(by_height) if by_height else None,
                needs_merge=True,
            )
        )

    for height in sorted(by_height, reverse=True)[:_MAX_VIDEO_OPTIONS]:
        group = by_height[height]
        combined = [f for f in group if f.get("acodec") != "none"]
        video_only = [f for f in group if f.get("acodec") == "none"]

        best_combined = max(combined, key=_format_score) if combined else None
        best_video = max(video_only, key=_format_score) if video_only else None

        if best_video is not None and audio_id:
            selector = f"{best_video['format_id']}+{audio_id}"
            needs_merge = True
            size = _size(best_video) + _size(best_audio)
            ext = str(best_video.get("ext") or "mp4")
            fps = best_video.get("fps")
        elif best_combined is not None:
            selector = str(best_combined["format_id"])
            needs_merge = False
            size = _size(best_combined)
            ext = str(best_combined.get("ext") or "mp4")
            fps = best_combined.get("fps")
        elif best_video is not None:
            selector = f"{best_video['format_id']}+bestaudio/{best_video['format_id']}"
            needs_merge = True
            size = _size(best_video)
            ext = str(best_video.get("ext") or "mp4")
            fps = best_video.get("fps")
        else:
            continue

        options.append(
            MediaOption(
                id=f"v{height}",
                label=_video_label(height, ext, size, fps),
                selector=selector,
                kind="video",
                ext=ext,
                height=height,
                filesize=size or None,
                needs_merge=needs_merge,
            )
        )

    if not by_height and loose_video:
        fmt = max(loose_video, key=_format_score)
        ext = str(fmt.get("ext") or "mp4")
        options.append(
            MediaOption(
                id="video",
                label=f"🎬 الفيديو · {ext.upper()}",
                selector=str(fmt.get("format_id")),
                kind="video",
                ext=ext,
                filesize=_size(fmt) or None,
            )
        )

    if has_video:
        options.append(
            MediaOption(
                id="audio",
                label="🎵 صوت MP3 · 192 kbps",
                selector="bestaudio/best",
                kind="audio",
                ext="mp3",
                filesize=_size(best_audio) if best_audio else None,
            )
        )
    elif best_audio is not None:
        options.append(
            MediaOption(
                id="best",
                label="🎵 أفضل جودة صوتية",
                selector="bestaudio/best",
                kind="audio",
                ext="mp3",
                filesize=_size(best_audio) if best_audio else None,
            )
        )

    if not options and image_formats:
        for index, fmt in enumerate(image_formats[:3]):
            ext = str(fmt.get("ext") or "jpg")
            options.append(
                MediaOption(
                    id=f"img{index}",
                    label=f"🖼 صورة · {ext.upper()}",
                    selector=str(fmt.get("format_id")),
                    kind="image",
                    ext=ext,
                    filesize=_size(fmt) or None,
                )
            )

    return options


def _unwrap_playlist(info: dict[str, Any], ydl: yt_dlp.YoutubeDL) -> tuple[dict[str, Any], int | None]:
    if info.get("_type") != "playlist":
        return info, None

    count = info.get("playlist_count")
    first: dict[str, Any] | None = None
    for entry in info.get("entries") or []:
        if entry:
            first = entry
            break

    if first is None:
        raise ProbeError("قائمة التشغيل فارغة أو غير متاحة.")

    if first.get("formats"):
        return first, count

    target = first.get("webpage_url") or first.get("url")
    if not target:
        raise ProbeError("تعذّر الوصول إلى عناصر قائمة التشغيل.")

    nested = ydl.extract_info(target, download=False)
    if not isinstance(nested, dict):
        raise ProbeError("تعذّر استخراج العنصر الأول من قائمة التشغيل.")
    if nested.get("_type") == "playlist":
        raise ProbeError("قوائم التشغيل المتداخلة غير مدعومة.")
    return nested, count


def _probe_sync(url: str, settings: Settings) -> ProbeResult:
    opts = _base_opts(settings)
    opts.update({"skip_download": True, "extract_flat": False})

    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)
        if not isinstance(info, dict) or not info:
            raise ProbeError("لم يعُد الموقع أي بيانات عن هذا الرابط.")

        info, playlist_count = _unwrap_playlist(info, ydl)
        options = _build_options(info)

    if not options:
        raise ProbeError("لم أجد صيغًا قابلة للتحميل في هذا الرابط.")

    title = (
        info.get("title")
        or info.get("fulltitle")
        or info.get("description")
        or "وسائط"
    )
    uploader = (
        info.get("uploader")
        or info.get("channel")
        or info.get("uploader_id")
        or info.get("channel_id")
    )

    duration_value = _num(info.get("duration"))
    duration = int(duration_value) if duration_value > 0 else None

    return ProbeResult(
        title=str(title).strip()[:200] or "وسائط",
        url=str(info.get("webpage_url") or url),
        options=options,
        duration=duration,
        uploader=str(uploader).strip()[:100] if uploader else None,
        thumbnail=info.get("thumbnail"),
        playlist_count=playlist_count,
        source="yt-dlp",
    )


async def probe(url: str, settings: Settings) -> ProbeResult:
    try:
        return await asyncio.wait_for(
            asyncio.to_thread(_probe_sync, url, settings),
            timeout=settings.probe_timeout,
        )
    except asyncio.TimeoutError as exc:
        raise ProbeError("انتهت مهلة فحص الرابط، قد يكون الموقع بطيئًا أو محجوبًا.") from exc
    except ProbeError:
        raise
    except DownloadError as exc:
        raise ProbeError(_clean_error(str(exc))) from exc
    except Exception as exc:
        log.debug("yt-dlp probe failed", exc_info=True)
        raise ProbeError(_clean_error(str(exc))) from exc


def _progress_payload(data: dict[str, Any]) -> dict[str, Any]:
    if data.get("status") == "finished":
        return {"stage": "processing"}

    downloaded = int(data.get("downloaded_bytes") or 0)
    total = int(data.get("total_bytes") or data.get("total_bytes_estimate") or 0)
    percent = (downloaded / total * 100) if total else None

    return {
        "stage": "downloading",
        "downloaded": downloaded,
        "total": total,
        "percent": percent,
        "speed": data.get("speed"),
        "eta": data.get("eta"),
    }


def _safe_progress(callback: ProgressCallback, payload: dict[str, Any]) -> None:
    try:
        callback(payload)
    except Exception:
        log.debug("progress callback failed", exc_info=True)


def _download_sync(
    url: str,
    option: MediaOption,
    workdir: Path,
    settings: Settings,
    on_progress: ProgressCallback,
    cancel_event: threading.Event,
) -> Path:
    def progress_hook(data: dict[str, Any]) -> None:
        if cancel_event.is_set():
            raise DownloadError("cancelled-by-user")
        _safe_progress(on_progress, _progress_payload(data))

    def postprocessor_hook(data: dict[str, Any]) -> None:
        if cancel_event.is_set():
            raise DownloadError("cancelled-by-user")
        _safe_progress(on_progress, {"stage": "processing"})

    opts = _base_opts(settings)
    opts.update(
        {
            "format": option.selector,
            "outtmpl": str(workdir / "%(id)s.%(ext)s"),
            "nopart": True,
            "overwrites": True,
            "continuedl": False,
            "concurrent_fragment_downloads": 4,
            "progress_hooks": [progress_hook],
            "postprocessor_hooks": [postprocessor_hook],
        }
    )

    if option.needs_merge:
        opts["merge_output_format"] = "mp4/mkv"

    if option.kind == "audio":
        opts["postprocessors"] = [
            {
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3",
                "preferredquality": "192",
            }
        ]

    with yt_dlp.YoutubeDL(opts) as ydl:
        ydl.download([url])

    return _pick_file(workdir)


def _pick_file(workdir: Path) -> Path:
    candidates: list[Path] = []
    for path in workdir.rglob("*"):
        if not path.is_file():
            continue
        if path.suffix.lower() in {".part", ".ytdl", ".temp", ".tmp"}:
            continue
        try:
            if path.stat().st_size <= 0:
                continue
        except OSError:
            continue
        candidates.append(path)

    if not candidates:
        raise DownloadFailed("لم يُنتج الموقع أي ملف قابل للإرسال.")
    return max(candidates, key=lambda item: item.stat().st_size)


def _consume_exception(task: "asyncio.Future[Any]") -> None:
    if task.cancelled():
        return
    try:
        task.exception()
    except Exception:
        pass


def _cleanup_abandoned(task: "asyncio.Future[Any]", workdir: Path) -> None:
    _consume_exception(task)
    shutil.rmtree(workdir, ignore_errors=True)


async def download(
    result: ProbeResult,
    option: MediaOption,
    workdir: Path,
    settings: Settings,
    on_progress: ProgressCallback,
    cancel_event: threading.Event,
) -> Path:
    workdir.mkdir(parents=True, exist_ok=True)
    if cancel_event.is_set():
        raise DownloadCancelled()

    loop = asyncio.get_running_loop()

    future = asyncio.ensure_future(
        asyncio.to_thread(
            _download_sync,
            result.url,
            option,
            workdir,
            settings,
            on_progress,
            cancel_event,
        )
    )

    deadline = loop.time() + settings.download_timeout
    cancel_deadline: float | None = None

    try:
        while True:
            done, _ = await asyncio.wait({future}, timeout=0.5)
            if done:
                if cancel_event.is_set():
                    raise DownloadCancelled()
                break

            now = loop.time()
            if cancel_event.is_set():
                if cancel_deadline is None:
                    cancel_deadline = now + 5.0
                elif now >= cancel_deadline:
                    raise DownloadCancelled()
            elif now >= deadline:
                cancel_event.set()
                raise DownloadTimeout()

        return future.result()

    except (DownloadCancelled, DownloadTimeout):
        raise
    except DownloadError as exc:
        if cancel_event.is_set():
            raise DownloadCancelled() from exc
        raise DownloadFailed(_clean_error(str(exc))) from exc
    except DownloadFailed:
        raise
    except Exception as exc:
        if cancel_event.is_set():
            raise DownloadCancelled() from exc
        log.debug("download failed", exc_info=True)
        raise DownloadFailed(_clean_error(str(exc))) from exc
    finally:
        if not future.done():
            future.add_done_callback(lambda task: _cleanup_abandoned(task, workdir))


def _clean_error(message: str) -> str:
    text = re.sub(r"\x1b\[[0-9;]*m", "", message or "").strip()
    text = text.replace("ERROR: ", "")
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return (lines[0] if lines else "خطأ غير معروف")[:300]


def download_direct_url(url: str, output_dir: Path) -> Path:
    """تحميل الروابط المباشرة أو ملفات الفيديو عبر الطلبات المباشرة كخطة احتياطية"""
    output_dir.mkdir(parents=True, exist_ok=True)
    file_path = output_dir / "downloaded_video.mp4"
    
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
        "Accept": "*/*",
        "Accept-Language": "en-US,en;q=0.9",
        "Referer": url,
    }
    
    response = requests.get(url, headers=headers, stream=True, timeout=90)
    response.raise_for_status()
    
    with open(file_path, "wb") as f:
        for chunk in response.iter_content(chunk_size=16384):
            if chunk:
                f.write(chunk)
                
    return file_path
