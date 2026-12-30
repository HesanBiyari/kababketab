from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from store.catalog_bot import lock_catalog_queue
from django.utils import timezone
from store.models import CatalogBotJob as Job


class Command(BaseCommand):
    help = "ثبت بررسی دوره‌ای ایران‌کتاب در صف پنل. اجرا توسط run_catalog_bot_job --loop"

    def add_arguments(self, parser):
        parser.add_argument(
            "--mode",
            choices=["live_price", "live_stock", "live_both", "live_desc", "repair"],
            default="live_both",
        )
        parser.add_argument("--publisher", default="")
        parser.add_argument("--nightly", action="store_true")
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--no-apply", action="store_true")
        parser.add_argument(
            "--import-new", action="store_true", help="گزینه قدیمی، نادیده گرفته می‌شود"
        )
        parser.add_argument("--sources", default="iranketab")
        parser.add_argument(
            "--allow-legacy-suppliers",
            action="store_true",
            help="کلید دستی قدیمی؛ منابع ققنوس/چشمه/کتاب گستر همچنان مجاز نیستند",
        )

    @transaction.atomic
    def handle(self, *args, **opts):
        if opts["sources"] != "iranketab":
            raise CommandError("تنها منبع فعال ایران‌کتاب است.")
        lock_catalog_queue()
        params = dict(
            mode=opts["mode"],
            publisher=opts["publisher"].strip(),
            preview=opts["no_apply"] or not opts["apply"],
        )
        if opts["nightly"]:
            if params["mode"] != "live_both" or params["publisher"] or params["preview"]:
                raise CommandError("اجرای شبانه فقط برای قیمت و موجودی کل کاتالوگ با --apply است.")
            now = timezone.now()
            day = timezone.localdate(now).isoformat()
            if Job.objects.filter(summary__nightly_day=day).exists():
                self.stdout.write("اجرای شبانه امروز از قبل ثبت شده است.")
                return
            active = Job.objects.filter(publisher="", preview=False, status__in=["queued", "running"])
            rebuilds = active.filter(mode=Job.Mode.REBUILD)
            discoveries = rebuilds.filter(summary__discovery_only=True)
            if rebuilds.exclude(pk__in=discoveries.values("pk")).exists():
                self.stdout.write("بازسازی کامل در حال اجراست؛ بررسی شبانهٔ تکراری ثبت نشد.")
                return
            if not discoveries.exists():
                discovery = Job.objects.create(
                    mode=Job.Mode.REBUILD, preview=False,
                    summary={"phase": "discovery", "discovery_only": True, "edition_policy": "iranketab_only"},
                )
                self.stdout.write(f"discovery_job={discovery.pk}")
            if active.filter(mode=Job.Mode.LIVE_BOTH, summary__has_key="nightly_started").exists():
                self.stdout.write("بررسی شبانه قبلی هنوز در صف یا در حال اجراست.")
                return
            job = Job.objects.create(**params, summary={
                "nightly_day": day, "nightly_started": now.isoformat(), "batch_size": 48,
            })
            self.stdout.write(f"job={job.pk} preview=False")
            return
        if Job.objects.filter(**params, status__in=["queued", "running"]).exists():
            self.stdout.write("درخواست مشابه در صف است.")
            return
        job = Job.objects.create(**params)
        self.stdout.write(f"job={job.pk} preview={job.preview}")
