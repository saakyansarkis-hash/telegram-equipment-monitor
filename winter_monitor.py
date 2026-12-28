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
    "/potential — потенциальные заказы\n/groups — кандидаты (/groups 2 — следующая страница)\n/active — доступные источники\n"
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
    "roller": "🚧 КАТОК",
    "snow": "❄️ УБОРКА / ВЫВОЗ СНЕГА",
    "ambiguous": "❓ ПОГРУЗЧИК / ЭКСКАВАТОР — УТОЧНИТЬ ТИП",
}
PATTERNS = {
    "truck": r"\b(?:самосвал\w*|howo|хово|тонар\w*|самик\w*|тр[её]хосник\w*|четыр[её]хосник\w*)\b",
    "excavator": r"\b(?:экскаватор[\s-]*погрузчик\w*|экс[\s-]*погрузчик\w*|jcb|дж[и]?с[и]?б[и]?|жсб|петушок|петушка)\b",
    "mini": r"\b(?:мини[\s-]*погрузчик\w*|bobcat|бобк[эеа]т\w*|мксм|миник\w*|skid[\s-]*steer)\b",
    "roller": r"\b(?:виброкаток\w*|каток|катка|катком|катки|катков)\b",
    "snow": r"\b(?:снег\w*|снежн\w*|снегоубор\w*|снегопогруз\w*)\b.{0,60}\b(?:вывоз\w*|уборк\w*|чист\w*|расчист\w*|погруз\w*|убрат\w*|вывез\w*|чистит\w*|грузит\w*|утилиз\w*|убира\w*|таялк\w*)\b|\b(?:вывоз\w*|уборк\w*|чист\w*|расчист\w*|погруз\w*|убрат\w*|вывез\w*|чистит\w*|грузит\w*|утилиз\w*|убира\w*)\b.{0,60}\b(?:снег\w*|снежн\w*)\b|\bснегоубор\w*\b",
}
DEMAND = re.compile(r"\b(?:нуж\w*|надо|треб\w*|ищ\w*|закаж\w*|возьм\w*|заказ\w*|кто\s+(?:может|сможет|свободен|свободны|готов|выедет|выйдет|заберет|уберет|на\s+смену)|есть\s+(?:работа|объем|объём|заказ)|на\s+(?:смену|объект|завтра|сегодня)|выход\s+(?:сегодня|завтра)|работа\s+для)\b", re.I)
OFFER = re.compile(r"\b(?:продам|продаю|сдам|сдаю|сдаем|сдаём|оказываем|предлагаем|предлагаю|наш\s+автопарк|наша\s+техника|свободна\s+техника|свободны\s+самосвалы|свободен\s+(?:самосвал|погрузчик|экскаватор)|техника\s+свободна|ищу\s+работу|вакансия)\b", re.I)
LONG = re.compile(r"\b(?:постоян\w*|долгосроч\w*|длительн\w*|на\s+(?:сезон|месяц\w*|год\w*|всю\s+зиму|недел\w*|постоянку)|круглосуточно|ежедневно|24/7)\b", re.I)
URGENT = re.compile(r"\b(?:срочно|сегодня|сейчас|немедленно|на\s+завтра|завтра|ночью)\b", re.I)
MANUAL = re.compile(r"\b(?:ручн\w*\s+уборк\w*|дворник\w*|лопат\w*|разнорабоч\w*)\b", re.I)
FOREIGN_ONLY = re.compile(r"\b(?:автокран\w*|кран\w*|манипулятор\w*|автовышк\w*|бульдозер\w*|грейдер\w*|трал\w*|мини[\s-]*экскаватор\w*)\b", re.I)
SNOW_CONTEXT = re.compile(r"\b(?:снег\w*|снежн\w*|снегопад\w*|таялк\w*)\b", re.I)
OUTSIDE = re.compile(r"\b(?:санкт[\s-]*петербург\w*|спб|ленинградск\w*\s+област\w*|казан[ьи]|татарстан\w*|екатеринбург\w*|новосибирск\w*|краснодар\w*|соч[ии]|ростов[\s-]*на[\s-]*дону|воронеж\w*|самар\w*|омск\w*|перм[ьи]|челябинск\w*|нижн\w*\s+новгород\w*|тульск\w*\s+област\w*|калужск\w*\s+област\w*|тверск\w*\s+област\w*|рязанск\w*\s+област\w*|владимирск\w*\s+област\w*)\b", re.I)
STALE = re.compile(r"\b(?:не\s*актуальн\w*|заявк\w*\s+закрыт\w*|уже\s+нашли|техник\w*\s+найден\w*|заказ\s+закрыт)\b", re.I)
JOB = re.compile(r"\b(?:нуж\w*|треб\w*|ищ\w*)\s+(?:опытн\w*\s+)?(?:водител\w*|машинист\w*|оператор\w*|дворник\w*)\b", re.I)
STRONG_OFFER = re.compile(r"\b(?:самосвал\w*|погрузчик\w*|экскаватор\w*)\s+(?:свобод\w*|в\s+наличии|предлагаем)\b|\b(?:аренда|услуги)\s+спецтехник\w*\s+от\s+\d+|\b(?:свободны|свободен|свободна)\s+(?:\d+\s+)?(?:самосвал\w*|погрузчик\w*|экскаватор\w*|jcb|bobcat)\b", re.I)
SOURCE_NAME = re.compile(r"(?:спецтех|спец[\s-]*тех|самосвал|погрузчик|строй|строител|снег|грунт|жкх|подряд|перевоз|неруд|благоустрой|диспетчер)", re.I)
USERNAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]{4,31}$")

