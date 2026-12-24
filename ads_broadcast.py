"""Manual advertisements to groups that explicitly opt in via a group admin."""
import asyncio
import json
import secrets
import sqlite3
import time
import urllib.parse
import urllib.request
import urllib.error


class AdsError(Exception):
    def __init__(self, code=0):
        self.code = code
        super().__init__(f"Telegram API error {code}")


class Ads:
    MENU = "📢 Рассылка"
    NEW = "✍️ Новое объявление"
    GROUPS = "👥 Группы рассылки"
    TEMPLATES = "📝 Шаблоны рекламы"
    HISTORY = "📊 История рассылки"
    CANCEL = "❌ Отменить рассылку"

    def __init__(self, token, owner_id, db_path, reply):
        self.token = token
        self.owner = str(owner_id)
        self.reply = reply
        self.db = sqlite3.connect(str(db_path))
        self.db.execute("CREATE TABLE IF NOT EXISTS ad_groups (chat_id TEXT PRIMARY KEY, title TEXT NOT NULL, approved_by TEXT NOT NULL, stamp REAL NOT NULL)")
        self.db.execute("CREATE TABLE IF NOT EXISTS ad_history (stamp REAL NOT NULL, title TEXT NOT NULL, status TEXT NOT NULL)")
        self.db.commit()
        self.draft = None
        self.task = None
        self.stop_requested = False

    def _api(self, method, **params):
        url = f"https://api.telegram.org/bot{self.token}/{method}"
        body = urllib.parse.urlencode(params).encode("utf-8")
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data=body), timeout=20) as res:
                result = json.load(res)
        except urllib.error.HTTPError as error:
            raise AdsError(error.code) from None
        except Exception:
            raise AdsError() from None
        if not result.get("ok"):
            raise AdsError(result.get("error_code", 0))
        return result["result"]

    async def api(self, method, **params):
        return await asyncio.to_thread(self._api, method, **params)

    async def say(self, text):
        await asyncio.to_thread(self.reply, text)

    def groups(self):
        return self.db.execute("SELECT chat_id,title FROM ad_groups ORDER BY title,chat_id").fetchall()

    async def group_command(self, message):
        chat = message.get("chat") or {}
        if chat.get("type") not in {"group", "supergroup"}:
            return False
        parts = (message.get("text") or "").split()
        if not parts:
            return False
        command, _, target = parts[0].lower().partition("@")
        if command not in {"/ads_allow", "/ads_stop"}:
            return False
        # Explicitly address this bot; do not act on commands intended for other bots.
        if not target:
            return True
        sender = message.get("from") or {}
        if not sender.get("id") or sender.get("is_bot") or message.get("sender_chat"):
            return True
        try:
            bot = await self.api("getMe")
            if target != bot.get("username", "").lower():
                return False
            member = await self.api("getChatMember", chat_id=chat["id"], user_id=sender["id"])
            if member.get("status") not in {"creator", "administrator"}:
                return True
            if command == "/ads_allow":
                if self.db.execute("SELECT 1 FROM ad_groups WHERE chat_id=?", (str(chat["id"]),)).fetchone():
                    return True
                notice = "Администратор разрешил этому боту размещать объявления SAK STROY. Для отмены: /ads_stop@" + bot["username"]
                await self.api("sendMessage", chat_id=chat["id"], text=notice)
                with self.db:
                    self.db.execute("INSERT OR REPLACE INTO ad_groups VALUES(?,?,?,?)", (str(chat["id"]), chat.get("title", str(chat["id"])), str(sender["id"]), time.time()))
            else:
                with self.db:
                    self.db.execute("DELETE FROM ad_groups WHERE chat_id=?", (str(chat["id"]),))
                await self.api("sendMessage", chat_id=chat["id"], text="Реклама от этого бота отключена.")
        except AdsError:
            pass  # Fail closed if admin identity or posting permission cannot be checked.
        return True

    async def menu(self):
        keyboard = [
            [{"text": "👤 Рассылка от моего имени"}],
            [{"text": self.NEW}],
            [{"text": self.GROUPS}, {"text": self.TEMPLATES}],
            [{"text": self.HISTORY}, {"text": self.CANCEL}],
            [{"text": "🏠 Меню"}],
        ]
        await self.api("sendMessage", chat_id=self.owner,
            text="📢 Ручная рассылка SAK STROY\nВыбери отправку от своего Telegram-аккаунта или от бота. Без подтверждения ничего не публикуется.",
            reply_markup=json.dumps({"keyboard": keyboard, "resize_keyboard": True}, ensure_ascii=False))

    async def show_groups(self):
        rows = self.groups()
        if not rows:
            await self.say("Список пуст. Добавь этого бота в группу, где разрешена реклама. Администратор группы должен отправить /ads_allow@spec_clients_bot. Для проверки администратора может потребоваться назначить бота администратором. Отмена: /ads_stop@spec_clients_bot.")
        else:
            lines = [f"{i}. {title} ({chat_id})" for i,(chat_id,title) in enumerate(rows,1)]
            for start in range(0,len(lines),20):
                await self.say("Разрешённые группы:\n" + "\n".join(lines[start:start+20]))

    async def send_campaign(self, draft):
        sent = failed = 0
        try:
            for chat_id, title in draft["selected"]:
                if self.stop_requested:
                    break
                # Consent may have been withdrawn after the preview.
                if not self.db.execute("SELECT 1 FROM ad_groups WHERE chat_id=?", (chat_id,)).fetchone():
                    failed += 1
                    with self.db:
                        self.db.execute("INSERT INTO ad_history VALUES(?,?,?)", (time.time(), title, "согласие отозвано"))
                    continue
                status = "отправлено"
                try:
                    await self.api(draft["method"], chat_id=chat_id, **draft["payload"])
                    sent += 1
                except AdsError as e:
                    failed += 1
                    status = f"не отправлено (код {e.code})"
                    if e.code == 429:
                        status = "остановлено: лимит Telegram"
                with self.db:
                    self.db.execute("INSERT INTO ad_history VALUES(?,?,?)", (time.time(), title, status))
                if status.startswith("остановлено"):
                    break
                await asyncio.sleep(2)
        finally:
            remaining = len(draft["selected"]) - sent - failed
            await self.say(f"Рассылка завершена. Отправлено: {sent}. Не отправлено: {failed}. Не обработано: {remaining}. История: /ads_history")

    async def handle(self, message):
        chat = message.get("chat") or {}
        sender = message.get("from") or {}
        if chat.get("type") != "private" or str(chat.get("id")) != self.owner or str(sender.get("id")) != self.owner:
            return False
        text = (message.get("text") or "").strip()
        aliases = {self.MENU:"/ads", self.NEW:"/ads_new", self.GROUPS:"/ads_groups", self.TEMPLATES:"/ads_templates", self.HISTORY:"/ads_history", self.CANCEL:"/ads_cancel"}
        text = aliases.get(text,text)
        parts = text.split()
        command = parts[0].split("@")[0].lower() if parts else ""
        if command in {"/start","/menu","/help"} or text == "🏠 Меню":
            self.draft = None
            return False
        if command == "/ads":
            self.draft = None
            await self.menu()
        elif command == "/ads_new":
            if self.task and not self.task.done():
                await self.say("Предыдущая рассылка ещё выполняется.")
            else:
                self.draft = {"stage":"content","expires":time.time()+900}
                await self.say("Отправь одним сообщением текст объявления, фото с подписью или видео с подписью. /ads_cancel — отмена.")
        elif command == "/ads_groups":
            await self.show_groups()
        elif command == "/ads_templates":
            await self.say("Шаблон: ПРОДАМ АСФАЛЬТНУЮ КРОШКУ\nОбъём: ... т\nЦена: ... ₽/т\nМесто погрузки: ...\nДоставка: ...\nТелефон: ...\n\nШаблон: ПРОДАМ АСФАЛЬТНЫЙ СКОЛ\nОбъём: ... т\nЦена: ... ₽/т\nМесто погрузки: ...\nДоставка: ...\nТелефон: ...\n\nСкопируй нужный шаблон, заполни данные, нажми «Новое объявление».")
        elif command == "/ads_history":
            rows = self.db.execute("SELECT stamp,title,status FROM ad_history ORDER BY rowid DESC LIMIT 20").fetchall()
            await self.say("Последние 20 результатов:\n" + ("\n".join(f"{time.strftime('%d.%m %H:%M',time.gmtime(t))} UTC — {title}: {status}" for t,title,status in rows) or "Рассылок ещё нет."))
        elif command == "/ads_cancel":
            self.draft = None
            # A confirmed campaign stops before subsequent groups; no undo of delivered posts.
            if self.task and not self.task.done():
                self.stop_requested = True
            await self.say("Отмена принята. Текущая отправка может завершиться; следующие группы не обрабатываются. Уже отправленные объявления не удаляются.")
        elif command in {"/ads_to","/ads_send"}:
            if not self.draft or time.time() > self.draft["expires"]:
                self.draft = None
                await self.say("Нет активного черновика. Нажми «Новое объявление».")
            elif command == "/ads_to" and self.draft["stage"] == "select":
                rows = self.draft["groups"]
                try:
                    nums = list(dict.fromkeys(int(n) for n in parts[1:]))
                    if not nums or len(nums)>20 or any(n<1 or n>len(rows) for n in nums):
                        raise ValueError()
                except ValueError:
                    await self.say("Укажи от 1 до 20 номеров групп через пробел, например /ads_to 1 3")
                    return True
                selected = [rows[n-1] for n in nums]
                nonce = secrets.token_hex(3)
                self.draft.update(stage="confirm", selected=selected, nonce=nonce)
                await self.say("Выбрано групп: "+str(len(selected))+"\n"+"\n".join(t for _,t in selected)+"\nДля отправки именно предыдущего объявления: /ads_send "+nonce+"\nОтмена: /ads_cancel")
            elif command == "/ads_send" and self.draft["stage"] == "confirm" and len(parts)==2 and secrets.compare_digest(parts[1],self.draft["nonce"]):
                if self.task and not self.task.done():
                    await self.say("Дождись завершения текущей рассылки.")
                    return True
                draft, self.draft = self.draft, None
                await self.say("Рассылка запущена.")
                self.stop_requested = False
                self.task = asyncio.create_task(self.send_campaign(draft))
            else:
                await self.say("Неверная команда или этап. /ads_cancel — отмена.")
        elif command.startswith("/") or text in {"📋 Все заявки","♻️ Отвалы и приём","📡 Группы","🔍 Найти группы","📊 Статистика","🔐 Требуется проверка","🚫 Платные источники","⚙️ Настройки"}:
            return False
        elif self.draft and self.draft["stage"]=="content":
            if time.time()>self.draft["expires"]:
                self.draft=None
                await self.say("Черновик истёк. Нажми «Новое объявление».")
            elif message.get("media_group_id") or not (message.get("text") or message.get("photo") or message.get("video")):
                await self.say("Нужен один текст, одна фотография или одно видео. Альбомы пока не поддерживаются.")
            else:
                rows=self.groups()
                if not rows:
                    self.draft=None
                    await self.show_groups()
                else:
                    if message.get("photo"):
                        method = "sendPhoto"
                        payload = {"photo":message["photo"][-1]["file_id"],"caption":message.get("caption","")}
                    elif message.get("video"):
                        method = "sendVideo"
                        payload = {"video":message["video"]["file_id"],"caption":message.get("caption","")}
                    else:
                        method = "sendMessage"
                        payload = {"text":message["text"]}
                    self.draft.update(stage="select",method=method,payload=payload,groups=rows)
                    lines=[f"{i}. {title}" for i,(_,title) in enumerate(rows,1)]
                    for start in range(0,len(lines),20):
                        await self.say("\n".join(lines[start:start+20]))
                    await self.say("Выбери номера групп, например /ads_to 1 3. До подтверждения ничего не отправится.")
        else:
            return False
        return True
