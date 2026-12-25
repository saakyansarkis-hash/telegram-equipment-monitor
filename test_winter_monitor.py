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
