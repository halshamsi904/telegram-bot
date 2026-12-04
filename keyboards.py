"""
أزرار البوت التفاعلية (Inline Keyboard).
"""

from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from storage import PendingMedia


def options_keyboard(pending: PendingMedia) -> InlineKeyboardMarkup:
    """
    أزرار الجودات/الصيغ المتاحة.

    كل زر يحمل: نوع العملية + رمز الطلب + معرّف الخيار.
    مثال: ``dl:AbC123:v720``
    """
    rows: list[list[InlineKeyboardButton]] = []

    for option in pending.result.options:
        rows.append(
            [
                InlineKeyboardButton(
                    text=option.label,
                    callback_data=f"dl:{pending.token}:{option.id}",
                )
            ]
        )

    rows.append(
        [
            InlineKeyboardButton(
                text="✖️ إغلاق",
                callback_data=f"close:{pending.token}",
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def cancel_keyboard(token: str) -> InlineKeyboardMarkup:
    """زر إلغاء التحميل الجاري."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="⏹ إلغاء التحميل",
                    callback_data=f"stop:{token}",
                )
            ]
        ]
    )
