"""Winter monitoring rules and durable source/lead statistics (no credentials)."""
import re
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

MSK = timezone(timedelta(hours=3))
DISCOVERY_QUERIES = (
    "самосвалы Москва", "спецтехника Москва", "вывоз снега Москва",
    "уборка снега Москва", "аренда спецтехники МО", "погрузчики Москва",
    "земляные работы Москва", "ЖКХ Москва", "строительные заказы Москва",
    "вывоз грунта Москва", "самосвалы Подмосковье", "диспетчеры спецтехники",
)
MENU = (
    "🚜 SAK STROY — монитор заявок\n\n"
    "/truck — самосвалы\n/excavator — экскаватор-погрузчик\n"
    "/mini — мини-погрузчик\n/snow — уборка и вывоз снега\n"
    "/urgent — срочные\n/long — постоянная работа\n"
    "/potential — потенциальные заказы\n/groups — источники и кандидаты\n"
    "/discover — поиск публичных групп (по расписанию)\n"
    "/addgroup @username — добавить ссылку на проверку\n"
    "/stats — статистика за сегодня\n"
    "/settings — параметры мониторинга\n/status ID work — статус лида\n"
    "Кандидаты не подключаются автоматически: вступите в подходящий чат в Telegram."
)
CATEGORIES = {
    "truck": "🚛 HOWO / САМОСВАЛ",
    "excavator": "🚜 ЭКСКАВАТОР-ПОГРУЗЧИК",
    "mini": "🚜 МИНИ-ПОГРУЗЧИК",
    "snow": "❄️ УБОРКА / ВЫВОЗ СНЕГА",
}
PATTERNS = {
    "truck": r"\b(?:самосвал\w*|howo|хово|тонар\w*|самик\w*|тр[её]хосник\w*|четыр[её]хосник\w*)\b",
    "excavator": r"\b(?:экскаватор[\s-]*погрузчик\w*|экс[\s-]*погрузчик\w*|jcb|дж[и]?с[и]?б[и]?|жсб|петушок|петушка)\b",
    "mini": r"\b(?:мини[\s-]*погрузчик\w*|bobcat|бобк[эеа]т\w*|мксм|миник\w*|skid[\s-]*steer)\b",
    "snow": r"\b(?:снег\w*|снежн\w*|снегоубор\w*|снегопогруз\w*)\b.{0,60}\b(?:вывоз\w*|уборк\w*|чист\w*|расчист\w*|погруз\w*|убрат\w*|вывез\w*|чистит\w*|грузит\w*|утилиз\w*|убира\w*|таялк\w*)\b|\b(?:вывоз\w*|уборк\w*|чист\w*|расчист\w*|погруз\w*|убрат\w*|вывез\w*|чистит\w*|грузит\w*|утилиз\w*|убира\w*)\b.{0,60}\b(?:снег\w*|снежн\w*)\b|\bснегоубор\w*\b",
}
DEMAND = re.compile(r"\b(?:нуж\w*|надо|треб\w*|ищ\w*|закаж\w*|возьм\w*|заказ\w*|кто\s+(?:может|сможет|свободен|свободны|готов|выедет|выйдет|заберет|уберет|на\s+смену)|есть\s+(?:работа|объем|объём|заказ)|на\s+(?:смену|объект|завтра|сегодня)|выход\s+(?:сегодня|завтра)|работа\s+для)\b", re.I)
OFFER = re.compile(r"\b(?:продам|продаю|сдам|сдаю|сдаем|сдаём|оказываем|предлагаем|предлагаю|наш\s+автопарк|наша\s+техника|свободна\s+техника|свободны\s+самосвалы|свободен\s+(?:самосвал|погрузчик|экскаватор)|техника\s+свободна|ищу\s+работу|вакансия)\b", re.I)
LONG = re.compile(r"\b(?:постоян\w*|долгосроч\w*|длительн\w*|на\s+(?:сезон|месяц\w*|год\w*|всю\s+зиму|недел\w*)|круглосуточно|ежедневно|24/7)\b", re.I)
URGENT = re.compile(r"\b(?:срочно|сегодня|сейчас|немедленно|на\s+завтра|завтра|ночью)\b", re.I)
MANUAL = re.compile(r"\b(?:ручн\w*\s+уборк\w*|дворник\w*|лопат\w*|разнорабоч\w*)\b", re.I)
FOREIGN_ONLY = re.compile(r"\b(?:автокран\w*|кран\w*|манипулятор\w*|автовышк\w*|бульдозер\w*|грейдер\w*|трал\w*|мини[\s-]*экскаватор\w*)\b", re.I)
SNOW_CONTEXT = re.compile(r"\b(?:снег\w*|снежн\w*|снегопад\w*|таялк\w*)\b", re.I)
SOURCE_NAME = re.compile(r"(?:спецтех|спец[\s-]*тех|самосвал|погрузчик|строй|строител|снег|грунт|жкх|подряд|перевоз|неруд|благоустрой|диспетчер)", re.I)
USERNAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]{4,31}$")

