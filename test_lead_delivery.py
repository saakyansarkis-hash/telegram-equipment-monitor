import io
import json
import tempfile
import time
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

from lead_delivery import LeadOutbox, MAX_AGE, RETRY_DELAYS, SendResult, send_alert_part
from winter_monitor import MonitorState


class DeliveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "monitor.sqlite3"
        self.now = time.time()
        self.state = MonitorState(self.path)
        self.calls = []
        self.saved = []
        self.results = []
        self.outbox = self.make_outbox()

    def tearDown(self):
        self.state.db.close()
        self.temp.cleanup()

    def make_outbox(self):
        def send(part):
            self.calls.append(part)
            return self.results.pop(0)
        return LeadOutbox(self.state, send, self.saved.append, lambda: self.now)

    def put(self, key="key", parts=None, score=8):
        return self.outbox.enqueue(key, parts or ["alert"], {
            "category": "snow", "tags": ["snow"], "score": score,
            "link": "test", "source": "source", "text": "срочно",
        }, {"lead_id": key})

    def restart(self):
        self.state.db.close()
        self.state = MonitorState(self.path)
        self.outbox = self.make_outbox()

    async def test_transient_failure_restart_and_dedup(self):
        self.assertTrue(self.put())
        self.results = [SendResult(False)]
        self.assertTrue(await self.outbox.process_one())
        self.assertTrue(self.outbox.contains("key"))
        self.assertFalse(self.state.seen("key"))
        self.assertFalse(self.put())
        self.restart()
        self.assertTrue(self.outbox.contains("key"))
        self.assertFalse(await self.outbox.process_one())
        self.now += RETRY_DELAYS[0]
        self.results = [SendResult(True)]
        self.assertTrue(await self.outbox.process_one())
        self.assertEqual(self.calls, ["alert", "alert"])
        self.assertFalse(self.outbox.contains("key"))
        self.assertTrue(self.state.seen("key"))
        self.assertEqual(self.saved, [{"lead_id": "key"}])
        self.assertFalse(self.put())
        self.assertEqual(self.state.db.execute("SELECT sent FROM counters").fetchone()[0], 1)
        self.assertFalse(await self.outbox.process_one())

    async def test_partial_delivery_resumes_only_unsent_part(self):
        self.put(parts=["first", "second"], score=6)
        self.results = [SendResult(True), SendResult(False)]
        await self.outbox.process_one()
        self.restart()
        self.now += RETRY_DELAYS[0]
        self.results = [SendResult(True)]
        await self.outbox.process_one()
        self.assertEqual(self.calls, ["first", "second", "second"])
        self.assertEqual(self.state.db.execute("SELECT potential FROM counters").fetchone()[0], 1)

    async def test_rate_limit_blocks_new_leads_until_retry_after(self):
        self.put()
        self.results = [SendResult(False, True, 90)]
        await self.outbox.process_one()
        self.put("second")
        self.restart()
        self.now += 89
        self.assertFalse(await self.outbox.process_one())
        self.now += 1
        self.results = [SendResult(True), SendResult(True)]
        self.assertTrue(await self.outbox.process_one())
        self.assertTrue(await self.outbox.process_one())
        self.assertEqual(len(self.saved), 2)

    async def test_permanent_failure_does_not_retry(self):
        self.put()
        self.results = [SendResult(False, False)]
        await self.outbox.process_one()
        self.now += 120
        self.assertFalse(await self.outbox.process_one())
        self.assertTrue(self.outbox.contains("key"))
        self.assertEqual(self.saved, [])

    async def test_bounded_retries_and_expiration(self):
        self.put()
        for delay in (*RETRY_DELAYS, 0):
            self.results.append(SendResult(False))
            self.assertTrue(await self.outbox.process_one())
            self.now += delay
        self.assertFalse(await self.outbox.process_one())
        self.assertEqual(len(self.calls), len(RETRY_DELAYS)+1)
        self.now += MAX_AGE
        self.assertFalse(self.outbox.contains("key"))
        self.assertFalse(await self.outbox.process_one())

    async def test_acknowledged_parts_not_resent_if_finalization_interrupted(self):
        self.put()
        self.results = [SendResult(True)]
        with patch.object(self.outbox, "_finish", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                await self.outbox.process_one()
        self.restart()
        self.assertTrue(await self.outbox.process_one())
        self.assertEqual(self.calls, ["alert"])
        self.assertTrue(self.state.seen("key"))
        self.assertEqual(self.saved, [{"lead_id": "key"}])


class TransportTests(unittest.TestCase):
    @patch("lead_delivery.urllib.request.urlopen")
    def test_api_ack(self, open_url):
        open_url.return_value.__enter__.return_value.read.return_value = b'{"ok": true}'
        self.assertEqual(send_alert_part("mock-token", "123", "test"), SendResult(True))

    @patch("lead_delivery.urllib.request.urlopen")
    def test_network_and_http_errors(self, open_url):
        open_url.side_effect = urllib.error.URLError(ConnectionResetError())
        self.assertEqual(send_alert_part("mock-token", "123", "test"), SendResult(False))
        open_url.side_effect = urllib.error.HTTPError("url", 429, "rate", {}, io.BytesIO(
            json.dumps({"parameters": {"retry_after": 87}}).encode()))
        self.assertEqual(send_alert_part("mock-token", "123", "test"), SendResult(False, True, 87))
        open_url.side_effect = urllib.error.HTTPError("url", 403, "forbidden", {}, io.BytesIO(b"{}"))
        self.assertEqual(send_alert_part("mock-token", "123", "test"), SendResult(False, False))
