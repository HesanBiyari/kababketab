import re
from datetime import datetime, time, timedelta

import jdatetime
from django.contrib import admin
from django.core.exceptions import FieldDoesNotExist
from django.db import models
from django.utils import timezone

from .local_dates import JalaliDateInput, JalaliDateField, JalaliSplitField, JalaliSplitWidget, display_jalali
from .utils import _PERSIAN_DIGITS


class JalaliAdminDates:
    formfield_overrides = {
        models.DateField: {"form_class": JalaliDateField, "widget": JalaliDateInput},
        models.DateTimeField: {"form_class": JalaliSplitField, "widget": JalaliSplitWidget},
    }

    def get_list_display(self, request):
        def display(field_name):
            if not isinstance(field_name, str):
                return field_name
            try:
                field = self.model._meta.get_field(field_name)
            except FieldDoesNotExist:
                return field_name
            if not isinstance(field, models.DateField):
                return field_name

            @admin.display(description=field.verbose_name, ordering=field.name)
            def formatted(obj):
                return display_jalali(getattr(obj, field.name))

            formatted.__name__ = field.name
            return formatted

        return tuple(display(name) for name in super().get_list_display(request))


class JalaliModelAdmin(JalaliAdminDates, admin.ModelAdmin):
    pass


class JalaliDateFilter(admin.SimpleListFilter):
    title = "تاریخ شمسی"
    parameter_name = "jalali_date"
    template = "admin/jalali_date_filter.html"
    date_field = "created_at"
    error = ""

    def lookups(self, request, model_admin):
        return ()

    def has_output(self):
        return True

    def choices(self, changelist):
        hidden = changelist.params.copy()
        hidden.pop(self.parameter_name, None)
        hidden.pop("p", None)
        yield {
            "hidden": hidden.items(),
            "reset": changelist.get_query_string(remove=[self.parameter_name]),
        }

    def queryset(self, request, queryset):
        value = self.value()
        if not value:
            return queryset
        try:
            token = value.strip().translate(_PERSIAN_DIGITS)
            if not re.fullmatch(r"[0-9]{4}(?:/[0-9]{1,2}){0,2}", token):
                raise ValueError
            parts = list(map(int, token.split("/")))
            year, month, day = (parts + [1, 1])[:3]
            start = jdatetime.date(year, month, day).togregorian()
            if len(parts) == 1:
                end = jdatetime.date(year + 1, 1, 1).togregorian()
            elif len(parts) == 2:
                end = jdatetime.date(year + (month == 12), month % 12 + 1, 1).togregorian()
            else:
                end = start + timedelta(days=1)
        except (ValueError, OverflowError):
            self.error = "تاریخ را به شکل سال، سال/ماه یا سال/ماه/روز وارد کنید."
            return queryset.none()
        model_field = queryset.model._meta.get_field(self.date_field)
        if isinstance(model_field, models.DateTimeField):
            tehran = timezone.get_default_timezone()
            start = datetime.combine(start, time.min, tzinfo=tehran)
            end = datetime.combine(end, time.min, tzinfo=tehran)
        return queryset.filter(**{f"{self.date_field}__gte": start, f"{self.date_field}__lt": end})


class DispatchDateFilter(JalaliDateFilter):
    date_field = "dispatch_date"
