"""Read-only public procurement monitor."""
import asyncio
import datetime as dt
import json
import re
import sqlite3
import time
import secrets
from html.parser import HTMLParser
from functools import lru_cache
from pathlib import Path
from tender_documents import Credentials, get_docs, item_key, analyze_file
import urllib.parse
import urllib.request
from decimal import Decimal, InvalidOperation

MIN_PRICE=500000
MAX_PRICE=20000000
MSK=dt.timezone(dt.timedelta(hours=3))
INTERVAL=3600*6
QUERIES=("асфальтирование","благоустройство","ямочный ремонт","ремонт асфальтового покрытия",
         "ремонт автомобильных дорог","ремонт дорог","дорожное покрытие","асфальтобетонное покрытие",
         "ремонт дворовых территорий","ремонт проездов","устройство тротуаров","ремонт тротуаров",
         "дорожные работы","устройство парковки","бордюрный камень","дорожное полотно",
         "укладка тротуарной плитки","устройство дорожного покрытия")
REGIONS=("Москва","Московская область")
API="https://gentender.ru/api/tenders/search"
EIS="https://zakupki.gov.ru/epz/order/extendedsearch/results.html"
# Match the main subject, not incidental mentions in the customer/object description.
PREFIX=re.compile(r"^(?:(?:открытый\s+)?(?:электронный\s+)?(?:аукцион|конкурс|запрос\s+котировок)\s+на\s+(?:право\s+заключения\s+контракта\s+на\s+)?|(?:выполнени[ея]|проведени[ея]|осуществлени[ея])\s+(?:(?:комплекс[а]?\s+)?(?:строительн\w*|ремонтн\w*|дорожн\w*|комплексн\w*)\s+)?работ\s+(?:по\s+)?|(?:оказани[ея])\s+услуг\s+по\s+|работы\s+по\s+)",re.I)
ASPHALT=re.compile(r"^(?:асфальтирован\w*|ямочн\w*\s+ремонт\w*|(?:(?:капитальн\w*|текущ\w*|локальн\w*)\s+)?(?:ремонт\w*|восстановлени\w*|устройств\w*|замен\w*|укладк\w*)\s+(?:(?:существующ\w*|верхн\w*\s+сло\w*|дорожн\w*)\s+)*(?:асфальт\w*|дорожн\w*\s+покрыти\w*))",re.I)
LANDSCAPE=re.compile(r"^(?:(?:комплексн\w*|капитальн\w*)\s+)?(?:благоустройств\w*|ремонт\w*\s+(?:дворов\w*|дворов\w*\s+территори\w*|объект\w*\s+благоустройств\w*))",re.I)
OTHER=re.compile(r"проектирован|проектн\w*\s+документац|изыскани|изыскательск|строительн\w+\s+контрол|авторск\w+\s+надзор|содержани[ея]|подбор\w*\s+мусор|уборк\w*|вывоз\w*\s+(?:снег|мусор|отход)|кошени|покос|уход\w*\s+за|полив|рукав\w*\s+высок|электрохимзащит|озеленени|посадк\w*\s+(?:дерев|цвет|куст)",re.I)
NEAR=re.compile(r"\b(?:ювао|юго[- ]восточн\w*|люберц\w*|котельник\w*|дзержинск\w*|лыткарин\w*|жуковск\w*|раменск\w*|островц\w*|томилин\w*|красков\w*|некрасовк\w*|капотн\w*|печатник\w*|люблин\w*|жулебин\w*|кузьмин\w*|марьин\w*)\b",re.I)
ADJACENT=re.compile(r"\b(?:вао|юао|балаших\w*|реутов\w*|видн\w*|домодедов\w*|бронниц\w*|ленинск\w*)\b",re.I)

# Expand the main subject only; incidental mentions in supply, design,
# maintenance or engineering contracts do not turn those into road works.
REPAIR_ACTION=r"(?:(?:капитальн\w*|текущ\w*|локальн\w*|выборочн\w*)\s+)?(?:ремонт\w*|восстановлени\w*|устройств\w*|замен\w*|реконструкци\w*|строительств\w*|укладк\w*)"
ROAD_OBJECT=r"(?:(?:автомобильн\w*|внутриквартальн\w*|внутридворов\w*|подъездн\w*|межквартальн\w*|местн\w*)\s+)*(?:дорог\w*|дорожн\w*\s+(?:полотн\w*|покрыти\w*|одежд\w*)|проезд\w*|тротуар\w*|пешеходн\w*\s+(?:дорож\w*|зон\w*)|парков\w*|автостоян\w*|дворов\w*\s+территори\w*|асфальт\w*\s+покрыти\w*)"
ROAD_MAIN=re.compile(r"^(?:"+REPAIR_ACTION+r"\s+(?:участк\w*\s+)?"+ROAD_OBJECT+r"|дорожн\w*\s+работ\w*|(?:устройств\w*|укладк\w*|замен\w*|установк\w*)\s+(?:бортов\w*\s+кам\w*|бордюр\w*|тротуарн\w*\s+плитк\w*|брусчатк\w*))\b",re.I)
PHYSICAL=re.compile(r"\b(?:асфальтирован\w*|ямочн\w*\s+ремонт\w*|"+REPAIR_ACTION+r"\s+(?:участк\w*\s+)?"+ROAD_OBJECT+r"|(?:устройств\w*|укладк\w*|замен\w*|установк\w*)\s+(?:бортов\w*\s+кам\w*|бордюр\w*|тротуарн\w*\s+плитк\w*|брусчатк\w*|асфальт\w*))\b",re.I)
NOT_WORK=re.compile(r"^(?:поставк\w*|приобретени\w*|закупк\w*|аренд\w*|изготовлени\w*|разработк\w*\s+(?:проект\w*|смет\w*|документац\w*)|проектирован\w*|строительн\w*\s+контрол\w*|изыскани\w*|изыскательск\w*|(?:текущ\w*\s+)?содержани\w*|уборк\w*|озеленени\w*|кошени\w*|покос\w*|уход\w*|вывоз\w*|электрохимзащит\w*)\b",re.I)
SUBJECT_PREFIX=re.compile(r"^(?:на\s+право\s+заключения\s+(?:государственного\s+|муниципального\s+)?(?:контракта|договора)\s+на\s+|(?:выполнени[ея]|проведени[ея]|осуществлени[ея])\s+(?:комплекса\s+)?(?:строительно-монтажных\s+|ремонтно-строительных\s+)?работ\s*[:–—-]?\s*(?:по\s+)?|(?:работы|работ)\s*[:–—-]\s*)",re.I)

