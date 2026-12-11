"""alias: گزارش‌های ساعتی BlackBird."""
from .reporting import *  # noqa: F401,F403
from . import reporting as _reporting

# نام‌های جایگزین برای سازگاری با تست‌های احتمالی
reporting = _reporting
reports = _reporting
