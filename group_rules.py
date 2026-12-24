"""Read-only, bounded review of advertising rules. Never grants publication rights."""
import re

TOPICS = ("неруд", "вторич", "асфальт", "скол", "крошк", "благоустрой", "строй", "отвал", "самосвал", "щеб", "песок", "грунт", "спецтех", "дорог", "бой")
MATERIALS = ("неруд", "вторич", "асфальт", "скол", "крошк", "щеб", "песок", "отвал", "бой")
PAID = re.compile(r"(?:реклам\w*|размещени\w*|публикац\w*|объявлени\w*).{0,80}(?:платн\w*|оплат\w*|тариф\w*|\d+\s*(?:₽|руб\w*|р\b))|(?:платн\w*|оплат\w*|тариф\w*|\d+\s*(?:₽|руб\w*|р\b)).{0,80}(?:реклам\w*|размещени\w*|публикац\w*|объявлени\w*)", re.I|re.S)
BLOCK = re.compile(r"(?:реклам\w*|объявлени\w*|коммерческ\w+\s+публикац\w*).{0,55}(?:запрещ\w*|не\s+разреш\w*|нельзя)|(?:запрещ\w*|нельзя|не\s+разреш\w*).{0,55}(?:реклам\w*|объявлени\w*)", re.I|re.S)
CONDITIONAL = re.compile(r"(?:по\s+согласовани\w*|с\s+разрешени\w*|после\s+согласовани\w*|только\s+с\s+одобрени\w*|согласовать\s+с\s+админ\w*)", re.I)

def relevant(title):
    return any(s in title.casefold() for s in TOPICS)

def sort_key(title):
    t = title.casefold()
    return (not any(s in t for s in MATERIALS), t)

def classify(title, about, pins, allowed):
    """pins: (message ID, text, verified administrator). Positive status is a candidate only."""
    all_text = "\n".join([title, about] + [body for _,body,_ in pins])
    if PAID.search(all_text):
        return "paid", None
    if BLOCK.search(all_text):
        return "blocked", None
    if CONDITIONAL.search(all_text):
        return "unclear", None
    candidates = [(mid, body) for mid,body,admin in pins if admin and allowed(body)]
    if candidates:
        return "candidate", candidates[0][0]
    if allowed(about):
        return "description", None
    return "unclear", None

def rule_link(cid, username, mid):
    if username and re.fullmatch(r"[A-Za-z0-9_]{5,32}", username):
        return f"https://t.me/{username}/{mid}"
    if cid.startswith("-100") and cid[4:].isdigit():
        return f"https://t.me/c/{cid[4:]}/{mid}"
    return None

async def read_rules(client, entity, allowed):
    # Imports here keep pure classifier tests independent of Telegram.
    from telethon.tl.functions.channels import GetFullChannelRequest
    from telethon.tl.functions.messages import GetFullChatRequest
    from telethon.tl.types import Channel, Chat, InputMessagesFilterPinned
    if isinstance(entity, Channel):
        full = await client(GetFullChannelRequest(entity))
    elif isinstance(entity, Chat):
        full = await client(GetFullChatRequest(entity.id))
    else:
        raise ValueError("unsupported group")
    about = getattr(full.full_chat, "about", "") or ""
    pins = []
    async for msg in client.iter_messages(entity, filter=InputMessagesFilterPinned(), limit=3):
        body = getattr(msg, "raw_text", "") or ""
        admin = False
        if allowed(body) and getattr(msg, "sender_id", None):
            permissions = await client.get_permissions(entity, msg.sender_id)
            admin = bool(getattr(permissions, "is_admin", False) or getattr(permissions, "is_creator", False))
        pins.append((msg.id, body, admin))
    return about, pins
