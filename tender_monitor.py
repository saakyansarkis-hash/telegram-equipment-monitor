"""Read-only public procurement monitor."""
import asyncio
import datetime as dt
import json
import re
import sqlite3
import time
import urllib.parse
import urllib.request
from decimal import Decimal, InvalidOperation

MIN_PRICE=500000
MAX_PRICE=20000000
MSK=dt.timezone(dt.timedelta(hours=3))
INTERVAL=3600*6
QUERIES=("асфальтирование","благоустройство","ямочный ремонт","ремонт асфальтового покрытия")
REGIONS=("Москва","Московская область")
API="https://gentender.ru/api/tenders/search"
EIS="https://zakupki.gov.ru/epz/order/extendedsearch/results.html"
TOPIC=re.compile(r"асфальтирован|асфальтобетонн\w*\s+покрыти|асфальтов\w*\s+покрыти|благоустройств|ямочн\w*\s+ремонт",re.I)
NOT_WORK=re.compile(r"^\s*(?:поставк|приобретени|закупк[аи]\s+(?:материал|асфальт|щеб|песк)|аренд|проектирован|разработк[аи]\s+проект|авторск\w+\s+надзор|строительн\w+\s+контрол)",re.I)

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
    if law not in {"44","223","zmo"} or not TOPIC.search(title) or NOT_WORK.search(title):
        return None
    if re.search(r"заверш|отмен|отказ|подведен|работа комиссии|рассмотрение заявок|при[её]м.{0,15}окончен|исполнен",status):
        return None
    return {"id":num,"title":title[:600],"region":region,"price":str(p),"law":law,
            "deadline":end.isoformat(),"customer":str(row.get("customer_name") or "")[:200],
            "etp":str(row.get("etp_name") or "")[:100],"url":"https://gentender.ru/zakupka/"+num}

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
    for region in REGIONS:
        for query in QUERIES:
            for offset in (0,100,200):
                rows,total=fetch_page(query,region,offset)
                for row in rows:
                    item=normalize(row)
                    if item:
                        matches[item["id"]]=item
                time.sleep(2)
                if len(rows)<100 or offset+len(rows)>=total:
                    break
            else:
                truncated=True
    return sorted(matches.values(),key=lambda x:x["deadline"]),truncated

def rub(value):
    return f"{Decimal(str(value)):,.0f}".replace(","," ")+" ₽"

def format_item(item):
    law={"44":"44-ФЗ","223":"223-ФЗ","zmo":"Малая закупка"}[item["law"]]
    official=("\nЕИС: "+EIS+"?"+urllib.parse.urlencode({"searchString":item["id"],"fz44":"on","fz223":"on"})) if item["law"]!="zmo" else ""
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
    def __init__(self,path,reply):
        self.db=sqlite3.connect(path)
        self.reply=reply
        self.lock=asyncio.Lock()
        self.task=None
        self.db.execute("CREATE TABLE IF NOT EXISTS tender_items (id TEXT PRIMARY KEY, payload TEXT NOT NULL, notified INTEGER NOT NULL DEFAULT 0)")
        self.db.execute("CREATE TABLE IF NOT EXISTS tender_meta (key TEXT PRIMARY KEY,value TEXT NOT NULL)")
        self.db.commit()

    def meta(self,key,default=""):
        row=self.db.execute("SELECT value FROM tender_meta WHERE key=?",(key,)).fetchone()
        return row[0] if row else default

    def put(self,key,value):
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO tender_meta VALUES(?,?)",(key,str(value)))

    async def say(self,text):
        return await asyncio.to_thread(self.reply,text)

    async def run_scan(self,manual=False):
        if self.lock.locked():
            if manual:
                await self.say("Поиск тендеров уже выполняется.")
            return
        async with self.lock:
            self.put("last_attempt",time.time())
            try:
                items,truncated=await asyncio.to_thread(scan)
                with self.db:
                    for item in items:
                        self.db.execute("INSERT INTO tender_items(id,payload) VALUES(?,?) ON CONFLICT(id) DO UPDATE SET payload=excluded.payload",(item["id"],json.dumps(item,ensure_ascii=False)))
                self.put("last_success",time.time())
                self.put("error","")
                self.put("warned_error","")
                fresh=[item for item in items if not self.db.execute("SELECT notified FROM tender_items WHERE id=?",(item["id"],)).fetchone()[0]]
                for i in range(0,min(len(fresh),15),3):
                    if self.meta("paused")=="1" and not manual:
                        break
                    batch=fresh[i:i+3]
                    if not await self.say("🏆 Новые подходящие тендеры\n\n"+"\n\n".join(format_item(x) for x in batch)):
                        break
                    with self.db:
                        self.db.executemany("UPDATE tender_items SET notified=1 WHERE id=?",[(x["id"],) for x in batch])
                if manual:
                    await self.say(f"Проверка завершена. Подходящих открытых закупок: {len(items)}; новых до отправки: {len(fresh)}. Не более 15 уведомлений за цикл."+(" Выдача ограничена, охват неполный." if truncated else ""))
            except Exception as error:
                label=type(error).__name__+(" "+str(error.code) if hasattr(error,"code") else "")
                self.put("error",label)
                print("TENDER SCAN ERROR:",label,flush=True)
                if manual or self.meta("warned_error")!=label:
                    if await self.say("⚠️ Источник тендеров недоступен: "+label+". Это не означает, что закупок нет. Следующий автоматический запрос через 6 часов."):
                        self.put("warned_error",label)

    async def loop(self):
        while True:
            try:
                if self.meta("paused")!="1" and time.time()-float(self.meta("last_attempt","0"))>=INTERVAL:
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
            last=self.meta("last_success")
            stamp=dt.datetime.fromtimestamp(float(last),MSK).strftime("%d.%m %H:%M МСК") if last else "ещё нет"
            await self.say("🏆 Тендеры — Москва и МО\n500 000–20 000 000 ₽; асфальтирование, благоустройство, ямочный ремонт.\n"
                "Источник: GenTender (данные ЕИС, 44-ФЗ, 223-ФЗ, малые закупки). Частные коммерческие закупки вне этих источников пока не подключены. Каталог обновляется ежедневно.\n"
                f"Автопоиск: {'пауза' if self.meta('paused')=='1' else 'каждые 6 часов'}\nПоследняя успешная проверка: {stamp}\n"
                f"Ошибка: {self.meta('error') or 'нет'}\n"
                "/tender_scan — проверить сейчас\n/tender_pause — пауза\n/tender_resume — включить\n"
                "/tender_calc — предварительный расчёт расходов\nЕИС: https://zakupki.gov.ru/epz/main/public/home.html")
        elif cmd=="/tender_scan":
            if self.lock.locked() or (self.task and not self.task.done()):
                await self.say("Поиск уже выполняется.")
            elif time.time()-float(self.meta("last_attempt","0"))<300:
                await self.say("Повторная проверка доступна не чаще раза в 5 минут.")
            else:
                self.task=asyncio.create_task(self.run_scan(True))
                await self.say("Поиск тендеров запущен.")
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
