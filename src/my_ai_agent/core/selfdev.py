"""Self-development session helpers (framework-free): intent detection and the instructions given to the model."""
from __future__ import annotations

import re

# Requests like "upgrade yourself", "fix the chat page RTL and upgrade" - the app asks before switching mode.
_ACTION = re.compile(r"(ارتقا\s*(?:بده|بدهی|بدی|دهی|ده|کن|کنی)|ارتقای\s*خودت|آ?پ?گرید\s*(?:کن|کنی|بده)|"
                     r"upgrade\s+(?:yourself|this\s+app)|توسعه\s*(?:بده|بدهی|ده)|بروز\s*رسانی\s*کن|به\s*روز\s*رسانی\s*کن|"
                     r"به‌روزرسانی\s*کن|خودت\s*را\s*(?:بهتر|اصلاح|تغییر)|خودت\s*رو\s*(?:بهتر|اصلاح|تغییر))", re.I)
_FIX = re.compile(r"(حل\s*کن|درست\s*کن|اصلاح\s*کن|رفع\s*کن|fix|اضافه\s*کن|تغییر\s*بده|بهتر\s*کن)", re.I)
_SURFACE = re.compile(r"(خودت|yourself|this\s+app|برنامه|ایجنت|agent|صفحه\s*چت|رابط|\bui\b|دکمه|پنل|نوار|تب\s|نسخه\s*[\d۰-۹]+)", re.I)


def looks_like_self_development(text: str) -> bool:
    text = str(text or "").strip()
    if len(text) < 8:
        return False
    if _ACTION.search(text) and (_SURFACE.search(text) or "خودت" in text):
        return True
    return bool(_FIX.search(text) and re.search(r"(خودت|این\s*برنامه|رابط\s*برنامه|صفحه\s*چت)", text))


def build_dev_prompt(request: str, build_id: str) -> str:
    """Instructions appended to the user's message in a self-development session (not stored in history)."""
    return (
        f"{request}\n\n"
        "--- حالت توسعهٔ خود (دستور سیستم برنامه) ---\n"
        "این درخواست دربارهٔ تغییر خود برنامهٔ My AI Agent است (یک برنامهٔ دسکتاپ PySide6/Qt با پایتون؛ "
        "فایل HTML/CSS برای رابط وجود ندارد و استایل‌ها داخل کد پایتون است). "
        f"یک نسخهٔ آزمایشی از کد تو همین الان ساخته شد: build_id = {build_id}\n"
        "کد خودت داخل Workspace نیست؛ فقط با این ابزارها ببین‌اش و روی build_id بالا کار کن:\n"
        f"1) list_app_source / search_app_source / read_app_source با build_id=\"{build_id}\" (برای فایل‌های بزرگ start_line/end_line بده)\n"
        f"2) ویرایش: replace_in_upgrade_file (برای فایل‌های موجود) یا write_upgrade_file (فایل جدید) با build_id=\"{build_id}\"\n"
        "3) برای هر تغییر رفتاری، تست مناسب در tests/ اضافه یا اصلاح کن.\n"
        f"4) در پایان validate_package_upgrade با build_id=\"{build_id}\" و اگر تست شکست خورد، اصلاح و دوباره اعتبارسنجی.\n"
        "قوانین: اولین پاسخ تو باید فراخوانی ابزار باشد، نه توضیح. هرگز ادعا نکن چیزی تغییر کرده مگر نتیجهٔ ابزار آن را تأیید کند. "
        "تایپ‌کردن «تایید» در چت هیچ عملیاتی را تأیید نمی‌کند؛ تأیید فقط با پنجرهٔ تأیید برنامه انجام می‌شود. "
        "نسخهٔ در حال اجرا تغییر نمی‌کند؛ بعد از اتمام، کاربر تغییرات را در برنامه مرور و اعمال می‌کند."
    )


def gate_message(progress: str, build_id: str) -> str | None:
    """What the model must do next, or None when the staged build is complete and validated."""
    if progress == "ready":
        return None
    if progress == "no_changes":
        return (f"هنوز هیچ فایلی از ساخت {build_id} را ویرایش نکرده‌ای، پس کاری انجام نشده است. "
                f"با search_app_source/read_app_source (build_id=\"{build_id}\") کد مربوطه را پیدا کن و با "
                "replace_in_upgrade_file یا write_upgrade_file تغییر بده. الان یک ابزار فراخوانی کن؛ توضیح نده.")
    if progress == "needs_validation":
        return (f"فایل‌ها ویرایش شده‌اند اما ساخت {build_id} هنوز اعتبارسنجی نشده است. "
                f"validate_package_upgrade را با build_id=\"{build_id}\" فراخوانی کن و اگر تست‌ها شکست خوردند آن‌ها را اصلاح کن.")
    return f"ساخت {build_id} هنوز قابل مرور نیست ({progress}). مشکل را برطرف کن و دوباره validate_package_upgrade را اجرا کن."