def day_key():
    return datetime.now(MSK).date().isoformat()

def winter_tags(text):
    text = (text or "").lower().replace("ё", "е")
    tags = [key for key, pattern in PATTERNS.items() if re.search(pattern, text, re.I | re.S)]
    if not tags and re.search(r"\bпогрузчик\w*\b", text) and SNOW_CONTEXT.search(text):
        tags = ["snow"]
    return tags

def winter_priority(text, local=False, contact=False):
    tags = winter_tags(text)
    if not tags:
        return None
    if OFFER.search(text) and not re.search(r"\bкто\s+(?:свободен|свободны)|\b(?:нужен|нужна|нужны|требуются|требуется)\b", text, re.I):
        return None
    if MANUAL.search(text) and not any(x != "snow" for x in tags) and not re.search(r"механиз|техник|вывоз|погруз", text, re.I):
        return None
    if FOREIGN_ONLY.search(text) and not any(x != "snow" for x in tags):
        return None
    demand = bool(DEMAND.search(text))
    score = 5 + int(demand) * 2 + int(local) + int(bool(URGENT.search(text))) + int(bool(LONG.search(text)))
    if "snow" in tags and len(tags) > 1:
        score += 1
    if not demand:
        score = min(score, 6)
    return min(score, 10), tags, demand

