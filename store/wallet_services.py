from django.db.models import F
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from .models import CouponRedemption, KebabAccount, KebabLedger, Order, WalletAccount, WalletTransaction


@transaction.atomic
def adjust_wallet_balance(wallet_id, actor, direction, amount, note, expected_version):
    wallet = WalletAccount.objects.select_for_update().get(pk=wallet_id)
    if wallet.updated_at.isoformat() != expected_version:
        raise ValidationError("موجودی تغییر کرده است. مقدار جدید را بررسی و دوباره ثبت کنید.")
    balance = wallet.balance + (amount if direction == "credit" else -amount)
    if not 0 <= balance <= 2_147_483_647:
        raise ValidationError("موجودی بعد از تغییر باید بین صفر و ۲٬۱۴۷٬۴۸۳٬۶۴۷ تومان باشد.")
    wallet.balance = balance
    wallet.save(update_fields=["balance", "updated_at"])
    WalletTransaction.objects.create(
        user_id=wallet.user_id, kind="adjustment", direction=direction, amount=amount,
        note=note, status="posted", processed_by=actor, processed_at=timezone.now(),
    )


@transaction.atomic
def process_wallet_transaction(transaction_id, actor, approve=True):
    entry = WalletTransaction.objects.select_for_update().select_related("user").get(pk=transaction_id)
    if entry.status != "pending" or entry.kind not in {"topup", "adjustment"}:
        return False
    wallet, _ = WalletAccount.objects.select_for_update().get_or_create(user=entry.user)
    if approve:
        if entry.direction == "debit" and wallet.balance < entry.amount:
            return False
        wallet.balance += entry.amount if entry.direction == "credit" else -entry.amount
        wallet.save(update_fields=["balance", "updated_at"])
        entry.status = "posted"
    else:
        entry.status = "rejected"
    entry.processed_at = timezone.now()
    entry.processed_by = actor
    entry.save(update_fields=["status", "processed_at", "processed_by"])
    return True


@transaction.atomic
def refund_order_wallet(order, actor=None):
    # PostgreSQL cannot lock the nullable side of the optional user join.
    locked_order = Order.objects.select_for_update(of=("self",)).select_related("user").get(pk=order.pk)
    if not locked_order.user_id or not locked_order.wallet_amount:
        return False
    if WalletTransaction.objects.filter(order=locked_order, kind="refund").exists():
        return False
    payment = WalletTransaction.objects.filter(order=locked_order, kind="order_payment", status="posted").first()
    if not payment:
        return False
    wallet, _ = WalletAccount.objects.select_for_update().get_or_create(user=locked_order.user)
    wallet.balance += payment.amount
    wallet.save(update_fields=["balance", "updated_at"])
    WalletTransaction.objects.create(
        user=locked_order.user,
        order=locked_order,
        kind="refund",
        direction="credit",
        amount=payment.amount,
        status="posted",
        note="بازگشت خودکار سهم پرداخت‌شده از کیف پول",
        processed_at=timezone.now(),
        processed_by=actor,
    )
    return True


@transaction.atomic
def revoke_kebab_for_order(order, actor=None):
    """بازگشت سیخ کباب سفارش در لغو/استرداد (فقط یک بار)."""
    if not order.user_id:
        return False
    locked = Order.objects.select_for_update().get(pk=order.pk)
    entry = KebabLedger.objects.filter(order=locked, kind="purchase").first()
    if not entry:
        return False
    # The order lock serializes retries. Preserve unrelated manual adjustments.
    reason = f"لغو/استرداد سفارش {locked.tracking_code}"
    if KebabLedger.objects.filter(
        order=locked, user_id=locked.user_id, kind="adjustment",
        points_change=-entry.points_change, reason=reason,
    ).exists():
        return False
    account = KebabAccount.objects.select_for_update().filter(user_id=locked.user_id).first()
    if account:
        account.points = max(0, account.points - entry.points_change)
        account.save(update_fields=["points"])
    KebabLedger.objects.create(
        user_id=locked.user_id, order=locked, kind="adjustment", points_change=-entry.points_change,
        reason=reason,
    )
    return True


@transaction.atomic
def restock_order_items(order):
    """بازگرداندن موجودی اقلام سفارش در لغو/استرداد (فقط یک بار برای هر سفارش)."""
    locked = Order.objects.select_for_update().get(pk=order.pk)
    if locked.stock_released:
        return False
    from .models import Book, OrderItem

    items = list(OrderItem.objects.filter(order=locked, book__isnull=False, stock_reserved=True))
    for item in sorted(items, key=lambda item: item.book_id):
        Book.objects.filter(pk=item.book_id).exclude(last_stock_status_reason="explicit").update(stock=F("stock") + item.quantity)
    locked.stock_released = True
    locked.save(update_fields=["stock_released"])
    return True


@transaction.atomic
def settle_order_discounts(order, status, actor=None):
    if status in {"cancelled", "refunded"}:
        refund_order_wallet(order, actor)
        revoke_kebab_for_order(order, actor)
        restock_order_items(order)
        CouponRedemption.objects.filter(order=order, status__in=("reserved", "used")).update(status="released")
    elif status == "paid":
        CouponRedemption.objects.filter(order=order, status="reserved").update(status="used")
        if order.postal_credit and order.user_id:
            wallet, _ = WalletAccount.objects.select_for_update().get_or_create(user_id=order.user_id)
            _, created = WalletTransaction.objects.get_or_create(
                order=order, kind="postal_credit",
                defaults={
                    "user_id": order.user_id, "direction": "credit", "status": "posted",
                    "amount": order.postal_credit, "processed_at": timezone.now(),
                },
            )
            if created:
                wallet.balance += order.postal_credit
                wallet.save(update_fields=["balance", "updated_at"])
