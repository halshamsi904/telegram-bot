"""
معالجات تيليجرام (Handlers).

سير العمل:
1. يستقبل البوت نصًا → يستخرج الرابط.
2. يفحص الرابط بـ yt-dlp، وإذا فشل يجرّب التحميل المباشر عبر HTTP.
3. يعرض الأزرار، ثم عند اختيار المستخدم ينزّل الملف ويرسله ويحذفه فورًا.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import shutil
import time

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError, TelegramEntityTooLarge
from aiogram.filters import Command, CommandStart
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

import direct
import downloader
import keyboards
import sender
import texts
from config import get_settings
from downloader import (
    DownloadCancelled,
    DownloadFailed,
    DownloadTimeout,
    FileTooLarge,
    MediaOption,
)
from progress import ProgressReporter
from storage import ActiveJob, PendingMedia, job_registry, pending_store
from utils import extract_urls, is_valid_url

log = logging.getLogger(__name__)
router = Router(name="media")

# نحتفظ بمرجع للمهام الخلفية حتى لا يجمعها جامع القمامة قبل انتهائها.
_background_tasks: set[asyncio.Task] = set()

# آخر وقت أرسل فيه كل مستخدم رابطًا (لتطبيق فترة انتظار بسيطة).
_last_request_at: dict[int, float] = {}

# حد أقصى للتحميلات المتزامنة على مستوى البوت كله.
_download_semaphore: asyncio.Semaphore | None = None


def _get_semaphore() -> asyncio.Semaphore:
    global _download_semaphore
    if _download_semaphore is None:
        _download_semaphore = asyncio.Semaphore(get_settings().max_concurrent_downloads)
    return _download_semaphore


# ---------------------------------------------------------------------------
# الأوامر
# ---------------------------------------------------------------------------

@router.message(CommandStart())
async def cmd_start(message: Message) -> None:
    """رسالة الترحيب."""
    settings = get_settings()
    await message.answer(texts.start_text(settings.max_upload_mb))


@router.message(Command("help"))
async def cmd_help(message: Message) -> None:
    """رسالة المساعدة."""
    settings = get_settings()
    await message.answer(texts.help_text(settings.max_upload_mb))


# ---------------------------------------------------------------------------
# استقبال الروابط
# ---------------------------------------------------------------------------

@router.message(F.text)
async def on_text(message: Message) -> None:
    """أي رسالة نصية: نحاول استخراج رابط منها."""
    await _handle_link(message)


@router.message()
async def on_unsupported_message(message: Message) -> None:
    """أي محتوى غير نصي (صورة/ملف/ملصق…): نطلب رابطًا نصيًا."""
    await message.reply(texts.NOT_TEXT)


async def _handle_link(message: Message) -> None:
    """تنفيذ سير العمل الكامل لفحص رابط وعرض أزراره."""
    settings = get_settings()
    user = message.from_user
    if user is None:
        return

    if settings.has_whitelist and user.id not in settings.allowed_users:
        await message.reply(texts.NOT_ALLOWED)
        return

    urls = extract_urls(message.text or "", message.entities)
    if not urls:
        await message.reply(texts.NO_URL)
        return

    if not is_valid_url(urls[0]):
        await message.reply(texts.INVALID_URL)
        return

    if len(urls) > 1:
        await message.reply(texts.MULTIPLE_URLS)

    # فترة انتظار بسيطة بين الطلبات لمنع الإغراق.
    now = time.monotonic()
    previous = _last_request_at.get(user.id, 0.0)
    if settings.user_cooldown_seconds and now - previous < settings.user_cooldown_seconds:
        remaining = int(settings.user_cooldown_seconds - (now - previous)) + 1
        await message.reply(texts.cooldown(remaining))
        return
    _last_request_at[user.id] = now

    url = urls[0]
    status = await message.reply(texts.PROBING)

    # 1) المحاولة الأولى: yt-dlp (يدعم آلاف المواقع).
    result = None
    reason = ""
    try:
        result = await downloader.probe(url, settings)
    except downloader.ProbeError as exc:
        reason = str(exc)
        log.info("فشل فحص yt-dlp للرابط %s: %s", url, reason)
    except Exception:  # noqa: BLE001 - لا نريد أن يتوقف البوت أبدًا
        log.exception("خطأ غير متوقع أثناء فحص الرابط %s", url)
        reason = "خطأ غير متوقع"

    # 2) المحاولة الثانية: ملف مباشر (صورة/فيديو/صوت/PDF…).
    if result is None or not result.options:
        try:
            result = await direct.probe(url, settings)
        except Exception:  # noqa: BLE001
            log.debug("فشل الفحص المباشر للرابط %s", url, exc_info=True)
            result = None

    if result is None or not result.options:
        log.info("رابط غير مدعوم: %s (السبب: %s)", url, reason or "غير معروف")
        await _safe_edit(status, texts.UNSUPPORTED)
        return

    pending = pending_store.create(user.id, message.chat.id, result)
    await _safe_edit(status, texts.media_card(result), keyboards.options_keyboard(pending))


# ---------------------------------------------------------------------------
# أزرار الاختيار
# ---------------------------------------------------------------------------

@router.callback_query(F.data.startswith("dl:"))
async def on_download_choice(callback: CallbackQuery, bot: Bot) -> None:
    """المستخدم اختار جودة/صيغة: نبدأ التحميل في مهمة خلفية."""
    raw = callback.data or ""
    _, _, remainder = raw.partition(":")
    token, _, option_id = remainder.partition(":")

    pending = pending_store.get(token)
    if pending is None:
        await callback.answer(texts.EXPIRED, show_alert=True)
        return

    if callback.from_user.id != pending.user_id:
        await callback.answer(texts.NOT_YOUR_BUTTON, show_alert=True)
        return

    option = pending.options.get(option_id)
    if option is None:
        await callback.answer(texts.EXPIRED, show_alert=True)
        return

    settings = get_settings()
    if option.filesize and option.filesize > settings.max_upload_bytes:
        await callback.answer(
            texts.size_exceeded_alert(option.filesize, settings.max_upload_mb),
            show_alert=True,
        )
        return

    job = ActiveJob(token=token, user_id=callback.from_user.id, chat_id=pending.chat_id)
    if not job_registry.start(job):
        await callback.answer(texts.BUSY, show_alert=True)
        return

    await callback.answer(texts.download_accepted(option))

    task = asyncio.create_task(_run_download(bot, pending, option, job))
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)


@router.callback_query(F.data.startswith("stop:"))
async def on_cancel_download(callback: CallbackQuery) -> None:
    """طلب إلغاء التحميل الجاري."""
    token = (callback.data or "")[len("stop:"):]
    job = job_registry.get(token)

    if job is None:
        await callback.answer(texts.NOTHING_TO_CANCEL)
        return
    if job.user_id != callback.from_user.id:
        await callback.answer(texts.NOT_YOUR_BUTTON, show_alert=True)
        return

    job.cancel_event.set()
    await callback.answer(texts.CANCEL_REQUESTED)


@router.callback_query(F.data.startswith("close:"))
async def on_close_card(callback: CallbackQuery) -> None:
    """إغلاق بطاقة الخيارات وحذفها."""
    token = (callback.data or "")[len("close:"):]
    pending = pending_store.get(token)

    if pending is not None and pending.user_id != callback.from_user.id:
        await callback.answer(texts.NOT_YOUR_BUTTON, show_alert=True)
        return

    pending_store.drop(token)
    if isinstance(callback.message, Message):
        with contextlib.suppress(TelegramAPIError):
            await callback.message.delete()
    await callback.answer()


# ---------------------------------------------------------------------------
# تنفيذ التحميل
# ---------------------------------------------------------------------------

async def _run_download(
    bot: Bot,
    pending: PendingMedia,
    option: MediaOption,
    job: ActiveJob,
) -> None:
    """
    المهمة الخلفية الفعلية: تنزيل + إرسال + حذف الملف من السيرفر.

    كل الأخطاء تُلتقط هنا حتى لا تسقط المهمة بصمت.
    """
    settings = get_settings()
    workdir = settings.download_dir / f"job_{job.token}_{option.id}"

    status: Message | None = None
    reporter: ProgressReporter | None = None
    size = 0

    try:
        status = await bot.send_message(
            pending.chat_id,
            texts.download_started(option),
            reply_markup=keyboards.cancel_keyboard(job.token),
        )
        job.status_message_id = status.message_id
        reporter = ProgressReporter(status, job.token)

        async with _get_semaphore():
            await bot.send_chat_action(pending.chat_id, sender.chat_action_for(option.kind))

            if pending.result.source == "direct":
                path = await direct.download(
                    pending.result,
                    option,
                    workdir,
                    settings,
                    reporter.on_progress,
                    job.cancel_event,
                )
            else:
                path = await downloader.download(
                    pending.result,
                    option,
                    workdir,
                    settings,
                    reporter.on_progress,
                    job.cancel_event,
                )

        size = path.stat().st_size
        if size > settings.max_upload_bytes:
            raise FileTooLarge(size)

        # إيقاف تحديثات التقدم قبل بدء الإرسال.
        reporter.stop()
        reporter = None

        await _safe_edit(status, texts.SENDING)
        await bot.send_chat_action(pending.chat_id, sender.chat_action_for(option.kind))
        await sender.send_media(bot, pending.chat_id, path, pending, option, settings)

        # نجاح: نحذف رسالة التقدم ونبقي البطاقة وزر الإغلاق.
        if status is not None:
            with contextlib.suppress(TelegramAPIError):
                await status.delete()
            status = None

    except DownloadCancelled:
        await _safe_edit(status, texts.CANCELLED)

    except DownloadTimeout:
        await _safe_edit(status, texts.timeout_text(max(settings.download_timeout // 60, 1)))

    except FileTooLarge as exc:
        actual = exc.size or size or option.filesize or 0
        await _safe_edit(status, texts.size_exceeded(actual, settings.max_upload_mb))

    except DownloadFailed as exc:
        log.info("فشل تحميل %s: %s", pending.result.url, exc)
        await _safe_edit(status, texts.DOWNLOAD_FAILED)

    except TelegramEntityTooLarge:
        log.warning("حجم %s أكبر من حد تيليجرام.", pending.result.url)
        if size:
            await _safe_edit(status, texts.size_exceeded(size, settings.max_upload_mb))
        else:
            await _safe_edit(status, texts.DOWNLOAD_FAILED)

    except asyncio.CancelledError:
        raise

    except Exception:  # noqa: BLE001
        log.exception("خطأ غير متوقع أثناء تحميل %s", pending.result.url)
        await _safe_edit(status, texts.DOWNLOAD_FAILED)

    finally:
        if reporter is not None:
            reporter.stop()
        job_registry.finish(job)

        # الحذف الفوري للملفات المؤقتة — المتطلب الأساسي لتوفير المساحة.
        shutil.rmtree(workdir, ignore_errors=True)


# ---------------------------------------------------------------------------
# أدوات
# ---------------------------------------------------------------------------

async def _safe_edit(
    target: Message | None,
    text: str,
    markup: InlineKeyboardMarkup | None = None,
) -> None:
    """تعديل رسالة، وإن فشل التعديل نرسل رسالة جديدة (دون إفشال العملية)."""
    if target is None:
        return
    try:
        await target.edit_text(text, reply_markup=markup)
    except TelegramAPIError:
        with contextlib.suppress(TelegramAPIError):
            await target.answer(text, reply_markup=markup)