# Hard exclusions apply before scoring, independently of demand-like ad wording.
SELLER = re.compile(
    r"\b(?:прода[ею]м?|продам|продажа|поставляем|поставщик|дилер|лизинг\s+от|расчет\s+лизинга|с\s+эптс)\b"
    r"|\b(?:список|каталог|парк)\s+(?:грузов\w*\s+и\s+)?(?:спецтехник\w*|техник\w*|самосвал\w*|грузовик\w*)"
    r"|\b(?:спецтехник\w*|техник\w*|самосвал\w*|грузовик\w*)\s+в\s+наличии\b"
    r"|\bв\s+нашем\s+распоряжении\b|\bсобственн\w+\s+(?:автопарк|парк\s+(?:спец)?техник\w*)"
    r"|\b(?:компания|ооо|ип)\b[^.!?\n]{0,100}\bпредлага(?:ет|ем)\b"
    r"|\b(?:предлага(?:ю|ем|ет)|оказыва(?:ем|ет)|выполняем|предоставляем)\s+(?:услуг\w*|аренд\w*|спецтехник\w*|работ\w*)"
    r"|\b(?:сдам|сдаю|сдаем)\s+в\s+аренду\b|\bдоставка\s+по\s+всей\s+(?:рф|россии)\b",re.I)
PARTS = re.compile(
    r"\b(?:запчаст\w*|автозапчаст\w*|комплектующ\w*|расходник\w*|рукав\w*\s+высок\w*\s+давлен\w*)\b"
    r"|\b(?:ремонт|обслуживание|диагностика)\s+(?:двигател\w*|кпп|гидравлик\w*|спецтехник\w*)",re.I)
RECRUIT = re.compile(
    r"\b(?:ищ\w*|набира\w*|треб\w*|нуж\w*)\s+(?:(?:\d+|опытн\w*|подсобн\w*)\s+){0,3}(?:людей|человек|персонал\w*|рабоч\w*|разнорабоч\w*|подсобник\w*|водител\w*|машинист\w*|оператор\w*|дворник\w*)\b"
    r"|\b(?:ваканси\w*|трудоустройств\w*|ищу\s+работу|набор\s+персонала)\b"
    r"|\b(?:оплата|расчет)\s+после\s+смены\b.{0,100}\b(?:в\s+руки|на\s+карту|патент)\b",re.I|re.S)
HEAVY_EXCAVATOR = re.compile(
    r"\b(?:экскаватор\w*\s+(?:негабарит\w*|гусенич\w*|мощн\w*)|(?:негабарит\w*|гусенич\w*|мощн\w*)\s+экскаватор\w*)\b"
    r"|\b(?:экскаватор\w*)\b.{0,70}\b(?:гидромолот\w*|гусенич\w*|негабарит\w*)\b",re.I|re.S)
SALE_SPECS = re.compile(r"\b(?:19|20)\d{2}\s*г\s*\.?\s*в\b|\b\d{2,4}\s*л\s*\.?\s*с\b|\b(?:колесн\w*\s+формул\w*|п[- ]образн\w*\s+кузов|в\s+наличии\s*[:—-]?\s*\d+\s+единиц\w*)\b",re.I)
PURCHASE_MACHINE = re.compile(r"\b(?:куплю|купим|купить|приобрет\w*|покупа\w*)\s+(?:\d+\s+)?(?:нов\w*\s+|б/у\s+)?(?:самосвал\w*|howo|хово|экскаватор\w*|погрузчик\w*|каток\w*|спецтехник\w*)\b",re.I)
BUY_SAND = re.compile(r"\b(?:куплю|купим|покупаем|закупаем)\s+(?:чист\w*\s+)?(?:песок|пескогрунт\w*|щебен\w*|пгс)\b",re.I)
EXTRA_OUTSIDE = re.compile(r"\b(?:миасс\w*|твер[ьи]|г[у]зятин\w*|тула|туле|калуг\w*|рязань|рязани|владимир(?:е|а)?)\b",re.I)