def category(title):
    subject=" ".join(title.casefold().replace("ё","е").split()).lstrip("«\" ")
    for _ in range(5):
        old=subject
        subject=PREFIX.sub("",subject,count=1).lstrip("«\" ")
        subject=SUBJECT_PREFIX.sub("",subject,count=1).lstrip("«\" ")
        if subject==old:
            break
    if NOT_WORK.search(subject):
        return None
    if ASPHALT.search(subject) or ROAD_MAIN.search(subject):
        # Exclude contracts primarily described as design or supervision.
        if re.search(r"\b(?:проектирован\w*|строительн\w+\s+контрол\w*|авторск\w+\s+надзор\w*)\b",subject[:220]):
            return None
        return "Асфальтирование / дорожные работы"
    if LANDSCAPE.search(subject):
        # Mixed landscaping is allowed when an actual physical road/paving
        # component is explicit; greenery or maintenance alone remains excluded.
        if OTHER.search(subject[:220]) and not PHYSICAL.search(subject):
            return None
        if re.search(r"\b(?:проектирован\w*|строительн\w+\s+контрол\w*|авторск\w+\s+надзор\w*)\b",subject[:220]):
            return None
        return "Благоустройство"
    return None

def geo(item,custom=""):
    # The source supplies a region, not reliable site coordinates. Never use customer name.
    title=item["title"].casefold()
    places=[p.strip().casefold() for p in custom.split(",") if p.strip()]
    if places and any(p in title for p in places):
        return 0,"Приоритет по твоим районам (по названию)"
    if NEAR.search(title):
        return (1 if places else 0),"ЮВАО / ближний юго-восток МО (по названию)"
    if ADJACENT.search(title):
        return 2,"Соседняя зона (по названию)"
    return 3,"Москва / МО — точный район не подтверждён"

def price(value):
    try:
        n=Decimal(str(value))
        return n if n.is_finite() and MIN_PRICE<=n<=MAX_PRICE else None
    except (InvalidOperation,ValueError,TypeError):
        return None

def deadline(value):
    if not isinstance(value,str):
        return None
    try:
        d=dt.datetime.fromisoformat(value.replace("Z","+00:00"))
        return d.replace(tzinfo=MSK) if d.tzinfo is None else d
    except ValueError:
        return None

def normalize(row,now=None):
    if not isinstance(row,dict):
        return None
    now=now or dt.datetime.now(MSK)
    num=str(row.get("reg_number") or "")
    title=str(row.get("title") or "").strip()
    region=str(row.get("region") or "").strip()
    law=str(row.get("law") or "").lower()
    p=price(row.get("price"))
    end=deadline(row.get("deadline_date"))
    status=str(row.get("status_label") or "").lower()
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}",num) or p is None or end is None or end<=now:
        return None
    if region.casefold() not in {"москва","г. москва","город москва","московская область"}:
        return None
    if law not in {"44","223","zmo"} or not category(title):
        return None
    if re.search(r"заверш|отмен|отказ|подведен|работа комиссии|рассмотрение заявок|при[её]м.{0,15}окончен|исполнен",status):
        return None
    return {"id":num,"title":title[:600],"region":region,"price":str(p),"law":law,
            "deadline":end.isoformat(),"customer":str(row.get("customer_name") or "")[:200],
            "etp":str(row.get("etp_name") or "")[:100],"url":"https://gentender.ru/zakupka/"+num,
            "eis_url":validate_eis_card(row.get("eis_url") or row.get("official_url"),num),
            "method":str(row.get("purchase_method") or row.get("method_name") or "")[:150]}

def fetch_page(query,region,offset=0):
    params={"q":query,"region":region,"price_min":MIN_PRICE,"price_max":MAX_PRICE,"limit":100,"offset":offset}
    req=urllib.request.Request(API+"?"+urllib.parse.urlencode(params),headers={"Accept":"application/json","User-Agent":"SAK-STROY-tender-monitor/1.0"})
    with urllib.request.urlopen(req,timeout=25) as response:
        raw=response.read(5_000_001)
    if len(raw)>5_000_000:
        raise ValueError("oversized response")
    data=json.loads(raw)
    if not isinstance(data,dict) or not isinstance(data.get("rows"),list):
        raise ValueError("unexpected response")
    return data["rows"],int(data.get("total",len(data["rows"])))

def scan():
    matches={}
    truncated=False
    received=0
    for region in REGIONS:
        for query in QUERIES:
            for offset in (0,100,200):
                rows,total=fetch_page(query,region,offset)
                received+=len(rows)
                for row in rows:
                    item=normalize(row)
                    if item:
                        matches[item["id"]]=item
                time.sleep(2)
                if len(rows)<100 or offset+len(rows)>=total:
                    break
            else:
                truncated=True
    print(f"TENDER FILTER v4: received_rows={received} unique_matches={len(matches)} truncated={truncated}",flush=True)
    return sorted(matches.values(),key=lambda x:(geo(x)[0],x["deadline"])),truncated

