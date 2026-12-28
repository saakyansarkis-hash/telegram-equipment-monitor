import os
import re
import asyncio
import time
import hashlib
import csv
import json
from datetime import datetime, timedelta
from pathlib import Path
import urllib.parse
import urllib.request
import urllib.error

from ads_broadcast import Ads
from account_ads import AccountAds
from tender_monitor import TenderMonitor
from telethon import TelegramClient, events
from telethon.sessions import StringSession
from telethon.tl.functions.channels import JoinChannelRequest
from telethon.errors import FloodWaitError, UserAlreadyParticipantError
from telethon.tl.functions.contacts import SearchRequest
from telethon.tl.functions.messages import CheckChatInviteRequest, ImportChatInviteRequest
from telethon.tl.types import ChatInvite, ChatInviteAlready
import sqlite3
from winter_monitor import (moscow_metro, compact_lead_alert, dispatch_order, specific_work, ORDER_INTENT, MonitorState, winter_tags, winter_priority, lead_rejection, dump_rejection, relevant_order, address_map_lines, CATEGORIES, MENU,
    DISCOVERY_QUERIES, SOURCE_NAME, USERNAME, LONG, URGENT, OFFER, FOREIGN_ONLY, OUTSIDE, MSK, day_key)


# ============================================================
# НАСТРОЙКИ
# ============================================================

api_id = int(os.getenv("TELEGRAM_API_ID", "0"))
api_hash = os.getenv("TELEGRAM_API_HASH", "").strip()
session = os.getenv("TELEGRAM_SESSION", "").strip()

bot_token = os.getenv("BOT_TOKEN", "").strip()
bot_chat_id = os.getenv("BOT_CHAT_ID", "").strip()

if not api_id:
    raise RuntimeError("TELEGRAM_API_ID не указан")
if not api_hash:
    raise RuntimeError("TELEGRAM_API_HASH не указан")
if not session:
    raise RuntimeError("TELEGRAM_SESSION не указана")
if not bot_token:
    raise RuntimeError("BOT_TOKEN не указан")
if not bot_chat_id:
    raise RuntimeError("BOT_CHAT_ID не указан")

client = TelegramClient(StringSession(session), api_id, api_hash, flood_sleep_threshold=0)

# Автовступление в публичные Telegram-группы из нашей базы.
# Включено по умолчанию. Чтобы отключить: AUTO_JOIN_PRIORITY_SOURCES=0
AUTO_JOIN_PRIORITY_SOURCES = os.getenv("AUTO_JOIN_PRIORITY_SOURCES", "0").strip() not in {"0", "false", "False"}
# За один запуск не пытаемся вступить сразу во все недостающие группы,
# чтобы не упираться в лимиты Telegram.
AUTO_JOIN_MAX_PER_RUN = int(os.getenv("AUTO_JOIN_MAX_PER_RUN", "8"))
# Пауза между попытками вступления.
AUTO_JOIN_DELAY_SEC = float(os.getenv("AUTO_JOIN_DELAY_SEC", "4"))


# ============================================================
# ТАБЛИЦА ЛИДОВ + ЭКОНОМИКА HOWO
# ============================================================

DATA_DIR = Path(os.getenv("MONITOR_DATA_DIR") or ("/data" if Path("/data").is_dir() else "."))
DATA_DIR.mkdir(parents=True, exist_ok=True)
LEADS_CSV_PATH = os.getenv("LEADS_CSV_PATH", str(DATA_DIR / "leads.csv")).strip()
monitor = MonitorState(DATA_DIR / "monitor.sqlite3")
# Owner-approved expansion. Do not retry rejected/approval-gated candidates or bypass API limits.
SOURCE_TARGET = 300
EXPAND_BATCH = 6
EXPAND_INTERVAL = 3600
MONITOR_ACCOUNT_ID = None
monitor.db.execute("""CREATE TABLE IF NOT EXISTS source_review (
    username TEXT PRIMARY KEY, title TEXT NOT NULL, kind TEXT NOT NULL,
    reason TEXT NOT NULL, stamp REAL NOT NULL
)""")
monitor.db.commit()
monitor.db.execute("INSERT OR IGNORE INTO source_review VALUES(?,?,?,?,?)",
    ("spezmosscva", "Спецтехника Москва", "approval", "Требуется одобрение администратора", time.time()))
for name in ("spectekhnika_msk", "sbor_postov", "samosvali_otvali_nerudnie", "spectekhnika_oborudovanie", "samosvali_nerudnie_otvali"):
    monitor.db.execute("INSERT OR IGNORE INTO source_review VALUES(?,?,?,?,?)",
        (name, name, "excluded", "Не прошёл предыдущую проверку", time.time()))
monitor.db.commit()
# A broader rotation of public group-title searches, without auto-joining.
DISCOVERY_QUERIES = DISCOVERY_QUERIES + (
    "самосвалы заявки", "самосвалы работа мск", "самосвал 20 кубов",
    "самосвалы нерудка москва", "вывоз грунта МО", "снег самосвалы",
    "вывоз снега МО", "погрузка снега", "снегоуборка Москва",
    "зимнее содержание территорий", "уборка территории Москва",
    "аренда JCB Москва", "экскаватор погрузчик заявки",
    "мини погрузчик Москва", "Bobcat аренда МО", "спецтехника Люберцы",
    "спецтехника Раменское", "спецтехника Подольск", "спецтехника Балашиха",
    "строительные подряды Москва", "ЖКХ управляющие компании МО",
    "логистические склады Подмосковье", "дорожные работы Москва",
    "благоустройство Московская область",
)
# Targeted regional searches supplement the original nationwide queries.
# Do not search more often during Telegram-imposed cooldowns.
REGIONAL_CITIES = (
    "Люберцы", "Котельники", "Дзержинский", "Лыткарино", "Жуковский",
    "Раменское", "Балашиха", "Реутов", "Красково", "Томилино",
    "Домодедово", "Видное", "Подольск", "Щербинка", "Троицк",
    "Химки", "Красногорск", "Одинцово", "Мытищи", "Королёв",
    "Пушкино", "Щёлково", "Долгопрудный", "Лобня", "Истра",
    "Ногинск", "Электросталь", "Бронницы", "Воскресенск", "Коломна",
    "Чехов", "Серпухов", "Наро-Фоминск", "Дмитров", "Солнечногорск",
)
MOSCOW_DISTRICTS = ("ЮВАО", "ВАО", "ЮАО", "ЮЗАО", "НАО", "ТиНАО",
                    "САО", "СВАО", "СЗАО", "ЗАО", "ЦАО", "Зеленоград")
# Search local work requests first while keeping the existing rate and cooldown.
LOCAL_LEAD_QUERIES = (
    "асфальтирование Москва МО", "благоустройство подряды Москва",
    "дорожные работы подряды МО", "ямочный ремонт Москва",
    "строительные заказы Люберцы", "спецтехника заявки ЮВАО",
    "самосвалы работа Люберцы", "благоустройство Раменское",
    "экскаватор погрузчик Котельники", "вывоз снега Люберцы",
    "мини погрузчик ЮВАО", "каток аренда Москва МО",
    "подряды Жуковский", "дорожные работы Подмосковье",
    "дорожное строительство", "заказы асфальт", "заказы благоустройство",
    "самосвалы МСК", "экскаватор погрузчик заявки", "каток заявки",
    "вывоз снега Москва", "спецтехника Раменский округ",
)
LOCAL_SOURCE_TOPICS = ("спецтехника", "самосвалы", "вывоз снега", "строительные заказы", "благоустройство", "асфальтирование", "дорожные работы")
REGIONAL_QUERIES = tuple(
    f"{topic} {city}" for topic in LOCAL_SOURCE_TOPICS
    for city in REGIONAL_CITIES + MOSCOW_DISTRICTS
)
# Broad industry chat names generally match more sources than a single town.
DUMP_BROAD_QUERIES = (
    "отвалы", "прием грунта", "полигоны", "грунт Москва", "отвалы грунт",
    "нерудные материалы Москва", "ОССиГ", "стройотходы", "прием отходов",
    "строительный мусор", "вторичка бой", "асфальтный бой",
    "бетонный бой", "переработка отходов", "карьеры перевалки",
    "самосвалы грунт", "отвалы МО", "утилизация грунта",
    "прием асфальта", "прием строительного мусора",
    "приемка грунта", "приемка боя", "приемка строймусора", "отвалы и полигоны",
    "ОССиГ Москва МО", "пункты приема ОССиГ", "КПСО", "КПО строительные отходы",
    "стройотходы Москва", "строй мусор", "грунт бой вторичка", "нерудка отвалы",
    "асфальтовый лом", "асфальтный скол", "асфальтогранулят", "фрезеровка асфальта",
    "бетон кирпич бой", "лом ЖБИ", "прием вторсырья", "переработка строительного боя",
    "площадки приема", "площадки утилизации", "прием инертных отходов",
    "прием минеральных отходов", "прием чистого грунта", "прием суглинка",
    "прием пескогрунта", "диспетчеры отвалов", "отвалы МСК", "нерудка бой",
    "самосвалы отвалы грунт", "стройка грунт бой", "сдача грунта",
    "прием грунта круглосуточно", "прием асфальтовой крошки", "прием строительного лома",
    "отходы строительства и сноса", "объекты приема грунта", "приемные пункты",
)
DUMP_LOCAL_AREAS = ("ЮВАО", "Люберцы", "Островцы", "Жуковский", "Раменское",
    "Лыткарино", "Котельники", "Дзержинский", "Томилино", "Красково",
    "Малаховка", "Быково", "Чулково", "Мячково", "Софьино", "Бронницы",
    "Молоково", "Октябрьский", "Марусино", "Новорязанское шоссе",
    "Некрасовка", "Капотня", "Печатники", "Люблино")
DUMP_SEARCH_QUERIES = (
    "прием грунта Люберцы", "отвалы Островцы", "прием грунта Жуковский",
    "отвалы Раменское", "прием строительного мусора ЮВАО",
    "прием асфальтного боя Москва", "прием грунта Лыткарино",
    "прием грунта Котельники", "отвалы Москва МО", "полигоны строительные отходы МО",
    "прием асфальта Люберцы", "прием грунта Томилино", "прием бетона Жуковский",
    "прием грунта Софьино", "отвалы Бронницы", "переработка строительных отходов ЮВАО",
) + tuple(f"{topic} {area}" for area in DUMP_LOCAL_AREAS
          for topic in ("прием грунта", "отвал", "прием строительного мусора", "прием асфальтного боя", "прием бетона",
                        "приемка грунта", "пункт приема ОССиГ", "переработка боя", "прием асфальтного скола", "полигон"))
discovery_lock = asyncio.Lock()
dump_inflight = set()
monitor.db.execute("""CREATE TABLE IF NOT EXISTS dump_sites (
    key TEXT PRIMARY KEY, stamp REAL NOT NULL, materials TEXT NOT NULL,
    location TEXT NOT NULL, contact TEXT NOT NULL, link TEXT NOT NULL, notice TEXT NOT NULL
)""")
monitor.db.commit()
inflight_leads = set()


DIESEL_RUB_PER_L = float(
    os.getenv("DIESEL_RUB_PER_L", "85")
)

HOWO_BODY_M3 = float(
    os.getenv("HOWO_BODY_M3", "20")
)

# Пока это расчетное значение. Если знаешь реальный расход,
# задай HOWO_FUEL_L_PER_100KM через переменную окружения.
HOWO_FUEL_L_PER_100KM = float(
    os.getenv("HOWO_FUEL_L_PER_100KM", "40")
)

# Полная экономика HOWO.
# Зарплату водителя и лизинг именно этого HOWO нужно задать отдельно.
HOWO_DRIVER_MONTHLY_RUB = float(
    os.getenv("HOWO_DRIVER_MONTHLY_RUB", "200000")
)

HOWO_LEASE_MONTHLY_RUB = float(
    os.getenv("HOWO_LEASE_MONTHLY_RUB", "60000")
)

HOWO_WORK_DAYS_MONTH = float(
    os.getenv("HOWO_WORK_DAYS_MONTH", "26")
)

HOWO_REPAIR_RESERVE_PCT = float(
    os.getenv("HOWO_REPAIR_RESERVE_PCT", "10")
)

HOWO_TIRE_RUB_PER_KM = float(
    os.getenv("HOWO_TIRE_RUB_PER_KM", "5")
)

HOWO_OTHER_RUB_PER_TRIP = float(
    os.getenv("HOWO_OTHER_RUB_PER_TRIP", "0")
)

# Пороговая оценка рентабельности HOWO.
# Можно менять через переменные окружения без правки файла.
HOWO_GOOD_MARGIN_PCT = float(
    os.getenv("HOWO_GOOD_MARGIN_PCT", "25")
)

HOWO_BORDER_MARGIN_PCT = float(
    os.getenv("HOWO_BORDER_MARGIN_PCT", "10")
)

HOWO_MIN_PROFIT_TRIP_RUB = float(
    os.getenv("HOWO_MIN_PROFIT_TRIP_RUB", "3000")
)

LEADS_CSV_HEADERS = [
    "Дата",
    "Категория",
    "Приоритет",
    "Балл",
    "Тип заявки",
    "География",
    "Группа",
    "Username группы",
    "Телефон",
    "Telegram контакт",
    "Техника",
    "Работы",
    "Подряд",
    "Материалы",
    "Площадь",
    "Объем",
    "Цена/ставка",
    "Плечо км",
    "Ставка руб/м3",
    "Ставка руб/рейс",
    "Рейсов/день",
    "Кузов HOWO м3",
    "Расход л/100км",
    "Дизель руб/л",
    "Выручка/рейс",
    "Топливо л/рейс",
    "Топливо руб/рейс",
    "Остаток после топлива/рейс",
    "Выручка/день",
    "Топливо руб/день",
    "Остаток после топлива/день",
    "Зарплата водителя/день",
    "Лизинг HOWO/день",
    "Ремонтный резерв/рейс",
    "Резина/рейс",
    "Прочее/рейс",
    "Полная себестоимость/рейс",
    "Прибыль/рейс",
    "Полная себестоимость/день",
    "Прибыль/день",
    "Маржа %",
    "Оценка HOWO",
    "Причина оценки HOWO",
    "ID лида",
    "Ссылка",
    "Текст заявки",
    "Статус",
]


# ============================================================
# ПРИОРИТЕТНЫЙ СПИСОК TELEGRAM-ИСТОЧНИКОВ
# ============================================================
#
# FILTER v11 обрабатывает ВСЕ группы/каналы, которые видит Telegram-аккаунт.
#
# Источники ниже — наш дополнительный приоритетный список.
# Если аккаунт уже состоит в них, сообщения оттуда обрабатываются как обычно.
# Если аккаунт в них не состоит, Telethon сам читать их не сможет до вступления.
# Для публичных групп используем username.
# Для инвайт-групп без username используем название чата.
# ============================================================

PRIORITY_SOURCE_USERNAMES = {
    "spetstekhnika_arenda",
    "spetctechnika_arenda_uslugi",
    "spetstekhnika_moskva",
    "arenda_spechtekhniki",
    "arendaspecteh_stroika",
    "arenda_spetstekhniki_msk",
    "spectehnikfree",
    "spectehnika_msk_pro",
    "spectehnix",
    "zakazspecteh",
    "spectehnika_5",
    "goryachie_zakazy",
    "spec_tech_bot",
    "kotelniki_24",
    "kotelniki_24chat",
    "lytkarinoonline",
    "lytkarino_chat",
    "vsem_podryad",
    "vsempodryad",
    "samosvalinfo",
    "samosvalam_rabota",
    "stroiteli_moskva",
    "samosvval",
    "stroitelimsk5",
    "stroitelimsk3",
    "stroiteli_moscow",
    "samosval2",
    "podryadru",
    "tehzakaz",
    "stroitelimsk4",
    "stroycamoskva",
    "spec_tehnika24",
    "moskva_spectehnika_arenda",
    "arenda_spehtekhniki",
    "spectehnika_1",
    "spectechnikarent",
    "stroiteli_msk_1",
    "gksamolet",
    "arenda_spetstekhniky",
    "arenda_spectehniki1",
    "stroymaterialy_moskva",
    "myluber",
    "ramenskoe_tv",
    "rx_machine",
    "samosvalrussia",
    "stroitelimoscow",
    "samolet2021all",
    "zhukovskiyonline",
    "zhukovskiy_ramenskoe",
    "grad_zhukovskiy",
    "ugorodok",
    "vm_volkov",
    "moskva_spetstekhnika",
    "spectehnika_2",
}

# Инвайт-группы без стабильного username.
# Сравниваем по названию, если оно совпадает.
PRIORITY_SOURCE_TITLES = {
    "спецтехника и самосвалы + нерудка мо и рф",
    "спецтехника // аренда",
    "чат жкх лыткарино",
}


def normalize_source_name(value):
    return (value or "").strip().lower().replace("ё", "е")


def source_is_priority(chat):
    username = normalize_source_name(getattr(chat, "username", None)).lstrip("@")
    title = normalize_source_name(getattr(chat, "title", None))

    if username and username in PRIORITY_SOURCE_USERNAMES:
        return True

    if title and title in {
        normalize_source_name(x)
        for x in PRIORITY_SOURCE_TITLES
    }:
        return True

    return False


