"""
خطة بديلة للتحميل المباشر عبر HTTP.

كثير من الروابط ليست صفحات فيديو تدعمها yt-dlp، بل ملفات مباشرة
(صورة عالية الدقة، مقطع mp4، ملف صوتي، PDF…). هذه الوحدة تفحص ترويسات
الرابط وتنزّل الملف مباشرة عبر aiohttp مع مراقبة الحجم والمهلة والإلغاء.
"""

from __future__ import annotations

import asyncio
import logging
import re
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

import aiohttp

from config import DEFAULT_USER_AGENT, Settings
from downloader import (
    DownloadCancelled,
    DownloadFailed,
    DownloadTimeout,
    FileTooLarge,
    MediaOption,
    ProbeResult,
    ProgressCallback,
)
from utils import detect_kind, human_size

log = logging.getLogger(__name__)

# أنواع المحتوى المدعومة -> (نوع الوسيط، الامتداد)
_TYPE_MAP: dict[str, tuple[str, str]] = {
    "image/jpeg": ("image", "jpg"),
    "image/jpg": ("image", "jpg"),
    "image/png": ("image", "png"),
    "image/webp": ("image", "webp"),
    "image/gif": ("animation", "gif"),
    "image/bmp": ("image", "bmp"),
    "image/avif": ("image", "avif"),
    "image/heic": ("image", "heic"),
    "image/tiff": ("image", "tiff"),
    "video/mp4": ("video", "mp4"),
    "video/webm": ("video", "webm"),
    "video/quicktime": ("video", "mov"),
    "video/x-matroska": ("video", "mkv"),
    "video/mpeg": ("video", "mpeg"),
    "video/3gpp": ("video", "3gp"),
    "audio/mpeg": ("audio", "mp3"),
    "audio/mp4": ("audio", "m4a"),
    "audio/x-m4a": ("audio", "m4a"),
    "audio/aac": ("audio", "aac"),
    "audio/ogg": ("audio", "ogg"),
    "audio/opus": ("audio", "opus"),
    "audio/wav": ("audio", "wav"),
    "audio/x-wav": ("audio", "wav"),
    "audio/flac": ("audio", "flac"),
    "application/pdf": ("file", "pdf"),
    "application/zip": ("file", "zip"),
    "application/x-zip-compressed": ("file", "zip"),
}

_KIND_ICONS = {"video": "🎬", "image": "🖼", "animation": "🖼", "audio": "🎵", "file": "📄"}

_CHUNK_SIZE = 64 * 1024


# ---------------------------------------------------------------------------
# أدوات مساعدة
# ---------------------------------------------------------------------------

def _to_int(value: Any) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def _classify(content_type: str, url: str) -> tuple[str, str] | None:
    """تحديد نوع الوسيط وامتداده من Content-Type أو من امتداد الرابط."""
    main = (content_type or "").split(";")[0].strip().lower()
    if main in _TYPE_MAP:
        return _TYPE_MAP[main]

    url_ext = Path(urlparse(url).path).suffix.lower().lstrip(".")

    # بعض السيرفرات ترسل octet-stream لكل الملفات؛ نعتمد على امتداد الرابط هنا.
    if main in {"", "application/octet-stream", "binary/octet-stream"}:
        if url_ext:
            kind = detect_kind(f"file.{url_ext}")
            if kind != "file":
                return kind, url_ext
        return None

    if main.startswith("image/"):
        return "image", url_ext or "jpg"
    if main.startswith("video/"):
        return "video", url_ext or "mp4"
    if main.startswith("audio/"):
        return "audio", url_ext or "mp3"
    return None


def _filename_from_headers(disposition: str, url: str) -> str:
    """استخراج اسم الملف من Content-Disposition أو من مسار الرابط."""
    if disposition:
        match = re.search(r"filename\*\s*=\s*UTF-8''([^;]+)", disposition, re.IGNORECASE)
        if match:
            return unquote(match.group(1).strip().strip('"'))
        match = re.search(r'filename\s*=\s*"([^"]+)"', disposition, re.IGNORECASE)
        if match:
            return match.group(1).strip()
        match = re.search(r"filename\s*=\s*([^;]+)", disposition, re.IGNORECASE)
        if match:
            return match.group(1).strip().strip('"')

    name = Path(unquote(urlparse(url).path)).name
    return name or "media"


async def _fetch_headers(session: aiohttp.ClientSession, url: str, proxy: str | None) -> dict[str, Any] | None:
    """
    جلب ترويسات الرابط. نجرّب HEAD أولًا ثم GET مع Range صغير
    لأن بعض السيرفرات ترفض HEAD أو لا ترسل Content-Type معه.
    """
    attempts = (
        lambda: session.head(url, allow_redirects=True, proxy=proxy),
        lambda: session.get(
            url,
            allow_redirects=True,
            proxy=proxy,
            headers={"Range": "bytes=0-0"},
        ),
    )

    for make_request in attempts:
        try:
            async with make_request() as response:
                if response.status >= 400:
                    continue

                # مع طلب Range يعيد السيرفر 206 وحجم المقطع فقط،
                # لذلك نقرأ الحجم الكلي من Content-Range إن وُجد.
                length = _to_int(response.headers.get("Content-Length"))
                if response.status == 206:
                    match = re.search(r"/(\d+)\s*$", response.headers.get("Content-Range", ""))
                    if match:
                        length = int(match.group(1))

                return {
                    "url": str(response.url),
                    "content_type": response.headers.get("Content-Type", ""),
                    "content_length": length,
                    "content_disposition": response.headers.get("Content-Disposition", ""),
                }
        except Exception:  # noqa: BLE001 - نجرّب الطريقة التالية
            continue
    return None


