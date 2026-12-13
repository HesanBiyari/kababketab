import csv
from collections import Counter
from decimal import Decimal, InvalidOperation

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from django.utils import timezone

from store.models import VerifiedMobile, WalletAccount, WalletTransaction
from store.sms import iranian_mobile


FIELDS = {"email", "first_name", "last_name", "phone", "wallet"}
NOTE = "مانده آغازین مهاجرت مشتریان فروشگاه قبلی"
USER_PREFIX = "legacy-mobile-"


class Command(BaseCommand):
    help = "Preview or import legacy customers and opening wallet balances in toman."

    def add_arguments(self, parser):
        parser.add_argument("csv_file")
        parser.add_argument("--apply", action="store_true")

    def handle(self, *args, **options):
        counts = Counter()
        rows = {}
        duplicate_phones = set()
        with open(options["csv_file"], encoding="utf-8-sig", newline="") as stream:
            reader = csv.DictReader(stream)
            if set(reader.fieldnames or ()) != FIELDS:
                raise CommandError("Unexpected customer export columns.")
            for row in reader:
                if set(row) != FIELDS:
                    counts["invalid_rows"] += 1
                    continue
                row = {key: (value or "").strip() for key, value in row.items()}
                if not any(row.values()):
                    continue
                phone = iranian_mobile(row["phone"])
                if not phone:
                    counts["invalid_mobile"] += 1
                    continue
                try:
                    balance = Decimal(row["wallet"])
                    if not balance.is_finite() or not 0 <= balance <= 2147483647 or balance != int(balance):
                        raise InvalidOperation
                except InvalidOperation:
                    counts["invalid_balance"] += 1
                    continue
                if phone in rows:
                    duplicate_phones.add(phone)
                rows[phone] = row, int(balance)

        for phone in duplicate_phones:
            rows.pop(phone)
        counts["duplicate_mobiles"] = len(duplicate_phones)
        User = get_user_model()
        with transaction.atomic():
            if options["apply"]:
                if connection.vendor != "postgresql":
                    raise CommandError("Apply requires the PostgreSQL customer import lock.")
                with connection.cursor() as cursor:
                    cursor.execute("SELECT pg_advisory_xact_lock(%s)", [369201216])
            for phone, (row, balance) in rows.items():
                username = USER_PREFIX + phone[3:]
                mobile = VerifiedMobile.objects.select_related("user").filter(phone=phone).first()
                username_taken = User.objects.filter(username=username).exists()
                email_taken = bool(row["email"] and User.objects.filter(email__iexact=row["email"]).exists())
                if mobile and mobile.user.username == username and WalletTransaction.objects.filter(
                    user=mobile.user, kind="adjustment", direction="credit", status="posted", note=NOTE,
                ).exists():
                    counts["previously_imported"] += 1
                    continue
                if mobile or username_taken or email_taken:
                    counts["existing_account_conflicts"] += 1
                    continue
                counts["eligible"] += 1
                counts["eligible_wallet_toman"] += balance
                if not options["apply"]:
                    continue
                customer = User.objects.create_user(
                    username=username, email=row["email"][:254],
                    first_name=row["first_name"][:150], last_name=row["last_name"][:150],
                )
                VerifiedMobile.objects.create(user=customer, phone=phone)
                WalletAccount.objects.update_or_create(user=customer, defaults={"balance": balance})
                if balance:
                    WalletTransaction.objects.create(
                        user=customer, kind="adjustment", direction="credit", status="posted",
                        amount=balance, note=NOTE, processed_at=timezone.now(),
                    )
                counts["imported"] += 1
        self.stdout.write(str(dict(counts)))