class MonitorState:
    def __init__(self, path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), timeout=10)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS sources(
            id TEXT PRIMARY KEY, title TEXT NOT NULL, username TEXT, visible INTEGER DEFAULT 0,
            last_seen REAL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS counters(
            day TEXT, source TEXT, received INTEGER DEFAULT 0, sent INTEGER DEFAULT 0,
            potential INTEGER DEFAULT 0, PRIMARY KEY(day, source));
        CREATE TABLE IF NOT EXISTS candidates(
            username TEXT PRIMARY KEY, title TEXT NOT NULL, added REAL NOT NULL, origin TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS leads(
            key TEXT PRIMARY KEY, stamp REAL NOT NULL, category TEXT NOT NULL, tags TEXT NOT NULL,
            score INTEGER NOT NULL, link TEXT, source TEXT NOT NULL, urgent INTEGER, ongoing INTEGER);
        CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
        """)
        self.db.commit()

    def source(self, ident, title, username=None, visible=True):
        self.db.execute("""INSERT INTO sources(id,title,username,visible,last_seen) VALUES(?,?,?,?,?)
            ON CONFLICT(id) DO UPDATE SET title=excluded.title,username=excluded.username,
            visible=excluded.visible,last_seen=excluded.last_seen""",
            (str(ident), title or "Без названия", (username or "").lower(), int(visible), time.time()))
        self.db.commit()

    def inventory(self, rows):
        with self.db:
            self.db.execute("UPDATE sources SET visible=0")
            for ident, title, username in rows:
                self.db.execute("""INSERT INTO sources(id,title,username,visible,last_seen)
                VALUES(?,?,?,1,?) ON CONFLICT(id) DO UPDATE SET title=excluded.title,
                username=excluded.username,visible=1""", (str(ident), title, (username or "").lower(), 0))

    def count(self, source, field):
        if field not in ("received", "sent", "potential"):
            raise ValueError("invalid counter")
        self.db.execute("INSERT OR IGNORE INTO counters(day,source) VALUES(?,?)", (day_key(), str(source)))
        self.db.execute(f"UPDATE counters SET {field}={field}+1 WHERE day=? AND source=?", (day_key(), str(source)))
        self.db.commit()

    def add_candidate(self, username, title, origin):
        username = (username or "").strip().lstrip("@").lower()
        if not USERNAME.fullmatch(username) or username.endswith("bot"):
            return False
        if self.db.execute("SELECT 1 FROM sources WHERE username=? AND visible=1", (username,)).fetchone():
            return False
        cur = self.db.execute("INSERT OR IGNORE INTO candidates VALUES(?,?,?,?)", (username, title[:160], time.time(), origin))
        self.db.commit()
        return cur.rowcount > 0

    def candidates(self, limit=20):
        return self.db.execute("""SELECT c.* FROM candidates c WHERE NOT EXISTS(
            SELECT 1 FROM sources s WHERE s.username=c.username AND s.visible=1)
            ORDER BY c.added DESC LIMIT ?""", (limit,)).fetchall()

    def seen(self, key, ttl=86400):
        return self.db.execute("SELECT 1 FROM leads WHERE key=? AND stamp>?", (key, time.time()-ttl)).fetchone() is not None

    def remember(self, key, category, tags, score, link, source, text):
        with self.db:
            self.db.execute("""INSERT OR REPLACE INTO leads VALUES(?,?,?,?,?,?,?,?,?)""",
                (key,time.time(),category,",".join(tags),score,link,str(source),int(bool(URGENT.search(text))),int(bool(LONG.search(text)))))
            self.db.execute("DELETE FROM leads WHERE stamp<?", (time.time()-7*86400,))

    def setting(self, key, default=""):
        row = self.db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return row[0] if row else default

    def set_setting(self, key, value):
        self.db.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", (key,str(value)))
        self.db.commit()

    def stats_text(self):
        day = day_key()
        visible = self.db.execute("SELECT count(*) FROM sources WHERE visible=1").fetchone()[0]
        candidates = len(self.candidates(100000))
        totals = self.db.execute("SELECT coalesce(sum(received),0),coalesce(sum(sent),0),coalesce(sum(potential),0) FROM counters WHERE day=?", (day,)).fetchone()
        best = self.db.execute("""SELECT s.title,c.sent,c.potential FROM counters c JOIN sources s ON s.id=c.source
            WHERE c.day=? AND (c.sent+c.potential)>0 ORDER BY c.sent+c.potential DESC LIMIT 10""", (day,)).fetchall()
        lines = [f"📊 {day} (МСК)", f"Доступные группы/каналы: {visible}", f"Новые кандидаты: {candidates}",
            f"Получено сообщений: {totals[0]}", f"Точные заявки: {totals[1]}", f"Потенциальные: {totals[2]}",
            f"Не отправлено (включая дубли): {max(0, totals[0]-totals[1]-totals[2])}", "", "Лучшие источники:"]
        lines.extend(f"• {r[0]} — {r[1]+r[2]} заявок" for r in best)
        return "\n".join(lines)

    def groups_text(self):
        n = self.db.execute("SELECT count(*) FROM sources WHERE visible=1").fetchone()[0]
        rows = self.candidates()
        lines = [f"📡 Доступно источников: {n}", "Кандидаты для ручного вступления (до 20):"]
        lines.extend(f"• {r['title']} — https://t.me/{r['username']}" for r in rows)
        if not rows:
            lines.append("Пока нет новых кандидатов. Используйте /discover или /addgroup @username.")
        return "\n".join(lines)

    def leads_text(self, category):
        rows = self.db.execute("SELECT * FROM leads WHERE stamp>? ORDER BY stamp DESC LIMIT 500", (time.time()-7*86400,)).fetchall()
        if category in CATEGORIES:
            rows = [r for r in rows if category in r["tags"].split(",")]
        elif category == "urgent":
            rows = [r for r in rows if r["urgent"]]
        elif category == "long":
            rows = [r for r in rows if r["ongoing"]]
        elif category == "potential":
            rows = [r for r in rows if r["score"] < 7]
        lines = ["Последние заявки за 7 дней (до 15):"]
        lines.extend(f"• {r['category']} | {r['score']}/10 | {r['link'] or 'ссылка недоступна'}" for r in rows[:15])
        if len(lines) == 1:
            lines.append("Нет сохранённых заявок в этой категории.")
        return "\n".join(lines)