# Generic words such as shift, urgency, object or travel are never enough.
PERSONNEL = re.compile(r"\b(?:нуж\w*|необходим\w*|треб\w*|ищ\w*|набира\w*|приглаша\w*)[\s:—-]+(?:(?:срочно|опытн\w*|\d+|один|одного|на\s+работу)\s+){0,4}(?:человек\w*|людей|курьер\w*|доставщик\w*|сотрудник\w*|грузчик\w*|комплектовщик\w*|упаковщик\w*|охранник\w*|продавец\w*|продавц\w*|менеджер\w*|повар\w*|уборщик\w*|дворник\w*|подсобник\w*|разнорабоч\w*|рабочи\w*)\b|\bкурьер\w*\b.{0,100}\b(?:смен\w*|зарплат\w*|выплат\w*)\b",re.I|re.S)
MACHINE = re.compile(r"\b(?:самосвал\w*|howo|хово|тонар\w*|самик\w*|экскаватор[\s-]*погрузчик\w*|экс[\s-]*погрузчик\w*|jcb|дж[и]?с[и]?б[и]?|жсб|петушок|петушка|мини[\s-]*погрузчик\w*|bobcat|бобк[эеа]т\w*|мксм|миник\w*|виброкаток\w*|каток|катка|катком|катки)\b",re.I)
ROAD = re.compile(r"\b(?:асфальтирован\w*|заасфальтиров\w*|благоустрой\w*|ямочн\w*\s+ремонт\w*|дорожн\w*\s+работ\w*|(?:укладк\w*|уложить)\s+(?:асфальт\w*|брусчатк\w*|плитк\w*)|(?:ремонт\w*|устройств\w*|строительств\w*|сделать|отремонтировать)\s+(?:дорожн\w*\s+покрыти\w*|дорог\w*|парковк\w*|тротуар\w*|основани\w*|асфальт\w*)|(?:установк\w*|установить|монтаж\w*|замен\w*)\s+(?:бордюр\w*|бортов\w*\s+кам\w*)|(?:демонтаж\w*|срезк\w*|фрезеровк\w*)\s+асфальт\w*|щебеночн\w*\s+основани\w*|песчан\w*\s+основани\w*)\b",re.I)
EARTH = re.compile(r"\b(?:землян\w*\s+работ\w*|(?:разработк\w*|выемк\w*|вывоз\w*|вывезти|погрузк\w*|погрузить|замен\w*)\s+(?:строительн\w*\s+)?(?:грунт\w*|земл\w*|боя\b|бой\b)|(?:копк\w*|выкопать|рыть|разработать|отрыть)\s+(?:котлован\w*|транше\w*)|планировк\w*\s+(?:территори\w*|участк\w*|грунт\w*)|(?:отсыпк\w*|отсыпать)\s+(?:территори\w*|участ\w*|дорог\w*|площадк\w*)|обратн\w*\s+засыпк\w*|утилизац\w*\s+грунт\w*)\b",re.I)
MATERIAL_ORDER = re.compile(r"\b(?:асфальт\w*\s+(?:крошк\w*|скол\w*|лом\w*|срез\w*|бой\b)|фрезерат\w*|лом\s+асфальт\w*|бой\s+асфальт\w*)\b",re.I)
MATERIAL_DELIVERY = re.compile(r"\b(?:доставк\w*|доставить|привезти|привезет|перевезти|перевозк\w*)\b.{0,45}\b(?:пес\w*|щеб\w*|грунт\w*|асфальт\w*|пгс)\b|\b(?:пес\w*|щеб\w*|грунт\w*|асфальт\w*|пгс)\b.{0,45}\b(?:с\s+доставк\w*|доставить|привезти|перевезти)\b",re.I|re.S)
SNOW_HAUL = re.compile(r"\b(?:вывоз\w*|вывезти|погруз\w*)\b.{0,60}\bснег\w*\b|\bснег\w*\b.{0,60}\b(?:вывоз\w*|вывезти|погруз\w*)\b",re.I|re.S)
SNOW_SITE = re.compile(r"\b(?:механиз\w*|спецтехник\w*|трактор\w*|парковк\w*|склад\w*|промзон\w*|логистическ\w*\s+центр\w*|проезж\w*\s+част\w*|дорог\w*|дворов\w*\s+территори\w*|жкх|тц|жк)\b|\b\d[\d ]*\s*(?:м2|м²|кв\.?\s*м|га)\b",re.I)
MANUAL_SNOW = re.compile(r"\b(?:ручн\w*|лопат\w*|дворник\w*|разнорабоч\w*|подсобник\w*|человек\w*|людей|на\s+руки|крыши|кровл\w*)\b",re.I)
ORDER_INTENT = re.compile(r"\b(?:нуж\w*|необходим\w*|треб\w*|ищ\w*|надо|заказать|закажу|закажем|возьм\w*\s+в\s+аренду|арендовать|кто\s+(?:может|сможет|готов|свобод\w*|привезет|вывезет|доставит|возьмется|сделает)|есть\s+(?:работа|объем|заказ)|куплю|купим|покупаем|закупаем)\b",re.I)
OPERATION = re.compile(r"\b(?:на\s+(?:смену|объект|завтра|сегодня|ночь|месяц\w*|недел\w*)|смена|рейс\w*|плечо|ставка|подача|работа\s+для)\b",re.I)

