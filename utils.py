"""
دوال مساعدة عامة: تنسيق النصوص والأحجام، تنظيف أسماء الملفات،
استخراج الروابط من الرسائل، وتنظيف الملفات المؤقتة القديمة.
"""

from __future__ import annotations

import re
import shutil
import time
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import urlparse

# ---------------------------------------------------------------------------
# امتدادات الملفات وتصنيفها
# ---------------------------------------------------------------------------

VIDEO_EXTS: frozenset[str] = frozenset(
    {"mp4", "mkv", "webm", "mov", "avi", "flv", "ts", "m4v", "3gp", "mpeg", "mpg", "ogv"}
)

IMAGE_EXTS: frozenset[str] = frozenset(
    {"jpg", "jpeg", "png", "webp", "bmp", "gif", "heic", "heif", "avif", "tiff"}
)

AUDIO_EXTS: frozenset[str] = frozenset(
    {"mp3", "m4a", "aac", "ogg", "opus", "wav", "flac", "wma", "amr"}
)

ANIMATION_EXTS: frozenset[str] = frozenset({"gif"})

# الروابط النصية العادية (بدون الاعتماد على كيانات تيليجرام).
URL_RE = re.compile(r"https?://[^\s<>\"'`]+", re.IGNORECASE)

# علامات ترقيم قد تلتصق بنهاية الرابط عند نسخه من نص.
_TRAILING_CHARS = ".,;:!?،؛…»”\"')]}"

_INVALID_FILENAME_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


# ---------------------------------------------------------------------------
# تنسيق الأرقام والنصوص
# ---------------------------------------------------------------------------

def human_size(size: float | None) -> str:
    """تحويل عدد البايتات إلى نص مقروء بالعربية، مثال: 12.3 م.ب."""
    if size is None or size <= 0:
        return "غير معروف"
    value = float(size)
    units = ("بايت", "ك.ب", "م.ب", "غ.ب", "ت.ب")
    for unit in units:
        if value < 1024 or unit == units[-1]:
            if unit == "بايت":
                return f"{int(value)} بايت"
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} ت.ب"


def human_speed(bytes_per_second: float | None) -> str | None:
    """تحويل سرعة التنزيل (بايت/ثانية) إلى نص مقروء."""
    if not bytes_per_second or bytes_per_second <= 0:
        return None
    return f"{human_size(bytes_per_second)}/ث"


def human_duration(seconds: float | None) -> str:
    """تحويل الثواني إلى MM:SS أو HH:MM:SS."""
    if not seconds or seconds <= 0:
        return "00:00"
    total = int(seconds)
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def shorten(text: str, limit: int = 120) -> str:
    """قصّ النص مع إضافة علامة حذف عند الحاجة."""
    text = " ".join((text or "").split())
    if len(text) <= limit:
        return text
    return text[: max(limit - 1, 0)].rstrip() + "…"


def safe_name(name: str, limit: int = 110, fallback: str = "media") -> str:
    """تنظيف اسم الملف من الأحرف الممنوعة في أنظمة الملفات."""
    cleaned = _INVALID_FILENAME_CHARS.sub("_", name or "")
    cleaned = " ".join(cleaned.split()).strip(" .")
    if not cleaned:
        cleaned = fallback
    return cleaned[:limit]


# ---------------------------------------------------------------------------
# تصنيف الملفات
# ---------------------------------------------------------------------------

def detect_kind(path: Path | str, default: str = "file") -> str:
    """تحديد نوع الملف (فيديو/صورة/صوت/صورة متحركة/ملف) من امتداده."""
    suffix = Path(path).suffix.lower().lstrip(".")
    if suffix in VIDEO_EXTS:
        return "video"
    if suffix in AUDIO_EXTS:
        return "audio"
    if suffix in IMAGE_EXTS:
        return "animation" if suffix in ANIMATION_EXTS else "image"
    return default


# ---------------------------------------------------------------------------
# الروابط
# ---------------------------------------------------------------------------

def extract_urls(text: str, entities: Iterable[Any] | None = None) -> list[str]:
    """
    استخراج الروابط من نص الرسالة.

    نعتمد أولًا على كيانات تيليجرام (روابط مخفية خلف نص)، ثم على تعبير نمطي
    عادي، مع إزالة علامات الترقيم الملتصقة بنهاية الرابط.
    """
    found: list[str] = []

    for entity in entities or []:
        entity_type = getattr(entity, "type", None)
        url = getattr(entity, "url", None)
        if entity_type == "text_link" and url:
            found.append(url)
        elif entity_type == "url":
            offset = getattr(entity, "offset", 0)
            length = getattr(entity, "length", 0)
            fragment = text[offset : offset + length]
            if fragment:
                found.append(fragment)

    if not found:
        found = URL_RE.findall(text or "")

    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in found:
        url = raw.strip().rstrip(_TRAILING_CHARS)
        if not url:
            continue
        if url.startswith("www."):
            url = "https://" + url
        if url not in seen:
            seen.add(url)
            cleaned.append(url)
    return cleaned


def is_valid_url(url: str) -> bool:
    """فحص أولي بسيط: يجب أن يكون الرابط http(s) وله اسم نطاق معقول."""
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    if parsed.scheme not in {"http", "https"}:
        return False
    host = parsed.hostname or ""
    if not host:
        return False
    # نرفض المضيفات بلا نقطة (مثل "localhost") لأنها غالبًا غير مقصودة.
    return "." in host or host.startswith("[")


# ---------------------------------------------------------------------------
# تنظيف الملفات المؤقتة
# ---------------------------------------------------------------------------

def cleanup_stale_dirs(root: Path, max_age_minutes: int) -> int:
    """
    حذف مجلدات العمل القديمة داخل مجلد التنزيل.

    هذه شبكة أمان إضافية: الملفات تُحذف عادة فور إرسالها، لكن قد يبقى مجلد
    إذا توقف البوت أثناء التحميل. نعيد عدد المجلدات التي حُذفت.
    """
    if not root.exists():
        return 0
    cutoff = time.time() - max_age_minutes * 60
    removed = 0
    for child in root.iterdir():
        try:
            if not child.is_dir():
                continue
            if child.stat().st_mtime > cutoff:
                continue
            shutil.rmtree(child, ignore_errors=True)
            removed += 1
        except OSError:
            continue
    return removed