async def get_visible_priority_usernames():
    """Возвращает username источников из нашей базы, которые аккаунт уже видит."""
    visible = set()
    async for dialog in client.iter_dialogs():
        if not (dialog.is_group or dialog.is_channel):
            continue
        username = normalize_source_name(
            getattr(dialog.entity, "username", None)
        ).lstrip("@")
        if username and username in PRIORITY_SOURCE_USERNAMES:
            visible.add(username)
    return visible


async def auto_join_priority_sources():
    """
    Пытается вступить в недостающие ПУБЛИЧНЫЕ группы/каналы из
    PRIORITY_SOURCE_USERNAMES. Приватные источники без username автоматически
    не добавляются — для них нужна invite-ссылка или одобрение администратора.
    """
    result = {
        "joined": [],
        "already": [],
        "failed": [],
        "skipped": [],
    }

    if not AUTO_JOIN_PRIORITY_SOURCES:
        return result

    visible = await get_visible_priority_usernames()
    missing = sorted(PRIORITY_SOURCE_USERNAMES - visible)

    if not missing:
        return result

    attempts = 0

    for username in missing:
        if attempts >= AUTO_JOIN_MAX_PER_RUN:
            result["skipped"].extend(missing[missing.index(username):])
            break

        attempts += 1
        try:
            entity = await client.get_entity(username)
            await client(JoinChannelRequest(entity))
            result["joined"].append(username)
            print(f"✅ ВСТУПИЛИ: @{username}", flush=True)

        except UserAlreadyParticipantError:
            result["already"].append(username)

        except FloodWaitError as error:
            wait_seconds = int(getattr(error, "seconds", 0) or 0)
            result["failed"].append(
                (username, f"FloodWait {wait_seconds} сек")
            )
            print(
                f"⏳ TELEGRAM ОГРАНИЧИЛ ВСТУПЛЕНИЯ: ждать {wait_seconds} сек",
                flush=True,
            )
            # При FloodWait прекращаем попытки в этом запуске.
            remaining = missing[missing.index(username) + 1:]
            result["skipped"].extend(remaining)
            break

        except Exception as error:
            reason = str(error).replace("\n", " ")[:180]
            result["failed"].append((username, reason))
            print(
                f"⚠️ НЕ УДАЛОСЬ ВСТУПИТЬ В @{username}: {reason}",
                flush=True,
            )

        await asyncio.sleep(AUTO_JOIN_DELAY_SEC)

    return result


# ============================================================
# ГЕОГРАФИЯ
# ============================================================
#
# 1. ЗАЯВКИ ТОЛЬКО НА СПЕЦТЕХНИКУ / МАТЕРИАЛ:
#    только ЮВАО + наша ближайшая зона МО.
#
# 2. ЗАЯВКИ НА РАБОТЫ / ПОДРЯДЫ:
#    вся Москва + вся Московская область.
#
# 3. Если адрес не указан:
#    заявку не теряем.
# ============================================================

LOCAL_GEO_PATTERNS = {
    # Москва / ЮВАО
    "ЮВАО": [
        r"\bювао\b",
        r"юго[- ]восточн\w*\s+административн\w*\s+округ\w*",
    ],
    "Лефортово": [r"\bлефортов\w*\b"],
    "Нижегородский": [r"\bнижегородск\w*\b"],
    "Рязанский": [
        r"\bрязанск\w*\s+проспект\w*\b",
        r"\bрязанск\w*\s+район\w*\b",
        r"\bм\.?\s*рязанский\s+проспект\b",
    ],
    "Текстильщики": [r"\bтекстильщик\w*\b"],
    "Кузьминки": [r"\bкузьминк\w*\b"],
    "Выхино": [r"\bвыхин\w*\b"],
    "Жулебино": [r"\bжулебин\w*\b"],
    "Люблино": [r"\bлюблин\w*\b"],
    "Марьино": [r"\bмарьин\w*\b"],
    "Печатники": [r"\bпечатник\w*\b"],
    "Южнопортовый": [r"\bюжнопортов\w*\b"],
    "Капотня": [r"\bкапотн\w*\b"],
    "Некрасовка": [r"\bнекрасовк\w*\b"],

    # МО / наша зона
    "Люберцы": [r"\bлюберц\w*\b"],
    "Котельники": [r"\bкотельник\w*\b"],
    "Дзержинский": [
        r"\bг\.?\s*дзержинск\w*\b",
        r"\bгород\w*\s+дзержинск\w*\b",
        r"\bг\.?\s*о\.?\s*дзержинск\w*\b",
        r"\bгородск\w*\s+округ\w*\s+дзержинск\w*\b",
        r"\bдзержинский,\s*московск\w*\s+област\w*\b",
    ],
    "Островцы": [r"\bостровц\w*\b"],
    "Бронницы": [r"\bбронниц\w*\b"],
    "Софьино": [r"\bсофьин\w*\b"],
    "Лыткарино": [r"\bлыткарин\w*\b"],
    "Томилино": [r"\bтомилин\w*\b"],
    "Красково": [r"\bкрасков\w*\b"],
    "Марусино": [r"\bмарусин\w*\b"],
    "Малаховка": [r"\bмалаховк\w*\b"],
    "Октябрьский МО": [
        r"\bоктябрьск\w*\b.{0,40}\bлюбер",
        r"\bлюбер.{0,40}\bоктябрьск\w*\b",
    ],
    "Быково": [r"\bбыков\w*\b"],
    "Раменское": [r"\bраменск\w*\b"],
    "Жуковский": [
        r"\bг\.?\s*жуковск\w*\b",
        r"\bгород\w*\s+жуковск\w*\b",
        r"\bг\.?\s*о\.?\s*жуковск\w*\b",
        r"\bгородск\w*\s+округ\w*\s+жуковск\w*\b",
        r"\bжуковский,\s*московск\w*\s+област\w*\b",
    ],
}

MOSCOW_MO_PATTERNS = [
    r"\bмосква\b",
    r"\bмск\b",
    r"\bмосковск\w*\s+област\w*\b",
    r"\bподмосков\w*\b",

    r"\bбалаших\w*\b",
    r"\бреутов\w*\b",
    r"\bмытищ\w*\b",
    r"\bкоролев\w*\b",
    r"\bкоролёв\w*\b",
    r"\bкрасногорск\w*\b",
    r"\bхимк\w*\b",
    r"\bодинцов\w*\b",
    r"\bподольск\w*\b",
    r"\bдомодедов\w*\b",
    r"\bвидно\w*\b",
    r"\bногинск\w*\b",
    r"\bбогородск\w*\b",
    r"\bэлектростал\w*\b",
    r"\bпушкино\w*\b",
    r"\bщелков\w*\b",
    r"\bщёлков\w*\b",
    r"\bдолгопрудн\w*\b",
    r"\bлобн\w*\b",
    r"\bсолнечногорск\w*\b",
    r"\bистр\w*\b",
    r"\bчехов\w*\b",
    r"\bсерпухов\w*\b",
    r"\bступин\w*\b",
    r"\bколомн\w*\b",
    r"\bвоскресенск\w*\b",
    r"\bшатур\w*\b",
    r"\bегорьевск\w*\b",
    r"\bорехово[- ]зуев\w*\b",
    r"\bпавловск\w*\s+посад\w*\b",
    r"\bфрязин\w*\b",
    r"\bжелезнодорожн\w*\b",

    r"\bлюберц\w*\b",
    r"\bкотельник\w*\b",
    r"\bдзержинск\w*\b",
    r"\bлыткарин\w*\b",
    r"\bжуковск\w*\b",
    r"\bраменск\w*\b",
    r"\bбронниц\w*\b",
]

EXPLICIT_GEO_PATTERNS = [
    r"\bмосква\b",
    r"\bмосковск\w*\s+област\w*\b",
    r"\bг\.?\s*[а-яё-]{3,}",
    r"\bгород\w*\s+[а-яё-]{3,}",
    r"\bобласт\w*\b",
    r"\bрайон\w*\b",
    r"\bр-н\b",
    r"\bметро\s+[а-яё-]{3,}",
    r"\bм\.?\s+[а-яё-]{4,}",
    r"\bул\.?\s+[а-яё-]{3,}",
    r"\bулиц\w*\s+[а-яё-]{3,}",
    r"\bпроспект\w*\b",
    r"\bпр-т\b",
    r"\bшоссе\b",
    r"\bпос\.?\s*[а-яё-]{3,}",
    r"\bпос[её]лок\w*\s+[а-яё-]{3,}",
    r"\bдеревн\w*\s+[а-яё-]{3,}",
]


def normalize_text(text):
    return (text or "").lower().replace("ё", "е")


def find_pattern_labels(text, mapping):
    lower = normalize_text(text)
    found = []

    for label, patterns in mapping.items():
        for pattern in patterns:
            if re.search(pattern, lower, flags=re.IGNORECASE | re.DOTALL):
                found.append(label)
                break

    return list(dict.fromkeys(found))


def has_any_pattern(text, patterns):
    lower = normalize_text(text)
    return any(
        re.search(pattern, lower, flags=re.IGNORECASE | re.DOTALL)
        for pattern in patterns
    )


def analyze_geo_for_equipment(text):
    local_found = find_pattern_labels(text, LOCAL_GEO_PATTERNS)

    if local_found:
        return "allowed", local_found

    if has_any_pattern(text, EXPLICIT_GEO_PATTERNS):
        return "outside", []

    return "unknown", []


def analyze_geo_for_work(text):
    metro_found = moscow_metro(text)
    if metro_found:
        return "allowed", metro_found
    local_found = find_pattern_labels(text, LOCAL_GEO_PATTERNS)

    if local_found:
        return "allowed", local_found

    if has_any_pattern(text, MOSCOW_MO_PATTERNS):
        return "allowed", ["Москва / Московская область"]

    if has_any_pattern(text, EXPLICIT_GEO_PATTERNS):
        return "outside", []

    return "unknown", []


# ============================================================
# НАША ТЕХНИКА
# ============================================================

equipment_words = [
    "экскаватор-погрузчик",
    "экскаватор погрузчик",
    "jcb",
    "джсб",

    "мини-погрузчик",
    "мини погрузчик",
    "минипогрузчик",
    "бобкэт",
    "бобкат",
    "bobcat",

    "самосвал",
    "самосвалы",
    "самосвала",
    "самосвалов",
    "howo",
    "хово",
    "8x4",
    "8×4",
    "6x4",
    "6×4",
    "20 м3",
    "20 м³",

    "каток",
    "виброкаток",
    "дорожный каток",
]


# ============================================================
# РАБОТЫ / ПОДРЯДЫ
# ============================================================

work_words = [
    "асфальтирование",
    "укладка асфальта",
    "асфальтобетон",
    "асфальтобетонное покрытие",
    "аб покрытие",
    "дорожные работы",
    "строительство дороги",
    "строительство дорог",
    "ремонт дороги",
    "ремонт дорог",
    "ямочный ремонт",
    "внутриплощадочные дороги",
    "внутридворовые дороги",
    "парковка",
    "парковки",
    "стоянка",
    "стоянки",
    "площадка",
    "площадки",
    "тротуар",
    "тротуары",

    "благоустройство",
    "комплексное благоустройство",
    "благоустройство территории",
    "дворовая территория",
    "дворовые территории",

    "бордюр",
    "бордюры",
    "бортовой камень",
    "дорожный борт",
    "тротуарный борт",
    "устройство основания",
    "дорожная одежда",
    "подстилающий слой",
    "щебеночное основание",
    "щебёночное основание",
    "песчаное основание",
    "послойное уплотнение",
    "уплотнение",

    "земляные работы",
    "разработка грунта",
    "выемка грунта",
    "котлован",
    "котлованы",
    "траншея",
    "траншеи",
    "планировка",
    "планировка территории",
    "вертикальная планировка",
    "отсыпка",
    "обратная засыпка",
    "замена грунта",
    "вывоз грунта",
    "вывоз земли",

    "демонтаж асфальта",
    "демонтаж покрытия",
    "демонтаж покрытий",
    "строительный бой",
    "вывоз боя",
    "утилизация грунта",
    "прием грунта",
    "приём грунта",


]


contract_words = [
    "требуется подрядчик",
    "требуются подрядчики",
    "ищем подрядчика",
    "ищу подрядчика",
    "нужен подрядчик",
    "нужны подрядчики",
    "требуется бригада",
    "ищем бригаду",
    "можно приступать",
    "начало работ",
]



# ============================================================
# МАТЕРИАЛЫ
# ============================================================

material_words = [
    "песок",
    "песка",
    "щебень",
    "щебня",
    "грунт",
    "грунта",
    "чернозем",
    "чернозём",
    "пгс",
    "опгс",
    "щпс",
    "асфальт",
    "асфальтный скол",
    "асфальтовый скол",
    "асфальтная крошка",
    "асфальтовая крошка",
    "асфальтовый лом",
    "лом асфальта",
    "асфальтный срез",
    "асфальтовый срез",
    "бой бетона",
    "бетонный бой",
    "бой бетонный",
    "нерудка",
]


# ============================================================
# ПРИЗНАК ЗАЯВКИ
# ============================================================

request_words = [
    "нужен", "нужна", "нужно", "нужны", "надо",
    "необходим", "необходима", "необходимо", "необходимы",
    "требуется", "требуются",
    "ищу", "ищем", "ищет", "ищут",
    "кто может", "кто сможет", "кто есть", "есть кто",
    "возьму в аренду", "возьмем в аренду", "возьмём в аренду",
    "арендовать", "нужна техника", "нужна спецтехника",
    "нужен материал", "нужны материалы", "нужна доставка",
    "купить", "куплю", "купим", "приобрести",
    "заказать", "нужно заказать",
    "кто привезет", "кто привезёт", "кто доставит",
    "привезти", "доставить",
    "подрядчик", "подрядчики",
]



# ============================================================
# РЕКЛАМА / ВАКАНСИИ
# ============================================================

ad_exclude_words = [
    "помощь диспетчера",
    "по размещению рекламы",
    "размещение рекламы",
    "услуги спецтехники",
    "предлагаем спецтехнику",
    "предлагаю спецтехнику",
    "сдам в аренду",
    "сдаю в аренду",
    "сдаем в аренду",
    "сдаём в аренду",
    "сдам спецтехнику",
    "сдается техника",
    "сдаётся техника",
    "наша техника",
    "наш автопарк",
    "техника в наличии",
    "в наличии техника",
    "свободная техника",
    "свободна техника",
    "свободен экскаватор",
    "свободен погрузчик",
    "свободен самосвал",
    "есть свободная техника",
    "готовы выехать",
    "предоставим технику",
    "предоставляем технику",
    "оказываем услуги",
    "аренда спецтехники от",
    "предлагаем аренду",
    "вакансия",
    "ищу работу",
    "ищет работу",
    "машинист ищет работу",
    "водитель ищет работу",
    "резюме",
    "требуется машинист",
    "требуется водитель",
    "требуются рабочие",
    "требуется рабочий",
    "требуются сотрудники",
    "требуется сотрудник",
    "гражданство:",
    "фото паспорта",
    "выполняем асфальтирование",
    "выполняем благоустройство",
    "выполняем земляные работы",
    "предлагаем услуги",
    "предлагаю услуги",
    "наши услуги",
    "наша компания выполняет",
    "работаем по москве",
    "работаем по московской области",
    "цена от",
    "стоимость от",
    "заказывайте",
]

exclude_words = [
    "продам",
    "продаю",
    "продается",
    "продаётся",
    "вакансия",
    "ищу работу",
    "ищет работу",
    "резюме",
]

job_patterns = [
    r"\bтребует(?:ся|ются)\s+(?:\d+\s+)?рабоч",
    r"\bищем\s+(?:\d+\s+)?рабоч",
    r"\bнужн(?:ы|о|а|ен)\s+(?:\d+\s+)?рабоч",
    r"\bваканси",
    r"\bгражданство\s*:",
    r"\bфото\s+паспорта",
]


# ============================================================
# ЖЁСТКИЙ ФИЛЬТР МУСОРА / НЕ-КЛИЕНТСКИХ ПУБЛИКАЦИЙ
# ============================================================

# Тендеры, субподряды, закупки и конкурсные процедуры не присылаем.
blocked_procurement_patterns = [
    r"\bтендер\w*\b",
    r"\bаукцион\w*\b",
    r"\bгосзакуп\w*\b",
    r"\bзакупк\w*\b",
    r"\bконкурсн\w*\s+документац\w*\b",
    r"\bсубподряд\w*\b",
    r"\bгенподряд\w*\b",
    r"\bведомост\w*\s+об[ъь]ем\w*\b",
    r"(?<![а-яёa-z])вор(?![а-яёa-z])",
    r"\bзапрос\s+кп\b",
]

# Новости, отчеты и уже выполненные работы — не заявки.
news_completed_patterns = [
    r"\bадминистрац\w*\b.{0,120}\b(провел|провела|провели|сообщил|сообщила|сообщили)\w*\b",
    r"\b(отремонтировали|благоустроили|обустроили|построили|завершили|выполнили|провели)\b.{0,100}\b(работ|ремонт|дорог|двор|площадк|благоустрой)\w*\b",
    r"\bподвели\s+итоги\b",
    r"\bитоги\s+сезона\b",
    r"\bвстреч\w*\s+с\s+жител\w*\b",
]