# Independent public EIS feed. Only structured, explicitly labelled fields
# qualify for the active catalog. An inaccessible or unfamiliar feed is an
# error/limited result, never proof that no purchases exist.
EIS_RSS="https://zakupki.gov.ru/epz/order/extendedsearch/rss.html"
EIS_QUERIES=("асфальтирование","благоустройство","ямочный ремонт","ремонт дорог",
             "ремонт проездов","дорожное покрытие","тротуары","бордюр")
def eis_feed_url(query):
    return EIS_RSS+"?"+urllib.parse.urlencode({"searchString":query,"morphology":"on",
        "pageNumber":1,"fz44":"on","fz223":"on","af":"on","priceFrom":MIN_PRICE,"priceTo":MAX_PRICE})

class EISText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts=[]
    def handle_starttag(self,tag,attrs):
        if tag in {"br","p","div","tr","li","dt","dd","td"}:
            self.parts.append("\n")
    def handle_endtag(self,tag):
        if tag in {"p","div","tr","li","dt","dd","td"}:
            self.parts.append("\n")
    def handle_data(self,data):
        self.parts.append(data)
    def text(self):
        return "\n".join(" ".join(line.split()) for line in "".join(self.parts).splitlines() if line.strip())

def eis_field(text,labels):
    return next((m.group(1).strip() for label in labels
                 if (m:=re.search(r"(?im)^\s*(?:"+label+r")\s*(?::\s*|\n\s*)([^\n]+)",text))),"")

def eis_feed_parse(raw,now=None):
    import xml.etree.ElementTree as ET
    if len(raw)>5_000_000 or re.search(br"<!\s*(?:DOCTYPE|ENTITY)",raw,re.I):
        raise ValueError("unsafe RSS")
    root=ET.fromstring(raw)
    if root.tag.split("}")[-1].lower()!="rss" or root.find("channel") is None:
        raise ValueError("not RSS")
    entries=root.findall("./channel/item")
    items={}
    incomplete=0
    now=now or dt.datetime.now(MSK)
    for entry in entries:
        link=(entry.findtext("link") or "").strip()
        query=urllib.parse.parse_qs(urllib.parse.urlsplit(link).query)
        number=(query.get("regNumber") or [""])[0]
        if not re.fullmatch(r"(?:\d{19}|\d{11})",number) or not validate_eis_card(link,number):
            incomplete+=1
            continue
        parser=EISText()
        parser.feed(entry.findtext("description") or "")
        body=parser.text()
        title=eis_field(body,(r"наименование\s+(?:объекта\s+)?закупки",r"объект\s+закупки",r"предмет\s+(?:договора|закупки)"))
        if not title:
            title=(entry.findtext("title") or "").strip()
            title=re.sub(r"^(?:закупка\s+)?№?\s*\d{11,19}\s*[:–—-]?\s*","",title)
        if not category(title):
            continue
        region=eis_field(body,(r"регион(?:\s+(?:заказчика|закупки))?",r"субъект\s+рф"))
        region=region.strip(" .")
        if region.casefold() in {"г москва","г. москва","город москва","москва"}:
            region="Москва"
        elif region.casefold() in {"московская обл","московская область"}:
            region="Московская область"
        money=eis_field(body,(r"начальная\s*\(максимальная\)\s*цена(?:\s+(?:контракта|договора))?",r"нмцк",r"начальная\s+цена(?:\s+(?:контракта|договора))?"))
        value=re.fullmatch(r"([\d\s]+(?:[,.]\d{1,2})?)\s*(?:₽|руб\.?|российск\w*\s+рубл\w*|rub)?",money,re.I)
        end=eis_field(body,(r"дата\s+и\s+время\s+окончания\s+(?:срока\s+)?подачи\s+заявок",r"окончание\s+подачи\s+заявок",r"дата\s+окончания\s+подачи\s+заявок"))
        end_dt=None
        m=re.fullmatch(r"(\d{2}\.\d{2}\.\d{4})\s+(\d{2}:\d{2})(?::\d{2})?(?:\s*(?:мск|москва))?",end,re.I)
        if m:
            try:
                end_dt=dt.datetime.strptime(" ".join(m.groups()),"%d.%m.%Y %H:%M").replace(tzinfo=MSK)
            except ValueError:
                pass
        status=eis_field(body,(r"этап\s+закупки",r"статус(?:\s+закупки)?",r"состояние\s+закупки"))
        if not region or not value or not end_dt or not status:
            incomplete+=1
            continue
        if not re.search(r"подача\s+заявок|прием\s+заявок|приём\s+заявок",status,re.I):
            continue
        item=normalize({"reg_number":number,"title":title,"region":region,"law":"44" if len(number)==19 else "223",
            "price":re.sub(r"\s","",value.group(1)).replace(",","."),
            "deadline_date":end_dt.isoformat(),"status_label":status,
            "customer_name":eis_field(body,(r"заказчик",r"наименование\s+заказчика")),
            "eis_url":link},now)
        if item:
            item["url"]=item["eis_url"]
            item["source"]="ЕИС напрямую"
            items[number]=item
    return list(items.values()),len(entries),incomplete

def scan_eis():
    items={}
    received=missing=0
    for query in EIS_QUERIES:
        request=urllib.request.Request(eis_feed_url(query),headers={"Accept":"application/rss+xml, application/xml, text/xml","User-Agent":"SAK-STROY-tender-monitor/1.0"})
        with urllib.request.urlopen(request,timeout=15) as response:
            if urllib.parse.urlsplit(response.geturl()).hostname!="zakupki.gov.ru":
                raise ValueError("unexpected EIS redirect")
            raw=response.read(5_000_001)
        rows,count,incomplete=eis_feed_parse(raw)
        received+=count
        missing+=incomplete
        for item in rows:
            items[item["id"]]=item
        time.sleep(2)
    return list(items.values()),received,missing