# Dispatcher shorthand: accept concrete orders without "нужен" only with
# independent operational details; generic rental advertising is not enough.
DISPATCH_SIGNALS=(
    re.compile(r"\b(?:завтра|сегодня|послезавтра|срочно|утром|вечером|ночью|понедельник|вторник|среду|четверг|пятницу|субботу|воскресенье)\b|\b\d{1,2}[.:]\d{2}\b|\b\d{1,2}[./]\d{1,2}\b",re.I),
    re.compile(r"\b\d+(?:[.,]\d+)?\s*(?:час(?:а|ов)?|ч\b|смен\w*|рейс\w*|машин\w*|куб\w*|м[23²³]|тонн\w*|т\b|км\b)\b",re.I),
    re.compile(r"\b(?:оплат\w*|безнал\w*|б\s*/?\s*н|ндс|наличными|ставка|расчет)\b|\b\d[\d ]{2,}\s*(?:руб\w*|₽|р\b)",re.I),
    re.compile(r"\b(?:погрузить|вывезти|перевезти|загрузить|разгрузить|плечо|маршрут|погрузка|выгрузка|копать|разровнять|уплотнить)\b",re.I),
)
DISPATCH_HEADING=re.compile(r"(?m)^\s*(?:заявка|заказ|объект)\s*[:№—-]",re.I)
DISPATCH_PROVIDER=re.compile(r"\b(?:свободн\w*|свободен|свободна|свободны|освободил\w*|освобожда\w*|аренда|услуги|сдается|сдаются|ищем\s+заказы|ищу\s+заказы|готов\w*\s+работать|от\s+\d+\s*(?:руб|р\b|₽))\b",re.I)
def specific_work(text):
    if ROAD.search(text):
        return "дорожные работы / благоустройство"
    if EARTH.search(text):
        return "земляные работы"
    return ""

def dispatch_order(text):
    t=(text or "").casefold().replace("ё","е")
    if lead_rejection(t) or dump_rejection(t) or STALE.search(t) or OFFER.search(t) or STRONG_OFFER.search(t):
        return False
    if DISPATCH_PROVIDER.search(t) or (SNOW_CONTEXT.search(t) and MANUAL_SNOW.search(t)):
        return False
    if not (MACHINE.search(t) or specific_work(t) or SNOW_HAUL.search(t)):
        return False
    cues=sum(bool(p.search(t)) for p in DISPATCH_SIGNALS)
    return cues>=2 or (cues>=1 and bool(DISPATCH_HEADING.search(t)))

def relevant_order(text):
    t=(text or "").casefold().replace("ё","е")
    if lead_rejection(t) or dump_rejection(t) or STALE.search(t):
        return False
    tags=winter_tags(t)
    machine=bool(MACHINE.search(t) or "ambiguous" in tags)
    snow=bool(SNOW_CONTEXT.search(t))
    if snow and MANUAL_SNOW.search(t) and not (machine or SNOW_HAUL.search(t)):
        return False
    specific=bool(machine or ROAD.search(t) or EARTH.search(t) or MATERIAL_ORDER.search(t)
                  or MATERIAL_DELIVERY.search(t) or (snow and (SNOW_HAUL.search(t) or ("snow" in tags and SNOW_SITE.search(t)))))
    return specific and bool(ORDER_INTENT.search(t) or (machine and OPERATION.search(t)) or dispatch_order(t))

