"""
الذاكرة المؤقتة للبوت.

- PendingStore: يحفظ نتيجة فحص كل رابط لمدة محدودة، ويربطها برمز قصير
  يُستخدم في أزرار Inline (بدل وضع الرابط كاملًا داخل callback_data).
- JobRegistry: يمنع المستخدم من تشغيل أكثر من تحميل في نفس الوقت،
  ويسمح بالعثور على التحميل الجاري لإلغائه.
- janitor: مهمة دورية تحذف الطلبات المنتهية والمجلدات القديمة.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import threading
import time
from dataclasses import dataclass, field

from config import Settings
from downloader import MediaOption, ProbeResult
from utils import cleanup_stale_dirs

log = logging.getLogger(__name__)


@dataclass(slots=True)
class PendingMedia:
    """طلب فحص محفوظ بانتظار اختيار المستخدم."""

    token: str
    user_id: int
    chat_id: int
    result: ProbeResult
    options: dict[str, MediaOption]
    created_at: float


class PendingStore:
    """مخزن مؤقت في الذاكرة (يُفقد عند إعادة تشغيل البوت، وهذا مقبول)."""

    def __init__(self, ttl_seconds: int = 1800, max_items: int = 2000) -> None:
        self._items: dict[str, PendingMedia] = {}
        self.ttl_seconds = ttl_seconds
        self.max_items = max_items

    def create(self, user_id: int, chat_id: int, result: ProbeResult) -> PendingMedia:
        """تسجيل نتيجة فحص جديدة وإرجاعها مع رمزها الفريد."""
        token = self._new_token()
        pending = PendingMedia(
            token=token,
            user_id=user_id,
            chat_id=chat_id,
            result=result,
            options={option.id: option for option in result.options},
            created_at=time.time(),
        )
        self._items[token] = pending
        self._evict_overflow()
        return pending

    def get(self, token: str) -> PendingMedia | None:
        """جلب طلب ما زال صالحًا، أو None إذا انتهت صلاحيته."""
        item = self._items.get(token)
        if item is None:
            return None
        if time.time() - item.created_at > self.ttl_seconds:
            self._items.pop(token, None)
            return None
        return item

    def drop(self, token: str) -> None:
        """حذف طلب (بعد الإغلاق أو انتهاء الاستخدام)."""
        self._items.pop(token, None)

    def cleanup(self) -> int:
        """حذف كل الطلبات المنتهية، وإرجاع عددها."""
        now = time.time()
        expired = [token for token, item in self._items.items() if now - item.created_at > self.ttl_seconds]
        for token in expired:
            self._items.pop(token, None)
        return len(expired)

    def _evict_overflow(self) -> None:
        """إذا تجاوز المخزن حده، نحذف الأقدم."""
        while len(self._items) > self.max_items:
            oldest = min(self._items.values(), key=lambda item: item.created_at)
            self._items.pop(oldest.token, None)

    def _new_token(self) -> str:
        while True:
            token = secrets.token_urlsafe(9)
            if token not in self._items:
                return token


@dataclass(slots=True)
class ActiveJob:
    """تحميل جارٍ الآن."""

    token: str
    user_id: int
    chat_id: int
    cancel_event: threading.Event = field(default_factory=threading.Event)
    status_message_id: int | None = None
    started_at: float = field(default_factory=time.time)


class JobRegistry:
    """سجل التحميلات النشطة (تحميل واحد لكل مستخدم)."""

    def __init__(self) -> None:
        self._by_token: dict[str, ActiveJob] = {}
        self._by_user: dict[int, str] = {}
        self._lock = threading.Lock()

    def start(self, job: ActiveJob) -> bool:
        """تسجيل بدء تحميل، وإرجاع False إذا كان المستخدم مشغولًا."""
        with self._lock:
            if job.user_id in self._by_user:
                return False
            self._by_token[job.token] = job
            self._by_user[job.user_id] = job.token
            return True

    def finish(self, job: ActiveJob) -> None:
        """إزالة التحميل من السجل عند انتهائه (نجاحًا أو فشلًا)."""
        with self._lock:
            self._by_token.pop(job.token, None)
            if self._by_user.get(job.user_id) == job.token:
                self._by_user.pop(job.user_id, None)

    def get(self, token: str) -> ActiveJob | None:
        return self._by_token.get(token)

    def is_busy(self, user_id: int) -> bool:
        return user_id in self._by_user


# نسخ عالمية يستخدمها البوت بالكامل.
pending_store = PendingStore()
job_registry = JobRegistry()


async def janitor(settings: Settings, interval: int = 300) -> None:
    """
    مهمة خلفية دورية:
    - تُبطل الطلبات القديمة.
    - تحذف أي مجلدات تحميل بقيت بسبب توقف غير متوقع.
    """
    pending_store.ttl_seconds = settings.temp_ttl_minutes * 60

    while True:
        try:
            await asyncio.sleep(interval)
            expired = pending_store.cleanup()
            removed = cleanup_stale_dirs(settings.download_dir, settings.temp_ttl_minutes)
            if expired or removed:
                log.info(
                    "تنظيف دوري: حُذف %s طلبًا منتهيًا و%s مجلدًا قديمًا.",
                    expired,
                    removed,
                )
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - المهمة يجب ألا تتوقف
            log.exception("فشل التنظيف الدوري")