def rub(value):
    return f"{Decimal(str(value)):,.0f}".replace(","," ")+" ₽"

def eis_search(number,law):
    return EIS+"?"+urllib.parse.urlencode({"searchString":number,"fz44":"on" if law=="44" else "off","fz223":"on" if law=="223" else "off"})

def validate_eis_card(url,number):
    if not isinstance(url,str) or len(url)>2500:
        return None
    try:
        p=urllib.parse.urlsplit(urllib.parse.urljoin("https://zakupki.gov.ru/",url))
        if p.scheme not in ("http","https") or p.netloc!="zakupki.gov.ru":
            return None
        if not re.fullmatch(r"/epz/order/notice/[A-Za-z0-9]+/(?:view/)?(?:common-info|commonInfo)\.html",p.path):
            return None
        if urllib.parse.parse_qs(p.query).get("regNumber")!=[number]:
            return None
        return "https://zakupki.gov.ru"+p.path+"?"+urllib.parse.urlencode({"regNumber":number})
    except ValueError:
        return None

class EISLinks(HTMLParser):
    def __init__(self,number):
        super().__init__()
        self.number=number
        self.links=[]
    def handle_starttag(self,tag,attrs):
        if tag=="a":
            href=dict(attrs).get("href","")
            if href.startswith(("https://zakupki.gov.ru/","http://zakupki.gov.ru/","//zakupki.gov.ru/")):
                link=validate_eis_card(href,self.number)
                if link:
                    self.links.append(link)

@lru_cache(maxsize=256)
def source_eis_card(number,slot):
    # Only public pages from the existing provider; no credentials or private data.
    try:
        url="https://gentender.ru/zakupka/"+urllib.parse.quote(number,safe="")
        req=urllib.request.Request(url,headers={"User-Agent":"SAK-STROY-tender-monitor/2.1"})
        with urllib.request.urlopen(req,timeout=5) as response:
            if urllib.parse.urlsplit(response.geturl()).netloc!="gentender.ru":
                return None
            raw=response.read(1500001)
        if len(raw)>1500000:
            return None
        parser=EISLinks(number)
        parser.feed(raw.decode("utf-8",errors="replace"))
        return parser.links[0] if parser.links else None
    except Exception:
        return None

