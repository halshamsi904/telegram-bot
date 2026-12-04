"""
إعدادات البوت.

كل القيم تُقرأ من متغيرات البيئة، ويمكن وضعها في ملف `.env` بجانب هذا الملف.
هذا الملف هو المكان الوحيد الذي تحتاج لتعديله عند تغيير سلوك البوت العام.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

# تحميل ملف .env إن وُجد (المكتبة اختيارية: البوت يعمل بدونها بمتغيرات البيئة).
try:  # pragma: no cover - يعتمد على وجود الحزمة
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover
    def load_dotenv(*_args, **_kwargs) -> bool:  # type: ignore[misc]
        return False


BASE_DIR = Path(__file__).resolve().parent

# وكيل مستخدم حقيقي: كثير من المواقع ترفض الطلبات التي تحمل هوية "بوت".
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

log = logging.getLogger(__name__)


def _env_str(name: str, default: str = "") -> str:
    """قراءة متغير نصي مع إزالة المسافات الزائدة."""
    return (os.getenv(name) or default).strip()


def _env_int(name: str, default: int, minimum: int = 0) -> int:
    """قراءة متغير رقمي مع قيمة افتراضية وحد أدنى."""
    raw = _env_str(name)
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return max(value, minimum)


def _env_optional_path(name: str) -> Path | None:
    """قراءة مسار اختياري، مع دعم المسارات النسبية بالنسبة لمجلد المشروع."""
    raw = _env_str(name)
    if not raw:
        return None
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = BASE_DIR / path
    return path


@dataclass(frozen=True)
class Settings:
    """إعدادات البوت المجمّعة (غير قابلة للتعديل بعد التحميل)."""

    bot_token: str
    download_dir: Path
    max_upload_mb: int
    max_concurrent_downloads: int
    download_timeout: int
    probe_timeout: int
    ffmpeg_location: str | None
    cookies_file: Path | None
    proxy: str | None
    api_server_url: str | None
    allowed_users: frozenset[int]
    temp_ttl_minutes: int
    user_cooldown_seconds: int
    log_level: str

    @property
    def max_upload_bytes(self) -> int:
        """الحد الأقصى لحجم الملف المُرسل عبر تيليجرام بالبايت."""
        return self.max_upload_mb * 1024 * 1024

    @property
    def has_whitelist(self) -> bool:
        """هل تم تقييد استخدام البوت بقائمة مستخدمين؟"""
        return bool(self.allowed_users)


def _parse_allowed_users(raw: str) -> frozenset[int]:
    """تحويل قائمة "123,456" إلى مجموعة معرّفات صحيحة، وتجاهل القيم التالفة."""
    ids: set[int] = set()
    for chunk in raw.replace(";", ",").split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        try:
            ids.add(int(chunk))
        except ValueError:
            log.warning("تم تجاهل معرّف مستخدم غير صالح في ALLOWED_USERS: %r", chunk)
    return frozenset(ids)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """
    تحميل الإعدادات مرة واحدة وإعادة استخدامها في كل أنحاء البوت.

    تُرفع استثناءات واضحة بالعربية إذا كان الإعداد الأساسي (التوكن) ناقصًا،
    حتى يعرف المشغّل سبب توقف البوت فورًا.
    """
    load_dotenv(BASE_DIR / ".env")

    token = _env_str("BOT_TOKEN")
    if not token:
        raise RuntimeError(
            "لم يتم العثور على BOT_TOKEN. أنشئ ملف .env بجانب main.py وضع فيه:\n"
            "BOT_TOKEN=123456789:AA...\n"
            "ويمكنك الحصول على التوكن من @BotFather في تيليجرام."
        )
    if ":" not in token:
        raise RuntimeError("قيمة BOT_TOKEN غير صحيحة: يجب أن تكون بالشكل 123456:ABC...")

    download_dir = _env_optional_path("DOWNLOAD_DIR") or (BASE_DIR / "downloads")
    download_dir.mkdir(parents=True, exist_ok=True)

    max_upload_mb = _env_int("MAX_UPLOAD_MB", 50, minimum=1)
    if max_upload_mb > 2000:
        raise RuntimeError("MAX_UPLOAD_MB أكبر من الحد الأقصى الممكن لتيليجرام (2000 م.ب).")

    cookies_file = _env_optional_path("COOKIES_FILE")
    if cookies_file and not cookies_file.exists():
        log.warning("ملف الكوكيز المحدد غير موجود: %s (سيتم تجاهله)", cookies_file)
        cookies_file = None

    return Settings(
        bot_token=token,
        download_dir=download_dir,
        max_upload_mb=max_upload_mb,
        max_concurrent_downloads=_env_int("MAX_CONCURRENT_DOWNLOADS", 3, minimum=1),
        download_timeout=_env_int("DOWNLOAD_TIMEOUT", 600, minimum=30),
        probe_timeout=_env_int("PROBE_TIMEOUT", 60, minimum=10),
        ffmpeg_location=_env_str("FFMPEG_LOCATION") or None,
        cookies_file=cookies_file,
        proxy=_env_str("PROXY") or None,
        api_server_url=_env_str("TELEGRAM_API_URL") or None,
        allowed_users=_parse_allowed_users(_env_str("ALLOWED_USERS")),
        temp_ttl_minutes=_env_int("TEMP_TTL_MINUTES", 30, minimum=5),
        user_cooldown_seconds=_env_int("USER_COOLDOWN_SECONDS", 3, minimum=0),
        log_level=_env_str("LOG_LEVEL", "INFO").upper(),
    )
