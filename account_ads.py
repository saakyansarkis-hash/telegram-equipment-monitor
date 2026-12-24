"""Owner-controlled ads in existing groups with documented administrator permission."""
import asyncio
import hashlib
import json
import re
import secrets
import tempfile
import time
from pathlib import Path
import urllib.parse
import urllib.request

from ads_broadcast import Ads
from group_rules import relevant, sort_key, classify, rule_link, read_rules, PAID, CONDITIONAL

MAX_MEDIA = 20 * 1024 * 1024
MAX_GROUPS = 10
DAY = 86400
RULE_MAX_AGE = 30 * DAY
ALLOW = re.compile(r"(?:реклам\w*|объявлени\w*|коммерческ\w+\s+публикац\w*).{0,70}(?:разреш[её]н\w*|допуска\w*|можно\s+размещать)|(?:разреша\w*|можно\s+размещать|допуска\w*).{0,70}(?:реклам\w*|объявлени\w*|коммерческ\w+\s+публикац\w*)", re.I | re.S)
DENY = re.compile(r"(?:реклам\w*|объявлени\w*).{0,45}(?:запрещ\w*|не\s+разреш\w*|только\s+платн\w*|нельзя)|(?:запрещ\w*|нельзя|не\s+разреш\w*).{0,45}(?:реклам\w*|объявлени\w*)", re.I | re.S)


class AccountIdentityError(ValueError):
    pass