# Provider intent overrides demand-like advertising questions ("Нужна техника?").
# Do not block a customer merely for mentioning "услуги", "цена" or "звоните".
PROVIDER_DIRECT = re.compile(
    r"\b(?:мы\s+)?к\s+вашим\s+услугам\b"
    r"|\b(?:звоните|пишите|обращайтесь)\s*(?:[,!—-]\s*)?(?:и\s+)?(?:заказывайте|бронируйте|оформляйте\s+заказ)\b"
    r"|\b(?:заказывайте|закажите|бронируйте)\s+(?:у\s+нас|нашу\s+техник\w*|спецтехник\w*|самосвал\w*|услуг\w*)"
    r"|\b(?:предоставим|предоставляем|предоставляет|предложим|предлагает|предлагаем|окажем)\s+(?:в\s+аренду\s+)?(?:спецтехник\w*|техник\w*|самосвал\w*|экскаватор\w*|погрузчик\w*|каток\w*|услуг\w*)"
    r"|\b(?:сдаем|сдаю|сдам|сдает)\s+(?:свою\s+|нашу\s+)?(?:спецтехник\w*|самосвал\w*|экскаватор\w*|погрузчик\w*|каток\w*|катк\w*)"
    r"|\b(?:наш|нашем|нашего)\s+(?:парк\s+техник\w*|автопарк\w*)"
    r"|\b(?:принимаем|принимаю)\s+заказы\s+на\s+(?:аренд\w*|услуг\w*|асфальтирован\w*|благоустрой\w*|вывоз\w*)",
    re.I,
)
PROVIDER_CUES = (
    re.compile(r"\b(?:оперативн\w*|быстр\w*|своевременн\w*)\s+подач\w*\s+(?:спец)?техник\w*",re.I),
    re.compile(r"\b(?:доступн\w*|выгодн\w*|низк\w*|лучш\w*|конкурентн\w*)\s+(?:цен\w*|тариф\w*)",re.I),
    re.compile(r"\b(?:работаем|обслуживаем|выезжаем)\s+(?:по|в|с|на|от)\b",re.I),
    re.compile(r"\b(?:надежн\w*|исправн\w*|современн\w*)\s+(?:спец)?техник\w*",re.I),
    re.compile(r"\b(?:индивидуальн\w*\s+подход|гаранти\w*\s+качеств\w*|без\s+посредник\w*|любая\s+форма\s+оплат\w*)\b",re.I),
    re.compile(r"\b(?:звоните|обращайтесь|заказывайте|бронируйте)\b",re.I),
)
PROVIDER_QUESTION = re.compile(r"\b(?:нуж\w*|ищете|требуется|необходим\w*)\s+(?:[а-я0-9-]+\s+){0,3}(?:спецтехник\w*|техник\w*|самосвал\w*|экскаватор\w*|погрузчик\w*|каток\w*|услуг\w*)\s*[?!]",re.I)
PROVIDER_SERVICE = re.compile(r"\b(?:услуг\w*\s+спецтехник\w*|аренд\w*\s+(?:спецтехник\w*|самосвал\w*|экскаватор\w*|погрузчик\w*)|асфальтирован\w*|благоустрой\w*)\b",re.I)

def provider_advertisement(text):
    t=(text or "").casefold().replace("ё","е")
    if PROVIDER_DIRECT.search(t):
        return True
    # A sales slogan plus a second independent promotional signal, or three
    # promotional signals in a service ad, is stronger than an isolated question.
    cues=sum(bool(p.search(t)) for p in PROVIDER_CUES)
    return bool((PROVIDER_QUESTION.search(t) and cues>=2) or
                (PROVIDER_SERVICE.search(t) and cues>=3))

def lead_rejection(text):
    t=(text or "").casefold().replace("ё","е")
    if OUTSIDE.search(t) or EXTRA_OUTSIDE.search(t):
        return "outside_region"
    if RECRUIT.search(t) or PERSONNEL.search(t):
        return "recruitment"
    if PARTS.search(t):
        return "parts_or_repair"
    if provider_advertisement(t) or SELLER.search(t) or (SALE_SPECS.search(t) and re.search(r"\b(?:цена|в\s+наличии|рестайлинг|эптс)\b",t)):
        return "seller_ad"
    if PURCHASE_MACHINE.search(t):
        return "equipment_purchase"
    if HEAVY_EXCAVATOR.search(t) and not re.search(PATTERNS["excavator"],t,re.I):
        return "unsupported_excavator"
    return None

def dump_rejection(text):
    t=(text or "").casefold().replace("ё","е")
    # Buying construction sand for self-pickup is not a disposal facility.
    return bool(BUY_SAND.search(t) and not re.search(r"\b(?:отвал\w*|полигон\w*|пункт\s+приема|площадк\w*\s+приема|принимаем|приемка)\b",t))

