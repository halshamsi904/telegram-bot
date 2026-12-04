"""
إرسال الملفات إلى تيليجرام.

نختار الطريقة المناسبة حسب نوع الملف:
- فيديو  -> send_video (مع بيانات وصفية وصورة مصغرة إن أمكن)
- صورة   -> send_photo (وإن كانت أكبر من 10 م.ب نرسلها كملف)
- صوت    -> send_audio
- متحركة -> send_animation
- غير ذلك -> send_document

وإذا رفض تيليجرام صيغة معينة (مثل mkv في send_video) نعيد المحاولة كملف عادي.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from aiogram import Bot
from aiogram.enums import ChatAction
from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter
from aiogram.types import FSInputFile

import ffmpeg_utils
import texts
from config import Settings
from downloader import MediaOption
from storage import PendingMedia
from utils import safe_name

log = logging.getLogger(__name__)

# تيليجرام يعامل الصور المرسلة عبر send_photo بحد أقصى 10 م.ب.
PHOTO_LIMIT_BYTES = 10 * 1024 * 1024


def chat_action_for(kind: str) -> ChatAction:
    """نشاط مناسب لعرضه في المحادثة أثناء التحميل/الإرسال."""
    return {
        "video": ChatAction.UPLOAD_VIDEO,
        "image": ChatAction.UPLOAD_PHOTO,
        "animation": ChatAction.UPLOAD_VIDEO,
        "audio": ChatAction.UPLOAD_DOCUMENT,
        "file": ChatAction.UPLOAD_DOCUMENT,
    }.get(kind, ChatAction.UPLOAD_DOCUMENT)


async def _retry_on_flood(func, **kwargs):
    """إعادة المحاولة مرة واحدة إذا طلب تيليجرام الانتظار (FloodWait)."""
    try:
        return await func(**kwargs)
    except TelegramRetryAfter as exc:
        log.warning("تيليجرام طلب الانتظار %s ثانية قبل الإرسال.", exc.retry_after)
        await asyncio.sleep(exc.retry_after + 1)
        return await func(**kwargs)


def _build_filename(title: str, suffix: str) -> str:
    """اسم ملف نظيف وواضح يظهر للمستخدم عند تنزيله من تيليجرام."""
    name = safe_name(title, limit=90, fallback="media")
    suffix = suffix.lower()
    if suffix and not name.lower().endswith(suffix):
        name += suffix
    return name


async def send_media(
    bot: Bot,
    chat_id: int,
    path: Path,
    pending: PendingMedia,
    option: MediaOption,
    settings: Settings,
) -> None:
    """
    إرسال الملف بالطريقة الأنسب.

    تُرفع الاستثناءات للأعلى إذا فشلت كل المحاولات، ليعرض المعالج رسالة الخطأ.
    """
    caption = texts.media_caption(pending.result, option)
    filename = _build_filename(pending.result.title, path.suffix)
    size = path.stat().st_size
    info = await ffmpeg_utils.probe(path, settings)
    kind = option.kind

    if kind == "video":
        if await _send_video(bot, chat_id, path, filename, caption, info, settings):
            return

    elif kind == "image":
        if size <= PHOTO_LIMIT_BYTES:
            if await _send_photo(bot, chat_id, path, filename, caption):
                return

    elif kind == "animation":
        if await _send_animation(bot, chat_id, path, filename, caption):
            return

    elif kind == "audio":
        if await _send_audio(bot, chat_id, path, filename, caption, pending, info):
            return

    # الخطة الاحتياطية: إرسال الملف كما هو.
    await _retry_on_flood(
        bot.send_document,
        chat_id=chat_id,
        document=FSInputFile(path, filename=filename),
        caption=caption,
    )


# ---------------------------------------------------------------------------
# دوال الإرسال المتخصصة (تعيد False إذا رفض تيليجرام الصيغة)
# ---------------------------------------------------------------------------

async def _send_video(
    bot: Bot,
    chat_id: int,
    path: Path,
    filename: str,
    caption: str,
    info: ffmpeg_utils.MediaInfo | None,
    settings: Settings,
) -> bool:
    kwargs: dict = {
        "chat_id": chat_id,
        "video": FSInputFile(path, filename=filename),
        "caption": caption,
        "supports_streaming": True,
    }

    if info and info.duration:
        kwargs["duration"] = int(info.duration)
    if info and info.width and info.height:
        kwargs["width"] = info.width
        kwargs["height"] = info.height

    if info and info.duration:
        thumbnail = await ffmpeg_utils.make_thumbnail(path, settings, info.duration)
        if thumbnail is not None:
            kwargs["thumbnail"] = FSInputFile(thumbnail)

    try:
        await _retry_on_flood(bot.send_video, **kwargs)
        return True
    except TelegramBadRequest as exc:
        log.info("رفض تيليجرام إرسال الفيديو (%s)؛ سنحاول بدون صورة مصغرة.", exc.message)

        # أحيانًا سبب الرفض هو الصورة المصغرة only؛ نعيد المحاولة بدونها.
        if "thumbnail" in kwargs:
            kwargs.pop("thumbnail", None)
            kwargs["video"] = FSInputFile(path, filename=filename)
            try:
                await _retry_on_flood(bot.send_video, **kwargs)
                return True
            except TelegramBadRequest as retry_exc:
                log.info("فشلت إعادة المحاولة بدون صورة مصغرة: %s", retry_exc.message)

        return False


async def _send_photo(
    bot: Bot,
    chat_id: int,
    path: Path,
    filename: str,
    caption: str,
) -> bool:
    try:
        await _retry_on_flood(
            bot.send_photo,
            chat_id=chat_id,
            photo=FSInputFile(path, filename=filename),
            caption=caption,
        )
        return True
    except TelegramBadRequest as exc:
        log.info("رفض تيليجرام إرسال الصورة (%s)؛ سنرسلها كملف.", exc.message)
        return False


async def _send_animation(
    bot: Bot,
    chat_id: int,
    path: Path,
    filename: str,
    caption: str,
) -> bool:
    try:
        await _retry_on_flood(
            bot.send_animation,
            chat_id=chat_id,
            animation=FSInputFile(path, filename=filename),
            caption=caption,
        )
        return True
    except TelegramBadRequest as exc:
        log.info("رفض تيليجرام إرسال الصورة المتحركة (%s)؛ سنرسلها كملف.", exc.message)
        return False


async def _send_audio(
    bot: Bot,
    chat_id: int,
    path: Path,
    filename: str,
    caption: str,
    pending: PendingMedia,
    info: ffmpeg_utils.MediaInfo | None,
) -> bool:
    kwargs: dict = {
        "chat_id": chat_id,
        "audio": FSInputFile(path, filename=filename),
        "caption": caption,
        "title": safe_name(pending.result.title, limit=60, fallback="audio"),
    }

    if pending.result.uploader:
        kwargs["performer"] = safe_name(pending.result.uploader, limit=60)
    if info and info.duration:
        kwargs["duration"] = int(info.duration)

    try:
        await _retry_on_flood(bot.send_audio, **kwargs)
        return True
    except TelegramBadRequest as exc:
        log.info("رفض تيليجرام إرسال الصوت (%s)؛ سنرسله كملف.", exc.message)
        return False
