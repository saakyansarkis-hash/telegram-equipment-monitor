import datetime as dt
import json
import unittest
from unittest.mock import patch, AsyncMock
from tender_monitor import normalize, estimate, TenderMonitor, MSK, category, geo

class TenderTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        mock=patch("tender_monitor.scan_eis",return_value=([],0,0))
        mock.start()
        self.addCleanup(mock.stop)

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
    def test_expanded_road_subjects(self):
        for title in (
            "Выполнение работ по ремонту автомобильных дорог местного значения",
            "Текущий ремонт внутриквартальных проездов",
            "Капитальный ремонт дорожного полотна",
            "Выполнение комплекса работ по устройству тротуаров",
            "Выполнение работ по ремонту дворовых территорий",
            "Устройство парковки",
            "Замена бортового камня",
            "Комплексное благоустройство территории, включая озеленение и устройство тротуаров",
            "На право заключения муниципального контракта на выполнение работ по ремонту дорог",
        ):
            self.assertIsNotNone(normalize(self.row(title=title)),title)
        for title in (
            "Поставка бордюрного камня для ремонта дорог",
            "Оказание услуг по содержанию автомобильных дорог",
            "Проектирование ремонта тротуаров",
            "Озеленение территории в рамках благоустройства",
            "Благоустройство территории: посадка деревьев",
            "Строительный контроль при ремонте автомобильных дорог",
        ):
            self.assertIsNone(normalize(self.row(title=title)),title)

    def test_eis_feed_fields(self):
        import xml.etree.ElementTree as ET
        from tender_monitor import eis_feed_parse
        root=ET.Element("rss")
        channel=ET.SubElement(root,"channel")
        def add(number,region="Москва",end="31.12.2099 10:00",price="1 500 000,00 руб.",status="Подача заявок"):
            item=ET.SubElement(channel,"item")
            ET.SubElement(item,"title").text="Ремонт автомобильных дорог"
            ET.SubElement(item,"link").text="https://zakupki.gov.ru/epz/order/notice/ea20/view/common-info.html?regNumber="+number
            ET.SubElement(item,"description").text=f"Регион: {region}<br>НМЦК: {price}<br>Окончание подачи заявок: {end}<br>Статус: {status}"
        add("0123456789012345678")
        add("0123456789012345679",region="Тверская область")
        add("0123456789012345680",end="")
        add("0123456789012345681",status="Прием заявок окончен")
        add("0123456789012345682",price="30 000 000 руб.")
        rows,count,missing=eis_feed_parse(ET.tostring(root,encoding="utf-8"))
        self.assertEqual((count,missing),(5,1))
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]["source"],"ЕИС напрямую")
        with self.assertRaises(ValueError):
            eis_feed_parse(b"<html/>")

    async def test_independent_eis_source(self):
        monitor=TenderMonitor(":memory:",lambda text:True)
        item=normalize(self.row(reg_number="123"))
        direct=dict(item,id="456",source="ЕИС напрямую")
        try:
            with patch("tender_monitor.scan",return_value=([item],False)),patch("tender_monitor.scan_eis",return_value=([item,direct],2,0)):
                await monitor.run_scan()
            self.assertEqual({x["id"] for x in monitor.catalog()},{"123","456"})
            with patch("tender_monitor.scan",return_value=([item],False)),patch("tender_monitor.scan_eis",side_effect=TimeoutError):
                await monitor.run_scan()
            self.assertEqual(len(monitor.catalog()),2)
            self.assertIn("недоступен",monitor.meta("eis_status"))
            self.assertTrue(monitor.hide_item("456"))
            self.assertEqual(len(monitor.catalog()),1)
        finally:
            monitor.db.close()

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


    async def test_hidden_tenders_persist_and_restore(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import Mock
        from tender_documents import item_key
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/"tenders.sqlite3"
            view=Mock(return_value=True)
            monitor=TenderMonitor(path,lambda text:True,view)
            item=normalize(self.row(reg_number="123",title="Ямочный ремонт в Люберцах"))
            other=normalize(self.row(reg_number="456",title="Асфальтирование дворов"))
            with patch("tender_monitor.scan",return_value=([item,other],False)):
                await monitor.run_scan()
                await monitor.show_catalog()
                buttons=[b for row in view.call_args.args[1] for b in row]
                self.assertIn("thide:"+item_key(item)+":1",[b.get("callback_data") for b in buttons])
                self.assertTrue(monitor.hide_item(item_key(item)))
                self.assertFalse(monitor.hide_item(item_key(item)))
                await monitor.run_scan()
                self.assertEqual([x["id"] for x in monitor.catalog()],["456"])
                self.assertEqual(monitor.hidden_count(),1)
                monitor.db.close()
                monitor=TenderMonitor(path,lambda text:True,view)
                self.assertEqual([x["id"] for x in monitor.catalog()],["456"])
                await monitor.show_hidden()
                self.assertIn(item["title"],view.call_args.args[0])
                self.assertTrue(monitor.restore_item(item_key(item)))
                self.assertEqual(len(monitor.catalog()),2)
                self.assertEqual(monitor.hidden_count(),0)
                self.assertTrue(monitor.hide_item(item_key(item)))
                with patch("tender_monitor.scan",return_value=([other],False)):
                    await monitor.run_scan()
                self.assertTrue(monitor.restore_item(item_key(item)))
                self.assertEqual([x["id"] for x in monitor.catalog()],["456"])
                monitor.db.close()



class TenderDocumentTests(unittest.TestCase):
    def test_safe_urls(self):
        from tender_documents import safe_url
        self.assertIsNone(safe_url("https://gentender.ru.evil.test/file"))
        self.assertIsNone(safe_url("http://gentender.ru/file"))
        self.assertIsNone(safe_url(""))
        self.assertEqual(safe_url("/api/eis/file/1?k=abc"),"https://gentender.ru/api/eis/file/1?k=abc")

    def test_docs_filter(self):
        from tender_documents import get_docs
        result={"файлы":[
            {"имя":"Техническое задание.docx","скачать":"/tz","редакция":"действующая"},
            {"имя":"Локальная смета.xlsx","скачать":"/smeta","редакция":"действующая"},
            {"имя":"Старая смета.xlsx","скачать":"/old","редакция":"архивная"},
            {"имя":"Ссылка","скачать":"https://external.test/file"}]}
        with patch("tender_documents.api",return_value=result):
            files=get_docs({"law":"44","id":"0848300047126000587"},"gt_testtoken")
        self.assertEqual([x["name"] for x in files],["Локальная смета.xlsx","Техническое задание.docx"])
        with self.assertRaises(PermissionError):
            get_docs({"law":"44","id":"0848300047126000587"})

    def test_credential_pair(self):
        import tempfile
        from pathlib import Path
        from tender_documents import Credentials
        with tempfile.TemporaryDirectory() as d:
            creds=Credentials(Path(d)/"token")
            with patch("tender_documents.api",return_value={"ссылка_для_человека":"https://gentender.ru/connect/123","код_устройства":"secret"}):
                self.assertEqual(creds.start(),"https://gentender.ru/connect/123")
            with patch("tender_documents.api",return_value={"токен":"gt_exampletoken"}):
                self.assertEqual(creds.check(),"ok")
            self.assertEqual(creds.token(),"gt_exampletoken")
            creds.unlink()
            self.assertIsNone(creds.token())

    def test_read_csv(self):
        from tender_documents import text_lines, MATERIAL
        rows=text_lines("смета.csv","Наименование;Ед.;Количество\nАсфальт;т;20\nЩебень;м3;30".encode("utf-8"))
        self.assertEqual(len([s for _,s in rows if MATERIAL.search(s)]),2)

    def test_read_xlsx(self):
        import io,zipfile
        from tender_documents import text_lines
        buf=io.BytesIO()
        with zipfile.ZipFile(buf,"w") as z:
            z.writestr("xl/worksheets/sheet1.xml",'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row r="2"><c r="A2" t="inlineStr"><is><t>Асфальт</t></is></c><c r="B2"><v>20</v></c></row></sheetData></worksheet>')
        self.assertEqual(text_lines("смета.xlsx",buf.getvalue()),[("sheet1.xml: 2","A2=Асфальт | B2=20")])


class DirectEISTests(unittest.TestCase):
    def test_direct_and_fallback(self):
        from tender_monitor import eis_link, eis_button
        num="0848300047126000587"
        url,direct=eis_link({"id":num,"law":"44","method":"Электронный аукцион"})
        self.assertTrue(direct)
        self.assertIn("/ea20/view/common-info.html?regNumber="+num,url)
        for method,family in [("Запрос котировок в электронной форме","zk20"),("Открытый конкурс в электронной форме","ok20")]:
            url,direct=eis_link({"id":num,"law":"44","method":method})
            self.assertTrue(direct)
            self.assertIn("/"+family+"/",url)
        item={"id":num,"law":"44"}
        with patch("tender_monitor.source_eis_card",return_value=None):
            url,direct=eis_link(item,True)
            self.assertFalse(direct)
            self.assertIn("searchString="+num,url)
            self.assertIn("поиск",eis_button(item,True)["text"])
        self.assertTrue(eis_link({"id":"32616732645","law":"223"})[1])
        self.assertIsNone(eis_button({"id":"pp-auction-1","law":"zmo"}))
    def test_validated_source(self):
        from tender_monitor import validate_eis_card,EISLinks,eis_link
        num="0848300047126000587"
        url="https://zakupki.gov.ru/epz/order/notice/zk20/view/common-info.html?regNumber="+num
        self.assertEqual(validate_eis_card(url,num),url)
        self.assertIsNone(validate_eis_card(url,"0000000000000000000"))
        self.assertIsNone(validate_eis_card(url.replace("zakupki.gov.ru","evil.test"),num))
        parser=EISLinks(num)
        parser.feed('<a href="'+url+'">ЕИС</a>')
        self.assertEqual(parser.links,[url])
        with patch("tender_monitor.source_eis_card",return_value=url):
            self.assertEqual(eis_link({"id":num,"law":"44"},True),(url,True))