# Явная реклама исполнителя/владельца техники.
provider_ad_patterns = [
    r"\b(выполняем|оказываем|предлагаем|предлагаю)\b.{0,80}\b(услуг|работ|асфальт|благоустрой|землян|спецтехник)\w*\b",
    r"\b(сдаю|сдаем|сдаём|сдам)\b.{0,60}\b(в\s+аренду|техник|экскаватор|самосвал|каток|погрузчик)\w*\b",
    r"\b(наш\w*\s+автопарк|техника\s+в\s+наличии|свободн\w*\s+техник)\b",
    r"\b(цена|стоимость)\s*[-—:]?\s*от\s+\d+",
]

# Демонтаж зданий сам по себе не наша заявка. Пропускаем его только при наличии
# земляных работ / вывоза / расчистки / последующего благоустройства.
demolition_building_patterns = [
    r"\bдемонтаж\w*\b.{0,80}\b(дом|здани|ангар|гараж|склад|сооружени)\w*\b",
    r"\bснос\w*\b.{0,80}\b(дом|здани|ангар|гараж|склад|сооружени)\w*\b",
]

demolition_allowed_context = [
    "земляные работы", "разработка грунта", "вывоз грунта", "вывоз земли",
    "вывоз строительного мусора", "погрузка", "расчистка территории",
    "подготовка участка", "благоустройство", "асфальтирование",
    "экскаватор-погрузчик", "экскаватор погрузчик",
]


def matches_any_regex(text, patterns):
    return any(re.search(p, text, flags=re.IGNORECASE | re.DOTALL) for p in patterns)

# ============================================================
# НЕНУЖНАЯ ТЕХНИКА
# ============================================================

unwanted_equipment_patterns = [
    r"\bмини[\s-]*экскаватор\w*\b",
    r"\bминиэкскаватор\w*\b",
    r"\bманипулятор\w*\b",
    r"\bавтокран\w*\b",
    r"\bбульдозер\w*\b",
    r"\bтрактор\w*\b",
    r"\bгрейдер\w*\b",
    r"\bавтовышк\w*\b",
    r"\bбашенн\w*\s+кран\w*\b",
    r"\bтрал\w*\b",
    r"\bдлинномер\w*\b",
    r"\bбуров\w*\b",
    r"\bассенизатор\w*\b",
    r"\bилосос\w*\b",
    r"\bбетононасос\w*\b",
    r"\bкомпрессор\w*\b",
]


# ============================================================
# ПОИСК СЛОВ
# ============================================================

def contains_word(text, word):
    text = text.lower()
    word = word.lower()

    if " " in word or "-" in word or "×" in word:
        return word in text

    pattern = r"(?<!\w)" + re.escape(word) + r"(?!\w)"
    return re.search(pattern, text, flags=re.IGNORECASE) is not None


def find_matches(text, words):
    found = []

    for word in words:
        if contains_word(text, word):
            found.append(word)

    return list(dict.fromkeys(found))


# ============================================================
# ТЕЛЕФОН — ОБЯЗАТЕЛЕН
# ============================================================

phone_pattern = re.compile(
    r"""
    (?:
        (?:\+7|8)
        [\s\-\(\)\.]*
        \d{3}
        [\s\-\(\)\.]*
        \d{3}
        [\s\-\(\)\.]*
        \d{2}
        [\s\-\(\)\.]*
        \d{2}
    )
    """,
    re.VERBOSE
)


def find_phone(text):
    match = phone_pattern.search(text)

    if not match:
        return None

    digits = re.sub(r"\D", "", match.group(0))

    if len(digits) == 11 and digits.startswith("8"):
        digits = "7" + digits[1:]

    if len(digits) != 11 or not digits.startswith("7"):
        return None

    return "+" + digits


# ============================================================
# ДОПОЛНИТЕЛЬНАЯ ЛОГИКА FILTER v11
# ============================================================

BIG_LEAD_WORDS = [
    "комплексное благоустройство", "благоустройство под ключ",
    "строительство дороги", "строительство дорог", "асфальтирование",
]


AREA_PATTERN = re.compile(r"\b(\d[\d\s]{1,8})\s*(м2|м²|кв\.?\s*м)\b", re.IGNORECASE)
VOLUME_PATTERN = re.compile(r"\b(\d[\d\s]{1,8})\s*(м3|м³|куб(?:ов|а)?)\b", re.IGNORECASE)
MONEY_PATTERN = re.compile(r"\b(\d[\d\s]{2,12})\s*(₽|руб\.?|р\.)\b", re.IGNORECASE)
USERNAME_PATTERN = re.compile(r"(?<!\w)@([A-Za-z0-9_]{5,32})")

def extract_first_number(pattern, text):
    match = pattern.search(text or "")
    return match.group(0) if match else None

def extract_telegram_contact(text):
    match = USERNAME_PATTERN.search(text or "")
    return "@" + match.group(1) if match else None

def detect_big_lead(text_lower):
    reasons = []
    for word in BIG_LEAD_WORDS:
        if word in text_lower:
            reasons.append(word)
    area = extract_first_number(AREA_PATTERN, text_lower)
    volume = extract_first_number(VOLUME_PATTERN, text_lower)
    if area:
        digits = re.sub(r"\D", "", area)
        if digits and int(digits) >= 1000:
            reasons.append(f"крупная площадь: {area}")
    if volume:
        digits = re.sub(r"\D", "", volume)
        if digits and int(digits) >= 500:
            reasons.append(f"крупный объем: {volume}")
    return bool(reasons), list(dict.fromkeys(reasons))

def categorize_lead(text_lower, classification):
    equipment_found = classification["equipment_found"]
    work_found = classification["work_found"]
    if any(x in text_lower for x in ["самосвал", "howo", "хово", "8x4", "8×4", "6x4", "6×4"]):
        return "🚛 HOWO / САМОСВАЛ"
    if any(x in text_lower for x in ["асфальт", "благоустройство", "бордюр", "дорог", "парков"]):
        return "🛣 АСФАЛЬТ / БЛАГОУСТРОЙСТВО"
    if any(x in text_lower for x in ["землян", "грунт", "котлован", "транше", "планиров", "отсып", "засып"]):
        return "🚜 ЗЕМЛЯНЫЕ РАБОТЫ"
    if equipment_found and not work_found:
        return "🚜 ТЕХНИКА"
    return "📋 ПОДХОДЯЩАЯ ЗАЯВКА"



# ============================================================
# HOWO: СТАВКА / ПЛЕЧО / РЕЙСЫ / ТАБЛИЦА
# ============================================================

SHOULDER_PATTERN = re.compile(
    r"\b(?:плечо|расстояние)\s*[:\-]?\s*(\d+(?:[.,]\d+)?)\s*км\b",
    re.IGNORECASE,
)

RATE_M3_PATTERN = re.compile(
    r"\b(\d[\d\s]*(?:[.,]\d+)?)\s*(?:₽|руб(?:\.|лей)?|р\.?)?\s*/?\s*(?:м3|м³|куб)\b",
    re.IGNORECASE,
)

RATE_TRIP_PATTERN = re.compile(
    r"\b(\d[\d\s]*(?:[.,]\d+)?)\s*(?:₽|руб(?:\.|лей)?|р\.?)?\s*/?\s*(?:рейс|рейса)\b",
    re.IGNORECASE,
)

TRIPS_PATTERN = re.compile(
    r"\b(\d{1,2})(?:\s*[-–]\s*(\d{1,2}))?\s*рейс(?:а|ов)?\b",
    re.IGNORECASE,
)


def _to_float(value):
    if value is None:
        return None

    cleaned = str(value).replace(" ", "").replace(",", ".")

    try:
        return float(cleaned)
    except ValueError:
        return None


def extract_howo_inputs(text):
    lower = normalize_text(text)

    shoulder_match = SHOULDER_PATTERN.search(lower)
    rate_m3_match = RATE_M3_PATTERN.search(lower)
    rate_trip_match = RATE_TRIP_PATTERN.search(lower)
    trips_match = TRIPS_PATTERN.search(lower)

    shoulder_km = (
        _to_float(shoulder_match.group(1))
        if shoulder_match
        else None
    )

    rate_m3 = (
        _to_float(rate_m3_match.group(1))
        if rate_m3_match
        else None
    )

    rate_trip = (
        _to_float(rate_trip_match.group(1))
        if rate_trip_match
        else None
    )

    trips_per_day = None

    if trips_match:
        first = _to_float(trips_match.group(1))
        second = _to_float(trips_match.group(2))

        if first is not None and second is not None:
            trips_per_day = (first + second) / 2
        else:
            trips_per_day = first

    return {
        "shoulder_km": shoulder_km,
        "rate_m3": rate_m3,
        "rate_trip": rate_trip,
        "trips_per_day": trips_per_day,
    }


def calculate_howo_economy(text):
    data = extract_howo_inputs(text)

    shoulder_km = data["shoulder_km"]
    rate_m3 = data["rate_m3"]
    rate_trip = data["rate_trip"]
    trips_per_day = data["trips_per_day"]

    revenue_trip = None

    if rate_m3 is not None:
        revenue_trip = rate_m3 * HOWO_BODY_M3
    elif rate_trip is not None:
        revenue_trip = rate_trip

    fuel_l_trip = None
    fuel_cost_trip = None
    after_fuel_trip = None

    if shoulder_km is not None:
        round_trip_km = shoulder_km * 2

        fuel_l_trip = (
            round_trip_km
            * HOWO_FUEL_L_PER_100KM
            / 100
        )

        fuel_cost_trip = fuel_l_trip * DIESEL_RUB_PER_L

        if revenue_trip is not None:
            after_fuel_trip = revenue_trip - fuel_cost_trip

    revenue_day = None
    fuel_cost_day = None
    after_fuel_day = None

    if trips_per_day is not None:
        if revenue_trip is not None:
            revenue_day = revenue_trip * trips_per_day

        if fuel_cost_trip is not None:
            fuel_cost_day = fuel_cost_trip * trips_per_day

        if after_fuel_trip is not None:
            after_fuel_day = after_fuel_trip * trips_per_day

    driver_day = (
        HOWO_DRIVER_MONTHLY_RUB / HOWO_WORK_DAYS_MONTH
        if HOWO_WORK_DAYS_MONTH > 0
        else 0
    )

    lease_day = (
        HOWO_LEASE_MONTHLY_RUB / HOWO_WORK_DAYS_MONTH
        if HOWO_WORK_DAYS_MONTH > 0
        else 0
    )

    repair_reserve_trip = None
    tire_cost_trip = None
    full_cost_trip = None
    profit_trip = None
    full_cost_day = None
    profit_day = None
    margin_pct = None

    if revenue_trip is not None:
        repair_reserve_trip = (
            revenue_trip * HOWO_REPAIR_RESERVE_PCT / 100
        )

    if shoulder_km is not None:
        round_trip_km = shoulder_km * 2
        tire_cost_trip = round_trip_km * HOWO_TIRE_RUB_PER_KM

    if trips_per_day and trips_per_day > 0:
        driver_per_trip = driver_day / trips_per_day
        lease_per_trip = lease_day / trips_per_day
    else:
        driver_per_trip = 0
        lease_per_trip = 0

    if (
        fuel_cost_trip is not None
        and repair_reserve_trip is not None
        and tire_cost_trip is not None
    ):
        full_cost_trip = (
            fuel_cost_trip
            + repair_reserve_trip
            + tire_cost_trip
            + HOWO_OTHER_RUB_PER_TRIP
            + driver_per_trip
            + lease_per_trip
        )

        if revenue_trip is not None:
            profit_trip = revenue_trip - full_cost_trip

            if revenue_trip > 0:
                margin_pct = profit_trip / revenue_trip * 100

    if trips_per_day and trips_per_day > 0 and full_cost_trip is not None:
        full_cost_day = full_cost_trip * trips_per_day

        if revenue_day is not None:
            profit_day = revenue_day - full_cost_day

    return {
        **data,
        "revenue_trip": revenue_trip,
        "fuel_l_trip": fuel_l_trip,
        "fuel_cost_trip": fuel_cost_trip,
        "after_fuel_trip": after_fuel_trip,
        "revenue_day": revenue_day,
        "fuel_cost_day": fuel_cost_day,
        "after_fuel_day": after_fuel_day,
        "driver_day": driver_day,
        "lease_day": lease_day,
        "repair_reserve_trip": repair_reserve_trip,
        "tire_cost_trip": tire_cost_trip,
        "other_cost_trip": HOWO_OTHER_RUB_PER_TRIP,
        "full_cost_trip": full_cost_trip,
        "profit_trip": profit_trip,
        "full_cost_day": full_cost_day,
        "profit_day": profit_day,
        "margin_pct": margin_pct,
    }


def format_money(value):
    if value is None:
        return "не рассчитано"

    return f"{value:,.0f}".replace(",", " ") + " ₽"


def format_number(value, suffix=""):
    if value is None:
        return "не указано"

    if float(value).is_integer():
        value_text = str(int(value))
    else:
        value_text = f"{value:.1f}"

    return value_text + suffix



def make_short_lead_id(text, phone, chat_name):
    raw = (
        (phone or "")
        + "|"
        + (chat_name or "")
        + "|"
        + normalize_lead_text(text)[:500]
    )

    return hashlib.sha256(
        raw.encode("utf-8")
    ).hexdigest()[:8].upper()


def build_auto_reply(category):
    if category == "🚛 HOWO / САМОСВАЛ":
        return (
            "Добрый день. По вашей заявке есть свой самосвал HOWO 20 м³. "
            "Готовы обсудить маршрут, плечо, материал, ставку, количество рейсов "
            "и график работы. Напишите адрес погрузки/выгрузки и условия оплаты."
        )

    if category == "🚜 ТЕХНИКА РЯДОМ":
        return (
            "Добрый день. По вашей заявке есть своя техника: "
            "экскаватор-погрузчик, мини-погрузчик, самосвал HOWO 20 м³ и каток 4 т. "
            "Подскажите точный адрес, объём работ, дату начала и количество смен."
        )

    if category in {
        "🛣 АСФАЛЬТ / БЛАГОУСТРОЙСТВО",
        "🏗 КРУПНЫЙ ПОДРЯД",
    }:
        return (
            "Добрый день. Готовы рассмотреть ваш объект по асфальтированию, "
            "благоустройству и земляным работам. Есть своя техника. "
            "Пришлите адрес, ВОР/объёмы, сроки, условия по материалам и оплате — "
            "подготовим расчёт и КП."
        )

    return (
        "Добрый день. Увидел вашу заявку. Есть своя техника. "
        "Подскажите адрес, объём, сроки и условия оплаты."
    )



def assess_howo_profitability(howo):
    """
    Оценка только по тем данным, которые удалось извлечь из заявки.
    Если не хватает плеча/ставки — просим уточнить, а не выдумываем.
    """
    profit_trip = howo.get("profit_trip")
    margin_pct = howo.get("margin_pct")

    if profit_trip is None or margin_pct is None:
        return {
            "label": "⚪ НУЖНО УТОЧНИТЬ",
            "reason": "не хватает ставки, плеча или количества рейсов для полного расчёта",
        }

    if (
        margin_pct >= HOWO_GOOD_MARGIN_PCT
        and profit_trip >= HOWO_MIN_PROFIT_TRIP_RUB
    ):
        return {
            "label": "🟢 ВЫГОДНО",
            "reason": (
                f"маржа {margin_pct:.1f}% и прибыль "
                f"{format_money(profit_trip)} за рейс"
            ),
        }

    if (
        margin_pct >= HOWO_BORDER_MARGIN_PCT
        and profit_trip > 0
    ):
        return {
            "label": "🟡 НА ГРАНИ",
            "reason": (
                f"маржа {margin_pct:.1f}% и прибыль "
                f"{format_money(profit_trip)} за рейс"
            ),
        }

    return {
        "label": "🔴 НЕВЫГОДНО",
        "reason": (
            f"маржа {margin_pct:.1f}% и прибыль "
            f"{format_money(profit_trip)} за рейс"
        ),
    }


def ensure_leads_csv():
    path = Path(LEADS_CSV_PATH)

    if path.parent != Path("."):
        path.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

    if path.exists() and path.stat().st_size > 0:
        return

    with path.open(
        "w",
        newline="",
        encoding="utf-8-sig",
    ) as file:
        writer = csv.DictWriter(
            file,
            fieldnames=LEADS_CSV_HEADERS,
            delimiter=";",
        )
        writer.writeheader()