# Work-site addresses only: use street + house, never send a full lead or phone to Maps.
_STREET_KIND=r"(?:улица|ул\.?|проезд|пр[- ]?д\.?|проспект|пр[- ]?т\.?|шоссе|ш\.?|переулок|пер\.?|бульвар|бул\.?|наб(?:ережная)?\.?|площадь|пл\.?|тупик|аллея)"
_NAME_WORD=r"(?:[А-Яа-яЁё][А-Яа-яЁё-]{1,39}|\d{1,2}[- ]?(?:я|й|ая|ый|ой))"
_HOUSE=r"(?:\s*(?:дом|д\.?|владение|вл\.?)\s*)?\d{1,4}(?:/\d{1,4})?(?:[А-Яа-яЁё](?![А-Яа-яЁё0-9]))?"
# Compact building suffixes such as 9с1 and 12к2 are valid.
_BUILDING=r"(?:[ \t]*,?[ \t]*(?:строение|стр\.?|с\.?|корпус|корп\.?|к\.?)\s*\d{1,3}[А-Яа-яЁё]?(?![\w])){0,2}"
_NUMBER=r"[ \t]*,?[ \t]*"+_HOUSE+_BUILDING+r"(?![\w])"
_PREFIX_STREET=re.compile(r"(?<!\w)"+_STREET_KIND+r"\s+(?:"+_NAME_WORD+r"\s+){0,3}"+_NAME_WORD+_NUMBER,re.I)
# For suffix streets, match names with an uppercase initial or numbered ordinal.
_SUFFIX_WORD=r"(?:[А-ЯЁ][а-яёА-ЯЁ-]{1,39}|\d{1,2}[- ]?(?:я|й|ая|ый|ой))"
_SUFFIX_STREET=re.compile(r"(?<!\w)(?:"+_SUFFIX_WORD+r"\s+){1,4}(?i:"+_STREET_KIND+_NUMBER+r")")
_LABEL=re.compile(r"(?:^|[;.!?]\s*)\s*(?:адрес(?:\s+(?:объекта|работ|погрузки|выгрузки))?|место\s+работ|погрузка|выгрузка)\s*[:—-]?\s*",re.I)
_LABEL_SUFFIX=re.compile(r"(?<!\w)(?:"+_NAME_WORD+r"\s+){1,4}"+_STREET_KIND+_NUMBER,re.I)
_CITY=re.compile(r"(?:^|[,;]\s*)(?:(?:г(?:ород)?\.?\s+)([А-ЯЁ][а-яёА-ЯЁ-]+(?:\s+[А-ЯЁ][а-яёА-ЯЁ-]+)?)|(Москва|Люберцы|Котельники|Дзержинский|Лыткарино|Жуковский|Раменское|Балашиха|Реутов|Домодедово|Видное|Подольск|Химки|Красногорск|Одинцово|Мытищи|Королев|Королёв|Бронницы|Томилино|Красково|Островцы))\s*[, ]*$",re.I)

def extract_work_addresses(text):
    addresses=[]
    seen=set()
    for line in (text or "").splitlines():
        # No cross-line match: avoids mistaking a phone, price or next sentence for a house.
        label=_LABEL.search(line)
        segment=line[label.end():] if label else line
        matches=list(_PREFIX_STREET.finditer(segment))+list(_SUFFIX_STREET.finditer(segment))
        if label:
            # Lowercase street names are accepted after an explicit address label.
            matches+=list(_LABEL_SUFFIX.finditer(segment))
        for m in sorted(matches,key=lambda x:(x.start(),-(x.end()-x.start()))):
            address=" ".join(m.group(0).strip(" ,").split())
            # Remove leading city from a suffix match when separated explicitly;
            # otherwise preserve source wording. Never assume a city from chat title.
            city=_CITY.search(segment[:m.start()].strip())
            if city:
                address=(city.group(1) or city.group(2))+", "+address
            if len(address)>160 or len(address)<5:
                continue
            key=address.casefold().replace("ё","е")
            if any(key in old or old in key for old in seen):
                continue
            seen.add(key)
            addresses.append(address)
            if len(addresses)>=3:
                return addresses
    return addresses

def yandex_map_url(address):
    from urllib.parse import urlencode, quote
    return "https://yandex.ru/maps/?"+urlencode({"text":address},quote_via=quote)

def address_map_lines(text):
    return "".join(f"📍 Адрес из заявки: {a}\n🗺 Яндекс Карты: {yandex_map_url(a)}\n" for a in extract_work_addresses(text))