# ---------------------------------------------------------------------------
# الفحص
# ---------------------------------------------------------------------------

async def probe(url: str, settings: Settings) -> ProbeResult | None:
    """
    فحص رابط ملف مباشر.

    نُعيد None إذا لم يكن الرابط ملفًا وسيطيًا مباشرًا (مثل صفحة HTML)،
    ليُظهر البوت رسالة "الرابط غير مدعوم" بدل تنزيل صفحة ويب.
    """
    timeout = aiohttp.ClientTimeout(total=30, connect=15, sock_read=20)
    headers = {"User-Agent": DEFAULT_USER_AGENT, "Accept": "*/*"}

    try:
        async with aiohttp.ClientSession(timeout=timeout, headers=headers) as session:
            info = await _fetch_headers(session, url, settings.proxy)
    except Exception:  # noqa: BLE001
        log.debug("direct probe failed", exc_info=True)
        return None

    if not info:
        return None

    final_url = info["url"]
    classified = _classify(info["content_type"], final_url)
    if not classified:
        return None

    kind, ext = classified
    size = info["content_length"] or None
    filename = _filename_from_headers(info["content_disposition"], final_url)
    title = Path(filename).stem or "ملف"

    label_parts = [f"{_KIND_ICONS.get(kind, '📄')} {title[:40]}".strip(), ext.upper()]
    if size:
        label_parts.append(f"~{human_size(size)}")

    option = MediaOption(
        id="direct",
        label=" · ".join(part for part in label_parts if part),
        selector="",
        kind=kind,
        ext=ext,
        filesize=size,
    )

    return ProbeResult(
        title=title,
        url=final_url,
        options=[option],
        source="direct",
    )


# ---------------------------------------------------------------------------
# التنزيل
# ---------------------------------------------------------------------------

def _report(
    callback: ProgressCallback,
    downloaded: int,
    total: int,
    speed: float | None,
) -> None:
    payload: dict[str, Any] = {
        "stage": "downloading",
        "downloaded": downloaded,
        "total": total,
        "percent": (downloaded / total * 100) if total else None,
        "speed": speed,
        "eta": int((total - downloaded) / speed) if speed and total > downloaded else None,
    }
    try:
        callback(payload)
    except Exception:  # noqa: BLE001
        log.debug("progress callback failed", exc_info=True)


async def download(
    result: ProbeResult,
    option: MediaOption,
    workdir: Path,
    settings: Settings,
    on_progress: ProgressCallback,
    cancel_event: threading.Event,
) -> Path:
    """تنزيل ملف مباشر إلى مجلد العمل مع فرض الحد الأقصى للحجم والمهلة."""
    workdir.mkdir(parents=True, exist_ok=True)
    if cancel_event.is_set():
        raise DownloadCancelled()

    target = workdir / f"direct_{int(time.time())}.{option.ext}"
    max_bytes = settings.max_upload_bytes

    timeout = aiohttp.ClientTimeout(
        total=settings.download_timeout,
        connect=20,
        sock_read=60,
    )
    headers = {"User-Agent": DEFAULT_USER_AGENT, "Accept": "*/*"}

    written = 0
    total = 0

    try:
        async with aiohttp.ClientSession(timeout=timeout, headers=headers) as session:
            async with session.get(
                result.url,
                proxy=settings.proxy,
                allow_redirects=True,
            ) as response:
                if response.status >= 400:
                    raise DownloadFailed(f"أعاد الموقع حالة HTTP {response.status}.")

                total = _to_int(response.headers.get("Content-Length"))
                if total and total > max_bytes:
                    raise FileTooLarge(
                        total,
                        f"حجم الملف ({human_size(total)}) أكبر من الحد الأقصى المسموح.",
                    )

                started_at = time.monotonic()
                last_report = 0.0

                with target.open("wb") as handle:
                    async for chunk in response.content.iter_chunked(_CHUNK_SIZE):
                        if cancel_event.is_set():
                            raise DownloadCancelled()

                        written += len(chunk)
                        if written > max_bytes:
                            raise FileTooLarge(
                                written,
                                "تجاوز حجم الملف الحد الأقصى المسموح أثناء التنزيل.",
                            )
                        handle.write(chunk)

                        now = time.monotonic()
                        if now - last_report >= 1.0:
                            elapsed = max(now - started_at, 0.001)
                            _report(on_progress, written, total, written / elapsed)
                            last_report = now

    except (DownloadCancelled, DownloadFailed):
        raise
    except asyncio.TimeoutError as exc:
        raise DownloadTimeout() from exc
    except aiohttp.ClientError as exc:
        raise DownloadFailed(f"تعذّر الاتصال بالرابط: {exc}") from exc

    if written <= 0:
        raise DownloadFailed("الملف الذي أعاده الموقع فارغ.")

    return target
