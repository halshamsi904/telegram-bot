#!/usr/bin/env python3
"""
نقطة تشغيل البوت.

التشغيل:
    python main.py

فحص البيئة دون تشغيل البوت (مفيد عند التثبيت):
    python main.py --check
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import platform
import sys
from importlib import metadata

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramUnauthorizedError
from aiogram.types import BotCommand

import storage
from config import Settings, get_settings
from handlers import router
from utils import cleanup_stale_dirs

log = logging.getLogger(__name__)

BOT_COMMANDS = [
    BotCommand(command="start", description="بدء البوت"),
    BotCommand(command="help", description="طريقة الاستخدام والمساعدة"),
]


def _setup_logging(level: str) -> None:
    """تهيئة التسجيل بشكل موحّد وواضح."""
    logging.basicConfig(
        level=getattr(logging, level, logging.INFO),
        format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        stream=sys.stdout,
    )
    # نخفّض ضجيج مكتبات الشبكة.
    logging.getLogger("aiogram.event").setLevel(logging.WARNING)
    logging.getLogger("aiohttp.access").setLevel(logging.WARNING)


def _mask_token(token: str) -> str:
    """إخفاء معظم التوكن في السجلات."""
    if ":" not in token:
        return "***"
    bot_id, _, secret = token.partition(":")
    return f"{bot_id}:{'*' * 6}{secret[-4:]}"


async def _set_commands(bot: Bot) -> None:
    """تسجيل قائمة الأوامر التي تظهر في واجهة تيليجرام."""
    try:
        await bot.set_my_commands(BOT_COMMANDS)
    except Exception:  # noqa: BLE001 - ليست حرجة
        log.warning("تعذّر تسجيل قائمة الأوامر في تيليجرام.", exc_info=True)


async def _run(settings: Settings) -> None:
    """تشغيل البوت حتى إيقافه."""
    # دعم سيرفر Bot API محلي (يرفع حد الملفات إلى 2 غ.ب عند تشغيله بالوضع المحلي).
    session: AiohttpSession | None = None
    if settings.api_server_url:
        session = AiohttpSession(api=TelegramAPIServer.from_base(settings.api_server_url))

    bot = Bot(
        token=settings.bot_token,
        session=session,
        default=DefaultBotProperties(
            parse_mode=ParseMode.HTML,
            link_preview_is_disabled=True,
        ),
    )
    dispatcher = Dispatcher()
    dispatcher.include_router(router)

    # تنظيف أي بقايا من تشغيل سابق.
    removed = cleanup_stale_dirs(settings.download_dir, settings.temp_ttl_minutes)
    if removed:
        log.info("حُذفت %s مجلدات مؤقتة قديمة عند بدء التشغيل.", removed)

    # إزالة أي Webhook قديم حتى لا يتعارض مع polling (خطأ 409).
    try:
        await bot.delete_webhook(drop_pending_updates=False)
    except Exception:  # noqa: BLE001
        log.warning("تعذّر حذف الـ Webhook القديم (سيُحاول تيليجرام مجددًا).", exc_info=True)

    await _set_commands(bot)
    janitor_task = asyncio.create_task(storage.janitor(settings))

    log.info("تم تشغيل البوت %s بنجاح.", _mask_token(settings.bot_token))
    log.info(
        "مجلد التحميل: %s | الحد الأقصى: %s م.ب | تحميلات متزامنة: %s",
        settings.download_dir,
        settings.max_upload_mb,
        settings.max_concurrent_downloads,
    )

    try:
        await dispatcher.start_polling(
            bot,
            allowed_updates=dispatcher.resolve_used_update_types(),
            close_bot_session=False,
        )
    finally:
        janitor_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await janitor_task
        await bot.session.close()
        log.info("تم إيقاف البوت.")


def _check_environment() -> int:
    """فحص المتطلبات الأساسية وإرجاع رمز الخروج (0 = كل شيء سليم)."""
    print("=" * 52)
    print("فحص بيئة تشغيل البوت")
    print("=" * 52)
    print(f"Python      : {platform.python_version()} ({platform.system()})")

    ok = True
    for package in ("aiogram", "yt-dlp", "aiohttp", "python-dotenv"):
        try:
            version = metadata.version(package)
            print(f"{package:<12}: {version}")
        except metadata.PackageNotFoundError:
            print(f"{package:<12}: غير مثبّت ❌")
            ok = False

    try:
        settings = get_settings()
        print(f"BOT_TOKEN   : موجود ({_mask_token(settings.bot_token)}) ✅")
    except Exception as exc:  # noqa: BLE001
        print(f"BOT_TOKEN   : غير مهيأ ❌ ({exc})")
        settings = None
        ok = False

    import ffmpeg_utils

    ffmpeg_path = ffmpeg_utils.resolve_tool("ffmpeg", settings)
    ffprobe_path = ffmpeg_utils.resolve_tool("ffprobe", settings)
    print(f"ffmpeg      : {ffmpeg_path or 'غير موجود ❌ (سيتم الإرسال بدون تحسينات)'}")
    print(f"ffprobe     : {ffprobe_path or 'غير موجود (بيانات الفيديو ستكون ناقصة)'}")

    if settings is not None:
        if settings.api_server_url:
            print(f"Bot API     : {settings.api_server_url}")
        try:
            probe_file = settings.download_dir / ".write_test"
            probe_file.write_text("ok", encoding="utf-8")
            probe_file.unlink(missing_ok=True)
            print(f"مجلد التنزيل : {settings.download_dir} ✅")
        except OSError as exc:
            print(f"مجلد التنزيل : غير قابل للكتابة ❌ ({exc})")
            ok = False

    print("=" * 52)
    print("النتيجة: " + ("كل شيء جاهز ✅" if ok else "هناك مشاكل يجب إصلاحها ❌"))
    return 0 if ok else 1


def main() -> None:
    """نقطة الدخول."""
    if "--check" in sys.argv:
        raise SystemExit(_check_environment())

    try:
        settings = get_settings()
    except Exception as exc:  # noqa: BLE001
        print(f"❌ خطأ في الإعدادات:\n{exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    _setup_logging(settings.log_level)

    try:
        asyncio.run(_run(settings))
    except KeyboardInterrupt:
        print("\nتم الإيقاف بواسطة المستخدم.")
    except TelegramUnauthorizedError:
        log.error("توكن البوت غير صالح. تأكد من BOT_TOKEN في ملف .env.")
        raise SystemExit(1) from None
    except Exception:  # noqa: BLE001
        log.exception("توقف البوت بسبب خطأ غير متوقع.")
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
