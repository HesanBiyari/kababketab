from . import mellat
from django.urls import path
from django.contrib.auth import views as auth_views
from django.views.generic import RedirectView
from . import library_views, sep, views
from .mobile_login import LegacyAccountLogin, mobile_login

legacy_shop = RedirectView.as_view(pattern_name="book_list", permanent=True, query_string=True)
urlpatterns = [
 path("accounts/library/", library_views.library, name="personal_library"),
 path("accounts/library/add/<int:book_id>/", library_views.add_to_library, name="library_add"),
 path("accounts/library/shelves/new/", library_views.create_shelf, name="library_create_shelf"),
 path("accounts/library/shelves/<int:shelf_id>/", library_views.shelf_action, name="library_shelf_action"),
 path("t", RedirectView.as_view(pattern_name="postal_tracking", query_string=True)),
 path("t/", RedirectView.as_view(pattern_name="postal_tracking", query_string=True)),
 path("accounts/addresses/", views.account_addresses, name="account_addresses"),
 path("accounts/addresses/add/", views.account_address_edit, name="account_address_add"),
 path("accounts/addresses/<int:pk>/", views.account_address_edit, name="account_address_edit"),
 path("accounts/profile/", views.account_profile, name="account_profile"),
 path("publishers/", views.publisher_list, name="publisher_list"),
 path("publishers/<str:slug>/", views.publisher_detail, name="publisher_detail"),
 path("tracking/dispatch/<int:pk>/", views.postal_dispatch_image, name="postal_dispatch_image"),
 path("accounts/sms/", mobile_login, name="mobile_login"),
 path("payment/mellat/start/", mellat.start, name="mellat_start"),
 path("payment/mellat/callback/<slug:key>/", mellat.callback, name="mellat_callback"),
 path("payment/sep/start/", sep.start, name="sep_start"),
 path("payment/sep/callback/<slug:key>/", sep.callback, name="sep_callback"),
 path("",views.home,name="home"), path("books/",views.book_list,name="book_list"), path("shop/",legacy_shop,name="shop"), path("shop",legacy_shop), path("product/<str:slug>/",views.book_detail,name="book_detail"), path("product/<str:slug>",views.book_detail), path("work/<str:code>/",views.work_detail,name="work_detail"), path("page/<str:slug>/",views.store_page_detail,name="store_page_detail"),
 path("books/suggestions/", views.book_suggestions, name="book_suggestions"),
 path("books/<slug:public_slug>/", views.book_detail, name="book_permalink"),
 path("books/edition/<int:edition_id>/<slug:edition_label>/", views.book_detail, name="book_permalink_pending"),
 path("cart/",views.cart_detail,name="cart"), path("cart/add/<int:book_id>/",views.cart_add,name="cart_add"), path("cart/update/<int:book_id>/",views.cart_update,name="cart_update"), path("cart/remove/<int:book_id>/",views.cart_remove,name="cart_remove"), path("checkout/",views.checkout,name="checkout"),
 path("orders/track/",views.order_lookup,name="order_lookup"), path("orders/confirmation/",views.order_confirmation,name="order_confirmation"),
 path("faq/",views.faq,name="faq"), path("about-us/",views.about,name="about"), path("contactus/", RedirectView.as_view(pattern_name="contact", permanent=True, query_string=True), name="contactus"), path("terms-and-conditions/",views.terms,name="terms"), path("podcast/",views.podcast,name="podcast"), path("tracking/",views.postal_tracking,name="postal_tracking"),
 path("orders/<int:order_id>/invoice/", views.order_invoice, name="order_invoice"),
 path("support/messages/", views.support_messages, name="support_messages"),
 path("support/t/<int:pk>/", views.support_ticket_detail, name="support_ticket_detail"),
 path("support/tickets/", views.legacy_support),
 path("my-account/tickets/", views.legacy_support),
 path("pledge/",views.pledge,name="pledge"), path("bank-accounts/",views.bank_accounts,name="bank_accounts"),
 path("conditions-for-submitting-a-book/", RedirectView.as_view(pattern_name="shipping_info", permanent=True, query_string=True)),
 path("کباب-و-کتاب-متعهّد-میشود-که/", RedirectView.as_view(pattern_name="pledge", permanent=True, query_string=True)),
 path("شماره-حسابها/", RedirectView.as_view(pattern_name="bank_accounts", permanent=True, query_string=True)),
 path("shipping/",views.shipping_info,name="shipping_info"), path("returns/",views.return_policy,name="return_policy"), path("returns/request/",views.return_request,name="return_request"), path("contact/",views.contact,name="contact"),
 path("wallet/",views.wallet_view,name="wallet"), path("accounts/me/",views.account,name="account"), path("my-account/",views.account,name="my_account"), path("my-account/orders/",views.account,name="my_orders"), path("accounts/register/",mobile_login,name="register"), path("accounts/login/",mobile_login,name="login"), path("accounts/verify-existing/",LegacyAccountLogin.as_view(template_name="registration/login.html", next_page="/accounts/sms/"),name="verify_existing_account"), path("accounts/logout/",auth_views.LogoutView.as_view(),name="logout"),
]




