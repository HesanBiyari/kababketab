from django import forms
from django.contrib.auth import get_user_model

from .destinations import canonical_name, cities_by_province
from .models import DeliveryAddress, Order, ReturnRequest, Review, SupportTicket, ShippingRate
from .sms import iranian_mobile
from .shipping import DESCRIPTIONS, METHODS, is_tehran_city, shipping_available, shipping_cost

EDITABLE_ORDER_STATUSES = {code for code, _ in Order.STATUS_CHOICES} - {"delivered"}

class ReviewForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["rating"].choices = [("", "امتیاز را انتخاب کنید"), *Review._meta.get_field("rating").choices]

    class Meta:
        model = Review
        fields = ("rating", "body")
        labels = {"rating": "امتیاز شما", "body": "دیدگاه"}
        widgets = {"body": forms.Textarea(attrs={"rows": 4})}

class DestinationForm(forms.ModelForm):
    province = forms.ChoiceField(label="استان", error_messages={"invalid_choice": "استان معتبر را انتخاب کنید."})
    city = forms.ChoiceField(label="شهر", error_messages={"invalid_choice": "شهر باید متعلق به استان انتخاب‌شده باشد."})

    def __init__(self, *args, legacy_delivery=None, **kwargs):
        super().__init__(*args, **kwargs)
        if not {"province", "city", "address"} <= self.fields.keys():
            return
        destinations = cities_by_province()
        self.destination_choices = {
            province: [(city, city) for city in cities]
            for province, cities in destinations.items()
        }
        provinces = [(name, name) for name in destinations]
        self.legacy_pair = None
        self.legacy_delivery = legacy_delivery

        province = canonical_name(self.initial.get("province") or "", destinations, "استان ")
        city = canonical_name(self.initial.get("city") or "", destinations.get(province, ()), "شهر ")
        if province and city and city not in destinations.get(province, ()) and legacy_delivery:
            self.legacy_pair = province, city
            if province not in self.destination_choices:
                provinces.append((province, f"{province} (نشانی قبلی)"))
                self.destination_choices[province] = []
            self.destination_choices[province].append((city, f"{city} (نشانی قبلی)"))
        self.initial.update(province=province, city=city)
        chosen = self.data.get(self.add_prefix("province")) if self.is_bound else province
        self.fields["province"].choices = [("", "استان را انتخاب کنید"), *provinces]
        self.fields["city"].choices = [
            ("", "شهر را انتخاب کنید" if chosen else "ابتدا استان را انتخاب کنید"),
            *self.destination_choices.get(chosen, ()),
        ]
        self.fields["address"].help_text = "برای روستا، شهرِ مسیر پستی را انتخاب و نام روستا را در نشانی وارد کنید."

    def clean(self):
        data = super().clean()
        pair = data.get("province"), data.get("city")
        # A nonstandard legacy destination can only reuse the original delivery details.
        if pair == getattr(self, "legacy_pair", None) and (
            data.get("address") != self.legacy_delivery.address.strip()
            or data.get("postal_code") != self.legacy_delivery.postal_code.strip()
        ):
            self.add_error("city", "برای تغییر نشانی قبلی، یک استان و شهر از فهرست انتخاب کنید.")
        return data


class DeliveryAddressForm(DestinationForm):
    class Meta:
        model = DeliveryAddress
        fields = ("province", "city", "address", "postal_code")
        widgets = {"address": forms.Textarea(attrs={"rows": 3})}

class AdminOrderForm(DestinationForm):
    shipping_cost = forms.IntegerField(label="هزینهٔ ارسال (تومان)", min_value=0, max_value=2_147_483_647)

    def __init__(self, *args, **kwargs):
        order = kwargs.get("instance")
        super().__init__(*args, legacy_delivery=order, **kwargs)
        if "shipping_cost" in self.fields:
            name = self.add_prefix("shipping_cost")
            if self.is_bound and name not in self.data:
                self.data = self.data.copy()
                self.data[name] = self.instance.shipping_cost
        if "address" in self.fields:
            self.fields["address"].help_text = ""
        if "province" in self.fields and "city" in self.fields:
            self.fields["province"].required = self.fields["city"].required = False
        current = Order.LEGACY_STATUS.get(order.status) if order else None
        if "status" in self.fields:
            self.fields["status"].choices = [
                (order.status if code == current else code, label) for code, label in Order.STATUS
            ]

    def clean(self):
        data = super().clean()
        if data.get("status") == "delivered":
            for field in ("shipping_method", "shipping_cost"):
                if field in self.changed_data:
                    self.add_error(field, "تغییرات ارسال را پیش از تکمیل سفارش ذخیره کنید.")
        if data.get("province") and not data.get("city") and "city" not in self.errors and (
            not self.instance.pk or self.instance.city or data["province"] != self.instance.province
        ):
            self.add_error("city", "شهر را انتخاب کنید.")
        return data

    class Meta:
        model = Order
        fields = ("user", "status", "customer_name", "phone", "email", "shipping_method",
                  "province", "city", "address", "postal_code", "postal_tracking_code", "shipping_cost", "customer_note")


