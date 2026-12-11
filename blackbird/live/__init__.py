"""زیرساخت ورود واقعی به بازار (Live Infrastructure).

سه هستهٔ مستقل:
  cores.core_alpha  — بدن: فید، قاعده، اجرا، ثبت سفارش
  cores.core_beta   — ذهن: شورا، JEV، فرمانده، یادگیرنده
  cores.core_gamma  — ایمنی: Dolphin (مجزا)، Witness، ممیزها، KillSwitch

پیش‌فرض پروژه «کاغذی» (paper) و پیرو قوانین است: بدون کلید API،
بدون ریسک واقعی، اما با حیات کامل چرخه و سودآوری حداقلی.
"""

from .config import LiveConfig

__all__ = ["LiveConfig"]