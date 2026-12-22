import tempfile
import unittest
from pathlib import Path
from winter_monitor import MonitorState, winter_priority, winter_tags, OUTSIDE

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
