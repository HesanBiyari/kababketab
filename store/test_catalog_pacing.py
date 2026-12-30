from contextlib import contextmanager
from http.client import RemoteDisconnected
from unittest.mock import patch

from django.test import SimpleTestCase

from .management.commands import run_catalog_bot_job as worker


class CatalogPacingTests(SimpleTestCase):
    def test_slow_web_pauses_until_two_fast_probes(self):
        pacer = worker.StorefrontPacer(38128)
        with patch.object(worker, "HTTPConnection") as connect, patch.object(
            worker.time, "monotonic", side_effect=[0, 0.7, 5, 10, 10.1, 20, 20.1],
        ):
            client = connect.return_value
            client.getresponse.return_value.__enter__.return_value.status = 200
            self.assertFalse(pacer.ready())
            self.assertFalse(pacer.ready())
            self.assertFalse(pacer.ready())
            self.assertTrue(pacer.ready())
        self.assertEqual(connect.call_count, 3)
        connect.assert_called_with("127.0.0.1", 38128, timeout=1)
        client.request.assert_called_with("HEAD", "/robots.txt", headers={
            "Host": "kababoketab.ir", "X-Forwarded-Proto": "https",
        })
        self.assertEqual(client.close.call_count, 3)

    def test_failed_probe_resets_recovery(self):
        pacer = worker.StorefrontPacer(38128)
        with patch.object(worker, "HTTPConnection") as connect, patch.object(
            worker.time, "monotonic", side_effect=[0, 0.1, 10, 10.1, 20, 20.1, 30, 30.1, 40, 40.1],
        ):
            client = connect.return_value
            response = client.getresponse.return_value
            response.__enter__.return_value.status = 200
            client.getresponse.side_effect = [RemoteDisconnected(), response, RemoteDisconnected(), response, response]
            self.assertEqual([pacer.ready() for _ in range(5)], [False, False, False, False, True])

    def test_pause_happens_outside_queue_lock_and_batch_resumes(self):
        events = []

        @contextmanager
        def lock():
            events.append("lock")
            yield True
            events.append("unlock")

        command = worker.Command()
        with patch.object(worker, "StorefrontPacer") as pacer, patch.object(worker, "catalog_worker_lock", lock), patch.object(
            worker, "close_old_connections",
        ), patch.object(worker, "cleanup_due_cover", side_effect=lambda: events.append("cleanup")), patch.object(
            command, "process", side_effect=lambda *args: events.append("batch") or True,
        ), patch.object(
            worker.time, "sleep", side_effect=lambda seconds: events.append(seconds),
        ):
            pacer.return_value.ready.side_effect = [False, True, KeyboardInterrupt]
            with self.assertRaises(KeyboardInterrupt):
                command.run_worker({"loop": True, "storefront_probe_port": 38128, "resume": None})
        self.assertEqual(events, [5, "lock", "cleanup", "batch", "unlock", 0.1])