def append_lead_to_csv(
    *,
    category,
    priority,
    score,
    lead_type,
    geo_line,
    chat_name,
    chat_username,
    phone,
    tg_contact,
    equipment_found,
    work_found,
    contract_found,
    material_found,
    text,
    message_link,
    howo,
    howo_assessment,
    lead_id,
):
    ensure_leads_csv()

    normalized = normalize_text(text)

    area = extract_first_number(
        AREA_PATTERN,
        normalized,
    )

    volume = extract_first_number(
        VOLUME_PATTERN,
        normalized,
    )

    price = extract_first_number(
        MONEY_PATTERN,
        normalized,
    )

    row = {
        "Дата": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "Категория": category,
        "Приоритет": priority,
        "Балл": score,
        "Тип заявки": lead_type,
        "География": geo_line,
        "Группа": chat_name,
        "Username группы": chat_username or "",
        "Телефон": phone or "",
        "Telegram контакт": tg_contact or "",
        "Техника": ", ".join(equipment_found),
        "Работы": ", ".join(work_found),
        "Подряд": ", ".join(contract_found),
        "Материалы": ", ".join(material_found),
        "Площадь": area or "",
        "Объем": volume or "",
        "Цена/ставка": price or "",
        "Плечо км": howo["shoulder_km"] or "",
        "Ставка руб/м3": howo["rate_m3"] or "",
        "Ставка руб/рейс": howo["rate_trip"] or "",
        "Рейсов/день": howo["trips_per_day"] or "",
        "Кузов HOWO м3": HOWO_BODY_M3,
        "Расход л/100км": HOWO_FUEL_L_PER_100KM,
        "Дизель руб/л": DIESEL_RUB_PER_L,
        "Выручка/рейс": howo["revenue_trip"] or "",
        "Топливо л/рейс": howo["fuel_l_trip"] or "",
        "Топливо руб/рейс": howo["fuel_cost_trip"] or "",
        "Остаток после топлива/рейс": howo["after_fuel_trip"] or "",
        "Выручка/день": howo["revenue_day"] or "",
        "Топливо руб/день": howo["fuel_cost_day"] or "",
        "Остаток после топлива/день": howo["after_fuel_day"] or "",
        "Зарплата водителя/день": howo["driver_day"] or "",
        "Лизинг HOWO/день": howo["lease_day"] or "",
        "Ремонтный резерв/рейс": howo["repair_reserve_trip"] or "",
        "Резина/рейс": howo["tire_cost_trip"] or "",
        "Прочее/рейс": howo["other_cost_trip"] or "",
        "Полная себестоимость/рейс": howo["full_cost_trip"] or "",
        "Прибыль/рейс": howo["profit_trip"] or "",
        "Полная себестоимость/день": howo["full_cost_day"] or "",
        "Прибыль/день": howo["profit_day"] or "",
        "Маржа %": howo["margin_pct"] or "",
        "Оценка HOWO": howo_assessment["label"],
        "Причина оценки HOWO": howo_assessment["reason"],
        "ID лида": lead_id,
        "Ссылка": message_link or "",
        "Текст заявки": text,
        "Статус": "Новый",
    }

    with Path(LEADS_CSV_PATH).open(
        "a",
        newline="",
        encoding="utf-8-sig",
    ) as file:
        writer = csv.DictWriter(
            file,
            fieldnames=LEADS_CSV_HEADERS,
            delimiter=";",
        )
        writer.writerow(row)


# ============================================================
# АНТИДУБЛЬ
# ============================================================

DUPLICATE_TTL = 24 * 60 * 60
seen_leads = {}


def normalize_lead_text(text):
    value = normalize_text(text)
    value = re.sub(r"https?://\S+", " ", value)
    value = re.sub(r"@\w+", " ", value)
    value = re.sub(r"[^a-zа-я0-9]+", " ", value, flags=re.IGNORECASE)
    value = re.sub(r"\s+", " ", value).strip()
    return value


def make_lead_key(text, phone):
    normalized = normalize_lead_text(text)
    raw_key = phone + "|" + normalized[:1000]
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def cleanup_seen_leads():
    now = time.time()

    expired = [
        key
        for key, created_at in seen_leads.items()
        if now - created_at > DUPLICATE_TTL
    ]

    for key in expired:
        seen_leads.pop(key, None)


def is_duplicate_lead(text, phone):
    cleanup_seen_leads()
    key = make_lead_key(text, phone)

    if key in seen_leads or key in inflight_leads or monitor.seen(key):
        return True, key

    return False, key


def remember_lead(key):
    seen_leads[key] = time.time()


# ============================================================
# КЛАССИФИКАЦИЯ
# ============================================================

def classify_lead(text_lower):
    equipment_found = find_matches(text_lower, equipment_words)
    work_found = find_matches(text_lower, work_words)
    contract_found = find_matches(text_lower, contract_words)
    material_found = find_matches(text_lower, material_words)

    is_work_lead = bool(work_found or contract_found)

    return {
        "equipment_found": equipment_found,
        "work_found": work_found,
        "contract_found": contract_found,
        "material_found": material_found,
        "is_work_lead": is_work_lead,
    }


def is_only_unwanted_equipment(text_lower, classification):
    if classification["equipment_found"]:
        return False

    if classification["work_found"] or classification["contract_found"]:
        return False

    if classification["material_found"]:
        return False

    return any(
        re.search(pattern, text_lower, flags=re.IGNORECASE)
        for pattern in unwanted_equipment_patterns
    )


# ============================================================
# ОЦЕНКА
# ============================================================

def calculate_score(text, classification, location_found, priority_source=False):
    score = 1

    equipment_found = classification["equipment_found"]
    work_found = classification["work_found"]
    material_found = classification["material_found"]

    # Явное намерение заказать / найти исполнителя — главный сигнал.
    if find_matches(text, request_words):
        score += 2

    if any(word in text for word in ["срочно", "сегодня", "прямо сейчас", "на сейчас", "в течение часа"]):
        score += 3
    elif any(word in text for word in ["завтра", "на завтра", "утром"]):
        score += 2

    if len(work_found) >= 3:
        score += 3
    elif work_found:
        score += 3

    if any(word in text for word in ["экскаватор-погрузчик", "экскаватор погрузчик", "jcb", "джсб"]):
        score += 4
    elif any(word in text for word in ["мини-погрузчик", "мини погрузчик", "минипогрузчик", "bobcat", "бобкэт", "бобкат", "самосвал", "каток"]):
        score += 3

    if material_found:
        score += 1
    if location_found:
        score += 1
    if priority_source:
        score += 1

    return min(score, 10)



# ============================================================
# ОТПРАВКА В БОТА
# ============================================================

# All matching leads are pushed to the same owner chat. Menu buttons are views only.
ALL_STREAM_MENU = (
    "🚜 SAK STROY — единая лента заявок\n\n"
    "✅ Все подходящие заявки приходят сюда автоматически, 24/7.\n"
    "🚛 Самосвал • 🚜 Экскаватор-погрузчик • Мини-погрузчик • Каток\n"
    "❄️ Уборка, погрузка и вывоз снега • Земляные и дорожные работы\n\n"
    "📋 Все заявки — последние 15 за 7 дней.\n"
    "♻️ Отвалы и приём — отдельные уведомления о площадках в ЮВАО и ближнем МО.\n"
    "📡 Группы — подключённые источники. /invites — очередь приглашений.\n"
    "🔍 Найти группы — поиск новых источников.\n"
    "📊 Статистика — результаты мониторинга.\n"
    "📢 Рассылка — ручная отправка рекламы в разрешённые группы.\n"
    "🏆 Тендеры — асфальтирование, благоустройство, ямочный ремонт; Москва и МО.\n"
    "🔐 Требуется проверка — группы с одобрением или капчей; проверяешь сам.\n"
    "🚫 Платные источники — исключённые каналы; /exclude @username — исключить источник.\n"
    "Ничего выбирать для получения уведомлений не нужно."
)
MENU_ALIASES = {
    "📋 Все заявки": "/all",
    "♻️ Отвалы и приём": "/dumps",
    "📡 Группы": "/active",
    "🔍 Найти группы": "/discover",
    "📊 Статистика": "/stats",
    "🔐 Требуется проверка": "/verify",
    "🚫 Платные источники": "/paid",
    "⚙️ Настройки": "/settings",
    "🏠 Меню": "/menu",
}


def tender_bot_api(method, params):
    # Only the existing owner chat is used; do not log token or response body.
    url=f"https://api.telegram.org/bot{bot_token}/{method}"
    try:
        req=urllib.request.Request(url,data=urllib.parse.urlencode(params).encode("utf-8"))
        with urllib.request.urlopen(req,timeout=20) as response:
            return bool(json.loads(response.read()).get("ok"))
    except urllib.error.HTTPError as error:
        if method=="editMessageText" and error.code==400:
            try:
                if "message is not modified" in error.read().decode("utf-8").lower():
                    return True
            except Exception:
                pass
        print("TENDER BOT HTTP:",error.code,flush=True)
        return False
    except Exception as error:
        print("TENDER BOT ERROR:",type(error).__name__,flush=True)
        return False


def tender_catalog_view(body,keyboard,message_id=None):
    params={"chat_id":bot_chat_id,"text":body,"disable_web_page_preview":"true",
            "reply_markup":json.dumps({"inline_keyboard":keyboard},ensure_ascii=False)}
    if message_id is not None:
        params["message_id"]=message_id
        return tender_bot_api("editMessageText",params)
    return tender_bot_api("sendMessage",params)


def send_bot_part(message, menu=False):
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"

    data = urllib.parse.urlencode({
        "chat_id": bot_chat_id,
        "text": message,
        "disable_web_page_preview": "true",
        **({"reply_markup": json.dumps({"keyboard": [
            [{"text": "📋 Все заявки"}],
            [{"text": "📢 Рассылка"}, {"text": "🏆 Тендеры"}],
            [{"text": "♻️ Отвалы и приём"}],
            [{"text": "📡 Группы"}, {"text": "🔍 Найти группы"}],
            [{"text": "🔐 Требуется проверка"}, {"text": "🚫 Платные источники"}],
            [{"text": "📊 Статистика"}, {"text": "⚙️ Настройки"}],
        ], "resize_keyboard": True}, ensure_ascii=False)} if menu else {}),
    }).encode("utf-8")

    request = urllib.request.Request(url, data=data)

    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            response.read()

        print("✅ Telegram: сообщение отправлено", flush=True)
        return True

    except urllib.error.HTTPError as error:
        try:
            body = error.read().decode("utf-8")
        except Exception:
            body = ""

        print(
            "❌ TELEGRAM HTTP ERROR:",
            error.code,
            body,
            flush=True,
        )

        return False

    except Exception as error:
        print(
            "❌ TELEGRAM ERROR:",
            repr(error),
            flush=True,
        )

        return False


def split_message(text, max_length=3800):
    if len(text) <= max_length:
        return [text]

    parts = []
    remaining = text

    while remaining:
        if len(remaining) <= max_length:
            parts.append(remaining)
            break

        cut = remaining.rfind("\n", 0, max_length)

        if cut < 1000:
            cut = max_length

        parts.append(remaining[:cut])
        remaining = remaining[cut:].lstrip()

    return parts


def send_to_bot(message):
    parts = split_message(message)

    for index, part in enumerate(parts, start=1):
        if len(parts) > 1:
            part = f"Часть {index}/{len(parts)}\n\n" + part

        if not send_bot_part(part):
            return False

    return True



# ============================================================
# MINI CRM: СТАТУСЫ ЛИДОВ ЧЕРЕЗ КОМАНДЫ БОТУ
# ============================================================

CRM_STATUS_MAP = {
    "called": "Позвонил",
    "wait": "Жду ответ",
    "calc": "Считаю",
    "kp": "Отправил КП",
    "work": "В работе",
    "refuse": "Отказ",
}


def update_lead_status(lead_id, new_status):
    path = Path(LEADS_CSV_PATH)

    if not path.exists():
        return False, "Таблица лидов ещё не создана."

    with path.open(
        "r",
        newline="",
        encoding="utf-8-sig",
    ) as file:
        reader = csv.DictReader(
            file,
            delimiter=";",
        )
        rows = list(reader)
        fieldnames = reader.fieldnames or LEADS_CSV_HEADERS

    found = False

    for row in rows:
        if (
            row.get("ID лида", "")
            .strip()
            .upper()
            == lead_id.strip().upper()
        ):
            row["Статус"] = new_status
            found = True
            break

    if not found:
        return False, f"Лид {lead_id} не найден."

    with path.open(
        "w",
        newline="",
        encoding="utf-8-sig",
    ) as file:
        writer = csv.DictWriter(
            file,
            fieldnames=fieldnames,
            delimiter=";",
        )
        writer.writeheader()
        writer.writerows(rows)

    return True, f"{lead_id}: статус → {new_status}"


def get_bot_updates(offset=None):
    url = f"https://api.telegram.org/bot{bot_token}/getUpdates"

    params = {
        "timeout": 20,
        "allowed_updates": '["message","callback_query"]',
    }

    if offset is not None:
        params["offset"] = offset

    full_url = url + "?" + urllib.parse.urlencode(params)

    try:
        with urllib.request.urlopen(
            full_url,
            timeout=30,
        ) as response:
            data = json.loads(
                response.read().decode("utf-8")
            )

        if not data.get("ok"):
            return []

        return data.get("result", [])

    except Exception as error:
        print(
            "⚠️ CRM getUpdates:",
            repr(error),
            flush=True,
        )
        return []


# Paid lead aggregators are not customer contacts. Keep mixed discussion groups.
PAYWALL_CONTACT = re.compile(
    r"(?:контакт\w*|телефон\w*|номер\w*|данные\s+заказчик\w*)\s*(?:заказчик\w*|клиент\w*)?\s*[:—-]?\s*(?:скрыт\w*|закрыт\w*|недоступ\w*|доступ\w*\s+(?:после|только|по\s+подписк\w*))"
    r"|(?:открыть|получить|узнать|показать|посмотреть|смотреть|купить|разблокировать)\s+(?:прямые\s+)?(?:контакт\w*|телефон\w*|номер\w*)"
    r"|(?:оплат\w*|куп\w*|оформ\w*|подпис\w*|тариф\w*|премиум|premium|vip)\s*.{0,85}(?:доступ\w*\s+к\s+(?:контакт\w*|заявк\w*)|(?:контакт\w*|телефон\w*)\s+заказчик\w*)"
    r"|(?:контакт\w*|телефон\w*)\s*.{0,65}(?:после\s+оплат\w*|по\s+подписк\w*|платн\w*\s+доступ|в\s+платн\w*\s+бот\w*)"
    r"|(?:полная\s+заявка|полный\s+текст|связь\s+с\s+заказчик\w*)\s*.{0,65}(?:в\s+бот\w*|по\s+подписк\w*|после\s+оплат\w*)",
    re.I | re.S,
)
PAID_SOURCE_TITLE = re.compile(r"(?:платн\w+\s+(?:заявк\w*|доступ\w*|подписк\w*)|заявк\w*\s+(?:по\s+подписк\w*|за\s+деньги)|контакт\w*\s+за\s+плат\w*)", re.I)


# Owner confirmed this source sells access to the customer's phone.
OWNER_EXCLUDED_SOURCE = "arendaspecteh_stroika"
OWNER_EXCLUDED_CHAT_ID = "-1002411468177"


def excluded_source(name):
    name = (name or "").lower().lstrip("@")
    return name == OWNER_EXCLUDED_SOURCE or bool(name and monitor.db.execute(
        "SELECT 1 FROM source_review WHERE username=? AND kind='paid'", (name,)
    ).fetchone())


def source_paid(name, title):
    return excluded_source(name) or bool(PAID_SOURCE_TITLE.search(title or ""))


def direct_contact(text, source_username=None):
    """Only explicit contact mentions, not an aggregator's @bot or channel handle."""
    source = (source_username or "").lower().lstrip("@")
    for match in re.finditer(r"(?<!\w)@([A-Za-z0-9_]{5,32})|(?:https?://)?t\.me/([A-Za-z0-9_]{5,32})(?![\w/])", text or "", re.I):
        name = match.group(1) or match.group(2)
        low = name.lower()
        if low.endswith("bot") or low == source or low in {"joinchat", "telegram", "share", "iv"}:
            continue
        before = (text or "")[max(0, match.start()-90):match.start()]
        if re.search(r"(?:канал|подпис|реклам|админ|поддержк|support|менеджер\s+канала)", before, re.I):
            continue
        if re.search(r"(?:контакт|заказчик|связ|писать|пишите|написать|личк|личн|обращ|звон|диспетчер)", before, re.I):
            return "@" + name
    return None


