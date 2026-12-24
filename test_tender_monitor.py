import datetime as dt
import json
import unittest
from unittest.mock import patch, AsyncMock
from tender_monitor import normalize, estimate, TenderMonitor, MSK, category, geo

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
    def test_false_positives_from_owner(self):
        for title in (
            'Оказание услуг по изготовлению рукавов высокого давления с поставкой для автотранспорта МБУ "Комбинат благоустройства"',
            "Оказание услуг по текущему содержанию и подбору мусора с объектов благоустройства",
            "Выполнение работ по устройству электрохимзащиты на объекте с благоустройством территории",
            "Выполнение изыскательских работ, разработка проектной документации на строительство тепловой сети с благоустройством",
            "Оказание услуг по уборке территории объектов благоустройства",
            "Выполнение работ по озеленению территории в рамках благоустройства",
            "Поставка асфальтовой смеси для благоустройства"):
            self.assertIsNone(normalize(self.row(title=title)),title)
        for title in (
            "Выполнение работ по асфальтированию дворовой территории",
            "Выполнение работ по благоустройству территории в Люберцах",
            "Выполнение работ по ремонту асфальтобетонного покрытия",
            "Ямочный ремонт дорог",
            "Комплексное благоустройство территории"):
            self.assertIsNotNone(normalize(self.row(title=title)),title)
    def test_geo(self):
        near=normalize(self.row(title="Ямочный ремонт дорог в Люберцах"))
        other=normalize(self.row(title="Ямочный ремонт дорог в Клину",customer_name="Люберцы"))
        self.assertLess(geo(near)[0],geo(other)[0])
        self.assertLess(geo(other,"Клину")[0],geo(near,"Клину")[0])
    async def test_silent_catalog(self):
        monitor=TenderMonitor(":memory:",lambda text:True)
        monitor.say=AsyncMock(return_value=True)
        item=normalize(self.row())
        try:
            with patch("tender_monitor.scan",return_value=([item],False)):
                await monitor.run_scan()
                await monitor.run_scan()
            monitor.say.assert_not_awaited()
            self.assertEqual(len(monitor.catalog()),1)
            bad=dict(item,id="bad",title="Оказание услуг по уборке объектов благоустройства")
            monitor.db.execute("INSERT INTO tender_items(id,payload) VALUES(?,?)",("bad",json.dumps(bad)))
            self.assertEqual(len(monitor.catalog()),1)
            with patch("tender_monitor.scan",side_effect=RuntimeError("test")):
                await monitor.run_scan()
            monitor.say.assert_not_awaited()
            self.assertEqual(len(monitor.catalog()),1)
            await monitor.handle("/tenders")
            monitor.say.assert_awaited_once()
            self.assertIn(item["title"],monitor.say.call_args.args[0])
            self.assertNotIn(bad["title"],monitor.say.call_args.args[0])
        finally:
            monitor.db.close()
    async def test_inline_catalog(self):
        from unittest.mock import Mock
        view=Mock(return_value=True)
        monitor=TenderMonitor(":memory:",lambda text:True,view)
        try:
            items=[normalize(self.row(reg_number=str(i),title="Ямочный ремонт дорог в Люберцах")) for i in range(3)]
            with patch("tender_monitor.scan",return_value=(items,False)):
                await monitor.run_scan()
            view.assert_not_called()
            await monitor.show_catalog(1)
            self.assertEqual(view.call_args.args[1][0][0]["callback_data"],"tender:2")
            await monitor.show_catalog(2,123)
            self.assertEqual(view.call_args.args[2],123)
        finally:
            monitor.db.close()
