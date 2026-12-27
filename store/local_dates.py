import re
from datetime import date, datetime

import jdatetime
from django import forms
from django.core.exceptions import ValidationError
from django.utils import timezone
from django.utils.dateparse import parse_date

from .utils import _PERSIAN_DIGITS


FA_DIGITS = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")
JALALI_MONTHS = (
    "فروردین", "اردیبهشت", "خرداد", "تیر", "مرداد", "شهریور",
    "مهر", "آبان", "آذر", "دی", "بهمن", "اسفند",
)


def jalali_month_start(value):
    month = jdatetime.date.fromgregorian(date=value)
    return month.replace(day=1).togregorian()


def next_jalali_month(value):
    month = jdatetime.date.fromgregorian(date=value)
    year = month.year + (month.month == 12)
    return jdatetime.date(year, month.month % 12 + 1, 1).togregorian()


def display_jalali_month(value):
    month = jdatetime.date.fromgregorian(date=value)
    return f"{JALALI_MONTHS[month.month - 1]} {str(month.year).translate(FA_DIGITS)}"


def display_jalali(value, style=None, *, persian_digits=True):
    if not isinstance(value, date):
        return "—"
    if isinstance(value, datetime) and timezone.is_aware(value):
        value = timezone.localtime(value, timezone.get_default_timezone())
    calendar = jdatetime.date.fromgregorian(date=value)
    text = f"{calendar.year:04d}/{calendar.month:02d}/{calendar.day:02d}"
    if isinstance(value, datetime) and style != "date":
        text += f" · {value:%H:%M}"
    return text.translate(FA_DIGITS) if persian_digits else text


def parse_jalali_day(value):
    text = value.strip().translate(_PERSIAN_DIGITS)
    # Older links and integrations used an explicit ISO Gregorian date.
    if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", text):
        return parse_date(text)
    if not re.fullmatch(r"[0-9]{4}/[0-9]{1,2}/[0-9]{1,2}", text):
        return None
    return jdatetime.date(*map(int, text.split("/"))).togregorian()


def jalali_calendar_data(today):
    current = display_jalali(today, persian_digits=False)
    current_year = int(current[:4])
    # Use the same calendar conversion as the form's server-side validation.
    years = {}
    for year in range(current_year - 100, current_year + 21):
        start = parse_jalali_day(f"{year}/1/1")
        following = parse_jalali_day(f"{year + 1}/1/1")
        years[year] = [(start.weekday() + 2) % 7, (following - start).days - (6 * 31 + 5 * 30)]
    return {"today": current, "years": years}


class JalaliDateInput(forms.DateInput):
    def __init__(self, attrs=None):
        super().__init__({"placeholder": "۱۴۰۵/۰۱/۱۵", "dir": "ltr", "size": 12, **(attrs or {})})

    def format_value(self, value):
        if isinstance(value, date):
            return display_jalali(value, "date")
        return value


class JalaliDateField(forms.DateField):
    widget = JalaliDateInput

    def to_python(self, value):
        if isinstance(value, date) or value in self.empty_values:
            return super().to_python(value)
        try:
            result = parse_jalali_day(value)
        except (ValueError, OverflowError):
            result = None
        if result is None:
            raise ValidationError("تاریخ شمسی معتبر را با قالب سال/ماه/روز وارد کنید.", code="invalid")
        return result


class JalaliSplitWidget(forms.SplitDateTimeWidget):
    template_name = "admin/widgets/split_datetime.html"

    def __init__(self, attrs=None):
        super().__init__(date_attrs={"placeholder": "۱۴۰۵/۰۱/۱۵", "dir": "ltr"}, time_format="%H:%M:%S")
        self.widgets[0] = JalaliDateInput()
        self.attrs.update(attrs or {})

    def get_context(self, name, value, attrs):
        context = super().get_context(name, value, attrs)
        return {**context, "date_label": "تاریخ شمسی", "time_label": "ساعت"}


class JalaliSplitField(forms.SplitDateTimeField):
    widget = JalaliSplitWidget

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.fields = (JalaliDateField(), self.fields[1])
