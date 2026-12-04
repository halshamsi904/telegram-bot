"""
جميع نصوص البوت بالعربية في مكان واحد.

فصل النصوص عن المنطق يسهّل تعديل الرسائل أو تعريبها أو ترجمتها لاحقًا
دون لمس كود التحميل والمعالجات.
"""

from __future__ import annotations

import html
from typing import TYPE_CHECKING, Any

from utils import human_duration, human_size, human_speed, shorten

if TYPE_CHECKING:  # pragma: no cover - للتوثيق فقط
    from downloader import MediaOption, ProbeResult


# ---------------------------------------------------------------------------
# رسائل عامة
# ---------------------------------------------------------------------------

NOT_ALLOWED = (
    "⛔️ <b>عذرًا، هذا البوت خاص.</b>\n"
    "أنت غير مسموح لك باستخدامه حاليًا."
)

NO_URL = (
    "🔗 <b>لم أجد رابطًا في رسالتك.</b>\n\n"
    "أرسل رابطًا يبدأ بـ <code>http://</code> أو <code>https://</code> "
    "وسأعرض لك الجودات المتاحة."
)

INVALID_URL = (
    "⚠️ <b>الرابط غير صالح.</b>\n\n"
    "تأكد أن الرابط مكتوب بالكامل ويبدأ بـ <code>http://</code> أو <code>https://</code>."
)

MULTIPLE_URLS = "ℹ️ وجدت أكثر من رابط، وسأعمل على الرابط الأول فقط."

NOT_TEXT = (
    "📎 <b>أرسل الرابط كنص.</b>\n\n"
    "انسخ رابط الفيديو أو الصورة أو الملف والصقه في المحادثة."
)

PROBING = "🔎 <b>جاري فحص الرابط واستخراج الجودات المتاحة…</b>"

UNSUPPORTED = (
    "😕 <b>الرابط غير مدعوم أو حدث خطأ أثناء التحميل.</b>\n\n"
    "<b>الأسباب المحتملة:</b>\n"
    "• الرابط تالف أو المحتوى محذوف.\n"
    "• الموقع يتطلب تسجيل دخول (يمكن ضبط ملف الكوكيز في إعدادات البوت).\n"
    "• الموقع محجوب عن السيرفر أو بطيء جدًا.\n"
    "• الموقع لا يوفّر ملفات قابلة للتحميل.\n\n"
    "جرّب رابطًا آخر أو أعد المحاولة بعد قليل."
)

DOWNLOAD_FAILED = (
    "❌ <b>تعذّر إكمال التحميل أو إرسال الملف.</b>\n\n"
    "قد يكون الرابط تالفًا، أو الموقع محجوبًا، أو انتهت مهلة التحميل.\n"
    "جرّب رابطًا آخر أو جودة أقل.\n\n"
    "ℹ️ إذا تكرر الخطأ مع تحويل الصوت أو دمج الفيديو، تأكد من تثبيت <b>FFmpeg</b>."
)

CANCELLED = "🚫 <b>تم إلغاء التحميل.</b>\nلم يتم إرسال أي ملف."

SENDING = "📤 <b>جاري إرسال الملف إلى تيليجرام…</b>"

# رسائل الأزرار السريعة (Toast)
EXPIRED = "⌛️ انتهت صلاحية هذه الأزرار. أرسل الرابط من جديد."
NOT_YOUR_BUTTON = "🔒 هذه الأزرار ليست لك. أرسل الرابط بنفسك لتحصل على أزرارك."
BUSY = "⏳ لديك تحميل جارٍ بالفعل. انتظر انتهاءه أو ألغِه أولًا."
NOTHING_TO_CANCEL = "لا يوجد تحميل جارٍ لإلغائه."
CANCEL_REQUESTED = "⏹ جاري إلغاء التحميل…"


def start_text(max_upload_mb: int) -> str:
    """رسالة الترحيب."""
    return (
        "👋 <b>مرحبًا بك في بوت تحميل الوسائط!</b>\n\n"
        "أرسل لي أي رابط (فيديو، صورة، صوت، أو محتوى من أي موقع) "
        "وسأفحصه وأعرض لك الجودات والملفات المتاحة كأزرار لتختار منها.\n\n"
        "🔗 <b>أمثلة:</b>\n"
        "• فيديو من يوتيوب أو تيك توك أو إنستغرام أو تويتر …\n"
        "• صورة عالية الدقة من أي موقع.\n"
        "• ملف صوتي أو مقطع من منصة بث.\n\n"
        "⚙️ الحد الأقصى لحجم الملف المُرسل: <b>{max_mb} م.ب</b>\n"
        "🧹 تُحذف الملفات من السيرفر فور إرسالها.\n\n"
        "أرسل الرابط الآن 👇"
    ).format(max_mb=max_upload_mb)


def help_text(max_upload_mb: int) -> str:
    """رسالة المساعدة (/help)."""
    return (
        "📖 <b>طريقة الاستخدام</b>\n\n"
        "1️⃣ أرسل رابطًا يبدأ بـ http:// أو https://\n"
        "2️⃣ انتظر حتى يفحص البوت الرابط ويعرض الأزرار.\n"
        "3️⃣ اضغط على الجودة أو الصيغة التي تريدها.\n"
        "4️⃣ سيُنزَّل الملف مؤقتًا ثم يُرسل إليك ويُحذف من السيرفر فورًا.\n\n"
        "<b>ملاحظات:</b>\n"
        f"• أقصى حجم ملف يمكن لتيليجرام استقباله من البوت: <b>{max_upload_mb} م.ب</b>.\n"
        "• بعض المواقع تتطلب ملف كوكيز (COOKIES_FILE) للوصول إلى محتواها.\n"
        "• يمكنك إلغاء أي تحميل من زر الإلغاء أسفل رسالة التقدم.\n\n"
        "⚖️ استخدم البوت لتحميل المحتوى الذي تملك حق الوصول إليه فقط."
    )


