"""
مُبلِّغ التقدم: يحدّث رسالة "جاري التحميل" أثناء تنزيل الملف.

تحديثات yt-dlp تصل من Thread منفصل، لذلك نستخدم
``loop.call_soon_threadsafe`` ثم نحدّث الرسالة من حلقة الأحداث فقط.
كما نحدّث بمعدل مرة كل ثانيتين لتجنّب حدود تيليجرام على تعديل الرسائل.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from aiogram.exceptions import TelegramAPIError
from aiogram.types import Message

import keyboards
import texts

log = logging.getLogger(__name__)


class ProgressReporter:
    """كائن واحد لكل عملية تحميل."""

    def __init__(self, message: Message, token: str, min_interval: float = 2.0) -> None:
        self._message = message
        self._token = token
        self._min_interval = min_interval
        self._loop = asyncio.get_running_loop()
        self._task: asyncio.Task[None] | None = None
        self._latest: dict[str, Any] | None = None
        self._last_text = ""
        self._stopped = False

    # ------------------------------------------------------------------
    # واجهة الخيط
    # ------------------------------------------------------------------
    def on_progress(self, data: dict[str, Any]) -> None:
        """تُستدعى من Thread التحميل (آمنة للاستخدام من أي خيط)."""
        if self._stopped:
            return
        try:
            self._loop.call_soon_threadsafe(self._push, data)
        except RuntimeError:
            # الحلقة أُغلقت (إيقاف البوت) — لا شيء لنفعله.
            pass

    # ------------------------------------------------------------------
    # حلقة الأحداث
    # ------------------------------------------------------------------
    def _push(self, data: dict[str, Any]) -> None:
        if self._stopped:
            return
        self._latest = data
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run())

    async def _run(self) -> None:
        while not self._stopped:
            data, self._latest = self._latest, None
            if data is None:
                return

            text = texts.render_progress(data)
            if text and text != self._last_text:
                self._last_text = text
                try:
                    await self._message.edit_text(
                        text,
                        reply_markup=keyboards.cancel_keyboard(self._token),
                    )
                except TelegramAPIError:
                    # "message is not modified" أو انتهاء صلاحية الرسالة… نتجاهل.
                    pass

            await asyncio.sleep(self._min_interval)

    def stop(self) -> None:
        """إيقاف التحديثات (تُستدعى قبل إرسال الملف وبعد انتهاء التحميل)."""
        self._stopped = True
        if self._task is not None and not self._task.done():
            self._task.cancel()