class AccountProfileForm(forms.ModelForm):
    class Meta:
        model = get_user_model()
        fields = ("first_name", "last_name", "email")


class CheckoutForm(DestinationForm):
    def __init__(self, *args, subtotal, book_count, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["address"].help_text = ""
        rates = {rate.code: rate for rate in ShippingRate.objects.filter(active=True)}
        labels = dict(Order.SHIPPING)
        self.shipping_options = [
            {
                "code": code,
                "description": DESCRIPTIONS[code],
                "tehran": shipping_available(code, True),
                "other": shipping_available(code, False),
                "cost": shipping_cost(rates[code], subtotal, book_count),
            }
            for code in METHODS if code in rates
        ]
        self.fields["shipping_method"].choices = [
            (option["code"], f'{labels[option["code"]]} — {option["cost"]:,} تومان')
            for option in self.shipping_options
        ]

    def clean_phone(self):
        phone = iranian_mobile(self.cleaned_data["phone"])
        if not phone:
            raise forms.ValidationError("شماره موبایل ایران را وارد کنید.")
        return "0" + phone[-10:]

    def clean(self):
        cleaned = super().clean()
        method = cleaned.get("shipping_method")
        province, city = cleaned.get("province"), cleaned.get("city")
        if method and province and city and not shipping_available(method, is_tehran_city(province, city)):
            self.add_error("shipping_method", "این روش ارسال برای شهر مقصد در دسترس نیست.")
        if method and method != "pickup" and not cleaned.get("address"):
            self.add_error("address", "برای ارسال، نشانی کامل لازم است.")
        if method in ("post_insured", "post_standard") and not cleaned.get("postal_code"):
            self.add_error("postal_code", "برای ارسال پستی کد پستی لازم است.")
        return cleaned
    class Meta:
        model = Order
        fields = ("customer_name", "phone", "province", "city", "address", "postal_code", "customer_note", "shipping_method")
        widgets = {
            "address": forms.Textarea(attrs={"rows": 3}),
            "customer_note": forms.Textarea(attrs={"rows": 2}),
            "shipping_method": forms.RadioSelect,
        }
        labels = {"customer_name":"نام و نام خانوادگی", "phone":"شماره موبایل", "address":"نشانی کامل", "postal_code":"کد پستی", "customer_note":"یادداشت مشتری (اختیاری)", "shipping_method":"روش دریافت"}

class CheckoutExtrasForm(forms.Form):
    payment_method = forms.ChoiceField(widget=forms.RadioSelect, required=False)
    use_wallet = forms.BooleanField(required=False)

    def __init__(self, *args, gateways, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["payment_method"].choices = gateways
        if gateways:
            self.initial.setdefault("payment_method", gateways[0][0])


    def clean_use_wallet(self):
        method = self.cleaned_data.get("payment_method")
        return method == "wallet" if method else self.cleaned_data["use_wallet"]

class WalletTopUpForm(forms.Form):
    amount = forms.IntegerField(label="مبلغ شارژ (تومان)", min_value=10000, max_value=50000000, widget=forms.NumberInput(attrs={"step": "1", "placeholder": "مثلاً ۳۰۰۰۰۰"}))

class TicketForm(forms.ModelForm):
    message = forms.CharField(label="متن پیام", max_length=4000, widget=forms.Textarea(attrs={"rows": 3}))

    class Meta:
        model = SupportTicket
        fields = ("subject", "message")
        labels = {"subject":"موضوع", "message":"متن پیام"}

class ReturnRequestForm(forms.ModelForm):
    tracking_code = forms.CharField(
        label="کد سفارش", max_length=24,
        error_messages={"required": "کد سفارش را وارد کنید."},
        widget=forms.TextInput(attrs={"dir": "ltr", "autocapitalize": "characters", "spellcheck": "false"}),
    )
    phone = forms.CharField(
        label="شماره موبایل سفارش", max_length=40,
        error_messages={"required": "شماره موبایل سفارش را وارد کنید."},
        widget=forms.TextInput(attrs={"type": "tel", "inputmode": "numeric", "autocomplete": "tel", "dir": "ltr"}),
    )
    class Meta:
        model = ReturnRequest
        fields = ("reason",)
        labels = {"reason":"شرح مغایرت یا ایراد"}
        widgets = {"reason": forms.Textarea(attrs={"rows": 4})}