def eis_link(item,lookup=False):
    number=item["id"]
    law=item["law"]
    if law=="223" and re.fullmatch(r"\d{11}",number):
        return "https://zakupki.gov.ru/epz/order/notice/notice223/common-info.html?regNumber="+number,True
    if law!="44" or not re.fullmatch(r"\d{19}",number):
        return None,False
    explicit=validate_eis_card(item.get("eis_url"),number)
    if explicit:
        return explicit,True
    method=str(item.get("method") or "").casefold()
    family=None
    if "электрон" in method:
        if "аукцион" in method:
            family="ea20"
        elif "котиров" in method:
            family="zk20"
        elif "открыт" in method and "конкурс" in method:
            family="ok20"
    if family:
        return f"https://zakupki.gov.ru/epz/order/notice/{family}/view/common-info.html?regNumber={number}",True
    if lookup:
        direct=source_eis_card(number,int(time.time()//3600))
        if direct:
            return direct,True
    return eis_search(number,law),False

def eis_button(item,lookup=False):
    url,direct=eis_link(item,lookup)
    if not url:
        return None
    return {"text":("🇷🇺 ЕИС № " if direct else "🔎 ЕИС: поиск № ")+item["id"],"url":url}

def format_item(item):
    law={"44":"44-ФЗ","223":"223-ФЗ","zmo":"Малая закупка"}[item["law"]]
    url,direct=eis_link(item)
    official=("\n"+("Карточка ЕИС: " if direct else "Поиск по номеру в ЕИС: ")+url) if url else ""
    return (f"🏆 {item['title']}\n💰 НМЦК: {rub(item['price'])}\n"
            f"📍 {item['region']} • {law}\n"
            f"⏰ Подача до: {dt.datetime.fromisoformat(item['deadline']).astimezone(MSK):%d.%m.%Y %H:%M} МСК (проверь на площадке)\n"
            f"Заказчик: {item['customer'] or 'не указан'}\nПлощадка: {item['etp'] or 'не указана'}\n"
            f"Номер: {item['id']}\nИсточник: {item['url']}"+official)

def estimate(workers,days,asphalt,stone,sand,diesel):
    nums=[Decimal(str(v)) for v in (workers,days,asphalt,stone,sand,diesel)]
    if any(not v.is_finite() or v<0 or v>10000000 for v in nums) or nums[0]!=int(nums[0]) or nums[1]!=int(nums[1]) or not nums[0] or not nums[1]:
        raise ValueError("invalid quantities")
    w,d,a,st,sa,f=nums
    return {"Рабочие":w*d*10000,"Асфальт":a*6000,"Щебень":st*3000,"Песок":sa*900,"Дизель":f*85,"Лизинг":Decimal(360000)*d/30}

class TenderMonitor:
    def __init__(self,path,reply,view=None):
        self.db=sqlite3.connect(path)
        self.reply=reply
        self.view=view
        self.credentials=Credentials(Path(path).with_name('gentender.token'))
        self.doc_sessions={}
        self.doc_lock=asyncio.Lock()
        self.lock=asyncio.Lock()
        self.task=None
        self.db.execute("CREATE TABLE IF NOT EXISTS tender_items (id TEXT PRIMARY KEY, payload TEXT NOT NULL, notified INTEGER NOT NULL DEFAULT 0)")
        self.db.execute("CREATE TABLE IF NOT EXISTS tender_eis_items (id TEXT PRIMARY KEY,payload TEXT NOT NULL)")
        self.db.execute("CREATE TABLE IF NOT EXISTS tender_meta (key TEXT PRIMARY KEY,value TEXT NOT NULL)")
        self.db.execute("CREATE TABLE IF NOT EXISTS tender_hidden (id TEXT PRIMARY KEY, payload TEXT NOT NULL, hidden_at REAL NOT NULL)")
        self.db.commit()

    def meta(self,key,default=""):
        row=self.db.execute("SELECT value FROM tender_meta WHERE key=?",(key,)).fetchone()
        return row[0] if row else default

    def put(self,key,value):
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO tender_meta VALUES(?,?)",(key,str(value)))

    async def say(self,text):
        return await asyncio.to_thread(self.reply,text)

    def catalog(self):
        now=dt.datetime.now(MSK)
        items=[]
        seen=set()
        for (payload,) in self.db.execute("SELECT payload FROM tender_items WHERE id NOT IN (SELECT id FROM tender_hidden) UNION ALL SELECT payload FROM tender_eis_items WHERE id NOT IN (SELECT id FROM tender_hidden)"):
            try:
                item=json.loads(payload)
                end=deadline(item["deadline"])
                if end and end>now and price(item["price"]) is not None and category(item["title"]) and item["id"] not in seen:
                    seen.add(item["id"])
                    items.append(item)
            except (ValueError,TypeError,KeyError):
                continue
        return sorted(items,key=lambda x:(geo(x,self.meta("area"))[0],x["deadline"],x["id"]))

    def hidden_count(self):
        return self.db.execute("SELECT COUNT(*) FROM tender_hidden").fetchone()[0]

    def hide_item(self,key):
        item=next((x for x in self.catalog() if key==x["id"] or key==item_key(x)),None)
        if not item:
            return False
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO tender_hidden(id,payload,hidden_at) VALUES(?,?,?)",
                            (item["id"],json.dumps(item,ensure_ascii=False),time.time()))
        return True

    def hidden_items(self):
        items=[]
        for (payload,) in self.db.execute("SELECT payload FROM tender_hidden ORDER BY hidden_at DESC,id"):
            try:
                items.append(json.loads(payload))
            except (ValueError,TypeError):
                continue
        return items

    def restore_item(self,key):
        item=next((x for x in self.hidden_items() if key==item_key(x)),None)
        if not item:
            return False
        # Do not recreate stale purchases: restore only removes the exclusion.
        with self.db:
            self.db.execute("DELETE FROM tender_hidden WHERE id=?",(item["id"],))
        return True

    async def show_hidden(self,page=1,message_id=None):
        items=self.hidden_items()
        total=max(1,(len(items)+2)//3)
        page=max(1,min(page,total))
        body=f"🗃 Удалённые тендеры: {len(items)} · {page}/{total}\nЭти закупки не появляются при обновлении каталога. Восстановленная закупка вернётся, если она ещё есть в актуальных результатах."
        keyboard=[]
        for i,item in enumerate(items[(page-1)*3:page*3],1):
            body+=f"\n\n{i}. {item['title'][:450]}\nНМЦК: {rub(item['price'])}\n№ {item['id']}"
            keyboard.append([{"text":f"↩️ Восстановить {i}","callback_data":f"trestore:{item_key(item)}:{page}"}])
        nav=[]
        if page>1:
            nav.append({"text":"◀️ Назад","callback_data":f"thidden:{page-1}"})
        if page<total:
            nav.append({"text":"Вперёд ▶️","callback_data":f"thidden:{page+1}"})
        if nav:
            keyboard.append(nav)
        keyboard.append([{"text":"🏆 Каталог","callback_data":"tender:1"}])
        await self.doc_view(body,keyboard,message_id)

    def catalog_page(self,page=1,items=None):
        items=self.catalog() if items is None else items
        total=max(1,(len(items)+1)//2)
        page=max(1,min(page,total))
        last=self.meta("last_success")
        stamp=dt.datetime.fromtimestamp(float(last),MSK).strftime("%d.%m %H:%M МСК") if last else "ещё нет"
        header=(f"🏆 Тендеры | {len(items)} актуальных по сроку подачи | {page}/{total}\n"
                "Москва и МО · 500 тыс.–20 млн ₽\n"
                "Приоритет: "+(self.meta("area") or "ЮВАО, Люберцы и ближний юго-восток МО")+
                f"\nОбновление: {stamp} · "+("пауза" if self.meta("paused")=="1" else "каждые 6 часов")+
                "\nСортировка приблизительная, по названиям; адрес объекта проверяй в документации.")
        if self.meta("error"):
            header+="\n⚠️ Источник недоступен: "+self.meta("error")+"; показан сохранённый каталог."
        eis=self.meta("eis_status","Проверка ещё не выполнена")
        header+="\nЕИС напрямую: "+eis
        if self.meta("truncated")=="1":
            header+="\n⚠️ Выдача источника ограничена."
        if self.lock.locked():
            header+="\n⏳ Идёт обновление. Нажми «Показать каталог» позже."
        cards=[]
        for item in items[(page-1)*2:page*2]:
            cards.append("📍 "+geo(item,self.meta("area"))[1]+"\n"+format_item(item))
        return header+"\n\n"+("\n\n".join(cards) or "Подходящих закупок в каталоге пока нет.")+"\n\nИсточники: GenTender и прямой RSS ЕИС (при доступности). Частные торги вне источников не подключены.",page,total

    async def show_catalog(self,page=1,message_id=None):
        items=self.catalog()
        body,page,total=self.catalog_page(page,items)
        body+="\n\n/tender_area — изменить приоритет районов\n/tender_calc — расчёт расходов\n/tender_scan — обновить данные"
        if self.view:
            buttons=[]
            if page>1:
                buttons.append({"text":"◀️ Назад","callback_data":f"tender:{page-1}"})
            if page<total:
                buttons.append({"text":"Вперёд ▶️","callback_data":f"tender:{page+1}"})
            keyboard=[buttons] if buttons else []
            keyboard.append([{"text":"🔄 Показать каталог","callback_data":f"tender:{page}"}])
            shown=items[(page-1)*2:page*2]
            links=await asyncio.gather(*(asyncio.to_thread(eis_button,item,True) for item in shown))
            for i,(item,link) in enumerate(zip(shown,links),1):
                if link:
                    keyboard.append([link])
                keyboard.append([{"text":f"📂 Документы {i}","callback_data":f"tdoc:{item_key(item)}:{page}"},{"text":f"🗑 Удалить {i}","callback_data":f"thide:{item_key(item)}:{page}"}])
            keyboard.append([{"text":f"🗃 Удалённые ({self.hidden_count()})","callback_data":"thidden:1"}])
            keyboard.append([{"text":"🔑 Подключить документы ЕИС","callback_data":"tconnect"}])
            await asyncio.to_thread(self.view,body,keyboard,message_id)
        else:
            await self.say(body+f"\nСтраницы: /tenders {max(1,page-1)} | /tenders {min(total,page+1)}")

    async def doc_view(self,body,keyboard,message_id=None):
        if self.view:
            await asyncio.to_thread(self.view,body,keyboard,message_id)
        else:
            await self.say(body)

    async def connect_docs(self,message_id=None,check=False):
        if self.doc_lock.locked():
            return
        async with self.doc_lock:
            try:
                if check:
                    status=await asyncio.to_thread(self.credentials.check)
                    labels={"ok":"✅ Документы ЕИС подключены. Открой /tenders и выбери закупку.","pending":"Авторизация ещё не подтверждена. Открой ссылку и нажми «Разрешить», затем проверь снова.","wait":"Повтори проверку не раньше чем через 5 секунд.","expired":"Ссылка истекла. Начни подключение заново.","denied":"Доступ не разрешён. Подключение прекращено."}
                    await self.doc_view(labels[status],[[{"text":"🔄 Проверить доступ","callback_data":"tcheck"}],[{"text":"🏆 Каталог","callback_data":"tender:1"}]],message_id)
                else:
                    link=await asyncio.to_thread(self.credentials.start)
                    await self.doc_view("Для скачивания документов ЕИС GenTender требует бесплатную авторизацию. Открой ссылку, войди или зарегистрируйся и разреши доступ. Затем вернись сюда и нажми «Проверить доступ». Ссылка действует 10 минут. Покупать заявки и платный анализ не нужно.",
                        [[{"text":"🔑 Разрешить доступ","url":link}],[{"text":"✅ Проверить доступ","callback_data":"tcheck"}],[{"text":"🏆 Каталог","callback_data":"tender:1"}]],message_id)
            except Exception as error:
                await self.say("Подключение документов не завершено: "+type(error).__name__+". Повтори по /tender_connect. Не присылай ключи в чат.")

    async def show_docs(self,key,page=1,message_id=None):
        item=next((x for x in self.catalog() if item_key(x)==key or x["id"]==key),None)
        back=[[{"text":"◀️ Каталог","callback_data":f"tender:{page}"}]]
        if not item:
            await self.doc_view("Закупки больше нет в актуальном каталоге. Проверь её на ЕИС.",back,message_id)
            return
        if self.doc_lock.locked():
            await self.say("Документы уже загружаются.")
            return
        async with self.doc_lock:
            try:
                docs=await asyncio.to_thread(get_docs,item,self.credentials.token())
            except PermissionError:
                await self.doc_view("Для документов этой закупки нужно один раз подключить бесплатный доступ GenTender.",[[{"text":"🔑 Подключить документы ЕИС","callback_data":"tconnect"}]]+back,message_id)
                return
            except Exception as error:
                code=getattr(error,"code",None)
                buttons=([[{"text":"🔑 Подключить заново","callback_data":"tconnect"}]] if code==401 else [])
                await self.doc_view("Документы пока недоступны: "+(str(code) if code else type(error).__name__)+". Проверь закупку по официальной ссылке:\n"+EIS+"?"+urllib.parse.urlencode({"searchString":item["id"]}) ,buttons+back,message_id)
                return
            if not docs:
                await self.doc_view("Источник не вернул действующие файлы. Это не означает, что смета отсутствует. Проверь карточку закупки:\n"+item["url"],back,message_id)
                return
            now=time.time()
            self.doc_sessions={k:v for k,v in self.doc_sessions.items() if v[0]>now}
            if len(self.doc_sessions)>50:
                self.doc_sessions.clear()
            sid=secrets.token_hex(8)
            self.doc_sessions[sid]=(now+900,item,docs,page)
            await self.docs_page(sid,0,message_id)

    async def docs_page(self,sid,index,message_id=None):
        session=self.doc_sessions.get(sid)
        if not session or session[0]<time.time():
            await self.doc_view("Список файлов устарел. Открой документы закупки заново.",[[{"text":"🏆 Каталог","callback_data":"tender:1"}]],message_id)
            return
        _,item,docs,page=session
        index=max(0,min(index,(len(docs)-1)//5))
        body=f"📂 Документы закупки {item['id']}\n{item['title']}\nНМЦК: {rub(item['price'])}\nФайлов: {len(docs)} · страница {index+1}/{(len(docs)+4)//5}\nСначала сметы и ведомости. Проверяй редакцию и полноту в ЕИС."
        link=await asyncio.to_thread(eis_button,item,True)
        keyboard=[[link]] if link else []
        for i,d in enumerate(docs[index*5:index*5+5],index*5):
            body+=f"\n{i+1}. {d['name']}"
            keyboard.append([{"text":f"📥 Скачать файл {i+1}","url":d["url"]},{"text":f"🔎 Разобрать {i+1}","callback_data":f"tan:{sid}:{i}"}])
        nav=[]
        if index:
            nav.append({"text":"◀️ Файлы","callback_data":f"tdp:{sid}:{index-1}"})
        if (index+1)*5<len(docs):
            nav.append({"text":"Файлы ▶️","callback_data":f"tdp:{sid}:{index+1}"})
        if nav:
            keyboard.append(nav)
        keyboard.append([{"text":"◀️ Каталог","callback_data":f"tender:{page}"}])
        await self.doc_view(body,keyboard,message_id)

    async def analyze_doc(self,sid,index,message_id=None):
        session=self.doc_sessions.get(sid)
        if not session or session[0]<time.time() or not 0<=index<len(session[2]):
            await self.say("Открой документы закупки заново.")
            return
        _,item,docs,page=session
        if self.doc_lock.locked():
            await self.say("Обработка уже выполняется.")
            return
        async with self.doc_lock:
            try:
                hits,total=await asyncio.to_thread(analyze_file,docs[index])
                body=f"🔎 Предварительный разбор файла\n{docs[index]['name']}\nЗакупка: {item['id']}\nНМЦК: {rub(item['price'])}\n"
                body+="\nНайденные строки (не подтверждённые объёмы):\n" if hits else "\nПодходящих строк не найдено. Возможно, файл содержит сканы или нестандартную таблицу.\n"
                for loc,line in hits:
                    body+=f"\n{loc}: {line[:160]}\n"
                body+="\nПроверено до "+str(total)+" текстовых строк. Единицы, количества, повторы и итоговые строки нужно сверить вручную. Автоматически не суммирую и не рассчитываю срок без подтверждённых объёмов."
            except Exception as error:
                body="Не удалось разобрать файл: "+type(error).__name__+". Скачай оригинал. Поддерживаются XLSX, DOCX, CSV и текстовый PDF до 8 МБ; архивы, старые XLS и сканы не разбираются."
            body+=f"\n\nРасчёт сценария:\n/tender_profit {item['id']} рабочие дни асфальт_т щебень_м3 песок_м3 дизель_л доп_расходы цена_договора\nДни, объёмы, налоги и прочие расходы вводятся по проверенной смете."
            await self.doc_view(body,[[{"text":"◀️ Документы","callback_data":f"tdp:{sid}:{index//5}"}],[{"text":"🏆 Каталог","callback_data":f"tender:{page}"}]],message_id)

    async def callback(self,data,message_id):
        parts=data.split(":")
        if data=="tconnect":
            await self.connect_docs(message_id)
        elif data=="tcheck":
            await self.connect_docs(message_id,True)
        elif parts[0]=="tender":
            await self.show_catalog(int(parts[1]),message_id)
        elif parts[0]=="thide":
            self.hide_item(parts[1])
            await self.show_catalog(int(parts[2]),message_id)
        elif parts[0]=="thidden":
            await self.show_hidden(int(parts[1]),message_id)
        elif parts[0]=="trestore":
            self.restore_item(parts[1])
            await self.show_hidden(int(parts[2]),message_id)
        elif parts[0]=="tdoc":
            await self.show_docs(parts[1],int(parts[2]),message_id)
        elif parts[0]=="tdp":
            await self.docs_page(parts[1],int(parts[2]),message_id)
        elif parts[0]=="tan":
            await self.analyze_doc(parts[1],int(parts[2]),message_id)

    async def run_scan(self,manual=False):
        if self.lock.locked():
            return
        async with self.lock:
            self.put("last_attempt",time.time())
            self.put("refresh_version","5")
            try:
                items,truncated=await asyncio.to_thread(scan)
                # Atomic refresh; on failure keep previous snapshot. No unsolicited messages.
                with self.db:
                    self.db.execute("DELETE FROM tender_items")
                    self.db.executemany("INSERT INTO tender_items(id,payload) VALUES(?,?)",
                        [(item["id"],json.dumps(item,ensure_ascii=False)) for item in items])
                    self.db.executemany("INSERT OR REPLACE INTO tender_meta VALUES(?,?)",
                        [("last_success",str(time.time())),("error",""),("truncated","1" if truncated else "0"),("filter_version","4")])
                print("TENDER CATALOG:",len(items),flush=True)
            except Exception as error:
                label=type(error).__name__+(" "+str(error.code) if hasattr(error,"code") else "")
                self.put("error",label)
                print("TENDER SCAN ERROR:",label,flush=True)

            try:
                rows,received,missing=await asyncio.to_thread(scan_eis)
                with self.db:
                    self.db.execute("DELETE FROM tender_eis_items")
                    self.db.executemany("INSERT INTO tender_eis_items(id,payload) VALUES(?,?)",[(item["id"],json.dumps(item,ensure_ascii=False)) for item in rows])
                self.put("eis_status",f"RSS получен: {received} записей, {len(rows)} подходят; неполных полей: {missing}. Выдача ограничена RSS.")
                print(f"EIS DIRECT RSS: received={received} matches={len(rows)} incomplete={missing}",flush=True)
            except Exception as error:
                label=type(error).__name__+(" "+str(error.code) if hasattr(error,"code") else "")
                self.put("eis_status","недоступен ("+label+"); сохранены прежние результаты")
                print("EIS DIRECT ERROR:",label,flush=True)

    async def loop(self):
        while True:
            try:
                if self.meta("paused")!="1" and (self.meta("refresh_version")!="5" or time.time()-float(self.meta("last_attempt","0"))>=INTERVAL):
                    await self.run_scan()
            except Exception as error:
                print("TENDER LOOP ERROR:",type(error).__name__,flush=True)
            await asyncio.sleep(60)

    async def handle(self,text):
        text=text.strip()
        cmd=text.split()[0].split("@")[0] if text else ""
        if text=="🏆 Тендеры":
            cmd="/tenders"
        if cmd=="/tenders":
            page=1
            if len(text.split())>1 and text.split()[1].isdigit():
                page=min(10000,int(text.split()[1]))
            await self.show_catalog(page)
        elif cmd=="/tender_hidden":
            await self.show_hidden()
        elif cmd=="/tender_hide":
            if self.hide_item(text.partition(" ")[2].strip()):
                await self.say("Тендер удалён из каталога. Восстановление: /tender_hidden")
            else:
                await self.say("Закупка не найдена в активном каталоге.")
        elif cmd=="/eis":
            number=text.partition(" ")[2].strip()
            if not re.fullmatch(r"(?:\d{19}|\d{11})",number):
                await self.say("Формат: /eis номер закупки (11 или 19 цифр).")
            else:
                item=next((x for x in self.catalog() if x["id"]==number),{"id":number,"law":"44" if len(number)==19 else "223"})
                link=await asyncio.to_thread(eis_button,item,True)
                if link:
                    await self.doc_view("Закупка № "+number+"\n"+("Прямая карточка ЕИС" if link["text"].startswith("🇷🇺") else "Прямая карточка не найдена. Открывается поиск ЕИС с уже введённым номером."),[[link]])
        elif cmd=="/tender_connect":
            await self.connect_docs()
        elif cmd=="/tender_disconnect":
            if self.doc_lock.locked():
                await self.say("Дождись завершения текущего запроса.")
            else:
                self.credentials.unlink()
                self.doc_sessions.clear()
                await self.say("Локальный ключ удалён. Для полного отзыва доступа также отключи агента в кабинете GenTender.")
        elif cmd=="/tender_docs":
            await self.show_docs(text.partition(" ")[2].strip())
        elif cmd=="/tender_profit":
            try:
                parts=text.split()[1:]
                if len(parts)!=9:
                    raise ValueError()
                item=next((x for x in self.catalog() if x["id"]==parts[0]),None)
                if not item:
                    raise ValueError()
                amounts=[Decimal(v.replace(",",".")) for v in parts[1:]]
                result=estimate(*amounts[:6])
                extra,contract=amounts[6:]
                if not extra.is_finite() or not contract.is_finite() or extra<0 or contract<=0 or contract>Decimal(item["price"]):
                    raise ValueError()
                cost=sum(result.values())+extra
                await self.say("Предварительный сценарий (не официальная смета):\n"+"\n".join(f"{k}: {rub(v)}" for k,v in result.items())+
                    f"\nДоп. расходы: {rub(extra)}\nСебестоимость по введённым данным: {rub(cost)}\nЦена договора: {rub(contract)}\nОстаток после указанных затрат: {rub(contract-cost)}\nБезубыточная цена по введённым затратам: {rub(cost)}\nРабочих: {amounts[0]} · дней работ: {amounts[1]}\nСрок введён вручную. Налоги, техника, логистика, обеспечение, резерв и прочие затраты должны быть включены в доп. расходы. Это сценарий, а не гарантия прибыли.")
            except (ValueError,InvalidOperation):
                await self.say("Формат: /tender_profit номер рабочие дни асфальт_т щебень_м3 песок_м3 дизель_л доп_расходы цена_договора\nЦена договора не выше НМЦК; число рабочих и дней целое.")
        elif cmd=="/tender_area":
            area=text.partition(" ")[2].strip()[:180]
            if not area:
                await self.say("Текущий приоритет: "+(self.meta("area") or "ЮВАО и ближний юго-восток МО")+"\nФормат: /tender_area Люберцы, Котельники\nСброс: /tender_area default")
            else:
                self.put("area","" if area=="default" else area)
                await self.say("Приоритет сохранён. /tenders — открыть каталог. Районы определяются по названию закупки.")
        elif cmd=="/tender_scan":
            if self.lock.locked() or (self.task and not self.task.done()):
                await self.say("Поиск уже выполняется.")
            elif time.time()-float(self.meta("last_attempt","0"))<300:
                await self.say("Повторная проверка доступна не чаще раза в 5 минут.")
            else:
                self.task=asyncio.create_task(self.run_scan(True))
                await self.say("Обновление каталога запущено. Результаты появятся только при открытии /tenders.")
        elif cmd=="/tender_pause":
            self.put("paused",1)
            await self.say("Автоматический поиск поставлен на паузу.")
        elif cmd=="/tender_resume":
            self.put("paused",0)
            await self.say("Автоматический поиск включён.")
        elif cmd=="/tender_calc":
            try:
                parts=text.split()[1:]
                if len(parts)!=6:
                    raise ValueError()
                result=estimate(*[v.replace(",",".") for v in parts])
                await self.say("Предварительные расходы:\n"+"\n".join(f"{k}: {rub(v)}" for k,v in result.items())+
                    "\nИтого: "+rub(sum(result.values()))+"\nЛизинг распределён по 30 календарным дням. Не включены налоги, ремонт, доставка техники, обеспечение, прочие расходы и прибыль. Дни и объёмы вводятся вручную.")
            except (ValueError,InvalidOperation):
                await self.say("Формат: /tender_calc рабочие дни асфальт_т щебень_м3 песок_м3 дизель_л\nПример: /tender_calc 6 5 100 30 20 400\nРабочий — 10 000 ₽/день за человека, без постоянной зарплаты.")
        else:
            return False
        return True