# Recognise a conservative set of Moscow metro names. A bare name must
# occupy its own line (or follow a location marker); ambiguous names require metro.
METRO_NAMES = (
    "Тушинская", "Сходненская", "Планерная", "Спартак", "Щукинская",
    "Строгино", "Мякинино", "Волоколамская", "Митино", "Пятницкое шоссе",
    "Речной вокзал", "Ховрино", "Беломорская", "Водный стадион", "Войковская",
    "Сокол", "Аэропорт", "Динамо", "Белорусская", "Рижская", "ВДНХ",
    "Ботанический сад", "Свиблово", "Бабушкинская", "Медведково",
    "Алтуфьево", "Бибирево", "Отрадное", "Владыкино", "Петровско-Разумовская",
    "Дмитровская", "Тимирязевская", "Савеловская", "Марьина Роща",
    "Курская", "Бауманская", "Электрозаводская", "Семеновская",
    "Партизанская", "Измайловская", "Первомайская", "Щелковская",
    "Перово", "Новогиреево", "Новокосино", "Шоссе Энтузиастов", "Авиамоторная",
    "Площадь Ильича", "Римская", "Таганская", "Марксистская", "Пролетарская",
    "Волгоградский проспект", "Текстильщики", "Кузьминки", "Рязанский проспект",
    "Выхино", "Лермонтовский проспект", "Жулебино", "Котельники", "Некрасовка",
    "Лухмановская", "Улица Дмитриевского", "Косино", "Юго-Восточная", "Окская",
    "Стахановская", "Нижегородская", "Печатники", "Волжская", "Люблино",
    "Братиславская", "Марьино", "Борисово", "Шипиловская", "Зябликово",
    "Красногвардейская", "Домодедовская", "Орехово", "Царицыно", "Кантемировская",
    "Каширская", "Коломенская", "Технопарк", "Автозаводская", "Павелецкая",
    "Нагатинская", "Нагорная", "Нахимовский проспект", "Севастопольская",
    "Чертановская", "Южная", "Пражская", "Улица Академика Янгеля",
    "Аннино", "Бульвар Дмитрия Донского", "Улица Старокачаловская",
    "Ясенево", "Теплый Стан", "Коньково", "Беляево", "Калужская", "Новые Черемушки",
    "Профсоюзная", "Академическая", "Ленинский проспект", "Октябрьская",
    "Университет", "Проспект Вернадского", "Юго-Западная", "Тропарево",
    "Румянцево", "Саларьево", "Филатов Луг", "Прокшино", "Ольховая",
    "Рассказовка", "Новопеределкино", "Боровское шоссе", "Солнцево", "Говорово",
    "Озерная", "Мичуринский проспект", "Раменки", "Ломоносовский проспект",
    "Минская", "Парк Победы", "Кутузовская", "Фили", "Багратионовская",
    "Филевский парк", "Пионерская", "Кунцевская", "Молодежная", "Крылатское",
)
_METRO_AMBIGUOUS = {"спартак","сокол","аэропорт","динамо","отрадное","фили","университет","южная","октябрьская","парк победы","технопарк","первомайская","академическая","минская","орехово","борисово","перово","люблино","марьино","царицыно","выхино","котельники","раменки","солнцево","строгино","митино","кузьминки","текстильщики","некрасовка"}
def moscow_metro(text):
    t=(text or "").casefold().replace("ё","е")
    result=[]
    for name in sorted(METRO_NAMES,key=len,reverse=True):
        n=name.casefold().replace("ё","е")
        p=re.escape(n).replace(r"\ ",r"[ \t]+")
        explicit=re.search(r"(?<!\w)(?:метро|м\.)[ \t]*[«\"]?"+p+r"(?!\w)",t)
        standalone=n not in _METRO_AMBIGUOUS and re.search(r"(?m)^[ \t]*(?:(?:адрес|район|место)[ \t]*[:—-]?[ \t]*)?[«\"]?"+p+r"[»\"]?[ \t]*[,.;]?[ \t]*$",t)
        if explicit or standalone:
            result.append("Москва, м. "+name)
    return result[:3]

# Capture payment mode and VAT separately from the numerical rate.
_NONCASH=r"(?:безнал(?:ичн\w*)?(?:[ \t]+расчет\w*)?|б[ \t]*/?[ \t]*н|без[ \t]+нал(?:а|ичный[ \t]+расчет)?|по[ \t]+счету)"
_CASH=r"(?:наличный[ \t]+расчет|нал(?:ичными|ичн\w*|ом|а)?)"
def payment_label(text):
    t=(text or "").casefold().replace("ё","е")
    forms=[]
    # Match the VAT qualifier immediately following a payment mode.
    for m in re.finditer(r"(?<!\w)("+_NONCASH+r"|"+_CASH+r")(?!\w)(?:[ \t,;:—-]*(с[ \t]*ндс|без[ \t]*ндс|б[ \t]*/[ \t]*ндс|ндс)(?!\w))?",t):
        if re.search(r"\b(?:не|без)\s*$",t[max(0,m.start()-8):m.start()]):
            continue
        mode=m.group(1)
        vat=m.group(2) or ""
        is_non=bool(re.fullmatch(_NONCASH,mode))
        label="Безнал" if is_non else "Наличные"
        if vat.startswith("без") or re.match(r"б\s*/",vat):
            label+=" без НДС"
        elif vat.startswith("с"):
            label+=" с НДС"
        elif vat=="ндс":
            label+=" (НДС указан, уточнить)"
        if label not in forms:
            forms.append(label)
    if forms:
        return " / ".join(forms)
    if re.search(r"\bбез\s+ндс\b|\bб\s*/\s*ндс\b",t):
        return "Без НДС (форма не указана)"
    if re.search(r"\bс\s+ндс\b",t):
        return "С НДС (форма не указана)"
    return ""