# Disposal/recycling facilities are a distinct feed, not transport orders.
DUMP_MATERIALS = {
    "Грунт": r"\b(?:грунт\w*|земл[яюеи]\b|суглин\w*|глин[аыуеой]\b|пескогрунт\w*)",
    "Строительный мусор": r"\b(?:строительн\w*\s+(?:мусор\w*|отход\w*)|строймусор\w*|стро[йи][\s-]*отход\w*|мусор\w*|отход\w*)",
    "Асфальтный бой": r"\b(?:асфальт\w*|асфальтобо\w*|асфальтн\w*\s+скол\w*|фрезерат\w*)",
    "Строительный бой / ОССиГ (вид уточнить)": r"\b(?:бой\b|боя\b|оссиг\b|осс\b|стройлом\w*|строительн\w*\s+лом\w*|инертн\w*\s+отход\w*)",
    "Бетонный / кирпичный бой": r"\b(?:бетон\w*|железобетон\w*|кирпич\w*|жби|бой\s+бетона|бой\s+кирпича)\b",
}
DUMP_RECEIVE_STRONG = re.compile(
    r"\b(?:принима[еюя]\w*|примем|приму|берем|беру|возьмем|возьму|закупаем|куплю|покупаем)\b.{0,90}\b(?:грунт\w*|глин\w*|суглин\w*|пескогрунт\w*|бой\b|боя\b|бетон\w*|кирпич\w*|мусор\w*|отход\w*|асфальт\w*|оссиг\b|фрезерат\w*)"
    r"|\b(?:прием|приемка|приемный\s+пункт|пункт\s+приема|площадка\s+приема)\s+(?:грунт\w*|глин\w*|суглин\w*|пескогрунт\w*|бой\b|боя\b|бетон\w*|кирпич\w*|мусор\w*|отход\w*|асфальт\w*|оссиг\b|строительн\w*)"
    r"|\b(?:отвал\w*|полигон\w*|площадк\w*)\s*(?:открыт\w*|работает|работаем|24/7|круглосуточно)"
    r"|\b(?:грунт\w*|бой\b|боя\b|бетон\w*|кирпич\w*|асфальт\w*|мусор\w*)\s+(?:принимаем|принимается|примем|приму|берем)\b",
    re.I | re.S,
)
DUMP_QUESTION = re.compile(r"(?:\?|^|\n)\s*(?:где|куда|кто|подскажите|посоветуйте|ищу|ищем|нужен|нужна)\b.{0,75}\b(?:отвал\w*|полигон\w*|приемк\w*|принима\w*|примет|сдать|вывезти)\b", re.I)
DUMP_ACCEPT = re.compile(r"\b(?:принима[еюя]\w*|прием\w*|принимается|примем|приму|принять|принимает)\b|\b(?:отвал\w*|полигон\w*|площадк\w*\s+(?:приема|утилизац\w*|переработк\w*))\b", re.I)
DUMP_REQUEST = re.compile(r"\b(?:ищ\w*|нуж\w*|треб\w*|подскаж\w*|посовет\w*|где|куда|кто)\s*.{0,55}\b(?:отвал\w*|полигон\w*|прием\w*|приня\w*|принима\w*|сдат\w*|вывез\w*|скинут\w*|слит\w*)\b|\b(?:вывозим|вывезем|вывожу|вывезу|продам|продаем|продаю|доставим|отдам|отдаем)\b", re.I | re.S)
DUMP_CLOSED = re.compile(r"\b(?:не\s+принима\w*|прием\s+(?:закрыт\w*|остановлен\w*|приостановлен\w*)|отвал\s+закрыт\w*|полигон\s+закрыт\w*|нелегальн\w*|без\s+(?:документ\w*|разрешени\w*|лицензи\w*)|несанкционированн\w*)\b", re.I)
DUMP_OFFER = re.compile(r"\b(?:принима[еюя]\w*|примем|приму)\b|\bприем\s+(?:грунт\w*|строительн\w*|мусор\w*|отход\w*|асфальт\w*|бетон\w*|боя\b)|\b(?:отвал\w*|полигон\w*)\s*(?:открыт\w*|работает|работаем|круглосуточно|24/7|[:—-])", re.I)
DUMP_EXTRA_GEO = {
    "Жуковский": [r"\bжуковск(?:ий|ом|ого|ому)\b"],
    "Дзержинский": [r"\bдзержинск(?:ий|ом|ого|ому)\b"],
    "Островцы": [r"\b(?:островц|остравц)\w*\b"],
    "Михнево (Люберцы)": [r"\bмихнев\w*\b.{0,45}\bлюберц\w*\b"],
    "Молоково": [r"\bмолоков\w*\b"],
    "Чулково": [r"\bчулков\w*\b"],
    "Мячково": [r"\bмячков\w*\b"],
    "Новорязанское шоссе": [r"\bноворязанск\w*\s+(?:шоссе|ш\b)"],
    "Октябрьский (МО, уточнить)": [r"\bоктябрьск\w*\b.{0,50}\b(?:мо|московск\w*\s+обл\w*)\b"],
}
DUMP_SOURCE = re.compile(r"\b(?:отвал\w*|полигон\w*|стро[йи][\s-]*мусор\w*|асфальтобо\w*|утилизац\w*|переработк\w*|прием\w*\s+(?:грунт\w*|отход\w*|асфальт\w*|бетон\w*|мусор\w*))\b", re.I)


def matching_source_title(title):
    normalized = normalize_text(title)
    return bool(SOURCE_NAME.search(title or "") or DUMP_SOURCE.search(normalized)
                or re.search(r"вторичк|\bбой\b|карьер|перевалк|оссиг|стройотход|профсоюз\s+msk|асфальтирован|дорожн\w*\s+(?:работ|строительств)|ямочн\w*\s+ремонт", normalized, re.I))


def classify_dump(text):
    lower = normalize_text(text)
    if dump_rejection(lower) or lead_rejection(lower):
        return None
    materials = [name for name, pattern in DUMP_MATERIALS.items() if re.search(pattern, lower, re.I)]
    strong = bool(DUMP_RECEIVE_STRONG.search(lower))
    if not materials:
        return None
    if DUMP_CLOSED.search(lower):
        return None
    if DUMP_QUESTION.search(lower):
        return None
    if not strong and (not DUMP_ACCEPT.search(lower) or DUMP_REQUEST.search(lower)):
        return None
    if not strong and not DUMP_OFFER.search(lower) and not re.search(r"\b(?:отвал\w*|полигон\w*|площадк\w*)\b", lower):
        return None
    if OUTSIDE.search(lower):
        return None
    location = list(dict.fromkeys(find_pattern_labels(lower, LOCAL_GEO_PATTERNS) + find_pattern_labels(lower, DUMP_EXTRA_GEO)))
    if not location:
        # General Moscow/MO offers are potential locations only, not verified local sites.
        # Exclude named distant districts/towns; do not assume the source title is the site address.
        if not strong or not re.search(r"\b(?:москва|москве|мск|мо|подмосков\w*|московск\w*\s+област\w*)\b", lower):
            return None
        if re.search(r"\b(?:зеленоград\w*|химк\w*|солнечногор\w*|истрин\w*|истра|одинцов\w*|красногор\w*|дмитров\w*|лобн\w*|долгопруд\w*|клин\w*|пушкин\w*|королев\w*|мытищ\w*|щелков\w*|ногин\w*|электростал\w*|подольск\w*|чехов\w*|серпухов\w*|домодедов\w*|наро[- ]фомин\w*|красн\w*\s+пахр\w*)\b", lower):
            return None
        location = ["Москва / МО — точный район не указан, уточнить ЮВАО"]
    return materials, location


def dump_history_text():
    rows = monitor.db.execute("SELECT notice FROM dump_sites ORDER BY stamp DESC LIMIT 10").fetchall()
    return "♻️ ОТВАЛЫ / ПРИЁМ — последние 10 объявлений\n\n" + ("\n\n──────────\n\n".join(r["notice"] for r in rows) or "Пока нет подходящих объявлений. Поиск работает автоматически.")


async def notify_dump(event, text, chat_name, chat_username, username, original_person, phone, explicit_contact):
    result = classify_dump(text)
    if not result:
        return False
    print(f"DUMP_MATCH source={event.chat_id}", flush=True)
    materials, location = result
    source_id = str(event.chat_id)
    link = f"https://t.me/{chat_username}/{event.id}" if chat_username else (
        f"https://t.me/c/{source_id[4:]}/{event.id}" if source_id.startswith("-100") else "")
    contact = phone or explicit_contact or ("@" + username if original_person and username else "")
    if not contact and not (original_person and link):
        return True
    key = "dump:" + make_lead_key(text, phone or explicit_contact or "")
    old = monitor.db.execute("SELECT 1 FROM dump_sites WHERE key=? AND stamp>?", (key, time.time()-86400)).fetchone()
    if old or key in dump_inflight:
        return True
    dump_inflight.add(key)
    try:
        # Keep the original conditions verbatim rather than mistaking a transport rate for disposal price.
        rate = re.search(r"(?:\bбесплатно\b|\bбез\s+оплат\w*\b|\b\d[\d ]{0,8}\s*(?:₽|руб\.?|р\.)\s*(?:[/]\s*(?:м[³3]|т\b|тонн\w*|машин\w*|рейс\w*)|за\s+(?:м[³3]|тонн\w*|машин\w*|рейс\w*))?)", text, re.I)
        notice = (
            "♻️ ОТВАЛ / ПЛОЩАДКА ПРИЁМА\n"
            f"📍 Район: {', '.join(location)}\n"
            f"{address_map_lines(text)}"
            f"🧱 Материалы: {', '.join(materials)}\n"
            f"💰 Указанная цена/условие: {rate.group(0) if rate else 'уточнить у площадки'}\n"
            f"📞 Контакт: {contact or 'ответить автору в исходной группе'}\n"
            f"📢 Источник: {chat_name}\n"
            "⚠️ Право на приём этого вида отходов и документы не проверены. Уточнить до рейса.\n\n"
            f"📝 Объявление:\n{text[:2400]}\n"
            + (f"\n🔗 {link}" if link else "")
        )
        if await asyncio.to_thread(send_to_bot, notice):
            with monitor.db:
                monitor.db.execute("INSERT OR REPLACE INTO dump_sites VALUES(?,?,?,?,?,?,?)",
                    (key, time.time(), ", ".join(materials), ", ".join(location), contact, link, notice))
            print(f"DUMP_SENT source={source_id}", flush=True)
        return True
    finally:
        dump_inflight.discard(key)


def paid_gate(text, markup):
    chunks = [text or ""]
    for row in getattr(markup, "rows", []) or []:
        for button in getattr(row, "buttons", []) or []:
            chunks.append(getattr(button, "text", "") or "")
    return bool(PAYWALL_CONTACT.search("\n".join(chunks)))


async def refresh_inventory():
    rows = []
    async for dialog in client.iter_dialogs():
        if dialog.is_group or dialog.is_channel:
            name = getattr(dialog.entity, "username", None)
            title = dialog.name or "Без названия"
            if str(dialog.id) == OWNER_EXCLUDED_CHAT_ID or source_paid(name, title):
                if name:
                    review_source(name, title, "paid", "Платный источник: скрытые контакты")
                continue
            rows.append((dialog.id, title, name))
    monitor.inventory(rows)
    return len(rows)


def review_source(name, title, kind, reason):
    name = (name or "").lower().lstrip("@")
    if not USERNAME.fullmatch(name):
        return
    with monitor.db:
        monitor.db.execute("""INSERT INTO source_review VALUES(?,?,?,?,?)
            ON CONFLICT(username) DO UPDATE SET title=excluded.title, kind=excluded.kind,
            reason=excluded.reason, stamp=excluded.stamp""", (name, title[:160], kind, reason[:240], time.time()))


def review_text(page=1):
    rows = monitor.db.execute("""SELECT * FROM source_review WHERE kind IN ('approval','captcha')
        AND NOT (kind='approval' AND EXISTS (SELECT 1 FROM sources s
        WHERE s.username=source_review.username AND s.visible=1))
        ORDER BY stamp DESC LIMIT 20 OFFSET ?""", ((page-1)*20,)).fetchall()
    lines = ["🔐 Группы, требующие ручной проверки"]
    if not rows:
        lines.append("На этой странице нет групп с известной проверкой.")
    for row in rows:
        lines.append(f"• {row['title']} — {row['reason']}\nhttps://t.me/{row['username']}")
    lines.append(f"/verify {page+1} — следующая страница\n/verified @username — отметить проверку пройденной.")
    return "\n\n".join(lines)


def available_count():
    return monitor.db.execute("SELECT COUNT(*) FROM sources WHERE visible=1").fetchone()[0]


def expansion_text():
    total = available_count()
    pending = monitor.db.execute("""SELECT COUNT(*) FROM source_review WHERE kind IN ('approval','captcha')
        AND NOT (kind='approval' AND EXISTS (SELECT 1 FROM sources s
        WHERE s.username=source_review.username AND s.visible=1))""").fetchone()[0]
    candidates = monitor.db.execute("""SELECT COUNT(*) FROM candidates c WHERE NOT EXISTS(
        SELECT 1 FROM sources s WHERE s.username=c.username AND s.visible=1)
        AND NOT EXISTS(SELECT 1 FROM source_review r WHERE r.username=c.username)""").fetchone()[0]
    blocked = monitor.setting("expand_blocked", "")
    return (f"📡 Доступные источники: {total}/{SOURCE_TARGET}\n"
            f"Кандидаты на проверку: {candidates}\n🔐 Ручная проверка: {pending}\n"
            + (f"Автоподключение остановлено: {blocked}" if blocked else
               ("Цель по числу доступных источников достигнута." if total >= SOURCE_TARGET else "Пополнение базы включено; учитываются ограничения Telegram.")))


def pending_candidates(page=1):
    rows = monitor.db.execute("""SELECT c.* FROM candidates c WHERE NOT EXISTS(
        SELECT 1 FROM sources s WHERE s.username=c.username AND s.visible=1)
        AND NOT EXISTS(SELECT 1 FROM source_review r WHERE r.username=c.username)
        ORDER BY c.added DESC LIMIT 20 OFFSET ?""", ((page-1)*20,)).fetchall()
    return expansion_text() + "\n\n" + "\n".join(f"• {r['title']} — https://t.me/{r['username']}" for r in rows) + f"\n/groups {page+1} — далее; /verify — ручная проверка."


# Explicit owner-supplied invitations; access tokens are stored only in Railway.
# No history crawl, payment, approval bypass or posting is performed.
INVITE_ENV="OWNER_MONITOR_INVITES"
INVITE_RESTRICTED=re.compile(r"(?:запрещ\w*|нельзя|не\s+разреш\w*).{0,70}(?:бот\w*|мониторинг\w*|пересыл\w*|копирован\w*|сбор\s+данных)|(?:бот\w*|мониторинг\w*|пересыл\w*|копирован\w*).{0,50}(?:запрещ\w*|нельзя)|платн\w*\s+(?:вступлен\w*|доступ\w*|подписк\w*)",re.I|re.S)

def owner_invites():
    try:
        raw=json.loads(os.getenv(INVITE_ENV,"[]"))
        if not isinstance(raw,list) or len(raw)>100:
            return {}
        result={}
        for pair in raw:
            if not isinstance(pair,list) or len(pair)!=2:
                continue
            label,token=pair
            if not isinstance(label,str) or not isinstance(token,str) or not re.fullmatch(r"[A-Za-z0-9_-]{10,100}",token):
                continue
            key=hashlib.sha256(token.encode()).hexdigest()
            result[key]=(label[:100],token)
        return result
    except (ValueError,TypeError):
        return {}

def invite_queue_init():
    with monitor.db:
        monitor.db.execute("""CREATE TABLE IF NOT EXISTS owner_invites (
            key TEXT PRIMARY KEY, label TEXT NOT NULL, state TEXT NOT NULL, reason TEXT NOT NULL)""")
        for key,(label,token) in owner_invites().items():
            monitor.db.execute("INSERT OR IGNORE INTO owner_invites VALUES(?,?,?,?)",(key,label,"pending",""))
        # Interrupted attempts require review instead of blindly trying again.
        monitor.db.execute("UPDATE owner_invites SET state='manual',reason='Прервано: проверь членство вручную' WHERE state='checking'")

def linked_monitor_account():
    if MONITOR_ACCOUNT_ID is None or str(MONITOR_ACCOUNT_ID)==str(bot_chat_id):
        return False
    path=DATA_DIR / "account_ads.sqlite3"
    if not path.is_file():
        return False
    try:
        with sqlite3.connect(f"file:{path}?mode=ro",uri=True,timeout=3) as db:
            row=db.execute("SELECT session_id FROM account_binding WHERE owner_id=?",(str(bot_chat_id),)).fetchone()
        return bool(row and row[0]==str(MONITOR_ACCOUNT_ID))
    except sqlite3.Error:
        return False

def invite_state(key,state,reason=""):
    with monitor.db:
        monitor.db.execute("UPDATE owner_invites SET state=?,reason=? WHERE key=?",(state,reason[:160],key))

