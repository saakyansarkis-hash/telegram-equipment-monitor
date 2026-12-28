import tempfile
import unittest
from pathlib import Path
from winter_monitor import MonitorState, winter_priority, winter_tags, OUTSIDE, lead_rejection, dump_rejection

class WinterTests(unittest.TestCase):
    def test_snow_no_phone(self):
        result = winter_priority("Нужно вывезти снег с территории склада")
        self.assertIn("snow", result[1])
        self.assertGreaterEqual(result[0], 7)
    def test_truck_long(self):
        result = winter_priority("Требуются самосвалы на вывоз снега на месяц, Москва", True)
        self.assertIn("truck", result[1])
        self.assertIn("snow", result[1])
        self.assertGreaterEqual(result[0], 9)
    def test_excavator(self):
        self.assertIn("excavator", winter_tags("Нужен экскаватор-погрузчик на смену"))
        self.assertIn("excavator", winter_tags("JCB на завтра"))
    def test_mini(self):
        self.assertIn("mini", winter_tags("Нужен бобкэт на уборку снега"))
        self.assertIn("mini", winter_tags("миник на сегодня"))
    def test_ads(self):
        self.assertIsNone(winter_priority("Сдаю в аренду самосвал"))
        self.assertIsNone(winter_priority("Самосвал свободен сегодня"))
        self.assertIsNone(winter_priority("Нужен водитель самосвала"))
        self.assertIsNone(winter_priority("Требуется ручная уборка снега, дворники"))
        self.assertIsNone(winter_priority("Самосвал на завтра, заявка закрыта"))
    def test_unknown_loader(self):
        result = winter_priority("Нужен погрузчик на завтра")
        self.assertIn("ambiguous", result[1])
        self.assertLessEqual(result[0], 6)
    def test_no_crane(self):
        self.assertFalse(winter_tags("Нужен кран 25 т на парковку"))
    def test_other_region(self):
        self.assertTrue(OUTSIDE.search("Нужны самосвалы, Тульская область"))
    def test_owner_screenshot_false_positives(self):
        cases=[
            ("SHACMAN 6x4 440 л.с. — КДМ, кузов-самосвал из стали. Цена: 14 500 000 руб. В наличии: 3 единицы. С ЭПТС. Доставка по всей РФ, расчет лизинга.", "seller_ad"),
            ("Ищу людей на объекты, Москва и МО. Смены от 5000 руб, расчет после смены, в руки или на карту. Демонтаж, мусор, подсобка.", "recruitment"),
            ("Нужны запчасти АМТ / IVECO под заявку? Закроем быстро. Расходники, фильтры, двигатели. Самосвал.", "parts_or_repair"),
            ("Список грузовой и спецтехники в наличии: самосвалы FAW J6P 6x6, 2026 г.в., 460 л.с., 13 700 000 руб.", "seller_ad"),
            ("Компания ООО МЛК предлагает услуги спецтехники. В нашем распоряжении собственный парк техники: самосвалы, экскаваторы-погрузчики, дорожные катки.", "seller_ad"),
            ("Москва и МО, Санкт-Петербург, Ленинградская обл. Требуется экскаватор негабаритный, мощный с гидромолотом Тверская область, поселения Гузятино. 3 мес.", "outside_region"),
            ("Требуется экскаватор негабаритный с гидромолотом, Москва", "unsupported_excavator"),
            ("Куплю самосвал HOWO", "equipment_purchase"),
        ]
        for message,reason in cases:
            self.assertEqual(lead_rejection(message),reason,message)
            self.assertIsNone(winter_priority(message),message)
        self.assertTrue(dump_rejection("МСК\nКуплю песок и пескогрунт на самовывоз"))
        self.assertFalse(dump_rejection("Принимаем асфальтовый бой, Люберцы"))
    def test_real_customer_requests_preserved(self):
        for message in (
            "Нужны самосвалы 20 м3 на вывоз снега в Люберцах",
            "Требуется экскаватор-погрузчик JCB на завтра, Котельники",
            "Нужен мини-погрузчик на смену в Раменском",
            "Нужно вывезти снег, Москва",
            "Ищем подрядчика на асфальтирование дворов, Жуковский",
            "Нужен каток 4 тонны на укладку асфальта",
            "Принимаем грунт, полигон Люберцы",
            "Куплю асфальтовую крошку, Москва",
        ):
            self.assertIsNone(lead_rejection(message),message)
            self.assertFalse(dump_rejection(message),message)

    def test_strict_order_gate(self):
        from winter_monitor import relevant_order
        rejected=(
            "Здравствуйте, на даче навалило много снега, необходим человек для уборки кто сможет? Привезу и отвезу, теплый обед в конце, 3500р на руки",
            "Срочно требуются курьеры в компанию 4-5к руб/смена. Все расходы на проезд покрываем.",
            "Нужен курьер на самосвале, оплата за смену",
            "Срочно ищу человека на уборку снега в Люберцах",
            "Нужна ручная уборка снега лопатами с парковки",
            "Кто может почистить крышу от снега",
            "Срочно нужна работа, оплата проезда",
            "Ищем подрядчика на объект, подробности в ЛС",
            "Срочно, парковка, 5000 рублей",
            "Самосвалы в наличии, доставка по всей РФ",
        )
        accepted=(
            "Нужны самосвалы 20 м3 на вывоз снега в Люберцах",
            "Нужен экскаватор-погрузчик на смену",
            "JCB на завтра",
            "Нужен погрузчик на завтра",
            "Нужен каток 4 тонны на укладку асфальта",
            "Нужно вывезти снег с территории склада",
            "Требуется уборка снега на парковке ТЦ",
            "Нужен мини-погрузчик для уборки снега на даче",
            "Ищем подрядчика на асфальтирование дворов",
            "Нужно выполнить земляные работы в Котельниках",
            "Куплю асфальтовую крошку в Москве",
            "Нужен щебень с доставкой в Люберцы",
            "Нужно установить бордюр",
        )
        for msg in rejected:
            self.assertFalse(relevant_order(msg),msg)
        for msg in accepted:
            self.assertTrue(relevant_order(msg),msg)

    def test_address_map_links(self):
        from winter_monitor import extract_work_addresses, yandex_map_url, address_map_lines
        from urllib.parse import urlsplit, parse_qs
        cases=(
            ("На воскресенье нужен самосвал 15-20 кубов\nАдрес Новомещерский проезд дом 9 с1\nоплата безнал с ндс", "Новомещерский проезд дом 9 с1"),
            ("Москва, ул. Ленина, д. 12, корп. 2", "Москва, ул. Ленина, д. 12, корп. 2"),
            ("Адрес: новорязанское шоссе 15к2", "новорязанское шоссе 15к2"),
            ("Погрузка: ул. Строителей 5", "ул. Строителей 5"),
            ("Новомещерский проезд 9с1", "Новомещерский проезд 9с1"),
        )
        for msg,expected in cases:
            self.assertEqual(extract_work_addresses(msg),[expected],msg)
            url=yandex_map_url(expected)
            self.assertEqual(urlsplit(url).netloc,"yandex.ru")
            self.assertEqual(parse_qs(urlsplit(url).query)["text"],[expected])
            self.assertIn(url,address_map_lines(msg))
        self.assertEqual(extract_work_addresses("Нужен самосвал 20 кубов. Все расходы на проезд покрываем.\nТелефон: 89991234567"),[])
        self.assertEqual(address_map_lines("Адрес уточнить по телефону"),"")
        self.assertEqual(len(extract_work_addresses("Погрузка: ул. Строителей 5\nВыгрузка: ул. Ленина 12")),2)

    def test_owner_invites_parser(self):
        import ast, hashlib, json, os, re
        from unittest.mock import patch
        source=Path(__file__).with_name("main.py").read_text(encoding="utf-8")
        tree=ast.parse(source)
        nodes=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=="owner_invites"]
        self.assertEqual(len(nodes),1)
        ns={"os":os,"json":json,"re":re,"hashlib":hashlib,"INVITE_ENV":"OWNER_MONITOR_INVITES"}
        exec(compile(ast.Module(body=nodes,type_ignores=[]),"main.py","exec"),ns)
        sample=[["Самосвал","dummy_token_A1"],["Повтор","dummy_token_A1"],["Каток","dummy_token_B2"],["bad","https://bad.example"]]
        with patch.dict(os.environ,{"OWNER_MONITOR_INVITES":json.dumps(sample)}):
            result=ns["owner_invites"]()
            self.assertEqual(len(result),2)
            self.assertTrue(all(len(k)==64 for k in result))
            self.assertNotIn("dummy_token_A1",result)
        with patch.dict(os.environ,{"OWNER_MONITOR_INVITES":"invalid"}):
            self.assertEqual(ns["owner_invites"](),{})

    def test_provider_intent_overrides_advertising_question(self):
        from winter_monitor import lead_rejection, relevant_order, winter_priority
        offers=(
            "УСЛУГИ СПЕЦТЕХНИКИ! Нужна спецтехника? Мы к вашим услугам!\nМанипуляторы\nАвтокраны\nСамосвалы\nТракторы\nОперативная подача техники\nДоступные цены\nРаботаем с Лобни до Рогачево\nЗВОНИТЕ И ЗАКАЗЫВАЙТЕ!",
            "Нужен самосвал? Предоставим технику с водителем.",
            "Нужен экскаватор? Звоните и заказывайте.",
            "Услуги спецтехники. Самосвалы. Оперативная подача техники. Выгодные цены. Работаем по Москве.",
            "Нужна техника? Самосвалы, экскаваторы. Надежная техника, доступные цены.",
            "Нужен каток? Сдаем катки, самосвалы, экскаваторы.",
            "Асфальтирование. Принимаем заказы на благоустройство.",
        )
        for msg in offers:
            self.assertEqual(lead_rejection(msg),"seller_ad",msg)
            self.assertFalse(relevant_order(msg),msg)
            self.assertIsNone(winter_priority(msg),msg)
        orders=(
            "Нужен самосвал? Есть кто свободный на вывоз снега в Люберцах? Звоните.",
            "Нужна оперативная подача техники. Требуется самосвал на завтра.",
            "Нужны услуги спецтехники: экскаватор-погрузчик на смену в Москве.",
            "Нужен подрядчик на асфальтирование со своей техникой, без посредников.",
            "Нужен самосвал в Лобне, оплата безнал. Пишите цену.",
            "Кто может предоставить самосвал на вывоз грунта?",
            "Нужен каток 4 тонны, звоните по заявке.",
        )
        for msg in orders:
            self.assertIsNone(lead_rejection(msg),msg)
            self.assertTrue(relevant_order(msg),msg)

    def test_metro_payment_and_compact_alert(self):
        from winter_monitor import moscow_metro, payment_label, compact_lead_alert
        message="Заявка на завтра\nТушинская\nЭкскаватор погрузчик на смену\nПогрузить 3 машины\nБН с НДС"
        self.assertEqual(moscow_metro(message),["Москва, м. Тушинская"])
        self.assertEqual(moscow_metro("м. Рижская, на завтра"),["Москва, м. Рижская"])
        self.assertEqual(moscow_metro("Университет"),[])
        self.assertEqual(moscow_metro("Тушинская улица, дом 5"),[])
        for msg,expected in (
            ("БН с НДС","Безнал с НДС"),
            ("безнал с ндс по сканам","Безнал с НДС"),
            ("б/н без НДС","Безнал без НДС"),
            ("оплата нал","Наличные"),
            ("оплата наличными","Наличные"),
            ("с НДС","С НДС (форма не указана)"),
            ("без НДС","Без НДС (форма не указана)"),
            ("б/н","Безнал"),
            ("оплата не указана",""),
        ):
            self.assertEqual(payment_label(msg),expected,msg)
        alert=compact_lead_alert("ХОРОШАЯ ЗАЯВКА",8,"Экскаватор-погрузчик","Москва, м. Тушинская",message,"не указан","не указана","","+user","Группа","срочно","https://t.me/example/1",moscow_metro(message))
        self.assertIn("💳 Оплата: Безнал с НДС",alert)
        self.assertIn("https://yandex.ru/maps/?text=",alert)
        self.assertIn("Погрузить 3 машины",alert)
        self.assertIn("https://t.me/example/1",alert)
        self.assertNotIn("не указан",alert)
        self.assertNotIn("Причина:",alert)

    def test_short_dispatch_orders(self):
        from winter_monitor import relevant_order,dispatch_order,winter_priority,specific_work
        for message in (
            "Самосвал 20 кубов, завтра, Люберцы, БН с НДС",
            "Бобкэт 8 часов, 09:00, Котельники",
            "JCB 8 часов, оплата безнал",
            "Каток 4 тонны, завтра, Москва",
            "Вывоз снега 100 м3, сегодня, Люберцы",
            "Асфальтирование двора 500 м2, оплата безнал",
            "Заявка: ремонт дороги, завтра",
        ):
            self.assertTrue(dispatch_order(message),message)
            self.assertTrue(relevant_order(message),message)
        self.assertIn("roller",winter_priority("Каток 4 тонны, завтра, Москва")[1])
        self.assertEqual(specific_work("Необходимо уложить асфальт"),"дорожные работы / благоустройство")
        for message in (
            "Самосвал свободен завтра, 20 кубов, оплата безнал",
            "Аренда самосвалов 20 кубов, завтра, оплата безнал",
            "Самосвал 20 кубов",
            "Нужна спецтехника? Мы к вашим услугам! Самосвал 20 кубов, завтра",
            "Курьер сегодня 8 часов, оплата",
            "Ручная уборка снега, 8 часов, оплата",
            "Самосвал 20 кубов, завтра, Тверская область",
        ):
            self.assertFalse(dispatch_order(message),message)

    def test_storage(self):
        with tempfile.TemporaryDirectory() as path:
            filename = Path(path) / "monitor.db"
            state = MonitorState(filename)
            state.source("1", "Test", "testsource")
            state.count("1", "received")
            self.assertTrue(state.add_candidate("candidate1", "Candidate", "test"))
            self.assertFalse(state.add_candidate("candidate1", "Candidate", "test"))
            self.assertFalse(state.add_candidate("testsource", "Active", "test"))
            state.remember("key", "Test", ["truck"], 8, "https://t.me/testsource/1", "1", "срочно")
            state.count("1", "sent")
            state.db.close()
            state = MonitorState(filename)
            self.assertTrue(state.seen("key"))
            self.assertIn("Точные заявки: 1", state.stats_text())
            self.assertIn("candidate1", state.groups_text())
            self.assertIn("testsource", state.active_text())
            self.assertIn("https://t.me/testsource/1", state.leads_text("truck"))
            state.inventory([("2", "Candidate", "candidate1")])
            self.assertFalse(state.candidates())
            state.db.close()

if __name__ == "__main__":
    unittest.main()
