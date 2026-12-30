"""Persistent delivery of accepted equipment orders, separate from filtering."""
import asyncio
import json
import http.client
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

from winter_monitor import LONG, URGENT, day_key

# Initial send plus six retries over about five hours; never send stale orders.
RETRY_DELAYS = (15, 60, 300, 900, 3600, 14400)
MAX_AGE = 86400


@dataclass(frozen=True)
class SendResult:
    ok: bool
    retryable: bool = True
    retry_after: int = 0


def send_alert_part(token, chat_id, text):
    """Only orders use this path; other bot messages retain their existing sender."""
    request = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendMessage",
        data=urllib.parse.urlencode({
            "chat_id": chat_id, "text": text, "disable_web_page_preview": "true",
        }).encode("utf-8"),
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            data = json.loads(response.read())
        if not isinstance(data, dict):
            return SendResult(False)
        if data.get("ok") is True:
            return SendResult(True)
        code = data.get("error_code", 500)
        return _failure(code, data)
    except urllib.error.HTTPError as error:
        try:
            data = json.loads(error.read())
        except (ValueError, OSError, http.client.HTTPException):
            data = {}
        return _failure(error.code, data)
    except (OSError, ValueError, http.client.HTTPException):
        return SendResult(False)


def _failure(code, data):
    try:
        retry_after = max(0, int((data.get("parameters") or {}).get("retry_after", 0)))
    except (TypeError, ValueError, AttributeError):
        retry_after = 0
    return SendResult(False, code in (408, 429) or 500 <= code < 600, retry_after)


class LeadOutbox:
    """One event-loop worker owns sends; SQLite persists payload and acknowledged parts."""
    def __init__(self, state, sender, on_delivered, clock=time.time):
        self.db = state.db
        self.sender = sender
        self.on_delivered = on_delivered
        self.clock = clock
        self.wake = asyncio.Event()
        self.db.execute("""CREATE TABLE IF NOT EXISTS lead_outbox(
            key TEXT PRIMARY KEY, created REAL NOT NULL, next_try REAL NOT NULL,
            payload TEXT NOT NULL, part_index INTEGER NOT NULL DEFAULT 0,
            failures INTEGER NOT NULL DEFAULT 0, exhausted INTEGER NOT NULL DEFAULT 0)""")
        self.db.commit()

    def contains(self, key):
        return self.db.execute(
            "SELECT 1 FROM lead_outbox WHERE key=? AND created>?",
            (key, self.clock()-MAX_AGE),
        ).fetchone() is not None

    def enqueue(self, key, parts, record, csv_fields):
        now = self.clock()
        payload = json.dumps({"parts": parts, "record": record, "csv": csv_fields}, ensure_ascii=False)
        with self.db:
            self.db.execute("DELETE FROM lead_outbox WHERE created<=?", (now-MAX_AGE,))
            if self.db.execute("SELECT 1 FROM leads WHERE key=? AND stamp>?", (key, now-MAX_AGE)).fetchone():
                return False
            inserted = self.db.execute(
                "INSERT OR IGNORE INTO lead_outbox(key,created,next_try,payload) VALUES(?,?,?,?)",
                (key, now, now, payload),
            ).rowcount
        if inserted:
            self.wake.set()
        return bool(inserted)

    def _finish(self, key, record):
        # Record the lead and counter together with removing the outbox entry.
        # The acknowledged part index is already durable, so a failed transaction
        # can be retried without sending a confirmed part again.
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO leads VALUES(?,?,?,?,?,?,?,?,?)", (
                key, self.clock(), record["category"], ",".join(record["tags"]), record["score"],
                record["link"], str(record["source"]), int(bool(URGENT.search(record["text"]))),
                int(bool(LONG.search(record["text"]))),
            ))
            day, source = day_key(), str(record["source"])
            self.db.execute("INSERT OR IGNORE INTO counters(day,source) VALUES(?,?)", (day, source))
            field = "potential" if record["score"] < 7 else "sent"
            self.db.execute(f"UPDATE counters SET {field}={field}+1 WHERE day=? AND source=?", (day, source))
            self.db.execute("DELETE FROM leads WHERE stamp<?", (self.clock()-7*MAX_AGE,))
            self.db.execute("DELETE FROM lead_outbox WHERE key=?", (key,))

    async def process_one(self):
        now = self.clock()
        with self.db:
            self.db.execute("DELETE FROM lead_outbox WHERE created<=?", (now-MAX_AGE,))
        cooldown = self.db.execute("SELECT value FROM settings WHERE key='lead_outbox_cooldown'").fetchone()
        if cooldown and float(cooldown[0]) > now:
            return False
        row = self.db.execute(
            "SELECT * FROM lead_outbox WHERE exhausted=0 AND next_try<=? ORDER BY next_try,created LIMIT 1",
            (now,),
        ).fetchone()
        if row is None:
            return False
        key = row["key"]
        payload = json.loads(row["payload"])
        parts = payload["parts"]
        for index in range(row["part_index"], len(parts)):
            result = await asyncio.to_thread(self.sender, parts[index])
            if not result.ok:
                fails = row["failures"] + 1
                exhausted = not result.retryable or fails > len(RETRY_DELAYS)
                retry = max(RETRY_DELAYS[min(fails-1, len(RETRY_DELAYS)-1)], result.retry_after)
                due = self.clock() + retry
                exhausted = exhausted or due >= row["created"] + MAX_AGE
                with self.db:
                    self.db.execute("UPDATE lead_outbox SET failures=?,next_try=?,exhausted=? WHERE key=?",
                                    (fails, due, int(exhausted), key))
                    # Respect Telegram's Retry-After for all queued order sends.
                    if result.retry_after:
                        self.db.execute("UPDATE lead_outbox SET next_try=max(next_try,?) WHERE exhausted=0",
                                        (self.clock()+result.retry_after,))
                        self.db.execute("INSERT OR REPLACE INTO settings VALUES(?,?)",
                                        ("lead_outbox_cooldown", str(self.clock()+result.retry_after)))
                print(f"LEAD_OUTBOX {'EXHAUSTED' if exhausted else 'RETRY'} key={key[:12]} attempt={fails} delay={retry}s", flush=True)
                return True
            with self.db:
                self.db.execute("UPDATE lead_outbox SET part_index=? WHERE key=?", (index+1, key))
        self._finish(key, payload["record"])
        try:
            self.on_delivered(payload["csv"])
        except Exception as error:
            print("⚠️ НЕ УДАЛОСЬ ЗАПИСАТЬ В ТАБЛИЦУ:", type(error).__name__, flush=True)
        print("✅ ЗАЯВКА УШЛА В TELEGRAM-БОТА", flush=True)
        return True

    async def loop(self):
        print("LEAD_OUTBOX READY", flush=True)
        while True:
            self.wake.clear()
            try:
                if await self.process_one():
                    continue
                await asyncio.wait_for(self.wake.wait(), timeout=5)
            except asyncio.TimeoutError:
                continue
            except Exception as error:
                print("LEAD_OUTBOX ERROR:", type(error).__name__, flush=True)
                await asyncio.sleep(5)