def invite_status(page=1):
    rows=monitor.db.execute("SELECT label,state,reason FROM owner_invites ORDER BY rowid").fetchall()
    labels={"pending":"В очереди","checking":"Проверяется","joined":"Вступили","already":"Уже участник","manual":"Вручную","skipped":"Пропущено"}
    counts={state:sum(r["state"]==state for r in rows) for state in labels}
    header="📡 Приглашения владельца: "+str(len(rows))+"\n"+"\n".join(f"{label}: {counts[state]}" for state,label in labels.items())
    if not linked_monitor_account():
        header+="\n⚠️ Второй аккаунт не подтверждён: /account_pair"
    if monitor.setting("invite_paused")=="1":
        header+="\nОчередь на паузе."
    if monitor.setting("expand_blocked"):
        header+="\nВступление остановлено ограничением Telegram."
    page=max(1,min(page,max(1,(len(rows)+11)//12)))
    body="\n".join(f"• {r['label']} — {labels.get(r['state'],r['state'])}"+(f" ({r['reason']})" if r["reason"] else "") for r in rows[(page-1)*12:page*12])
    return header+"\n\n"+body+f"\n\n/invites {page+1} — далее\n/invite_pause — пауза · /invite_resume — продолжить"

async def process_owner_invites():
    # Share the existing public expansion budget and all existing cooldowns.
    async with discovery_lock:
        if not linked_monitor_account() or monitor.setting("invite_paused")=="1" or monitor.setting("expand_blocked",""):
            return
        now=time.time()
        if now<max(float(monitor.setting(k,"0")) for k in ("expand_next","join_not_before","api_not_before")):
            return
        links=owner_invites()
        row=next((r for r in monitor.db.execute("SELECT key,label FROM owner_invites WHERE state='pending' ORDER BY rowid") if r["key"] in links),None)
        if not row:
            return
        key=row["key"]
        token=links[key][1]
        monitor.set_setting("expand_next",now+EXPAND_INTERVAL)
        invite_state(key,"checking")
        try:
            preview=await client(CheckChatInviteRequest(token),flood_sleep_threshold=0)
            if isinstance(preview,ChatInviteAlready):
                invite_state(key,"already")
                return
            if not isinstance(preview,ChatInvite):
                invite_state(key,"manual","Тип приглашения требует проверки")
                return
            title=getattr(preview,"title","") or row["label"]
            about=getattr(preview,"about","") or ""
            if getattr(preview,"broadcast",False) or not (getattr(preview,"megagroup",False) or not getattr(preview,"channel",False)):
                invite_state(key,"skipped","Не группа")
                return
            if source_paid(None,title) or INVITE_RESTRICTED.search(title+"\n"+about) or getattr(preview,"subscription_pricing",None) or getattr(preview,"noforwards",False):
                invite_state(key,"skipped","Платный или ограниченный доступ")
                return
            if getattr(preview,"request_needed",False):
                invite_state(key,"manual","Одобрение администратора")
                return
            result=await client(ImportChatInviteRequest(token),flood_sleep_threshold=0)
            chats=[x for x in getattr(result,"chats",[]) if not getattr(x,"left",False) and not getattr(x,"kicked",False)]
            if chats:
                invite_state(key,"joined")
                await refresh_inventory()
            else:
                invite_state(key,"manual","Проверь членство в Telegram")
        except UserAlreadyParticipantError:
            invite_state(key,"already")
        except FloodWaitError as error:
            until=time.time()+max(int(error.seconds),1)
            monitor.set_setting("api_not_before",until)
            monitor.set_setting("join_not_before",until)
            invite_state(key,"pending","Пауза по лимиту Telegram")
        except Exception as error:
            reason=type(error).__name__
            if reason in {"ChannelsTooMuchError","UserRestrictedError","PeerFloodError","AuthKeyUnregisteredError","SessionRevokedError","PhoneNumberBannedError"}:
                monitor.set_setting("expand_blocked",reason)
            invite_state(key,"manual",reason)
        finally:
            # Never log a private invite token or the request/response body.
            print("OWNER_INVITE: attempt finished",flush=True)

async def expand_public_sources():
    # Only public, relevant groups. No joining private chats, solving challenges or sending ads.
    async with discovery_lock:
        now = time.time()
        if monitor.setting("expand_blocked", "") or available_count() >= SOURCE_TARGET:
            return
        if now < max(float(monitor.setting("expand_next", "0")),
                     float(monitor.setting("join_not_before", "0")),
                     float(monitor.setting("api_not_before", "0"))):
            return
        monitor.set_setting("expand_next", now + EXPAND_INTERVAL)
        rows = monitor.db.execute("""SELECT c.* FROM candidates c WHERE NOT EXISTS(
            SELECT 1 FROM sources s WHERE s.username=c.username AND s.visible=1)
            AND NOT EXISTS(SELECT 1 FROM source_review r WHERE r.username=c.username)
            ORDER BY CASE WHEN c.origin='public catalog regional' THEN 0 WHEN c.origin='Telegram public search' THEN 1 ELSE 2 END, c.added DESC LIMIT ?""",
            (min(EXPAND_BATCH, SOURCE_TARGET-available_count()),)).fetchall()
        joined = 0
        for row in rows:
            name, title = row["username"], row["title"]
            try:
                entity = await client.get_entity(name)
                title = getattr(entity, "title", "") or title
                if not getattr(entity, "username", None) or not (
                    getattr(entity, "megagroup", False) or getattr(entity, "broadcast", False)
                ) or not matching_source_title(title):
                    review_source(name, title, "excluded", "Нет подходящей публичной группы")
                    continue
                if source_paid(name, title):
                    review_source(name, title, "paid", "Платный источник: скрытые контакты")
                    continue
                if OUTSIDE.search(title) and not re.search(r"москв|мск|подмосков", title, re.I):
                    review_source(name, title, "excluded", "Другая география")
                    continue
                if getattr(entity, "join_request", False):
                    review_source(name, title, "approval", "Требуется одобрение администратора")
                    continue
                await client(JoinChannelRequest(entity), flood_sleep_threshold=0)
                joined += 1
                review_source(name, title, "joined", "Подключено")
                print(f"EXPAND_JOIN_OK @{name}", flush=True)
            except UserAlreadyParticipantError:
                review_source(name, title, "joined", "Уже участник")
            except FloodWaitError as error:
                until = time.time() + max(int(error.seconds), 1)
                monitor.set_setting("api_not_before", until)
                monitor.set_setting("join_not_before", until)
                print(f"EXPAND_WAIT {error.seconds}", flush=True)
                break
            except Exception as error:
                reason = type(error).__name__
                if reason in {"InviteRequestSentError", "ChatAdminRequiredError", "ChannelPrivateError", "InviteHashExpiredError"}:
                    review_source(name, title, "approval", "Требуется ручная проверка доступа: " + reason)
                elif reason in {"ChannelsTooMuchError", "UserRestrictedError", "PeerFloodError", "AuthKeyUnregisteredError", "SessionRevokedError", "PhoneNumberBannedError"}:
                    monitor.set_setting("expand_blocked", reason)
                    print(f"EXPAND_STOP {reason}", flush=True)
                    break
                else:
                    review_source(name, title, "excluded", reason)
            await asyncio.sleep(10)
        await refresh_inventory()
        print(f"EXPAND_SUMMARY joined={joined} visible={available_count()} target={SOURCE_TARGET}", flush=True)


async def discover_public_sources():
    # Telegram's native public directory; no automatic joining or private-chat crawling.
    async with discovery_lock:
        now = time.time()
        next_search = max(float(monitor.setting("discover_next", "0")), float(monitor.setting("api_not_before", "0")))
        if now < next_search:
            return f"Следующий поиск через {max(1, int((next_search-now)/60))} мин. /groups — список кандидатов."
        index = int(monitor.setting("discover_index", "0"))
        # Alternate established queries with regional terms to avoid delaying winter searches.
        regional_index = int(monitor.setting("regional_discover_index", "0"))
        if index % 4 == 2:
            broad_index = int(monitor.setting("dump_broad_index", "0"))
            query = DUMP_BROAD_QUERIES[broad_index % len(DUMP_BROAD_QUERIES)]
            monitor.set_setting("dump_broad_index", broad_index + 1)
        elif index % 4 == 3:
            dump_index = int(monitor.setting("dump_discover_index", "0"))
            query = DUMP_SEARCH_QUERIES[dump_index % len(DUMP_SEARCH_QUERIES)]
            monitor.set_setting("dump_discover_index", dump_index + 1)
        elif index % 4 == 1:
            if regional_index % 2 == 0:
                local_index=int(monitor.setting("local_lead_index","0"))
                query=LOCAL_LEAD_QUERIES[local_index % len(LOCAL_LEAD_QUERIES)]
                monitor.set_setting("local_lead_index",local_index+1)
            else:
                query=REGIONAL_QUERIES[(regional_index//2) % len(REGIONAL_QUERIES)]
            monitor.set_setting("regional_discover_index", regional_index + 1)
        else:
            # Every second general slot focuses on lead-oriented local searches.
            general_index=index//4
            if general_index % 2 == 0:
                local_index=int(monitor.setting("local_lead_index","0"))
                query=LOCAL_LEAD_QUERIES[local_index % len(LOCAL_LEAD_QUERIES)]
                monitor.set_setting("local_lead_index",local_index+1)
            else:
                query = DISCOVERY_QUERIES[(general_index // 2) % len(DISCOVERY_QUERIES)]
        monitor.set_setting("discover_next", now + 1800)
        monitor.set_setting("discover_index", index + 1)
        try:
            result = await client(SearchRequest(q=query, limit=20), flood_sleep_threshold=0)
            found = 0
            for chat in result.chats:
                username = getattr(chat, "username", None)
                title = getattr(chat, "title", "") or ""
                if username and not source_paid(username, title) and matching_source_title(title) and (getattr(chat, "megagroup", False) or getattr(chat, "broadcast", False)):
                    found += int(monitor.add_candidate(username, title, "Telegram public search"))
                    if getattr(chat, "join_request", False) and not excluded_source(username):
                        review_source(username, title, "approval", "Требуется одобрение администратора")
            return f"🔍 Поиск: {query}\nНовых кандидатов: {found}.\n/groups — кандидаты; /verify — ручная проверка."
        except FloodWaitError as error:
            monitor.set_setting("discover_next", max(now + 1800, time.time() + int(error.seconds)))
            monitor.set_setting("api_not_before", time.time() + int(error.seconds))
            return "Telegram ограничил поиск. Повтор только после разрешённого интервала."
        except Exception as error:
            print("DISCOVERY ERROR:", type(error).__name__, flush=True)
            return "Поиск временно недоступен. Существующий мониторинг продолжается."


async def source_maintenance_loop():
    while True:
        try:
            await refresh_inventory()
            report = await discover_public_sources()
            if "Новых кандидатов:" in report:
                print(report.replace("\n", " | "), flush=True)
            await process_owner_invites()
            await expand_public_sources()
            now_msk = datetime.now(MSK)
            yesterday = (now_msk.date() - timedelta(days=1)).isoformat()
            if now_msk.hour >= 8 and monitor.setting("daily_report") != yesterday:
                if await asyncio.to_thread(send_to_bot, monitor.stats_text(yesterday)):
                    monitor.set_setting("daily_report", yesterday)
        except FloodWaitError as error:
            await asyncio.sleep(max(3600, int(error.seconds)))
        except Exception as error:
            print("MAINTENANCE ERROR:", type(error).__name__, flush=True)
        await asyncio.sleep(300)


async def winter_command(text):
    text = MENU_ALIASES.get(text.strip(), text)
    parts = text.split()
    if not parts:
        return False
    command = parts[0].split("@")[0].lower()
    if command in {"/start", "/menu", "/help"}:
        await asyncio.to_thread(send_bot_part, ALL_STREAM_MENU, True)
    elif command == "/stats":
        await asyncio.to_thread(send_to_bot, monitor.stats_text() + "\n\n" + expansion_text())
    elif command in {"/groups", "/active", "/verify"}:
        page = min(1000, max(1, int(parts[1]))) if len(parts) == 2 and parts[1].isdigit() and len(parts[1]) <= 4 else 1
        response = pending_candidates(page) if command == "/groups" else (review_text(page) if command == "/verify" else monitor.active_text(page))
        await asyncio.to_thread(send_to_bot, response)
    elif command == "/invites":
        page=min(1000,int(parts[1])) if len(parts)==2 and parts[1].isdigit() and len(parts[1])<=4 else 1
        await asyncio.to_thread(send_to_bot,invite_status(page))
    elif command in {"/invite_pause","/invite_resume"}:
        monitor.set_setting("invite_paused","1" if command=="/invite_pause" else "0")
        await asyncio.to_thread(send_to_bot,"Очередь приглашений: "+("пауза" if command=="/invite_pause" else "включена. Ограничения Telegram сохранены."))
    elif command == "/dumps":
        await asyncio.to_thread(send_to_bot, dump_history_text())
    elif command == "/paid":
        rows = monitor.db.execute("SELECT title,username FROM source_review WHERE kind='paid' ORDER BY stamp DESC LIMIT 25").fetchall()
        response = "🚫 Исключённые платные источники:\n" + ("\n".join(f"• {row['title']} — https://t.me/{row['username']}" for row in rows) or "Пока нет подтверждённых платных каналов.")
        await asyncio.to_thread(send_to_bot, response)
    elif command == "/exclude":
        name = parts[1].removeprefix("https://t.me/").lstrip("@").strip("/").lower() if len(parts) == 2 else ""
        if USERNAME.fullmatch(name):
            review_source(name, name, "paid", "Исключён владельцем")
            with monitor.db:
                monitor.db.execute("UPDATE sources SET visible=0 WHERE username=?", (name,))
            response = f"🚫 @{name} исключён из мониторинга. Подписку аккаунта не меняю."
        else:
            response = "Формат: /exclude @username"
        await asyncio.to_thread(send_to_bot, response)
    elif command == "/verified":
        name = parts[1].lstrip("@").lower() if len(parts) == 2 else ""
        if USERNAME.fullmatch(name):
            with monitor.db:
                monitor.db.execute("DELETE FROM source_review WHERE username=? AND kind IN ('captcha','approval')", (name,))
            response = "Отметка снята. Если вступление завершено, сообщения будут поступать автоматически."
        else:
            response = "Формат: /verified @username"
        await asyncio.to_thread(send_to_bot, response)
    elif command == "/discover":
        await asyncio.to_thread(send_to_bot, await discover_public_sources())
    elif command == "/addgroup":
        name = parts[1] if len(parts) == 2 else ""
        name = name.removeprefix("https://t.me/").removeprefix("@").strip("/")
        if not USERNAME.fullmatch(name):
            response = "Формат: /addgroup @username публичной группы."
        else:
            added = monitor.add_candidate(name, name, "owner")
            response = ("Кандидат добавлен: " if added else "Уже доступен или в базе: ") + "https://t.me/" + name
        await asyncio.to_thread(send_to_bot, response)
    elif command == "/settings":
        await asyncio.to_thread(send_to_bot, "FILTER v12 — WINTER PRO\nТочные заявки: 7–10, потенциальные: 5–6.\nМосква и МО; неизвестные адреса не отсекаются.\nПоиск публичных источников не чаще 1 раза в 30 минут. При ограничениях Telegram — пауза.\nЦель: 300 доступных источников. Одобрение и капча — вручную, /verify.\nНе более 6 кандидатов за час, остановка при ограничениях.\nДубли: 24 часа.")
    elif command.lstrip("/") in {*CATEGORIES, "all", "urgent", "long", "potential"}:
        await asyncio.to_thread(send_to_bot, monitor.leads_text(command.lstrip("/")))
    else:
        return False
    return True


async def crm_bot_loop():
    try:
        tenders = TenderMonitor(DATA_DIR / "tenders.sqlite3", send_to_bot, tender_catalog_view)
        asyncio.create_task(tenders.loop())
    except Exception as error:
        print("TENDER INIT ERROR:", type(error).__name__, flush=True)
        tenders = None
    try:
        ads = Ads(bot_token, bot_chat_id, DATA_DIR / "ads.sqlite3", send_to_bot)
    except Exception as error:
        print("ADS INIT ERROR:", type(error).__name__, flush=True)
        ads = None
    try:
        account_ads = AccountAds(bot_token, bot_chat_id, DATA_DIR / "account_ads.sqlite3", send_to_bot, client)
    except Exception as error:
        print("ACCOUNT ADS INIT ERROR:", type(error).__name__, flush=True)
        account_ads = None
    offset = None

    while True:
        updates = await asyncio.to_thread(
            get_bot_updates,
            offset,
        )

        for update in updates:
            offset = update["update_id"] + 1

            callback=update.get("callback_query")
            if callback:
                try:
                    msg=callback.get("message") or {}
                    cb_chat=msg.get("chat") or {}
                    data=callback.get("data") or ""
                    if (tenders and cb_chat.get("type")=="private" and str(cb_chat.get("id"))==str(bot_chat_id)
                            and str((callback.get("from") or {}).get("id"))==str(bot_chat_id)
                            and re.fullmatch(r"(?:(?:tender|thidden):\d{1,5}|(?:tdoc|thide|trestore):[0-9a-f]{20}:\d{1,5}|(?:tdp|tan):[0-9a-f]{16}:\d{1,3}|tconnect|tcheck)",data) and isinstance(msg.get("message_id"),int)):
                        await asyncio.to_thread(tender_bot_api,"answerCallbackQuery",{"callback_query_id":callback["id"]})
                        await tenders.callback(data,msg["message_id"])
                except Exception as error:
                    print("TENDER VIEW ERROR:",type(error).__name__,flush=True)
                continue

            message = update.get("message") or {}
            chat = message.get("chat") or {}
            text = (message.get("text") or "").strip()

            try:
                if ads and await ads.group_command(message):
                    continue
                if account_ads and (await account_ads.link_command(message) or await account_ads.revoke_command(message)):
                    continue
                if str(chat.get("id")) != str(bot_chat_id):
                    continue
                if text.split(maxsplit=1) and text.split(maxsplit=1)[0].split("@")[0] in {"/invites","/invite_pause","/invite_resume"}:
                    if chat.get("type")=="private" and str((message.get("from") or {}).get("id"))==str(bot_chat_id):
                        await winter_command(text)
                    continue
                if tenders and chat.get("type") == "private" and str((message.get("from") or {}).get("id")) == str(bot_chat_id) and await tenders.handle(text):
                    if ads:
                        ads.draft = None
                    if account_ads:
                        account_ads.draft = None
                    continue
                if account_ads and await account_ads.handle(message):
                    if ads:
                        ads.draft = None
                    continue
                if ads and text == AccountAds.BACK:
                    await ads.menu()
                    continue
                if ads and await ads.handle(message):
                    if account_ads:
                        account_ads.draft = None
                    continue
            except Exception as error:
                # Advertising must never stop lead monitoring or the CRM loop.
                print("ADS ERROR:", type(error).__name__, flush=True)
                continue

            if await winter_command(text):
                continue
            if not text.startswith("/status "):
                continue

            parts = text.split()

            if len(parts) != 3:
                await asyncio.to_thread(
                    send_bot_part,
                    "Формат: /status ID called|wait|calc|kp|work|refuse",
                )
                continue

            _, lead_id, status_code = parts

            status_name = CRM_STATUS_MAP.get(
                status_code.lower()
            )

            if not status_name:
                await asyncio.to_thread(
                    send_bot_part,
                    "Статусы: called, wait, calc, kp, work, refuse",
                )
                continue

            ok, result_text = await asyncio.to_thread(
                update_lead_status,
                lead_id,
                status_name,
            )

            await asyncio.to_thread(
                send_bot_part,
                ("✅ " if ok else "❌ ") + result_text,
            )

        await asyncio.sleep(2)


# ============================================================
# ОБРАБОТЧИК
# ============================================================

@client.on(events.NewMessage)
async def handler(event):
    lead_key = None
    try:
        # Only incoming messages from groups/channels accessible to this account.
        if event.out or not (event.is_group or event.is_channel):
            return
        text = (event.raw_text or "").strip()

        if not text:
            print("REJECT: пустое сообщение", flush=True)
            return

        text_lower = normalize_text(text)

        # ----------------------------------------------------
        # ЧАТ
        # ----------------------------------------------------
        try:
            chat = await event.get_chat()
        except Exception:
            chat = None

        if not chat:
            print("REJECT: не удалось определить чат", flush=True)
            return
        if getattr(chat,"noforwards",False) or getattr(event.message,"noforwards",False):
            return

        chat_name = (
            getattr(chat, "title", None)
            or getattr(chat, "username", None)
            or "Личный чат"
        )

        chat_username = getattr(chat, "username", None)
        source_id = str(event.chat_id)
        if source_id == OWNER_EXCLUDED_CHAT_ID or source_paid(chat_username, chat_name):
            print(f"REJECT_EXCLUDED_SOURCE source={source_id}", flush=True)
            return
        monitor.source(source_id, chat_name, chat_username)
        monitor.count(source_id, "received")
        tags = winter_tags(text_lower)
        winter = winter_priority(text_lower)
        # Dump offers must be handled before the equipment advertisement filter.

        # ----------------------------------------------------
        # ИСТОЧНИК
        # ----------------------------------------------------
        # Читаем ВСЕ группы/каналы, которые видит аккаунт.
        # Наш собранный список только помечаем как приоритетный.
        priority_source = source_is_priority(chat)

        print(
            f"ИСТОЧНИК: {'⭐ из нашей базы' if priority_source else 'обычная группа аккаунта'}",
            flush=True,
        )

        # ----------------------------------------------------
        # АВТОР
        # ----------------------------------------------------
        try:
            sender = await event.get_sender()
        except Exception:
            sender = None

        username = getattr(sender, "username", None)
        first_name = getattr(sender, "first_name", None)
        last_name = getattr(sender, "last_name", None)

        # Only record challenge notices addressed to this account in an accessible group.
        if getattr(sender, "bot", False) and chat_username and re.search(
            r"капч|captcha|провер[кь]|подтверд|verify|не робот|not a robot", text_lower
        ):
            addressed = bool(getattr(event, "mentioned", False))
            if not addressed and event.is_reply:
                try:
                    reply = await event.get_reply_message()
                    addressed = bool(reply and reply.sender_id == MONITOR_ACCOUNT_ID)
                except Exception:
                    pass
            if addressed:
                review_source(chat_username, chat_name, "captcha", "Бот группы просит ручную проверку")
                await asyncio.to_thread(send_to_bot, f"🔐 Требуется проверка в группе {chat_name}\nhttps://t.me/{chat_username}\n/verify — отдельный список.")
                return

        # A person's original message remains usable without a telephone.
        # Automated or broadcast posts must expose an actual customer contact.
        from telethon.tl.types import User
        sender_is_bot = bool(getattr(sender, "bot", False) or (username and username.lower().endswith("bot")))
        original_person = isinstance(sender, User) and not sender_is_bot and not getattr(event.message, "fwd_from", None)
        explicit_contact = direct_contact(text, chat_username)
        direct_phone = find_phone(text)
        gate = paid_gate(text, getattr(event.message, "reply_markup", None))
        # A contact-reveal button is not a direct customer contact, even if an aggregator username is mentioned.
        if gate and not direct_phone and (not original_person or not explicit_contact):
            if getattr(chat, "broadcast", False) and chat_username:
                review_source(chat_username, chat_name, "paid", "Контакты заказчика скрыты")
                with monitor.db:
                    monitor.db.execute("UPDATE sources SET visible=0 WHERE id=?", (source_id,))
            print(f"REJECT_PAID_CONTACT source={source_id}", flush=True)
            return
        if not original_person and not (direct_phone or explicit_contact):
            print(f"REJECT_NO_DIRECT_CONTACT source={source_id}", flush=True)
            return

        if username and username.lower() == "spec_clients_bot":
            print("REJECT: собственный бот", flush=True)
            return

        if await notify_dump(event, text, chat_name, chat_username, username, original_person, direct_phone, explicit_contact):
            return
        rejection = lead_rejection(text_lower)
        if rejection or dump_rejection(text_lower):
            print(f"REJECT_LEAD_QUALITY {rejection or 'material_purchase'} source={source_id}", flush=True)
            return
        if not relevant_order(text_lower):
            print(f"REJECT_NO_SPECIFIC_ORDER source={source_id}", flush=True)
            return
        if tags and winter is None:
            return

        # ----------------------------------------------------
        # ЛОГ
        # ----------------------------------------------------
        print(f"RECEIVED | source={source_id} | message={event.id}", flush=True)

        # ----------------------------------------------------
        # РЕКЛАМА / ВАКАНСИЯ
        # ----------------------------------------------------
        ad_found = find_matches(
            text_lower,
            ad_exclude_words + exclude_words,
        )

        if ad_found and (not winter or OFFER.search(text_lower) or any(
            x in ad_found for x in ["продам", "продаю", "вакансия", "ищу работу", "требуется машинист", "требуется водитель", "требуются рабочие", "требуется рабочий", "резюме"]
        )):
            print(
                "REJECT: реклама/вакансия:",
                ad_found,
                flush=True,
            )
            return

        for pattern in job_patterns:
            if re.search(
                pattern,
                text_lower,
                flags=re.IGNORECASE,
            ):
                print("REJECT: job", flush=True)
                return

        # Жёстко отсекаем тендеры/субподряд/закупки.
        if matches_any_regex(text_lower, blocked_procurement_patterns) and not (winter and winter[2]):
            print("REJECT: тендер/субподряд/закупка", flush=True)
            return

        # Отсекаем новости, отчёты и публикации о уже выполненных работах.
        if matches_any_regex(text_lower, news_completed_patterns):
            print("REJECT: новость/отчёт/выполненные работы", flush=True)
            return

        # Отсекаем рекламу чужих услуг и предложение своей техники.
        if matches_any_regex(text_lower, provider_ad_patterns) and (not winter or OFFER.search(text_lower)):
            print("REJECT: реклама исполнителя/техники", flush=True)
            return

        # Демонтаж зданий пропускаем только если есть смежные наши работы.
        if matches_any_regex(text_lower, demolition_building_patterns):
            if not any(word in text_lower for word in demolition_allowed_context):
                print("REJECT: демонтаж зданий без наших смежных работ", flush=True)
                return

        # ----------------------------------------------------
        # КЛАССИФИКАЦИЯ
        # ----------------------------------------------------
        classification = classify_lead(text_lower)
        dispatch = dispatch_order(text_lower)
        concrete_work = specific_work(text_lower)
        if concrete_work and not classification["work_found"]:
            classification["work_found"].append(concrete_work)
            classification["is_work_lead"] = True
        if winter:
            for tag in tags:
                if tag == "snow":
                    classification["work_found"].append("уборка / вывоз снега")
                else:
                    classification["equipment_found"].append(CATEGORIES[tag])
            classification["is_work_lead"] = bool(classification["work_found"] or classification["contract_found"])
        elif is_only_unwanted_equipment(text_lower, classification) or (
            FOREIGN_ONLY.search(text_lower) and not classification["equipment_found"]
        ):
            return
        if not winter and any(x in classification["contract_found"] for x in ("требуется бригада", "ищем бригаду")) and not classification["work_found"]:
            return

        equipment_found = classification["equipment_found"]
        work_found = classification["work_found"]
        contract_found = classification["contract_found"]
        material_found = classification["material_found"]

        print("Наша техника:", equipment_found, flush=True)
        print("Работы:", work_found, flush=True)
        print("Подряд:", contract_found, flush=True)
        print("Материалы:", material_found, flush=True)

        if (
            not equipment_found
            and not work_found
            and not contract_found
            and not material_found
        ):
            if is_only_unwanted_equipment(
                text_lower,
                classification,
            ):
                print(
                    "REJECT: только ненужная техника",
                    flush=True,
                )
            else:
                print(
                    "REJECT: нет нашей техники/работ/материалов",
                    flush=True,
                )

            return

        # ----------------------------------------------------
        # ПРИЗНАК ЗАЯВКИ
        # ----------------------------------------------------
        request_found = find_matches(
            text_lower,
            request_words,
        )

        print(
            "Признак заявки:",
            request_found,
            flush=True,
        )

        if not request_found and not contract_found and not winter and not dispatch and not ORDER_INTENT.search(text_lower):
            print(
                "REJECT: нет признака заявки",
                flush=True,
            )
            return

        # ----------------------------------------------------
        # ГЕОГРАФИЯ
        # ----------------------------------------------------
        if classification["is_work_lead"]:
            lead_type = "🏗 РАБОТЫ"
            geo_status, location_found = analyze_geo_for_work(
                text_lower
            )

            if geo_status == "outside":
                return

        else:
            lead_type = "🚜 ТЕХНИКА / МАТЕРИАЛ"
            geo_status, location_found = analyze_geo_for_work(
                text_lower
            )

            if geo_status == "outside":
                return

        if OUTSIDE.search(text_lower):
            return

        print("Тип:", lead_type, flush=True)
        print(
            "География:",
            geo_status,
            location_found,
            flush=True,
        )

        # ----------------------------------------------------
        # КОНТАКТЫ / ДВА ПОТОКА
        # ----------------------------------------------------
        phone = find_phone(text)
        tg_contact = explicit_contact or ("@" + username if original_person and username else None)
        big_lead, big_reasons = detect_big_lead(text_lower)

        # Для качества оставляем заявки, где есть прямой контакт:
        # телефон или Telegram пользователя в тексте.
        # No explicit phone or username is required: original message/source is sufficient.

        print("Контакт указан:", bool(phone or tg_contact), flush=True)
        print("Крупный лид:", big_lead, big_reasons, flush=True)

        # ----------------------------------------------------
        # АНТИДУБЛЬ
        # ----------------------------------------------------
        contact_key = phone or explicit_contact or ""

        duplicate, candidate_key = is_duplicate_lead(
            text,
            contact_key,
        )

        if duplicate:
            print(
                "REJECT: такая заявка уже приходила "
                "за последние 24 часа",
                flush=True,
            )
            return

        lead_key = candidate_key
        inflight_leads.add(lead_key)
        # ----------------------------------------------------
        # ОЦЕНКА
        # ----------------------------------------------------
        score = calculate_score(
            text_lower,
            classification,
            location_found,
            priority_source=priority_source,
        )

        if winter:
            score = winter_priority(text_lower, bool(find_pattern_labels(text_lower, LOCAL_GEO_PATTERNS)), bool(phone or tg_contact))[0]
            if not location_found and not (phone or tg_contact):
                score = min(score, 6)
        if not location_found:
            score = min(score, 6)
        # A concrete, independently validated order may be worth checking even
        # without the legacy keyword score. Keep rescued orders in the potential tier.
        rescued = not winter and score < (7 if location_found else 6) and bool(concrete_work or dispatch)
        if rescued:
            score = 6
        if score < (5 if winter or rescued else (7 if location_found else 6)):
            print(f"REJECT: низкий приоритет {score}/10", flush=True)
            return

        if score < 7:
            priority = "🟡 ПОТЕНЦИАЛЬНАЯ ЗАЯВКА"
        elif score >= 9 and URGENT.search(text_lower):
            priority = "🔥🔥🔥 СРОЧНАЯ ЗАЯВКА"
        elif LONG.search(text_lower):
            priority = "📅 ДЛИТЕЛЬНАЯ РАБОТА"
        elif score >= 8:
            priority = "🔥🔥 ХОРОШАЯ ЗАЯВКА"
        else:
            priority = "🔥 ПОДХОДИТ"

        category = CATEGORIES["snow"] if "snow" in tags else (CATEGORIES[tags[0]] if tags else categorize_lead(text_lower, classification))

        howo = calculate_howo_economy(text)

        howo_assessment = assess_howo_profitability(
            howo
        )

        lead_id = make_short_lead_id(
            text,
            phone,
            chat_name,
        )

        # ----------------------------------------------------
        # АВТОР
        # ----------------------------------------------------
        if username:
            sender_name = "@" + username
        else:
            sender_name = " ".join(
                part
                for part in [
                    first_name,
                    last_name,
                ]
                if part
            ).strip()

            if not sender_name:
                sender_name = "Не указан"

        # ----------------------------------------------------
        # ССЫЛКА
        # ----------------------------------------------------
        message_link = ""

        if chat_username:
            message_link = (
                "https://t.me/"
                f"{chat_username}/"
                f"{event.id}"
            )

        elif str(event.chat_id).startswith("-100"):
            message_link = f"https://t.me/c/{str(event.chat_id)[4:]}/{event.id}"

        # ----------------------------------------------------
        # СТРОКИ
        # ----------------------------------------------------
        geo_line = (
            ", ".join(location_found)
            if location_found
            else "не указан"
        )

        equipment_line = ""
        if equipment_found:
            equipment_line = (
                "🚜 Наша техника: "
                + ", ".join(equipment_found)
                + "\n"
            )

        work_line = ""
        if work_found:
            work_line = (
                "🏗 Работы: "
                + ", ".join(work_found)
                + "\n"
            )

        material_line = ""
        if material_found:
            material_line = (
                "🧱 Материалы: "
                + ", ".join(material_found)
                + "\n"
            )

        # ----------------------------------------------------
        # СООБЩЕНИЕ
        # ----------------------------------------------------
        source_line = (
            "⭐ Источник: из нашей собранной базы"
            if priority_source
            else "📢 Источник: одна из ваших текущих групп"
        )

        area_or_volume = (
            extract_first_number(AREA_PATTERN, text_lower)
            or extract_first_number(VOLUME_PATTERN, text_lower)
            or "не указан"
        )
        price_line = extract_first_number(MONEY_PATTERN, text_lower) or "не указана"

        # Причина приоритета — одна короткая строка.
        reason_parts = []
        if equipment_found:
            reason_parts.append("нужна наша техника")
        if work_found:
            reason_parts.append("наши работы")
        if location_found:
            reason_parts.append("подходящая география")
        if phone or tg_contact:
            reason_parts.append("есть контакт")
        priority_reason = ", ".join(reason_parts[:3]) or "подходящая заявка"

        alert = compact_lead_alert(
            priority, score, category, geo_line, text, area_or_volume, price_line,
            phone, tg_contact, chat_name,
            "длительный" if LONG.search(text_lower) else ("срочно" if URGENT.search(text_lower) else "уточнить"),
            message_link, metro=moscow_metro(text_lower),
        )

        # ----------------------------------------------------
        # ОТПРАВКА
        # ----------------------------------------------------
        print(
            "SEND: заявка прошла фильтры",
            flush=True,
        )

        sent = await asyncio.to_thread(send_to_bot, alert)

        if sent:
            remember_lead(lead_key)
            monitor.remember(lead_key, category, tags, score, message_link, source_id, text_lower)
            monitor.count(source_id, "potential" if score < 7 else "sent")

            try:
                append_lead_to_csv(
                    category=category,
                    priority=priority,
                    score=score,
                    lead_type=lead_type,
                    geo_line=geo_line,
                    chat_name=chat_name,
                    chat_username=chat_username,
                    phone=phone,
                    tg_contact=tg_contact,
                    equipment_found=equipment_found,
                    work_found=work_found,
                    contract_found=contract_found,
                    material_found=material_found,
                    text=text,
                    message_link=message_link,
                    howo=howo,
                    howo_assessment=howo_assessment,
                    lead_id=lead_id,
                )

                print(
                    f"📊 ЗАЯВКА ЗАПИСАНА В ТАБЛИЦУ: {LEADS_CSV_PATH}",
                    flush=True,
                )

            except Exception as table_error:
                print(
                    "⚠️ НЕ УДАЛОСЬ ЗАПИСАТЬ В ТАБЛИЦУ:",
                    repr(table_error),
                    flush=True,
                )

            print(
                "✅ ЗАЯВКА УШЛА В TELEGRAM-БОТА",
                flush=True,
            )
        else:
            print(
                "❌ TELEGRAM НЕ ПРИНЯЛ СООБЩЕНИЕ",
                flush=True,
            )

    except Exception as error:
        print("❌ ОШИБКА ОБРАБОТКИ:", type(error).__name__, flush=True)
    finally:
        if lead_key:
            inflight_leads.discard(lead_key)


# ============================================================
# ЗАПУСК
# ============================================================

# Explicitly approved one-time batch of public sources checked on Telegram.
# No messages to groups, no automatic retries, no joining private groups.
APPROVED_JOIN_BATCH = (
    "spectexnikaa", "spectehnikamsk", "rabota_dlya_samosvalov_promsru",
    "nerudkamaterialmsk", "rentagzayavki", "samosvali_otvali_nerudnie",
    "spectekhnika_oborudovanie", "samosvali_nerudnie_otvali",
)
APPROVED_JOIN_BATCH_KEY = "approved_join_20261223_b"


async def join_approved_public_batch():
    report = {"joined": [], "already": [], "failed": [], "skipped": []}
    if monitor.setting(APPROVED_JOIN_BATCH_KEY):
        return report
    if float(monitor.setting("join_not_before", "0")) > time.time():
        print("JOIN_STOP: Telegram cooldown still active", flush=True)
        return report
    # Persist before any side effects: a restart must not repeat this batch.
    monitor.set_setting(APPROVED_JOIN_BATCH_KEY, "started")
    visible = set()
    async for dialog in client.iter_dialogs():
        if dialog.is_group or dialog.is_channel:
            username = getattr(dialog.entity, "username", None)
            if username:
                visible.add(username.lower())
    for i, name in enumerate(APPROVED_JOIN_BATCH):
        if name in visible:
            report["already"].append(name)
            continue
        try:
            entity = await client.get_entity(name)
            title = getattr(entity, "title", "") or ""
            if not getattr(entity, "username", None) or not (
                getattr(entity, "broadcast", False) or getattr(entity, "megagroup", False)
            ) or not matching_source_title(title):
                report["skipped"].append(name)
                print(f"JOIN_SKIPPED @{name}: not a matching public source", flush=True)
                continue
            if getattr(entity, "join_request", False):
                report["skipped"].append(name)
                print(f"JOIN_SKIPPED @{name}: admin approval required", flush=True)
                continue
            await client(JoinChannelRequest(entity), flood_sleep_threshold=0)
            report["joined"].append(name)
            print(f"JOIN_OK @{name}", flush=True)
        except UserAlreadyParticipantError:
            report["already"].append(name)
        except FloodWaitError as error:
            monitor.set_setting("join_not_before", str(time.time() + error.seconds))
            report["failed"].append((name, f"FloodWait {error.seconds} sec"))
            report["skipped"].extend(APPROVED_JOIN_BATCH[i+1:])
            print(f"JOIN_STOP FloodWait {error.seconds}", flush=True)
            break
        except Exception as error:
            reason = type(error).__name__
            report["failed"].append((name, reason))
            print(f"JOIN_FAILED @{name}: {reason}", flush=True)
            if reason in {"ChannelsTooMuchError", "UserRestrictedError", "PeerFloodError", "AuthKeyUnregisteredError", "SessionRevokedError"}:
                report["skipped"].extend(APPROVED_JOIN_BATCH[i+1:])
                break
        await asyncio.sleep(4)
    monitor.set_setting(APPROVED_JOIN_BATCH_KEY, "done")
    print(f"JOIN_SUMMARY joined={len(report['joined'])} already={len(report['already'])} failed={len(report['failed'])} skipped={len(report['skipped'])}", flush=True)
    return report


async def main():
    global MONITOR_ACCOUNT_ID
    print("\n" + "=" * 70, flush=True)
    print(
        "🚀 МОНИТОР ЗАЯВОК ЗАПУСКАЕТСЯ — FILTER v12 WINTER PRO",
        flush=True,
    )
    print("=" * 70, flush=True)

    await client.start()

    me = await client.get_me()
    MONITOR_ACCOUNT_ID = me.id
    invite_queue_init()

    if getattr(me, "bot", False):
        raise RuntimeError(
            "TELEGRAM_SESSION авторизована как БОТ. "
            "Для мониторинга нужен обычный Telegram-аккаунт."
        )

    print(
        "✅ TELEGRAM АККАУНТ АВТОРИЗОВАН",
        flush=True,
    )

    # --------------------------------------------------------
    # АВТОВСТУПЛЕНИЕ В ПУБЛИЧНЫЕ ИСТОЧНИКИ ИЗ НАШЕЙ БАЗЫ
    # --------------------------------------------------------
    join_report = {"joined": [], "failed": [], "skipped": []}
    # The earlier one-time batches are complete. Periodic expansion handles remaining candidates.
    # Other sources stay candidates until separately approved.
    await refresh_inventory()
    # Publicly documented candidate chats, not yet verified by the monitor.
    # Catalogs: tgcatalog.org/chats/construction; Telegram public group pages;
    # tgland.ru/telegram/catalog/group/cuv1-stroiteli-moskvy-chat.
    for name, title in {
        "remstroyresurs_rf": "РемСтройРесурс РФ — стройка и аренда техники",
        "stroitely_top": "Строители Москвы — чат",
        "stroika_mo": "Строительный чат №1",
        "moskva_rabota_spectehnika": "Работа и спецтехника Москва",
        "otdelka_msk": "Строительство и отделка Москва МО",
        "speczayavka": "СпецЗаявка — бесплатный сервис (проверить открытые контакты)",
        "tehzakaz": "Заказы спецтехники Москва и область",
        "mosrent": "Открытая группа аренды спецтехники Москва",
        "stroiteli_msk_1": "Строительные подряды Москва и МО",
        "arenda_spetstekhniki_msk": "Аренда спецтехники Москва и МО",
    }.items():
        if not source_paid(name, title):
            monitor.add_candidate(name, title, "public catalog regional")
    # This public channel advertises paid lead groups. Do not monitor or join it.
    review_source(OWNER_EXCLUDED_SOURCE, "Аренда спецтехники | Строительство", "paid",
                  "Владелец подтвердил: номер заказчика показывается за деньги")
    review_source("arendatehnikimoskvamo", "Техника ИЗ сервис заявок", "paid",
                  "Публичное описание предлагает подключение к платным группам")
    await refresh_inventory()
    # Public references from Telegram pages; membership and type are checked before joining.
    # https://t.me/otvalmoskva ; https://t.me/vtorichka_boy
    # https://t.me/s/Goryachie_Zakazy?before=343 ; https://t.me/s/Msk_regionstroy
    for name, title in {
        "otvalmoskva": "Отвалы / грунт / Москва",
        "vtorichka_boy": "Вторичка бой",
        "otvaly_svalki": "Отвалы свалки полигоны",
        "karrery": "Карьеры перевалки",
        "msk_regionstroy": "PROFсоюз MSK — стройка и прием грунта",
        "Goryachie_Zakazy": "Горячие заказы МСК МО — грунт и стройматериалы",
        "priemgrunta": "Прием грунта Москва МО",
    }.items():
        if not source_paid(name, title):
            monitor.add_candidate(name, title, "public catalog regional")
    review_source("samosval2", "Москва / Самосвалы / Грунт / Бой", "approval", "В описании группы требуется обратиться к администратору")
    for name in sorted(PRIORITY_SOURCE_USERNAMES):
        monitor.add_candidate(name, name, "existing base")
    for name in APPROVED_JOIN_BATCH:
        monitor.add_candidate(name, name, "checked public Telegram source")
    # Publicly listed candidate sources, not verified membership/permission.
    # https://search-t.me/channel/spectexnikaa
    # https://search-t.me/channel/spectehnikamsk
    # https://t.me/s/Goryachie_Zakazy?before=406
    # https://telepilotpro.com/telegram-directory/priemgrunta
    # https://ru.intelegram.one/chat/spectekhnika_oborudovanie
    for name, title in {
        "spectexnikaa": "Мск и МО — заявки на спецтехнику",
        "spectehnikamsk": "Запросы и заказы спецтехники Москва и МО",
        "sbor_postov": "Посты групп: нерудные, аренда спецтехники",
        "priemgrunta": "Приём грунта, самосвалы, Москва и МО",
        "spectekhnika_oborudovanie": "Спецтехника и оборудование — РФ",
        "samosvali_nerudnie_otvali": "Самосвалы и нерудные",
        # Additional publicly listed candidates (not confirmed membership).
        "spctehmoscow": "Биржа заказов спецтехники — Москва",
        "spec_mos": "Спецтехника. Москва. Аренда",
        "spectechnika": "Спецтехника МСК–СПБ — заказы",
        "spectekhnika_msk": "Спецтехника МСК — заявки",
        "mosrent": "Аренда спецтехники — Москва и МО",
        "arenda_spetstekhnika": "Аренда спецтехники — Москва и другие города",
        "samosvalwork": "Работа для самосвалов и тонаров",
        "promecogroup": "Самосвалы Москва — вывоз мусора",
        "specteh_zapchasti": "Спецтехника Москва и МО — заявки",
        "nerudkamaterialmsk": "Нерудные материалы Москва и МО",
        "samosvali_otvali_nerudnie": "Самосвалы, отвалы, нерудные",
        "rabota_dlya_samosvalov_promsru": "Работа для самосвалов и тонаров PROMS",
        "speczakazrf": "Спецтехника РФ — аренда, заказы",
        "moscow_podryady": "Москва и МО — подряды и спецтехника",
        "rentagzayavki": "Rentag — заявки на спецтехнику",
        "spectehnika_msk1": "Аренда спецтехники Москва",
        "ups2y1": "Нерудные материалы и самосвалы МСК",
        "nerudkamck": "Нерудные материалы Москва и МО",
        "bezprokladok": "Заявки — свалки, вторичка, нерудка",
        "svobodnaya_tekhnika": "Свободная техника — Москва и Подмосковье",
        "grun_pochvosmemi": "Грунт, почвосмеси",
        "otvaly_svalki": "Отвалы, свалки, полигоны",
        "snos_demontazh": "Снос и демонтаж",
        "stroyka_remonts": "Стройка и ремонт Москва и МО",
        "dorozhnye_raboty": "Дорожные работы",
        "blagoustroystvo_mo_msk": "Благоустройство Москва и МО",
        "rabotavmsk777": "Стройки Москвы и МО",
    }.items():
        monitor.add_candidate(name, title, "public directory")

    # Publicly listed new candidates, not claimed as joined or permission-verified.
    # https://tgden.com/ru/chat/spectexnika_zakazi
    # https://chatcrawler.app/v/stroyka_moskva1
    # https://t.me/msk_orders_1
    # https://chatcrawler.app/v/GuRuAs09
    # https://telegram.menu/%40MetraStroi
    # https://chatcrawler.app/v/stroitelMSKMO
    # https://tgden.com/ru/chat/nedvizhimostt
    for name,title in {
        "spectexnika_zakazi": "Срочные заказы на спецтехнику МСК/МО Диспетчер24",
        "stroyka_moskva1": "Стройка | Асфальт | Брусчатка | Бордюр | Москва",
        "msk_orders_1": "Заказы для строителей — Москва и МО",
        "guruas09": "Строительство Москва и МО. Объекты, подряды, рабочие",
        "metrastroi": "Строительство Москва и МО",
        "stroitelmskmo": "Стройки Москвы и МО — объекты, подряды",
        "nedvizhimostt": "Запад Самосвал МО МСК",
        "stroysnab_moskva": "Стройка, заказы, Москва",
    }.items():
        if not source_paid(name,title):
            monitor.add_candidate(name,title,"public catalog regional")

    # New public candidates from 2026-12-26. No claims of actual membership.
    # https://tgden.com/ru/chat/birzha_podryadov
    # https://t.me/highwaychat ; https://t.me/spectehnika_uslugi
    for name,title,review_reason in (
        ("birzha_podryadov","Биржа Подрядов | Заказы • Исполнители • Сотрудничество",""),
        ("highwaychat","Дороги | чат и доска объявлений дорожного строительства","Проверить правила и условия бесплатного просмотра заказов"),
        ("spectehnika_uslugi","Спецтехника | аренда | услуги | работа для спецтехники","В описании указано вступление через администратора"),
    ):
        if source_paid(name,title):
            continue
        monitor.add_candidate(name,title,"public catalog regional")
        if review_reason and not monitor.db.execute("SELECT 1 FROM source_review WHERE username=?",(name,)).fetchone() and not monitor.db.execute("SELECT 1 FROM sources WHERE username=? AND visible=1",(name,)).fetchone():
            review_source(name,title,"approval",review_reason)

    # Даём Telegram немного времени обновить список диалогов после вступления.
    if join_report["joined"]:
        await asyncio.sleep(2)

    # --------------------------------------------------------
    # СЧИТАЕМ ВСЕ ГРУППЫ И НАШ ПРИОРИТЕТНЫЙ СПИСОК
    # --------------------------------------------------------
    group_count = 0
    priority_visible = 0

    print(
        "\n📋 ГРУППЫ / КАНАЛЫ:",
        flush=True,
    )

    async for dialog in client.iter_dialogs():
        if dialog.is_group or dialog.is_channel:
            group_count += 1
            entity = dialog.entity

            priority_source = source_is_priority(entity)

            if priority_source:
                priority_visible += 1

            username = (
                getattr(entity, "username", None)
                or "-"
            )

            marker = "⭐" if priority_source else "  "

            print(
                f"{marker} GROUP {group_count}: "
                f"{dialog.name} | "
                f"@{username} | "
                f"ID: {dialog.id}",
                flush=True,
            )

    print(
        "\n📊 ВСЕГО ВИДНО ГРУПП/КАНАЛОВ:",
        group_count,
        flush=True,
    )

    print(
        "⭐ ИЗ НАШЕЙ СОБРАННОЙ БАЗЫ ВИДНО:",
        priority_visible,
        flush=True,
    )

    print(
        "👂 ЖДУ НОВЫЕ СООБЩЕНИЯ...",
        flush=True,
    )

    # --------------------------------------------------------
    # ТЕСТ
    # --------------------------------------------------------
    test_message = (
        "✅ МОНИТОР ЗАЯВОК ЗАПУЩЕН — WINTER PRO\n\n"
        f"Всего видно групп/каналов: {group_count}\n"
        f"Из нашей собранной базы видно: {priority_visible}\n"
        f"Автовступление: добавлено {len(join_report['joined'])}, "
        f"ошибок {len(join_report['failed'])}, "
        f"отложено {len(join_report['skipped'])}\n\n"
        "📬 Единая лента: все подходящие заявки приходят автоматически, без выбора техники.\n"
        "♻️ Отдельные уведомления об отвалах и площадках приёма в ЮВАО и ближнем МО; /dumps — история.\n"
        "📌 Точные 7–10, потенциальные зимние 5–6.\n"
        "🚫 Реклама, вакансии, новости и отчёты блокируются. Целевые зимние субподряды разрешены.\n"
        "🚫 Заявки на чужую технику блокируются.\n\n"
        "🚜 Наша техника: экскаватор-погрузчик, мини-погрузчик, HOWO/самосвал, каток.\n"
        "🏗 Наши работы: асфальтирование, благоустройство, основания, бордюры, земляные работы, вывоз/погрузка грунта.\n\n"
        "📍 Москва и Московская область. Ближайшие районы — приоритет.\n"
        "📞 Платные агрегаторы и автоматические посты без открытого контакта исключаются. Оригинальные заявки людей остаются.\n"
        "🔁 Дубли: не чаще 1 раза за 24 часа."
    )

    if await asyncio.to_thread(send_to_bot, test_message):
        print(
            "✅ ТЕСТОВОЕ СООБЩЕНИЕ В БОТА ОТПРАВЛЕНО",
            flush=True,
        )
    else:
        print(
            "❌ ТЕСТОВОЕ СООБЩЕНИЕ В БОТА НЕ УШЛО",
            flush=True,
        )

    # Отдельный короткий отчёт, если какие-то публичные группы не удалось добавить.
    if join_report["failed"]:
        failed_lines = [
            f"• @{username}: {reason}"
            for username, reason in join_report["failed"][:12]
        ]
        send_to_bot(
            "⚠️ НЕ УДАЛОСЬ АВТОМАТИЧЕСКИ ВСТУПИТЬ В НЕКОТОРЫЕ ГРУППЫ:\n\n"
            + "\n".join(failed_lines)
            + "\n\nЗакрытые группы и группы с заявкой на вступление нужно добавить вручную."
        )

    asyncio.create_task(
        crm_bot_loop()
    )

    await asyncio.to_thread(send_bot_part, ALL_STREAM_MENU, True)
    asyncio.create_task(source_maintenance_loop())
    await client.run_until_disconnected()


# ============================================================
# СТАРТ
# ============================================================

if __name__ == "__main__":
    try:
        asyncio.run(main())

    except KeyboardInterrupt:
        print(
            "Монитор остановлен.",
            flush=True,
        )

    except Exception as error:
        print(
            "❌ КРИТИЧЕСКАЯ ОШИБКА:",
            repr(error),
            flush=True,
        )
        raise