def compact_lead_alert(priority,score,category,geo_line,text,area,price,phone,tg_contact,chat_name,term,message_link,metro=()):
    lines=[f"{priority} · {score}/10",category]
    if geo_line and geo_line!="не указан":
        lines.append("📍 "+geo_line)
    maps=address_map_lines(text).strip()
    if maps:
        lines.append(maps)
    elif metro:
        lines.append("🗺 Яндекс Карты: "+yandex_map_url(metro[0]))
    payment=payment_label(text)
    if price and price!="не указана":
        lines.append("💰 Ставка: "+price)
    if payment:
        lines.append("💳 Оплата: "+payment)
    if area and area!="не указан":
        lines.append("📐 "+area)
    if term and term!="уточнить":
        lines.append("📅 "+term)
    if phone:
        lines.append("📞 "+phone)
    if tg_contact:
        lines.append("💬 "+tg_contact)
    lines.extend(["","📝 "+text,"","📢 "+chat_name])
    if message_link:
        lines.append("🔗 "+message_link)
    return "\n".join(lines)

def day_key():
    return datetime.now(MSK).date().isoformat()

def winter_tags(text):
    text = (text or "").lower().replace("ё", "е")
    tags = [key for key, pattern in PATTERNS.items() if re.search(pattern, text, re.I | re.S)]
    if tags and SNOW_CONTEXT.search(text) and "snow" not in tags:
        tags.append("snow")
    if not tags and re.search(r"\b(?:погрузчик\w*|экскаватор\w*)\b", text) and DEMAND.search(text) and not re.search(r"\b(?:гусеничн\w*|фронтальн\w*|вилочн\w*|мини[\s-]*экскаватор\w*)\b", text):
        tags = ["ambiguous"]
    if tags == ["snow"] and re.search(r"\b(?:гусеничн\w*|фронтальн\w*|вилочн\w*)\s+(?:погрузчик\w*|экскаватор\w*)\b", text):
        tags.append("ambiguous")
    return tags

def winter_priority(text, local=False, contact=False):
    if lead_rejection(text):
        return None
    tags = winter_tags(text)
    if not tags or STALE.search(text) or JOB.search(text):
        return None
    if STRONG_OFFER.search(text) and not re.search(r"\bкто\s+свобод", text, re.I):
        return None
    if OFFER.search(text) and not re.search(r"\bкто\s+(?:свободен|свободны)|\b(?:нужен|нужна|нужны|требуются|требуется)\b", text, re.I):
        return None
    if MANUAL.search(text) and not any(x != "snow" for x in tags) and not re.search(r"механиз|техник|вывоз|погруз", text, re.I):
        return None
    if FOREIGN_ONLY.search(text) and not any(x != "snow" for x in tags):
        return None
    demand = bool(DEMAND.search(text))
    if not demand and not (dispatch_order(text) or URGENT.search(text) or LONG.search(text) or re.search(r"\b(?:смен\w*|рейс\w*|ставк\w*|объ[её]м\w*|подач\w*|объект\w*)\b", text, re.I)):
        return None
    score = 5 + int(demand) * 2 + int(local) + int(contact) + int(bool(URGENT.search(text))) + int(bool(LONG.search(text)))
    if "snow" in tags and len(tags) > 1:
        score += 1
    if not demand or "ambiguous" in tags:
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
        day = day_key()
        self.db.execute("INSERT OR IGNORE INTO counters(day,source) VALUES(?,?)", (day, str(source)))
        self.db.execute(f"UPDATE counters SET {field}={field}+1 WHERE day=? AND source=?", (day, str(source)))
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

    def candidates(self, limit=20, offset=0):
        return self.db.execute("""SELECT c.* FROM candidates c WHERE NOT EXISTS(
            SELECT 1 FROM sources s WHERE s.username=c.username AND s.visible=1)
            ORDER BY c.added DESC LIMIT ? OFFSET ?""", (limit, offset)).fetchall()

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

    def stats_text(self, day=None):
        day = day or day_key()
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

    def groups_text(self, page=1):
        n = self.db.execute("SELECT count(*) FROM sources WHERE visible=1").fetchone()[0]
        rows = self.candidates(20, (page-1)*20)
        lines = [f"📡 Доступно источников: {n}", f"Кандидаты для ручного вступления, страница {page} (до 20):"]
        lines.extend(f"• {r['title']} — https://t.me/{r['username']}" for r in rows)
        if not rows:
            lines.append("Пока нет новых кандидатов. Используйте /discover или /addgroup @username.")
        lines.append(f"/groups {page+1} — следующая страница; /active — подключённые.")
        return "\n".join(lines)

    def active_text(self, page=1):
        n = self.db.execute("SELECT count(*) FROM sources WHERE visible=1").fetchone()[0]
        rows = self.db.execute("SELECT title,username FROM sources WHERE visible=1 ORDER BY title LIMIT 30 OFFSET ?", ((page-1)*30,)).fetchall()
        lines = [f"Доступные источники: {n} | страница {page}"]
        lines.extend(f"• {r[0]} {'@' + r[1] if r[1] else '(без публичной ссылки)'}" for r in rows)
        lines.append(f"/active {page+1} — следующая страница")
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
