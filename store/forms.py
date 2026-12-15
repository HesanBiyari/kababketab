from django import forms
from .models import Order, ReturnRequest, Review, SupportTicket, ShippingRate
from .utils import normalize_phone
from .shipping import DESCRIPTIONS, METHODS, is_tehran_city, shipping_available, shipping_cost

class ReviewForm(forms.ModelForm):
    class Meta:
        model = Review
        fields = ("rating", "body")
        labels = {"rating": "امتیاز شما", "body": "دیدگاه"}
        widgets = {"body": forms.Textarea(attrs={"rows": 4})}

class CheckoutForm(forms.ModelForm):
    def __init__(self, *args, subtotal, book_count, **kwargs):
        super().__init__(*args, **kwargs)
        for field in ("province", "city"):
            self.fields[field].required = True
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
        self.fields["shipping_method"].choices = [("", "روش دریافت را انتخاب کنید")] + [
            (option["code"], f'{labels[option["code"]]} — {option["cost"]:,} تومان')
            for option in self.shipping_options
        ]

    def clean_phone(self):
        return normalize_phone(self.cleaned_data["phone"])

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
        fields = ("customer_name", "phone", "email", "province", "city", "address", "postal_code", "customer_note", "shipping_method")
        widgets = {"address": forms.Textarea(attrs={"rows": 3}), "customer_note": forms.Textarea(attrs={"rows": 2, "placeholder": "مثلاً زمان مناسب تحویل یا توضیح برای سفارش"})}
        labels = {"customer_name":"نام و نام خانوادگی", "phone":"شماره موبایل", "email":"ایمیل (اختیاری)", "address":"نشانی کامل", "postal_code":"کد پستی", "customer_note":"یادداشت مشتری (اختیاری)", "shipping_method":"روش دریافت"}

class CheckoutExtrasForm(forms.Form):
    use_wallet = forms.BooleanField(label="استفاده از موجودی کیف پول", required=False)

class WalletTopUpForm(forms.Form):
    amount = forms.IntegerField(label="مبلغ شارژ (تومان)", min_value=10000, max_value=50000000, widget=forms.NumberInput(attrs={"step": "1", "placeholder": "مثلاً ۳۰۰۰۰۰"}))

class TicketForm(forms.ModelForm):
    message = forms.CharField(label="متن پیام", max_length=4000, widget=forms.Textarea(attrs={"rows": 3}))

    class Meta:
        model = SupportTicket
        fields = ("subject", "message")
        labels = {"subject":"موضوع", "message":"متن پیام"}

class ReturnRequestForm(forms.ModelForm):
    tracking_code = forms.CharField(label="کد سفارش", max_length=24)
    phone = forms.CharField(label="شماره موبایل سفارش")
    class Meta:
        model = ReturnRequest
        fields = ("reason",)
        labels = {"reason":"شرح مغایرت یا ایراد"}
        widgets = {"reason": forms.Textarea(attrs={"rows": 4})}