# ---------------------------------------------------------------------------
# بطاقة الخيارات
# ---------------------------------------------------------------------------

def media_card(result: "ProbeResult") -> str:
    """نص البطاقة التي تُعرض بعد فحص الرابط بنجاح."""
    lines: list[str] = [f"🎬 <b>{html.escape(shorten(result.title, 120))}</b>"]

    if result.uploader:
        lines.append(f"👤 {html.escape(shorten(result.uploader, 60))}")

    if result.duration:
        lines.append(f"⏱ المدة: {human_duration(result.duration)}")

    if result.playlist_count and result.playlist_count > 1:
        lines.append(
            f"📃 هذا الرابط قائمة تشغيل فيها <b>{result.playlist_count}</b> عنصرًا، "
            "وسيتم التعامل مع العنصر الأول فقط."
        )

    lines.append("")
    lines.append("👇 <b>اختر ما تريد تحميله:</b>")
    return "\n".join(lines)


def download_started(option: "MediaOption") -> str:
    """رسالة تُرسل لحظة بدء التحميل."""
    return (
        "⬇️ <b>بدأ التحميل…</b>\n"
        f"الصيغة المختارة: {html.escape(option.label)}\n\n"
        "يمكنك إلغاء التحميل من الزر أسفل هذه الرسالة."
    )


def media_caption(result: "ProbeResult", option: "MediaOption") -> str:
    """التعليق المرفق بالملف المُرسل (بحد أقصى 1024 حرفًا في تيليجرام)."""
    title = html.escape(shorten(result.title, 150))
    parts = [f"<b>{title}</b>"]

    details: list[str] = []
    if option.height and option.kind == "video":
        details.append(f"{option.height}p")
    if option.ext:
        details.append(option.ext.upper())
    if details:
        parts.append("🎚 " + " · ".join(details))

    if result.duration:
        parts.append(f"⏱ {human_duration(result.duration)}")

    caption = "\n".join(parts)
    return caption[:1000]


# ---------------------------------------------------------------------------
# التقدم والأخطاء المرتبطة بالحجم
# ---------------------------------------------------------------------------

def _progress_bar(percent: float, width: int = 10) -> str:
    """شريط تقدم نصي بسيط."""
    filled = max(0, min(width, int(percent / 100 * width)))
    return "▰" * filled + "▱" * (width - filled)


def render_progress(data: dict[str, Any]) -> str:
    """
    بناء نص رسالة التقدم من بيانات yt-dlp.

    ``data`` يُبنى في downloader.py ويحتوي: stage / percent / downloaded /
    total / speed / eta.
    """
    stage = data.get("stage")
    if stage in {"processing", "postprocessing"}:
        return (
            "⚙️ <b>جاري معالجة الوسائط (دمج/تحويل)…</b>\n"
            "قد يستغرق هذا بعض الوقت للجودات العالية."
        )

    downloaded = int(data.get("downloaded") or 0)
    total = int(data.get("total") or 0)
    percent = data.get("percent")

    if percent is None and total:
        percent = downloaded / total * 100

    if isinstance(percent, (int, float)):
        percent = max(0.0, min(100.0, float(percent)))
        lines = [
            f"⬇️ <b>جاري التحميل… {percent:.0f}%</b>",
            _progress_bar(percent),
        ]
    else:
        lines = ["⬇️ <b>جاري التحميل…</b>"]

    if total:
        lines.append(f"📦 {human_size(downloaded)} من {human_size(total)}")
    elif downloaded:
        lines.append(f"📦 تم تنزيل {human_size(downloaded)}")

    speed = human_speed(data.get("speed"))
    eta = human_duration(data.get("eta")) if data.get("eta") else None
    footer = " · ".join(part for part in (f"⚡ {speed}" if speed else None, f"⏳ {eta}" if eta else None) if part)
    if footer:
        lines.append(footer)

    return "\n".join(lines)


def size_exceeded(size: float, max_upload_mb: int) -> str:
    """رسالة كاملة عند تجاوز حجم الملف للحد المسموح."""
    return (
        "⚠️ <b>حجم الملف أكبر من الحد المسموح.</b>\n\n"
        f"حجم الملف: <b>{human_size(size)}</b>\n"
        f"الحد الأقصى: <b>{max_upload_mb} م.ب</b>\n\n"
        "اختر جودة أقل، أو ارفع الحد من إعدادات البوت إذا كنت تستخدم "
        "سيرفر Bot API محليًا."
    )


def size_exceeded_alert(size: float, max_upload_mb: int) -> str:
    """نسخة قصيرة تُعرض كتنبيه منبثق على الزر."""
    return (
        f"الملف {human_size(size)} أكبر من الحد ({max_upload_mb} م.ب). اختر جودة أقل."
    )


def cooldown(seconds: int) -> str:
    """رسالة الانتظار بين الطلبات."""
    return f"⏳ انتظر <b>{seconds}</b> ثانية قبل إرسال رابط جديد."


def timeout_text(minutes: int) -> str:
    """رسالة انتهاء مهلة التحميل."""
    return (
        "⌛️ <b>انتهت مهلة التحميل.</b>\n\n"
        f"توقف التحميل بعد أكثر من {minutes} دقيقة. "
        "قد يكون الموقع بطيئًا أو الرابط كبيرًا جدًا.\n"
        "جرّب جودة أقل أو رابطًا آخر."
    )


def download_accepted(option: "MediaOption") -> str:
    """تنبيه قصير يظهر عند الضغط على زر التحميل."""
    return f"⏳ بدأ تحميل: {shorten(option.label, 60)}"
