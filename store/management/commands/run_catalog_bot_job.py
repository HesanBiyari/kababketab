import logging
from pathlib import Path

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from store.catalog_bot import run_job
from store.models import CatalogBotJob


logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "Process one pending catalog job against the server's IranKetab export."

    def add_arguments(self, parser):
        parser.add_argument("--source", type=Path, required=True)

    def handle(self, *args, **options):
        with transaction.atomic():
            jobs = CatalogBotJob.objects
            if jobs.select_for_update().filter(status=CatalogBotJob.Status.RUNNING).first():
                return
            job = jobs.select_for_update().filter(status=CatalogBotJob.Status.QUEUED).order_by("pk").first()
            if job is None:
                return
            if not jobs.filter(pk=job.pk, status=CatalogBotJob.Status.QUEUED).update(status=CatalogBotJob.Status.RUNNING):
                return

        try:
            summary = run_job(job, options["source"])
        except Exception as exc:
            logger.error("Catalog bot job %s failed (%s).", job.pk, type(exc).__name__)
            job.refresh_from_db(fields=["summary"])
            summary = {**job.summary, "error": str(exc) if type(exc) is ValueError else "اجرای بات کامل نشد."}
            status = CatalogBotJob.Status.FAILED
        else:
            status = CatalogBotJob.Status.FAILED if summary["failed_batches"] else CatalogBotJob.Status.DONE
        CatalogBotJob.objects.filter(pk=job.pk).update(
            summary=summary, status=status, finished_at=timezone.now(),
        )
