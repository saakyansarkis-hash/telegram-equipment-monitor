import datetime as dt
import unittest
from unittest.mock import patch, AsyncMock
from tender_monitor import normalize, estimate, TenderMonitor, MSK

class TenderTests(unittest.IsolatedAsyncioTestCase):
    def row(self,**changes):
        return dict({"reg_number":"0123456789","title":"Выполнение работ по асфальтированию двора","region":"Москва","law":"44","price":500000,"deadline_date":"2099-12-01T10:00:00+03:00","status_label":"Подача заявок"},**changes)
    def test_filters(self):
        now=dt.datetime(2026,12,24,tzinfo=MSK)
        self.assertIsNotNone(normalize(self.row(),now))
        self.assertIsNotNone(normalize(self.row(price=20000000,region="Московская область",title="Ямочный ремонт дорог",law="223"),now))
        for changes in ({"price":499999},{"price":20000001},{"region":"Тверская область"},{"title":"Аренда экскаватора"},{"title":"Поставка асфальтобетонной смеси для благоустройства"},{"deadline_date":"2020-01-01"},{"status_label":"Отменена"},{"price":"NaN"},{"law":"unknown"}):
            self.assertIsNone(normalize(self.row(**changes),now),changes)
    def test_cost(self):
        result=estimate(6,5,100,30,20,400)
        self.assertEqual(result["Рабочие"],300000)
        self.assertEqual(result["Лизинг"],60000)
        self.assertEqual(sum(result.values()),1102000)
        with self.assertRaises(ValueError):
            estimate(-1,5,0,0,0,0)
    async def test_deduplication(self):
        monitor=TenderMonitor(":memory:",lambda text:True)
        monitor.say=AsyncMock(return_value=True)
        item=normalize(self.row())
        try:
            with patch("tender_monitor.scan",return_value=([item],False)):
                await monitor.run_scan()
                await monitor.run_scan()
            self.assertEqual(monitor.say.await_count,1)
        finally:
            monitor.db.close()