class AccountAds(Ads):
    OPEN = "👤 Рассылка от моего имени"
    SOURCES = "📚 Мои строительные группы"
    APPROVED = "✅ Разрешённые группы аккаунта"
    CREATE = "✍️ Объявление от моего имени"
    REPORT = "📊 История отправки от аккаунта"
    STOP = "❌ Остановить отправку от аккаунта"
    BACK = "↩️ К рассылке от бота"
    SCAN = "🔎 Проверить правила групп"

    def __init__(self, token, owner_id, db_path, reply, client):
        super().__init__(token, owner_id, db_path, reply)
        self.client = client
        self.pending_rule = None
        self.pending_pair = None
        self.scan_task = None
        self.scan_stop = False
        self.db.execute("CREATE TABLE IF NOT EXISTS account_binding (owner_id TEXT PRIMARY KEY, session_id TEXT NOT NULL)")
        self.db.execute("""CREATE TABLE IF NOT EXISTS account_rules (
            chat_id TEXT PRIMARY KEY, title TEXT NOT NULL, message_id INTEGER NOT NULL,
            rule_hash TEXT NOT NULL, stamp REAL NOT NULL)""")
        self.db.execute("""CREATE TABLE IF NOT EXISTS account_attempts (
            id INTEGER PRIMARY KEY, chat_id TEXT NOT NULL, title TEXT NOT NULL,
            stamp REAL NOT NULL, status TEXT NOT NULL)""")
        self.db.commit()

    @staticmethod
    def allowed_rule(text):
        return bool(ALLOW.search(text or "")) and not DENY.search(text or "")

    @staticmethod
    def digest(text):
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    @staticmethod
    def parse_link(link):
        parsed = urllib.parse.urlparse(link)
        if parsed.scheme != "https" or parsed.netloc.lower() != "t.me" or parsed.query or parsed.fragment:
            raise ValueError("rule link")
        parts = parsed.path.strip("/").split("/")
        if len(parts) == 3 and parts[0] == "c" and parts[1].isdigit():
            target = "-100" + parts[1]
        elif len(parts) == 2 and re.fullmatch(r"[A-Za-z0-9_]{5,32}", parts[0]):
            target = "@" + parts[0].lower()
        else:
            raise ValueError("rule link")
        if not parts[-1].isdigit() or int(parts[-1]) <= 0:
            raise ValueError("rule link")
        return target, int(parts[-1])

    def linked_id(self):
        row = self.db.execute("SELECT session_id FROM account_binding WHERE owner_id=?", (self.owner,)).fetchone()
        return row[0] if row else None

    async def identity_ok(self):
        me = await self.client.get_me()
        return bool(me and not getattr(me, "bot", False) and str(me.id) in {self.owner, self.linked_id()})

    async def identity_report(self):
        me = await self.client.get_me()
        if not me or getattr(me, "bot", False):
            await self.say("Подключённая сессия не является обычным Telegram-аккаунтом. Отправка запрещена.")
        elif str(me.id) == self.owner:
            await self.say("Аккаунты совпадают. Рассылка доступна в разрешённые группы.")
        elif str(me.id) == self.linked_id():
            await self.say("Второй аккаунт подтверждён. Управление с основного аккаунта, публикация со второго. Группы: /account_groups")
        else:
            await self.say("Подключён второй аккаунт. Чтобы разрешить управление с основного, отправь /account_pair. Потребуется одноразовое подтверждение со второго аккаунта.")

    async def start_pair(self):
        me = await self.client.get_me()
        if not me or getattr(me, "bot", False):
            await self.say("Не найдена пользовательская сессия Telegram.")
            return
        if await self.identity_ok():
            await self.identity_report()
            return
        code = secrets.token_hex(8)
        self.pending_pair = (str(me.id), code, time.time()+600)
        await self.say("Переключись в Telegram на второй аккаунт, открой @spec_clients_bot, нажми Start и отправь ему эту команду:\n/account_link "+code+"\nКод действует 10 минут. Это код привязки нашего бота, не код входа Telegram. Затем вернись в основной аккаунт. Никаких объявлений не отправится.")

    async def link_command(self,message):
        chat,sender=message.get("chat") or {},message.get("from") or {}
        parts=(message.get("text") or "").strip().split()
        if not parts or parts[0].lower()!="/account_link":
            return False
        if chat.get("type")!="private" or str(chat.get("id"))!=str(sender.get("id")) or sender.get("is_bot"):
            return True
        pending=self.pending_pair
        if not pending or len(parts)!=2 or time.time()>pending[2] or str(sender.get("id"))!=pending[0] or not secrets.compare_digest(parts[1],pending[1]):
            return True
        me=await self.client.get_me()
        if not me or getattr(me,"bot",False) or str(me.id)!=pending[0]:
            return True
        self.pending_pair=None
        self.draft=None
        self.pending_rule=None
        self.stop_requested=True
        with self.db:
            self.db.execute("DELETE FROM account_rules")
            self.db.execute("INSERT OR REPLACE INTO account_binding VALUES(?,?)",(self.owner,pending[0]))
        await self.say("✅ Второй Telegram-аккаунт подтверждён. Управляй рассылкой здесь, в основном аккаунте. Нажми «Мои строительные группы». Разрешения групп нужно подключить отдельно. Отвязать: /account_unlink")
        try:
            await self.api("sendMessage",chat_id=str(sender["id"]),text="Второй аккаунт подтверждён для управления рассылкой с основного аккаунта. Для отзыва разрешения отправь /account_revoke.")
        except Exception:
            pass
        return True

    async def revoke_command(self,message):
        chat,sender=message.get("chat") or {},message.get("from") or {}
        if (message.get("text") or "").strip()!="/account_revoke":
            return False
        if chat.get("type")!="private" or str(chat.get("id"))!=str(sender.get("id")) or str(sender.get("id"))!=self.linked_id():
            return True
        await self.unlink()
        return True

    async def unlink(self):
        self.pending_pair=None
        self.draft=None
        self.pending_rule=None
        self.stop_requested=True
        self.scan_stop=True
        with self.db:
            self.db.execute("DELETE FROM account_binding WHERE owner_id=?",(self.owner,))
            self.db.execute("DELETE FROM account_rules")
        await self.say("Привязка второго аккаунта удалена, разрешения групп очищены. Отправка со второго аккаунта остановлена.")

    async def visible(self):
        if not await self.identity_ok():
            raise AccountIdentityError("Telegram account differs from owner chat")
        groups = {}
        async for dialog in self.client.iter_dialogs():
            entity = dialog.entity
            if (not dialog.is_group or getattr(entity, "broadcast", False)
                    or getattr(entity, "left", False) or getattr(entity, "deactivated", False)
                    or getattr(entity, "forum", False) or getattr(entity, "migrated_to", None)):
                continue
            groups[str(dialog.id)] = (dialog.name or str(dialog.id), entity)
        return groups

    def approved_rows(self):
        return self.db.execute("SELECT chat_id,title,message_id,rule_hash,stamp FROM account_rules ORDER BY title,chat_id").fetchall()

    async def rule(self, entity, message_id):
        message = await self.client.get_messages(entity, ids=message_id)
        if not message or not getattr(message, "sender_id", None):
            return None
        body = getattr(message, "raw_text", "") or ""
        if not self.allowed_rule(body) or PAID.search(body) or CONDITIONAL.search(body):
            return None
        permissions = await self.client.get_permissions(entity, message.sender_id)
        if not (getattr(permissions, "is_admin", False) or getattr(permissions, "is_creator", False)):
            return None
        return body

    async def account_menu(self):
        await self.api("sendMessage", chat_id=self.owner,
            text="👤 Ручная рассылка от твоего Telegram-аккаунта. Бот не вступает в группы и не отправляет рекламу без проверки правил и подтверждения. Подключи группы по ссылкам на правила администратора.",
            reply_markup=json.dumps({"keyboard":[
                [{"text":self.CREATE}],
                [{"text":self.SOURCES},{"text":self.APPROVED}],
                [{"text":self.SCAN}],
                [{"text":self.REPORT},{"text":self.STOP}],
                [{"text":self.BACK},{"text":"🏠 Меню"}],
            ],"resize_keyboard":True},ensure_ascii=False))

    async def show_visible(self, args):
        page = 1
        if args and args[0].isdigit():
            page = max(1,min(1000,int(args.pop(0))))
        query = " ".join(args).casefold()
        try:
            groups = await self.visible()
        except AccountIdentityError:
            await self.identity_report()
            return
        except Exception as error:
            await self.say("Не удалось получить группы аккаунта: "+type(error).__name__+". При ограничениях Telegram не повторяй запрос. Проверка аккаунта: /account_identity")
            return
        rows = sorted(groups.items(),key=lambda row:row[1][0].casefold())
        rows = [(cid,title,entity) for cid,(title,entity) in rows if not query or query in title.casefold()]
        approved = {r[0] for r in self.approved_rows() if time.time()-r[4]<RULE_MAX_AGE}
        lines = []
        for cid,title,entity in rows[(page-1)*15:page*15]:
            username = getattr(entity,"username",None)
            prefix = "✅" if cid in approved else "▫️"
            lines.append(f"{prefix} {title} ({cid})"+(f" — https://t.me/{username}" if username else ""))
        await self.say(f"Группы аккаунта: {len(rows)}; страница {page}/{max(1,(len(rows)+14)//15)}.\n"+
            ("\n".join(lines) or "На этой странице пусто.")+
            "\n\nПоиск: /account_groups 1 неруд\nСледующая страница: /account_groups "+str(page+1)+(" "+query if query else "")+
            "\nДля подключения скопируй ссылку на сообщение администратора, где разрешена коммерческая реклама, и отправь /account_allow ССЫЛКА. Группы форума и каналы не включены.")

    async def start_scan(self, args):
        if self.scan_task and not self.scan_task.done():
            await self.say("Проверка уже запущена.")
            return
        if self.task and not self.task.done():
            await self.say("Дождись завершения отправки.")
            return
        if not await self.identity_ok():
            await self.identity_report()
            return
        page = 1
        if args and args[0].isdigit():
            page = min(1000,max(1,int(args[0])))
            args = args[1:]
        query = " ".join(args).casefold()
        self.scan_stop = False
        await self.say("Проверяю до 5 групп: описание и до 3 закреплённых сообщений. Только чтение, без публикаций и вступления. При ограничении Telegram проверка остановится.")
        self.scan_task = asyncio.create_task(self.scan_rules(page,query))

    async def scan_rules(self,page,query):
        labels = {"paid":"💰 Платное размещение или цена в правилах","blocked":"🔴 Есть запрет рекламы","unclear":"🟡 Требуется уточнение","description":"🟡 Разрешение в описании — нужен источник от администратора","candidate":"🟢 Найдено разрешение администратора — проверь условия"}
        try:
            groups = await self.visible()
            rows = [(cid,title,entity) for cid,(title,entity) in groups.items()
                    if relevant(title) and (not query or query in title.casefold())]
            rows.sort(key=lambda r:sort_key(r[1]))
            batch = rows[(page-1)*5:page*5]
            report = [f"Проверка правил: {len(rows)} тематических групп, страница {page}/{max(1,(len(rows)+4)//5)}."]
            for cid,title,entity in batch:
                if self.scan_stop or not await self.identity_ok():
                    report.append("Проверка остановлена.")
                    break
                try:
                    about,pins = await read_rules(self.client,entity,self.allowed_rule)
                    status,mid = classify(title,about,pins,self.allowed_rule)
                    line = f"{labels[status]}\n{title}"
                    if mid:
                        link = rule_link(cid,getattr(entity,"username",None),mid)
                        if link:
                            line += "\nПравило: "+link+"\nПроверить и подтвердить: /account_allow "+link
                        else:
                            line += "\nСсылка недоступна — проверь правило вручную."
                    report.append(line)
                except Exception as error:
                    report.append(f"⚠️ {title}: {type(error).__name__}. Проверка остановлена, без повторных попыток.")
                    break
                await asyncio.sleep(2)
            if not batch:
                report.append("На этой странице нет групп.")
            if page*5<len(rows):
                report.append(f"Следующая страница: /account_scan {page+1}"+(" "+query if query else ""))
            report.append("Ни одна группа не подключена автоматически. Зелёный статус — найденный кандидат, не гарантия разрешения. Проверь ограничения на материалы, частоту и формат.")
            await self.say("\n\n".join(report))
        except Exception as error:
            await self.say("Проверка остановлена: "+type(error).__name__+". Не повторяй запрос при ограничениях Telegram.")

    async def request_rule(self, link):
        self.pending_rule = None
        try:
            target, mid = self.parse_link(link)
            groups = await self.visible()
            match = next(((cid,title,entity) for cid,(title,entity) in groups.items()
                         if cid==target or "@"+str(getattr(entity,"username","") or "").lower()==target),None)
            if not match:
                await self.say("Группа не найдена среди текущих обычных групп аккаунта. Автовступление отключено.")
                return
            cid,title,entity = match
            body = await self.rule(entity,mid)
            if not body:
                await self.say("Не удалось подтвердить явное разрешение рекламы в сообщении администратора этой группы. Группа не добавлена.")
                return
        except Exception as error:
            await self.say("Не удалось проверить ссылку: "+type(error).__name__+". Группа не добавлена.")
            return
        nonce = secrets.token_hex(4)
        self.pending_rule = (cid,title,mid,self.digest(body),nonce,time.time()+600)
        await self.say(f"Проверено сообщение администратора группы «{title}»:\n{body[:2000]}\n\nПодтверди, что правила разрешают именно твои коммерческие объявления (включая тип материала, время, частоту и формат), а не только отдельные исключения. Если нет — не подтверждай.\n/account_approve {nonce}")

    async def show_approved(self):
        rows = self.approved_rows()
        if not rows:
            await self.say("Разрешённых групп аккаунта пока нет. Открой «Мои строительные группы» и подключи нужную по ссылке на сообщение администратора.")
            return
        lines = [f"{title} ({cid}) — "+("разрешение сохранено" if time.time()-stamp<RULE_MAX_AGE else "нужно обновить правила") for cid,title,mid,digest,stamp in rows]
        for i in range(0,len(lines),15):
            await self.say("\n".join(lines[i:i+15]))
        await self.say("Удалить группу: /account_remove ID_ГРУППЫ")

    def recent(self,cid):
        return bool(self.db.execute("SELECT 1 FROM account_attempts WHERE chat_id=? AND stamp>? LIMIT 1",(cid,time.time()-DAY)).fetchone())

    def _download(self,file_id,folder,kind):
        info = self._api("getFile",file_id=file_id)
        path = info.get("file_path","")
        if (info.get("file_size",0)>MAX_MEDIA or not re.fullmatch(r"[A-Za-z0-9_./-]+",path)
                or ".." in path or path.startswith("/")):
            raise ValueError("media path or size")
        filename = Path(folder)/("photo.jpg" if kind=="photo" else "video.mp4")
        url = "https://api.telegram.org/file/bot"+self.token+"/"+urllib.parse.quote(path,safe="/")
        with urllib.request.urlopen(url,timeout=30) as response:
            data = response.read(MAX_MEDIA+1)
        if len(data)>MAX_MEDIA:
            raise ValueError("media too large")
        filename.write_bytes(data)
        return filename

    async def send_account(self,draft):
        sent=failed=0
        try:
            with tempfile.TemporaryDirectory() as folder:
                media = None
                if draft["kind"]!="text":
                    media = await asyncio.to_thread(self._download,draft["file_id"],folder,draft["kind"])
                visible = await self.visible()
                for cid,title,mid,digest,stamp in draft["selected"]:
                    if self.stop_requested or not await self.identity_ok():
                        break
                    current = self.db.execute("SELECT message_id,rule_hash,stamp FROM account_rules WHERE chat_id=?",(cid,)).fetchone()
                    if (not current or tuple(current)!=(mid,digest,stamp) or time.time()-stamp>=RULE_MAX_AGE
                            or cid not in visible or self.recent(cid)):
                        failed+=1
                        continue
                    entity=visible[cid][1]
                    try:
                        body=await self.rule(entity,mid)
                        if not body or self.digest(body)!=digest:
                            failed+=1
                            with self.db:
                                self.db.execute("DELETE FROM account_rules WHERE chat_id=?",(cid,))
                            await self.say("Правила изменились или удалены: "+title)
                            continue
                        # Mark before sending: no automatic retry after uncertain network outcome.
                        if self.stop_requested or not await self.identity_ok():
                            break
                        with self.db:
                            attempt=self.db.execute("INSERT INTO account_attempts(chat_id,title,stamp,status) VALUES(?,?,?,?)",(cid,title,time.time(),"отправка начата; результат не подтверждён")).lastrowid
                        if media is None:
                            await self.client.send_message(entity,draft["text"],parse_mode=None,link_preview=False)
                        else:
                            await self.client.send_file(entity,str(media),caption=draft["text"],parse_mode=None,supports_streaming=draft["kind"]=="video")
                        with self.db:
                            self.db.execute("UPDATE account_attempts SET status=? WHERE id=?",("отправлено",attempt))
                        sent+=1
                    except Exception as error:
                        failed+=1
                        await self.say("Рассылка остановлена: "+title+" — "+type(error).__name__+". Повторных попыток не будет.")
                        break
                    if not self.stop_requested:
                        await asyncio.sleep(5)
        except Exception as error:
            await self.say("Рассылка остановлена до следующей отправки: "+type(error).__name__+".")
        finally:
            await self.say(f"Отправлено: {sent}. Пропущено/ошибок: {failed}. Не обработано: {len(draft['selected'])-sent-failed}. История: /account_history")

    async def handle(self,message):
        chat,sender=message.get("chat") or {},message.get("from") or {}
        if chat.get("type")!="private" or str(chat.get("id"))!=self.owner or str(sender.get("id"))!=self.owner:
            return False
        raw=(message.get("text") or "").strip()
        aliases={self.OPEN:"/account_ads",self.SOURCES:"/account_groups",self.APPROVED:"/account_approved",self.CREATE:"/account_new",self.REPORT:"/account_history",self.STOP:"/account_cancel",self.SCAN:"/account_scan"}
        text=aliases.get(raw,raw)
        parts=text.split()
        command=parts[0].split("@")[0].lower() if parts else ""
        if raw==self.BACK:
            self.draft=None
            self.pending_rule=None
            return False
        if raw in {"🏠 Меню","📢 Рассылка"} or (command.startswith("/") and not command.startswith("/account_")):
            self.draft=None
            self.pending_rule=None
            return False
        if command=="/account_ads":
            self.draft=None
            await self.account_menu()
        elif command=="/account_identity":
            await self.identity_report()
        elif command=="/account_pair":
            await self.start_pair()
        elif command=="/account_unlink":
            await self.unlink()
        elif command=="/account_groups":
            await self.show_visible(parts[1:])
        elif command=="/account_scan":
            await self.start_scan(parts[1:])
        elif command=="/account_allow":
            if len(parts)==2:
                await self.request_rule(parts[1])
            else:
                await self.say("Формат: /account_allow https://t.me/имя_группы/номер_сообщения")
        elif command=="/account_approve":
            rule=self.pending_rule
            if not rule or len(parts)!=2 or time.time()>rule[5] or not secrets.compare_digest(parts[1],rule[4]):
                await self.say("Подтверждение недействительно. Проверь ссылку заново.")
            else:
                with self.db:
                    self.db.execute("INSERT OR REPLACE INTO account_rules VALUES(?,?,?,?,?)",(*rule[:4],time.time()))
                self.pending_rule=None
                await self.say("Группа подключена: "+rule[1]+". Правила перепроверяются перед отправкой; срок подтверждения 30 дней.")
        elif command=="/account_approved":
            await self.show_approved()
        elif command=="/account_remove":
            if len(parts)==2:
                with self.db:
                    self.db.execute("DELETE FROM account_rules WHERE chat_id=?",(parts[1],))
                await self.say("Разрешение удалено.")
        elif command=="/account_history":
            rows=self.db.execute("SELECT stamp,title,status FROM account_attempts ORDER BY id DESC LIMIT 20").fetchall()
            await self.say("История отправки:\n"+("\n".join(f"{time.strftime('%d.%m %H:%M',time.gmtime(t))} UTC — {title}: {s}" for t,title,s in rows) or "Пока нет отправок."))
        elif command=="/account_cancel":
            self.draft=None
            self.pending_rule=None
            self.stop_requested=True
            self.scan_stop=True
            await self.say("Отмена принята. Начатая операция может завершиться; следующие группы не обрабатываются.")
        elif command=="/account_new":
            if self.task and not self.task.done():
                await self.say("Предыдущая рассылка ещё выполняется.")
            elif not any(time.time()-r[4]<RULE_MAX_AGE for r in self.approved_rows()):
                await self.show_approved()
            else:
                self.draft={"stage":"content","expires":time.time()+900}
                await self.say("Отправь одним сообщением текст, фото с подписью или видео до 20 МБ. Альбомы не поддерживаются.")
        elif command in {"/account_to","/account_send"}:
            d=self.draft
            if not d or time.time()>d["expires"]:
                self.draft=None
                await self.say("Нет активного черновика.")
            elif command=="/account_to" and d["stage"]=="select":
                try:
                    nums=list(dict.fromkeys(int(n) for n in parts[1:]))
                    if not nums or len(nums)>MAX_GROUPS or any(n<1 or n>len(d["groups"]) for n in nums):
                        raise ValueError()
                except ValueError:
                    await self.say("Выбери от 1 до 10 номеров: /account_to 1 3")
                    return True
                selected=[d["groups"][n-1] for n in nums]
                nonce=secrets.token_hex(4)
                d.update(stage="confirm",selected=selected,nonce=nonce)
                await self.say("Публикация от твоего аккаунта:\n"+"\n".join(r[1] for r in selected)+"\n\nПроверь, что объявление и момент публикации соответствуют правилам всех групп. Для отправки: /account_send "+nonce+"\nОтмена: /account_cancel")
            elif command=="/account_send" and d["stage"]=="confirm" and len(parts)==2 and secrets.compare_digest(parts[1],d["nonce"]):
                if (self.task and not self.task.done()) or (self.scan_task and not self.scan_task.done()):
                    await self.say("Дождись завершения текущей отправки или проверки правил.")
                    return True
                self.draft=None
                self.stop_requested=False
                self.task=asyncio.create_task(self.send_account(d))
                await self.say("Рассылка от аккаунта запущена.")
            else:
                await self.say("Неверное подтверждение или этап.")
        elif command.startswith("/account_"):
            await self.say("Открой /account_ads.")
        elif self.draft and self.draft["stage"]=="content":
            if raw in {"✍️ Новое объявление","👥 Группы рассылки","📝 Шаблоны рекламы","📊 История рассылки","❌ Отменить рассылку","📋 Все заявки","♻️ Отвалы и приём","📡 Группы","🔍 Найти группы","📊 Статистика","🔐 Требуется проверка","🚫 Платные источники","⚙️ Настройки"}:
                self.draft=None
                return False
            if time.time()>self.draft["expires"]:
                self.draft=None
                await self.say("Черновик истёк.")
            elif message.get("media_group_id") or not (raw or message.get("photo") or message.get("video")):
                await self.say("Нужен один текст, одна фотография или одно видео.")
            else:
                kind="photo" if message.get("photo") else "video" if message.get("video") else "text"
                item=message["photo"][-1] if kind=="photo" else message.get("video",{}) if kind=="video" else {}
                if item.get("file_size",0)>MAX_MEDIA:
                    await self.say("Файл больше 20 МБ. Отправь меньший.")
                    return True
                rows=[r for r in self.approved_rows() if time.time()-r[4]<RULE_MAX_AGE and not self.recent(r[0])]
                if not rows:
                    self.draft=None
                    await self.say("Нет доступных разрешённых групп. После любой попытки повторная публикация в эту группу блокируется на 24 часа.")
                else:
                    self.draft.update(stage="select",kind=kind,text=raw if kind=="text" else message.get("caption",""),file_id=item.get("file_id"),groups=rows)
                    lines=[f"{i}. {r[1]}" for i,r in enumerate(rows,1)]
                    for start in range(0,len(lines),20):
                        await self.say("\n".join(lines[start:start+20]))
                    await self.say("Выбери номера групп, например /account_to 1 3. До подтверждения ничего не отправится.")
        else:
            return False
        return True
