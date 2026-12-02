import asyncio, logging, os, random, time, html, re, uuid
from datetime import datetime, timedelta, timezone
import aiosqlite
from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command
from aiogram.types import (Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton,
                          LabeledPrice, PreCheckoutQuery, ChatMemberUpdated)
from aiogram.utils.keyboard import InlineKeyboardBuilder

TOKEN=os.getenv("BOT_TOKEN","")
OWNER=int(os.getenv("OWNER_ID","0"))
GROUP=int(os.getenv("GROUP_ID","0"))
DB=os.getenv("DB_PATH","/data/bot.sqlite3")
if DB.startswith("/data") and not os.path.isdir("/data"): DB="/app/bot.sqlite3"
logging.basicConfig(level=logging.INFO)
bot=Bot(TOKEN)
dp=Dispatcher()
conn=None

async def db():
    global conn
    if conn is None:
        os.makedirs(os.path.dirname(DB) or ".",exist_ok=True)
        conn=await aiosqlite.connect(DB)
        conn.row_factory=aiosqlite.Row
        await conn.execute("PRAGMA journal_mode=WAL")
        await conn.execute("PRAGMA foreign_keys=ON")
        await conn.executescript("""
        CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY,v TEXT);
        CREATE TABLE IF NOT EXISTS admins(uid INTEGER PRIMARY KEY, role TEXT);
        CREATE TABLE IF NOT EXISTS users(uid INTEGER PRIMARY KEY, username TEXT, balance INTEGER DEFAULT 0, warns INTEGER DEFAULT 0, muted_until INTEGER DEFAULT 0, messages INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS input_states(uid INTEGER PRIMARY KEY, state TEXT);
        CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, payload TEXT, target INTEGER, expires INTEGER, active INTEGER DEFAULT 1, message_id INTEGER,
            media_type TEXT DEFAULT '', media_file_id TEXT DEFAULT '', button_text TEXT DEFAULT '', button_url TEXT DEFAULT '', prize TEXT DEFAULT '');
        CREATE TABLE IF NOT EXISTS products(id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT, description TEXT, price INTEGER, kind TEXT DEFAULT 'custom', enabled INTEGER DEFAULT 1);
        CREATE TABLE IF NOT EXISTS orders(id INTEGER PRIMARY KEY AUTOINCREMENT, uid INTEGER, product_id INTEGER, payload TEXT, status TEXT DEFAULT 'pending', created INTEGER);
        CREATE TABLE IF NOT EXISTS payments(payload TEXT PRIMARY KEY, uid INTEGER, amount INTEGER, status TEXT, created INTEGER,
            telegram_charge_id TEXT, provider_charge_id TEXT);
        CREATE TABLE IF NOT EXISTS payment_incidents(id INTEGER PRIMARY KEY AUTOINCREMENT, payload TEXT, uid INTEGER, amount INTEGER,
            currency TEXT, telegram_charge_id TEXT, provider_charge_id TEXT, reason TEXT, created INTEGER,
            status TEXT NOT NULL DEFAULT 'open', resolved_by INTEGER DEFAULT 0, resolved_at INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS punishments(id INTEGER PRIMARY KEY AUTOINCREMENT, uid INTEGER, admin INTEGER, kind TEXT, reason TEXT, until INTEGER, created INTEGER);
        CREATE TABLE IF NOT EXISTS ludoman_stats(uid INTEGER PRIMARY KEY, username TEXT, prizes INTEGER DEFAULT 0, nft INTEGER DEFAULT 0, updated INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS slot_spin_log(id INTEGER PRIMARY KEY AUTOINCREMENT, uid INTEGER NOT NULL, chat_id INTEGER NOT NULL, value INTEGER NOT NULL, created INTEGER NOT NULL, message_id INTEGER NOT NULL UNIQUE);
        CREATE TABLE IF NOT EXISTS slot_pending_games(id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id INTEGER NOT NULL, message_id INTEGER DEFAULT 0, uid INTEGER NOT NULL, prize TEXT NOT NULL, opened INTEGER DEFAULT 0, selected_cell INTEGER DEFAULT -1, created INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS slot_cooldowns(uid INTEGER PRIMARY KEY, last_play INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS mute_purchases(id INTEGER PRIMARY KEY AUTOINCREMENT, buyer INTEGER, target INTEGER DEFAULT 0, minutes INTEGER, payment_payload TEXT UNIQUE, status TEXT DEFAULT 'pending', created INTEGER);
        CREATE TABLE IF NOT EXISTS mute_tariffs(id INTEGER PRIMARY KEY AUTOINCREMENT, minutes INTEGER UNIQUE, enabled INTEGER DEFAULT 1);
        CREATE TABLE IF NOT EXISTS paid_activity(id INTEGER PRIMARY KEY AUTOINCREMENT, uid INTEGER, stars INTEGER, winner INTEGER, chance REAL, created INTEGER);
        CREATE TABLE IF NOT EXISTS event_claims(event_id INTEGER PRIMARY KEY, uid INTEGER, created INTEGER);
        CREATE TABLE IF NOT EXISTS fulfillment_orders(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            uid INTEGER NOT NULL,
            kind TEXT NOT NULL,
            title TEXT NOT NULL,
            amount INTEGER DEFAULT 0,
            details TEXT DEFAULT '',
            source_ref TEXT UNIQUE,
            status TEXT NOT NULL DEFAULT 'pending',
            created INTEGER NOT NULL,
            updated INTEGER NOT NULL,
            handled_by INTEGER DEFAULT 0
        );
        """)
        for col, definition in (("telegram_charge_id", "TEXT"), ("provider_charge_id", "TEXT")):
            try: await conn.execute(f"ALTER TABLE payments ADD COLUMN {col} {definition}")
            except Exception: pass
        for col, definition in (("media_type", "TEXT DEFAULT ''"), ("media_file_id", "TEXT DEFAULT ''"), ("button_text", "TEXT DEFAULT ''"), ("button_url", "TEXT DEFAULT ''"), ("prize", "TEXT DEFAULT ''")):
            try: await conn.execute(f"ALTER TABLE events ADD COLUMN {col} {definition}")
            except Exception: pass
        await conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_payments_telegram_charge ON payments(telegram_charge_id) WHERE telegram_charge_id IS NOT NULL")
        try: await conn.execute("ALTER TABLE users ADD COLUMN messages INTEGER DEFAULT 0")
        except Exception: pass
        try: await conn.execute("ALTER TABLE ludoman_stats ADD COLUMN slot_spins INTEGER DEFAULT 0")
        except Exception: pass
        defaults={"chance":"1","mult":"1","flood_count":"5","flood_seconds":"8","flood_mute":"300","warn_limit":"3","prefix_price":"50","group":str(GROUP),"gift_mode":"manual","guess_min":"1","guess_max":"1000","mute_price_minute":"2","mute_min_minutes":"5","mute_max_minutes":"1440","ludoman_template":"🎰 <b>ТОП ЛУДОМАНОВ ЧАТА</b>\\n⭐ Самые удачливые участники по количеству выбитых призов:\\n\\n{top}"}
        # Stage 10: add 100-Star prize. Existing Stage 9 databases are rebalanced
        # once so the new 1% chance is taken from the 15-Star remainder, not added
        # on top of a 100% pool.
        slot100_exists = await (await conn.execute("SELECT 1 FROM settings WHERE k='slot_bonus_chance_100'")).fetchone()
        slot15_exists = await (await conn.execute("SELECT 1 FROM settings WHERE k='slot_bonus_chance_15'")).fetchone()
        defaults.update({
            "slot_bonus_chance_15":"69.0", "slot_bonus_chance_25":"25.0", "slot_bonus_chance_50":"4.99", "slot_bonus_chance_100":"1.0", "slot_bonus_chance_nft":"0.01",
            "slot_emoji_closed":"🎁", "slot_emoji_15":"⭐️", "slot_emoji_25":"🎁", "slot_emoji_50":"💎", "slot_emoji_100":"💯", "slot_emoji_nft":"🏆",
            "slot_text_jackpot":"🎉 <b>{user_name}, ДЖЕКПОТ 777!</b>\n\n🎁 Тебе доступно бонусное поле!\nВыбери одну из 25 закрытых ячеек.",
            "slot_text_result":"🎉 <b>{user_name}, поле открыто!</b>\n\n🎁 Твой приз: <b>{prize}</b>",
            "slot_text_admin_win":"🚨 <b>ВЫИГРЫШ ПОСЛЕ 777!</b>\n\nИгрок: {user_name} (@{username}, ID {user_id})\nПриз: <b>{prize}</b>\n\nВыдай приз вручную."
        })
        for k,v in defaults.items(): await conn.execute("INSERT OR IGNORE INTO settings VALUES(?,?)",(k,v))
        # Migrate pending legacy purchases into the unified manual-fulfilment queue.
        await conn.execute("""INSERT OR IGNORE INTO fulfillment_orders(uid,kind,title,amount,details,source_ref,status,created,updated)
            SELECT o.uid, COALESCE(p.kind,'custom'), COALESCE(p.title,'Старый заказ'), 0,
                   COALESCE(o.payload,''), 'legacy_order:'||o.id, o.status, o.created, o.created
            FROM orders o LEFT JOIN products p ON p.id=o.product_id WHERE o.status='pending'""")
        await conn.execute("""INSERT OR IGNORE INTO fulfillment_orders(uid,kind,title,amount,details,source_ref,status,created,updated)
            SELECT mp.buyer, 'paid_mute', 'Покупка мута', 0,
                   'Длительность: '||mp.minutes||' минут; цель: '||mp.target,
                   'legacy_mute:'||mp.id, 'pending', mp.created, mp.created
            FROM mute_purchases mp WHERE mp.status IN ('pending','pending_owner')""")
        await conn.execute("""INSERT OR IGNORE INTO fulfillment_orders(uid,kind,title,amount,details,source_ref,status,created,updated)
            SELECT sg.uid, 'slot_prize', CASE sg.prize WHEN 'nft' THEN 'УНИКАЛЬНЫЙ NFT 💎' ELSE sg.prize||' ⭐️' END,
                   0, 'Старая открытая игра 777 #'||sg.id, 'legacy_slot:'||sg.id, 'pending', sg.created, sg.created
            FROM slot_pending_games sg WHERE sg.opened=1""")
        if not slot100_exists and slot15_exists:
            old15 = await (await conn.execute("SELECT v FROM settings WHERE k='slot_bonus_chance_15'")).fetchone()
            if old15:
                try: await conn.execute("UPDATE settings SET v=? WHERE k='slot_bonus_chance_15'",(str(max(0.0,float(old15['v'])-1.0)),))
                except (TypeError, ValueError): pass
        for mins in (10,30,60,180,720,1440):
            await conn.execute("INSERT OR IGNORE INTO mute_tariffs(minutes) VALUES(?)",(mins,))
        if OWNER: await conn.execute("INSERT OR IGNORE INTO admins VALUES(?,?)",(OWNER,"owner"))
        await conn.commit()
    return conn

async def get(k,default=""):
    c=await db(); r=await c.execute("SELECT v FROM settings WHERE k=?",(k,)); x=await r.fetchone(); return x["v"] if x else default
async def setv(k,v):
    c=await db(); await c.execute("INSERT INTO settings(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",(k,str(v))); await c.commit()
async def role(uid):
    c=await db(); r=await c.execute("SELECT role FROM admins WHERE uid=?",(uid,)); x=await r.fetchone()
    if uid==OWNER: return "owner"
    return x["role"] if x else ""
def is_admin_role(r): return r in ("owner","admin","mod")
async def allowed(uid,minimum="mod"):
    r=await role(uid); return {"owner":3,"admin":2,"mod":1}.get(r,0)>={"owner":3,"admin":2,"mod":1}.get(minimum,1)
async def group_ok(chat):
    # Strict allowlist: if no group is configured, group features are disabled.
    allowed_group = int(await get("group", str(GROUP or 0)))
    return bool(allowed_group) and chat.id == allowed_group
def kb(rows):
    b=InlineKeyboardBuilder()
    for row in rows:
        for label,cb in row: b.button(text=label,callback_data=cb)
        b.adjust(len(row))
    return b.as_markup()
async def user_up(uid,username=None):
    c=await db(); await c.execute("INSERT INTO users(uid,username) VALUES(?,?) ON CONFLICT(uid) DO UPDATE SET username=COALESCE(excluded.username,users.username)",(uid,username)); await c.commit()
async def logpun(uid,admin,kind,reason="",until=0):
    c=await db(); await c.execute("INSERT INTO punishments(uid,admin,kind,reason,until,created) VALUES(?,?,?,?,?,?)",(uid,admin,kind,reason,until,int(time.time()))); await c.commit()
async def menu(uid):
    r=await role(uid)
    rows=[[("🛍 Магазин","shop"),("📊 Мой профиль","profile")]]
    if r: rows.append([("🛠 Панель","panel")])
    return kb(rows)
@dp.message(Command("start"))
async def start(m):
    await user_up(m.from_user.id,m.from_user.username)
    await m.answer("Привет! Здесь магазин, профиль и управление ботом.",reply_markup=await menu(m.from_user.id))
@dp.callback_query(F.data=="profile")
async def profile(q):
    c=await db(); r=await c.execute("SELECT balance,warns FROM users WHERE uid=?",(q.from_user.id,)); x=await r.fetchone()
    await q.message.edit_text(f"👤 Профиль\nБаланс: {x['balance']}⭐\nПредупреждения: {x['warns']}",reply_markup=kb([[("⬅️ Назад","home")]]))
@dp.callback_query(F.data=="home")
async def home(q): await q.message.edit_text("Меню",reply_markup=await menu(q.from_user.id))
@dp.callback_query(F.data=="shop")
async def shop(q):
    c=await db(); r=await c.execute("SELECT * FROM products WHERE enabled=1 ORDER BY id"); products=await r.fetchall()
    if not products: return await q.message.edit_text("Пока товаров нет.",reply_markup=kb([[("⬅️ Назад","home")]]))
    rows=[]
    for p in products:
        if p["kind"].startswith("mute"):
            label=f"{p['title']} — от {int(await get('mute_min_minutes','5'))*int(await get('mute_price_minute','2'))}⭐"
        else:
            label=f"{p['title']} — {p['price']}⭐"
        rows.append([(label,f"buy:{p['id']}")])
    rows.append([("⬅️ Назад","home")])
    await q.message.edit_text("🛍 Магазин\nВыберите товар:",reply_markup=kb(rows))
@dp.callback_query(F.data.startswith("buy:"))
async def buy(q):
    pid=int(q.data.split(":")[1]); c=await db(); r=await c.execute("SELECT * FROM products WHERE id=? AND enabled=1",(pid,)); p=await r.fetchone()
    if not p: return await q.answer("Товар недоступен",show_alert=True)
    if p["kind"].startswith("mute"):
        c=await db()
        r=await c.execute("SELECT minutes FROM mute_tariffs WHERE enabled=1 ORDER BY minutes")
        tariffs=await r.fetchall()
        price_min=int(await get("mute_price_minute","2"))
        rows=[]
        for t in tariffs:
            mins=int(t["minutes"])
            rows.append([(f"⏱ {mins} мин. — {mins*price_min}⭐",f"mtariff:{pid}:{mins}")])
        rows.append([("✏️ Выбрать своё время","mtcustom:"+str(pid))])
        rows.append([("⬅️ Назад в магазин","shop")])
        await q.message.edit_text("🔇 Выберите длительность мута:",reply_markup=kb(rows))
        return await q.answer()
    payload=f"item:{pid}:{q.from_user.id}:{uuid.uuid4().hex}"
    await bot.send_invoice(q.from_user.id,title=p["title"],description=p["description"] or p["title"],payload=payload,currency="XTR",prices=[LabeledPrice(label=p["title"],amount=p["price"])])
    await q.answer()
@dp.callback_query(F.data.startswith("mtariff:"))
async def mute_tariff_pick(q):
    try:
        _, pid_s, mins_s = q.data.split(":")
        pid, mins = int(pid_s), int(mins_s)
    except Exception:
        return await q.answer("Некорректный тариф", show_alert=True)
    c=await db()
    p=await (await c.execute("SELECT * FROM products WHERE id=? AND enabled=1",(pid,))).fetchone()
    if not p or not p["kind"].startswith("mute"):
        return await q.answer("Товар недоступен",show_alert=True)
    price=mins*int(await get("mute_price_minute","2"))
    if price<1: return await q.answer("Цена не настроена",show_alert=True)
    payload=f"mutetime:{pid}:{mins}:{q.from_user.id}:{uuid.uuid4().hex}"
    await bot.send_invoice(q.from_user.id,title=f"Мут на {mins} минут",description=p["description"] or "Покупка мута участника",payload=payload,currency="XTR",prices=[LabeledPrice(label=f"Мут на {mins} минут",amount=price)])
    await q.answer()

@dp.callback_query(F.data.startswith("mtcustom:"))
async def mute_custom_pick(q):
    if not await allowed(q.from_user.id,"mod") and False: pass
    pid=int(q.data.split(":")[1])
    await setv(f"input:{q.from_user.id}",f"mute_custom:{pid}")
    await q.message.answer(f"Введите длительность в минутах от {await get('mute_min_minutes','5')} до {await get('mute_max_minutes','1440')}.")
    await q.answer()

@dp.pre_checkout_query()
async def checkout(q:PreCheckoutQuery):
    """Validate invoice owner, product type, duration, currency and exact Stars amount."""
    try:
        parts=q.invoice_payload.split(":")
        if q.currency != "XTR" or len(parts) not in (4,5):
            return await q.answer(ok=False,error_message="Платёж не распознан. Откройте магазин заново.")
        if parts[0] == "item" and len(parts) == 4:
            pid, buyer = int(parts[1]), int(parts[2])
            mins = None
        elif parts[0] == "mutetime" and len(parts) == 5:
            pid, mins, buyer = int(parts[1]), int(parts[2]), int(parts[3])
        else:
            return await q.answer(ok=False,error_message="Некорректный счёт. Создайте новый.")
        if buyer != q.from_user.id:
            return await q.answer(ok=False,error_message="Этот счёт создан для другого пользователя.")
        c=await db(); p=await (await c.execute("SELECT * FROM products WHERE id=? AND enabled=1",(pid,))).fetchone()
        if not p:
            return await q.answer(ok=False,error_message="Товар больше недоступен.")
        if mins is not None:
            if not str(p["kind"] or "").startswith("mute"):
                return await q.answer(ok=False,error_message="Этот товар не поддерживает покупку мута.")
            min_m=int(await get("mute_min_minutes","5")); max_m=int(await get("mute_max_minutes","1440"))
            if not (min_m <= mins <= max_m):
                return await q.answer(ok=False,error_message="Длительность изменилась. Выберите её заново.")
            expected=mins*int(await get("mute_price_minute","2"))
        else:
            if str(p["kind"] or "").startswith("mute"):
                return await q.answer(ok=False,error_message="Для этого товара выберите длительность мута.")
            expected=int(p["price"])
        if expected < 1 or int(q.total_amount) != expected:
            return await q.answer(ok=False,error_message="Цена изменилась. Создайте новый счёт.")
        await q.answer(ok=True)
    except Exception:
        logging.exception("Pre-checkout validation failed")
        await q.answer(ok=False,error_message="Не удалось проверить платёж. Попробуйте ещё раз.")

@dp.message(F.successful_payment)
async def payment(m):
    sp=m.successful_payment; payload=sp.invoice_payload; uid=m.from_user.id
    c=await db(); now=int(time.time())
    tg_charge=str(sp.telegram_payment_charge_id or "")
    provider_charge=str(sp.provider_payment_charge_id or "")
    try:
        if sp.currency != "XTR" or int(sp.total_amount) < 1:
            raise ValueError("Unexpected currency or non-positive amount")
        parts=payload.split(":")
        if len(parts) not in (4,5): raise ValueError("Malformed invoice payload")
        if parts[0] == "item" and len(parts) == 4:
            pid, buyer = int(parts[1]), int(parts[2]); mins=None
        elif parts[0] == "mutetime" and len(parts) == 5:
            pid, mins, buyer = int(parts[1]), int(parts[2]), int(parts[3])
        else: raise ValueError("Unknown payment payload")
        if buyer != uid: raise ValueError("Buyer mismatch")
        await c.execute("BEGIN IMMEDIATE")
        seen=await (await c.execute("SELECT status,telegram_charge_id FROM payments WHERE payload=? OR telegram_charge_id=?",(payload,tg_charge))).fetchone()
        if seen:
            await c.rollback()
            if seen["telegram_charge_id"] and seen["telegram_charge_id"] != tg_charge:
                reason="Один invoice payload использован для разных Telegram charge ID"
                try:
                    await c.execute("INSERT INTO payment_incidents(payload,uid,amount,currency,telegram_charge_id,provider_charge_id,reason,created) VALUES(?,?,?,?,?,?,?,?)",
                        (payload,uid,int(sp.total_amount),str(sp.currency),tg_charge,provider_charge,reason,now))
                    await c.commit()
                    if OWNER: await bot.send_message(OWNER,f"🚨 <b>Повторный платёж по одному счёту</b>\nID пользователя: <code>{uid}</code>\nСумма: {sp.total_amount}⭐\nCharge: <code>{html.escape(tg_charge)}</code>",parse_mode="HTML")
                except Exception: logging.exception("Could not record duplicate-payload payment incident")
                return await m.answer("Платёж получен, но требует сверки владельцем. Не оплачивайте повторно.")
            return await m.answer("Этот платёж уже зарегистрирован.")
        p=await (await c.execute("SELECT * FROM products WHERE id=?",(pid,))).fetchone()
        if not p: raise ValueError("Product not found after successful charge")
        if mins is not None:
            if not str(p["kind"] or "").startswith("mute"): raise ValueError("Mute invoice references a non-mute product")
            min_m=int(await get("mute_min_minutes","5")); max_m=int(await get("mute_max_minutes","1440"))
            if not min_m <= mins <= max_m: raise ValueError("Mute duration outside configured limits")
            expected=mins*int(await get("mute_price_minute","2"))
        else:
            if str(p["kind"] or "").startswith("mute"): raise ValueError("Mute product used a regular item invoice")
            expected=int(p["price"])
        if expected != int(sp.total_amount): raise ValueError("Payment amount mismatch")
        await c.execute("INSERT INTO payments(payload,uid,amount,status,created,telegram_charge_id,provider_charge_id) VALUES(?,?,?,'paid',?,?,?)",
                        (payload,uid,int(sp.total_amount),now,tg_charge or None,provider_charge or None))
        if mins is not None:
            await c.execute("INSERT INTO mute_purchases(buyer,target,minutes,payment_payload,status,created) VALUES(?,0,?,?,'pending',?)",(uid,mins,payload,now))
            purchase_id=(await (await c.execute("SELECT last_insert_rowid()")).fetchone())[0]
            title="Покупка мута"; order_kind="paid_mute"; details=f"Длительность: {mins} минут; ID покупки: {purchase_id}"
        else:
            title=str(p["title"]); order_kind=str(p["kind"] or "custom"); details=f"Товар #{pid}"
        await c.execute("INSERT INTO fulfillment_orders(uid,kind,title,amount,details,source_ref,status,created,updated) VALUES(?,?,?,?,?,?,'pending',?,?)",
                        (uid,order_kind,title,int(sp.total_amount),details,payload,now,now))
        oid=(await (await c.execute("SELECT id FROM fulfillment_orders WHERE source_ref=?",(payload,))).fetchone())["id"]
        await c.execute("INSERT INTO orders(uid,product_id,payload,status,created) VALUES(?,?,?,'pending',?)",(uid,pid,f"fulfillment_order:{oid}",now))
        await c.commit()
        if order_kind == "paid_mute":
            await setv(f"paidmute:{uid}",str(purchase_id)); await setv(f"input:{uid}","paidmute_target")
            await m.answer(f"✅ Оплата получена. Мут на {mins} минут. Укажите @username участника или перешлите его сообщение. После этого запрос поступит владельцу на ручное выполнение.")
        else:
            await m.answer("✅ Оплата получена! Заказ зарегистрирован, выдача будет выполнена вручную администрацией.")
        await notify_owner_order(oid,uid,title,details+f"; оплачено {sp.total_amount}⭐")
    except Exception as e:
        try: await c.rollback()
        except Exception: pass
        logging.exception("Payment registration failed; payload=%s uid=%s",payload,uid)
        # Preserve evidence outside the failed order transaction so a charged user can be reconciled.
        try:
            await c.execute("INSERT INTO payment_incidents(payload,uid,amount,currency,telegram_charge_id,provider_charge_id,reason,created) VALUES(?,?,?,?,?,?,?,?)",
                (payload,uid,int(sp.total_amount),str(sp.currency),tg_charge,provider_charge,str(e)[:500],now))
            await c.commit()
        except Exception: logging.exception("Could not persist payment incident")
        if OWNER:
            try: await bot.send_message(OWNER,f"🚨 <b>Платёж требует ручной сверки</b>\nПользователь: <code>{uid}</code>\nСумма: {sp.total_amount} {html.escape(str(sp.currency))}\nPayload: <code>{html.escape(payload)}</code>\nTelegram charge: <code>{html.escape(tg_charge)}</code>\nПричина: {html.escape(str(e))}",parse_mode="HTML")
            except Exception: logging.exception("Could not notify owner about payment incident")
        await m.answer("Оплата прошла, но заказ не удалось автоматически записать. Повторно не оплачивайте. Владелец получил данные платежа для ручной сверки.")

async def create_fulfillment_order(uid, kind, title, amount=0, details="", source_ref=None):
    """Persist a manual-fulfilment item once and return (id, created)."""
    c=await db(); now=int(time.time())
    cur=await c.execute(
        "INSERT OR IGNORE INTO fulfillment_orders(uid,kind,title,amount,details,source_ref,status,created,updated) VALUES(?,?,?,?,?,?,'pending',?,?)",
        (int(uid),str(kind),str(title),int(amount or 0),str(details or ""),source_ref,now,now)
    )
    await c.commit()
    if cur.rowcount != 1 and source_ref:
        row=await (await c.execute("SELECT id FROM fulfillment_orders WHERE source_ref=?",(source_ref,))).fetchone()
        return (int(row["id"]) if row else 0, False)
    return cur.lastrowid, True

async def notify_owner_order(order_id, uid, title, details=""):
    if not OWNER: return
    try:
        user=await bot.get_chat(uid)
        username=("@"+user.username) if user.username else "не указан"
        text=(f"📦 <b>Новая выдача #{order_id}</b>\n\n"
              f"Пользователь: {html.escape(user.full_name)}\n"
              f"Username: {html.escape(username)}\nID: <code>{uid}</code>\n"
              f"Награда/товар: <b>{html.escape(str(title))}</b>")
        if details: text += "\nДетали: " + html.escape(str(details))
        text += "\n\n⏳ Требуется ручная выдача."
        await bot.send_message(OWNER,text,parse_mode="HTML",reply_markup=kb([[ ("✅ Выдано",f"fulfilldone:{order_id}"),("❌ Закрыть",f"fulfillclose:{order_id}")]]))
    except Exception:
        logging.exception("Owner notification failed for fulfilment order %s",order_id)

async def admins():
    c=await db(); r=await c.execute("SELECT uid FROM admins"); return [x["uid"] for x in await r.fetchall()]
@dp.callback_query(F.data=="panel")
async def panel(q):
    if not await allowed(q.from_user.id,"mod"): return await q.answer("Нет доступа",show_alert=True)
    r=await role(q.from_user.id)
    rows=[[ ("🎲 Шанс","setchance"),("📈 Множитель","setmult")],[ ("🎉 Ивенты","events"),("🛍 Товары","products")],[ ("👮 Модерация","modhelp"),("📦 Заказы","orders")],[ ("📢 Сообщение в чат","broadcast"),("🔔 Напоминания","reminders")],[ ("🏆 Лидеры","leaderboard"), ("🎰 Топ лудоманов","ludoman_menu")],[ ("🎁 Механика 777","slotgame_menu")]]
    if r=="owner": rows.append([("👑 Управление ролями","roles"),("⚙️ Настройки","settings")]); rows.append([("🔗 Стартовая кнопка","startbutton"),("📊 Статистика","stats")])
    if r=="owner": rows.append([("🔇 Тарифы мута","mutetariffs")])
    await q.message.edit_text("Панель управления",reply_markup=kb(rows))
@dp.callback_query(F.data=="mutetariffs")
async def mutetariffs_menu(q):
    if not await allowed(q.from_user.id,"owner"): return await q.answer("Только владелец",show_alert=True)
    c=await db(); rows_db=await (await c.execute("SELECT minutes,enabled FROM mute_tariffs ORDER BY minutes")).fetchall()
    price=await get("mute_price_minute","2")
    text_msg=f"🔇 Тарифы покупаемого мута\\nЦена за минуту: {price}⭐\\nМинимум: {await get('mute_min_minutes','5')} мин.\\nМаксимум: {await get('mute_max_minutes','1440')} мин.\\n\\n"
    text_msg+="\\n".join(f"{r['minutes']} мин. — {'включён' if r['enabled'] else 'выключен'}" for r in rows_db) or "Тарифов пока нет"
    await q.message.edit_text(text_msg,reply_markup=kb([[("💰 Цена за минуту","mtprice"),("📏 Мин/макс","mtlimits")],[("➕ Добавить тариф","mtadd"),("🗑 Удалить тариф","mtdel")],[("⬅️ Панель","panel")]]))

@dp.callback_query(F.data.in_({"mtprice","mtlimits","mtadd","mtdel"}))
async def mutetariffs_input(q):
    if not await allowed(q.from_user.id,"owner"): return await q.answer("Только владелец",show_alert=True)
    states={"mtprice":"Введите цену в Stars за одну минуту (целое число).","mtlimits":"Введите минимум и максимум через |, например 5|1440.","mtadd":"Введите длительность нового тарифа в минутах.","mtdel":"Введите длительность тарифа, который нужно удалить."}
    await setv(f"input:{q.from_user.id}",q.data)
    await q.message.answer(states[q.data]); await q.answer()

@dp.callback_query(F.data=="setchance")
async def setchance(q):
    if not await allowed(q.from_user.id,"admin"): return await q.answer("Нет доступа",show_alert=True)
    await q.message.answer("Команда: /chance 1 (значение от 0 до 100)")
@dp.callback_query(F.data=="setmult")
async def setmult(q):
    if not await allowed(q.from_user.id,"admin"): return await q.answer("Нет доступа",show_alert=True)
    await q.message.answer("Команда: /mult 2 (множитель)")
@dp.callback_query(F.data=="events")
async def eventmenu(q):
    if not await allowed(q.from_user.id,"admin"): return await q.answer("Нет доступа",show_alert=True)
    await q.message.edit_text("🎉 Управление событиями\nСоздание и остановка доступны кнопками. Публикация идёт в GROUP_ID.",reply_markup=kb([[ ("🔢 Создать числовой","ev_create_number")],[ ("📝 Создать текстовый","ev_create_custom")],[ ("📋 Активные события","ev_list")],[ ("⬅️ Панель","panel")]]))

@dp.callback_query(F.data=="products")
async def prodmenu(q):
    if not await allowed(q.from_user.id,"owner"): return await q.answer("Доступ владельцу",show_alert=True)
    c=await db(); rows=await (await c.execute("SELECT id,title,price,enabled FROM products ORDER BY id DESC LIMIT 30")).fetchall()
    buttons=[[ ("➕ Добавить товар","product_add") ]]
    for x in rows:
        buttons.append([(f"{'🟢' if x['enabled'] else '⚫'} #{x['id']} {str(x['title'])[:22]} · {x['price']}⭐",f"product_view:{x['id']}")])
    buttons.append([( "⬅️ Панель","panel")])
    await q.message.edit_text("🛍 <b>Товары магазина</b>\nВыбери товар для редактирования или добавь новый.",parse_mode="HTML",reply_markup=kb(buttons))

@dp.callback_query(F.data=="product_add")
async def product_add_start(q):
    if not await allowed(q.from_user.id,"owner"): return await q.answer("Доступ владельцу",show_alert=True)
    await setv(f"input:{q.from_user.id}","product_add_title")
    await q.message.answer("Отправь название нового товара.",reply_markup=kb([[ ("❌ Отмена","cancelinput")]]))

@dp.callback_query(F.data.startswith("product_view:"))
async def product_view(q):
    if not await allowed(q.from_user.id,"owner"): return await q.answer("Доступ владельцу",show_alert=True)
    try: pid=int(q.data.split(":",1)[1])
    except: return await q.answer("Некорректный ID",show_alert=True)
    x=await (await (await db()).execute("SELECT * FROM products WHERE id=?",(pid,))).fetchone()
    if not x: return await q.answer("Товар не найден",show_alert=True)
    await q.message.edit_text(f"🛍 <b>{html.escape(x['title'])}</b>\nID: {pid}\nОписание: {html.escape(x['description'] or '—')}\nЦена: {x['price']}⭐\nТип: {html.escape(x['kind'] or 'custom')}\nСтатус: {'включён' if x['enabled'] else 'отключён'}",parse_mode="HTML",reply_markup=kb([[ ("✏️ Название",f"product_edit_title:{pid}"),("💰 Цена",f"product_edit_price:{pid}")],[ ("🟢 Включить" if not x['enabled'] else "⚫ Отключить",f"product_toggle:{pid}")],[ ("⬅️ К товарам","products")]]))

@dp.callback_query(F.data.startswith("product_toggle:"))
async def product_toggle(q):
    if not await allowed(q.from_user.id,"owner"): return await q.answer("Доступ владельцу",show_alert=True)
    pid=int(q.data.split(":",1)[1]); c=await db()
    await c.execute("UPDATE products SET enabled=CASE enabled WHEN 1 THEN 0 ELSE 1 END WHERE id=?",(pid,)); await c.commit()
    await q.answer("Статус изменён"); await product_view_refresh(q,pid)

async def product_view_refresh(q,pid):
    x=await (await (await db()).execute("SELECT * FROM products WHERE id=?",(pid,))).fetchone()
    if not x: return
    await q.message.edit_text(f"🛍 <b>{html.escape(x['title'])}</b>\nID: {pid}\nОписание: {html.escape(x['description'] or '—')}\nЦена: {x['price']}⭐\nТип: {html.escape(x['kind'] or 'custom')}\nСтатус: {'включён' if x['enabled'] else 'отключён'}",parse_mode="HTML",reply_markup=kb([[ ("✏️ Название",f"product_edit_title:{pid}"),("💰 Цена",f"product_edit_price:{pid}")],[ ("🟢 Включить" if not x['enabled'] else "⚫ Отключить",f"product_toggle:{pid}")],[ ("⬅️ К товарам","products")]]))

@dp.callback_query(F.data.startswith("product_edit_title:") | F.data.startswith("product_edit_price:"))
async def product_edit_start(q):
    if not await allowed(q.from_user.id,"owner"): return await q.answer("Доступ владельцу",show_alert=True)
    action,pid=q.data.split(":",1); await setv(f"input:{q.from_user.id}",f"{action}:{pid}")
    await q.message.answer("Отправь новое название товара." if action=="product_edit_title" else "Отправь новую цену в целых Stars (1–100000).",reply_markup=kb([[ ("❌ Отмена","cancelinput")]]))

@dp.callback_query(F.data=="ev_create_number")
async def ev_create_number(q):
    if not await allowed(q.from_user.id,"admin"): return await q.answer("Нет доступа",show_alert=True)
    await setv(f"input:{q.from_user.id}","event_create_number")
    await q.message.answer("Параметры через |: минимум|максимум|минуты\nНапример: 1|100|30",reply_markup=kb([[ ("❌ Отмена","cancelinput")]]))

@dp.callback_query(F.data=="ev_create_custom")
async def ev_create_custom(q):
    if not await allowed(q.from_user.id,"admin"): return await q.answer("Нет доступа",show_alert=True)
    await setv(f"input:{q.from_user.id}","event_create_custom")
    await q.message.answer("📝 Отправь текст события. Следом настроим длительность, приз, кнопку и медиа.",reply_markup=kb([[ ("❌ Отмена","cancelinput")]]))

@dp.callback_query(F.data=="ev_list")
async def ev_list_cb(q):
    if not await allowed(q.from_user.id,"admin"): return await q.answer("Нет доступа",show_alert=True)
    await ev_list_render(q)

async def ev_list_render(q):
    c=await db(); rows=await (await c.execute("SELECT id,kind,expires FROM events WHERE active=1 ORDER BY id DESC LIMIT 20")).fetchall()
    if not rows: return await q.message.edit_text("Активных событий нет.",reply_markup=kb([[ ("⬅️ К событиям","events")]]))
    lines=["📋 <b>Активные события</b>"]; buttons=[]
    for x in rows:
        lines.append(f"\n#{x['id']} · {html.escape(x['kind'])} · до {datetime.fromtimestamp(x['expires']).strftime('%d.%m %H:%M')}")
        buttons.append([(f"⏹ Остановить #{x['id']}",f"ev_stop:{x['id']}")])
    buttons.append([( "⬅️ К событиям","events")])
    await q.message.edit_text("".join(lines),parse_mode="HTML",reply_markup=kb(buttons))

@dp.callback_query(F.data.startswith("ev_stop:"))
async def ev_stop_cb(q):
    if not await allowed(q.from_user.id,"admin"): return await q.answer("Нет доступа",show_alert=True)
    try: eid=int(q.data.split(":",1)[1])
    except: return await q.answer("Некорректный ID",show_alert=True)
    c=await db(); row=await (await c.execute("SELECT target,message_id FROM events WHERE id=? AND active=1",(eid,))).fetchone()
    if not row: return await q.answer("Событие уже завершено",show_alert=True)
    await c.execute("UPDATE events SET active=0 WHERE id=? AND active=1",(eid,)); await c.commit()
    if row['message_id']:
        try: await bot.unpin_chat_message(row['target'],row['message_id'])
        except Exception: pass
    await q.answer("Событие остановлено"); await ev_list_render(q)

@dp.callback_query(F.data=="orders")
async def orders_cb(q):
    if not await allowed(q.from_user.id,"mod"): return await q.answer("Нет доступа",show_alert=True)
    is_owner=await allowed(q.from_user.id,"owner")
    c=await db(); rows=await (await c.execute("SELECT * FROM fulfillment_orders WHERE status='pending' ORDER BY id DESC LIMIT 30")).fetchall()
    if not rows and not is_owner: return await q.message.answer("Открытых заказов и выдач нет.")
    if not rows and is_owner: await q.message.answer("Открытых заказов и выдач нет.")
    for o in rows:
        markup=kb([[ ("✅ Выдано",f"fulfilldone:{o['id']}"),("❌ Закрыть",f"fulfillclose:{o['id']}")]]) if is_owner else None
        await q.message.answer(f"📦 Выдача #{o['id']}\nПользователь: {o['uid']}\nПозиция: {o['title']}\nСумма: {o['amount']}⭐\nДетали: {o['details'] or '—'}",reply_markup=markup)
    if is_owner:
        incidents=await (await c.execute("SELECT id,uid,amount,currency,reason,created FROM payment_incidents WHERE status='open' ORDER BY id DESC LIMIT 10")).fetchall()
        for inc in incidents:
            await q.message.answer(f"🚨 Платёж #{inc['id']} требует сверки\nПользователь: {inc['uid']}\nСумма: {inc['amount']} {inc['currency']}\nПричина: {inc['reason']}\nВремя: {datetime.fromtimestamp(inc['created']).strftime('%d.%m %H:%M')}",reply_markup=kb([[ ("✅ Сверено","incidentresolved:"+str(inc['id']))]]))
@dp.callback_query(F.data.startswith("orddone:"))
async def order_done_cb(q):
    if not await allowed(q.from_user.id,"owner"): return await q.answer("Только владелец",show_alert=True)
    try: oid=int(q.data.split(":",1)[1])
    except Exception: return await q.answer("Некорректный ID",show_alert=True)
    c=await db(); row=await (await c.execute("SELECT uid,payload FROM orders WHERE id=? AND status='pending'",(oid,))).fetchone()
    if not row: return await q.answer("Уже обработан",show_alert=True)
    await c.execute("UPDATE orders SET status='completed' WHERE id=? AND status='pending'",(oid,))
    if str(row["payload"]).startswith("fulfillment_order:"):
        try: fid=int(str(row["payload"]).split(":",1)[1])
        except Exception: fid=0
        if fid: await c.execute("UPDATE fulfillment_orders SET status='completed',updated=?,handled_by=? WHERE id=? AND status='pending'",(int(time.time()),q.from_user.id,fid))
    await c.commit()
    try: await bot.send_message(row['uid'],f"Заказ #{oid} отмечен выполненным.")
    except Exception: pass
    await q.answer("Выполнено"); await q.message.edit_text(f"Заказ #{oid}: выполнен")
@dp.callback_query(F.data.startswith("ordclose:"))
async def order_close_cb(q):
    if not await allowed(q.from_user.id,"owner"): return await q.answer("Только владелец",show_alert=True)
    try: oid=int(q.data.split(":",1)[1])
    except Exception: return await q.answer("Некорректный ID",show_alert=True)
    c=await db(); row=await (await c.execute("SELECT uid,payload FROM orders WHERE id=? AND status='pending'",(oid,))).fetchone()
    if not row: return await q.answer("Уже обработан",show_alert=True)
    await c.execute("UPDATE orders SET status='closed' WHERE id=? AND status='pending'",(oid,))
    if str(row["payload"]).startswith("fulfillment_order:"):
        try: fid=int(str(row["payload"]).split(":",1)[1])
        except Exception: fid=0
        if fid: await c.execute("UPDATE fulfillment_orders SET status='closed',updated=?,handled_by=? WHERE id=? AND status='pending'",(int(time.time()),q.from_user.id,fid))
    await c.commit()
    try: await bot.send_message(row['uid'],f"Заказ #{oid} закрыт. Если это ошибка, обратитесь к администрации.")
    except Exception: pass
    await q.answer("Закрыт"); await q.message.edit_text(f"Заказ #{oid}: закрыт")
@dp.callback_query(F.data.startswith("incidentresolved:"))
async def incident_resolved_cb(q):
    if not await allowed(q.from_user.id,"owner"): return await q.answer("Только владелец",show_alert=True)
    try: iid=int(q.data.split(":",1)[1])
    except Exception: return await q.answer("Некорректный ID",show_alert=True)
    c=await db(); cur=await c.execute("UPDATE payment_incidents SET status='resolved',resolved_by=?,resolved_at=? WHERE id=? AND status='open'",(q.from_user.id,int(time.time()),iid))
    await c.commit()
    if cur.rowcount != 1: return await q.answer("Уже сверено или не найдено",show_alert=True)
    await q.answer("Отмечено как сверенное")
    try: await q.message.edit_reply_markup(reply_markup=None)
    except Exception: pass

@dp.callback_query(F.data.startswith("fulfilldone:") | F.data.startswith("fulfillclose:"))
async def fulfillment_status_cb(q):
    if not await allowed(q.from_user.id,"owner"):
        return await q.answer("Только владелец может подтверждать выдачу",show_alert=True)
    try: oid=int(q.data.split(":",1)[1])
    except Exception: return await q.answer("Некорректный номер",show_alert=True)
    status="completed" if q.data.startswith("fulfilldone:") else "closed"
    c=await db(); cur=await c.execute("UPDATE fulfillment_orders SET status=?,updated=?,handled_by=? WHERE id=? AND status='pending'",(status,int(time.time()),q.from_user.id,oid))
    if cur.rowcount!=1: return await q.answer("Заказ уже обработан или не найден",show_alert=True)
    row=await (await c.execute("SELECT uid,title,kind,source_ref FROM fulfillment_orders WHERE id=?",(oid,))).fetchone()
    if row and row["kind"]=="paid_mute" and row["source_ref"]:
        await c.execute("UPDATE mute_purchases SET status=? WHERE payment_payload=? AND status IN ('pending','pending_owner')",(status,row["source_ref"]))
    await c.execute("UPDATE orders SET status=? WHERE payload=?",(status,f"fulfillment_order:{oid}"))
    await c.commit()
    try:
        msg=(f"Заказ #{oid} выполнен." if status=="completed" else f"Заказ #{oid} закрыт. Если это ошибка, обратитесь к администрации.")
        await bot.send_message(row["uid"],msg)
    except Exception: logging.exception("Could not notify buyer about order %s",oid)
    await q.answer("Статус сохранён")
    try: await q.message.edit_reply_markup(reply_markup=None)
    except Exception: pass
    await q.message.answer(f"Выдача #{oid}: {'выполнена' if status=='completed' else 'закрыта'}.")

@dp.callback_query(F.data=="stats")
async def stats_cb(q):
    if not await allowed(q.from_user.id,"owner"): return await q.answer("Доступ владельцу",show_alert=True)
    c=await db(); users=(await (await c.execute("SELECT COUNT(*) n FROM users")).fetchone())["n"]
    pending=(await (await c.execute("SELECT COUNT(*) n FROM fulfillment_orders WHERE status='pending'")).fetchone())["n"]
    paid=(await (await c.execute("SELECT COALESCE(SUM(amount),0) n FROM payments WHERE status='paid'")).fetchone())["n"]
    punish=(await (await c.execute("SELECT COUNT(*) n FROM punishments")).fetchone())["n"]
    products=(await (await c.execute("SELECT COUNT(*) n FROM products WHERE enabled=1")).fetchone())["n"]
    await q.message.answer(f"📊 Статистика\nПользователи: {users}\nАктивных товаров: {products}\nОткрытых заказов: {pending}\nStars по оплатам: {paid}\nЗаписей наказаний: {punish}")

@dp.callback_query(F.data=="modhelp")
async def modhelp(q):
    if not await allowed(q.from_user.id,"mod"): return await q.answer("Нет доступа",show_alert=True)
    await q.message.edit_text("👮 Модерация — управление доступно через существующие действия.\n\nВыберите действие:",reply_markup=kb([[ ("📜 История наказаний","mod_historyhelp"),("⚠️ Предупреждения","mod_warnhelp")],[ ("🔇 Мут","mod_mutehelp"),("🚫 Бан","mod_banhelp")],[ ("⬅️ Панель","panel")]]))
@dp.callback_query(F.data=="roles")
async def rolesmenu(q):
    if not await allowed(q.from_user.id,"owner"): return await q.answer("Доступ владельцу",show_alert=True)
    await q.message.edit_text("👑 Управление ролями",reply_markup=kb([[ ("➕ Добавить роль","role_addhelp"),("➖ Удалить роль","role_delhelp")],[ ("⬅️ Панель","panel")]]))
@dp.callback_query(F.data=="startbutton")
async def startbuttonmenu(q):
    if not await allowed(q.from_user.id,"owner"): return await q.answer("Доступ владельцу",show_alert=True)
    await q.message.answer("Настройка нижней кнопки меню:\n/startbutton Название|https://ссылка\n/startbuttonoff — выключить\n/startbuttonon — включить\n\nТекущая: "+await get("start_button_text","Наш чат")+" → "+await get("start_button_url",""))
@dp.message(Command("startbutton"))
async def set_startbutton_cmd(m):
    if not await allowed(m.from_user.id,"owner"): return
    try: title,url=m.text.partition(" ")[2].split("|",1); title=title.strip(); url=url.strip()
    except: return await m.reply("/startbutton Название|https://ссылка")
    if not title or not url.startswith(("https://","http://")): return await m.reply("Укажи название и http(s)-ссылку.")
    await setv("start_button_text",title[:64]); await setv("start_button_url",url); await setv("start_button_enabled","1")
    await m.reply("Нижняя кнопка обновлена. Новые меню будут использовать её.")
@dp.message(Command("startbuttonoff"))
async def disable_startbutton(m):
    if not await allowed(m.from_user.id,"owner"): return
    await setv("start_button_enabled","0"); await m.reply("Нижняя кнопка отключена.")
@dp.message(Command("startbuttonon"))
async def enable_startbutton(m):
    if not await allowed(m.from_user.id,"owner"): return
    await setv("start_button_enabled","1"); await m.reply("Нижняя кнопка включена.")
@dp.callback_query(F.data=="settings")
async def settingsmenu(q):
    if not await allowed(q.from_user.id,"owner"): return await q.answer("Доступ владельцу",show_alert=True)
    await q.message.answer(" /flood 5 8 300 — порог, окно секунд, мут секунд; /warnlimit 3; /giftmode manual")
@dp.message(Command("setgroup"))
async def setgroup(m):
    if not await allowed(m.from_user.id,"owner"): return
    try: gid=int(m.text.split()[1])
    except: return await m.reply("Использование: /setgroup -100...")
    if gid >= 0: return await m.reply("ID супергруппы обычно отрицательный; укажи корректный ID.")
    await setv("group",gid); await m.reply(f"Разрешённая группа сохранена: {gid}. Проверка доступа теперь использует БД.")
@dp.message(Command("addadmin"))
async def addadmin(m):
    if not await allowed(m.from_user.id,"owner"): return
    try: uid=int(m.text.split()[1]); r=m.text.split()[2].lower()
    except: return await m.reply(" /addadmin ID admin|mod")
    if r not in ("admin","mod") or uid==OWNER: return await m.reply("Роль admin или mod; владельца изменить нельзя.")
    c=await db(); await c.execute("INSERT INTO admins VALUES(?,?) ON CONFLICT(uid) DO UPDATE SET role=excluded.role",(uid,r)); await c.commit(); await m.reply("Роль назначена.")
@dp.message(Command("deladmin"))
async def deladmin(m):
    if not await allowed(m.from_user.id,"owner"): return
    try: uid=int(m.text.split()[1])
    except: return await m.reply(" /deladmin ID")
    c=await db(); await c.execute("DELETE FROM admins WHERE uid=? AND uid<>?",(uid,OWNER)); await c.commit(); await m.reply("Роль удалена.")
@dp.message(Command("chance"))
async def chance(m):
    if not await allowed(m.from_user.id,"admin"): return
    try: val=float(m.text.split()[1]); assert 0<=val<=100
    except: return await m.reply(" /chance 0..100")
    await setv("chance",val); await m.reply(f"Шанс установлен: {val}%")
@dp.message(Command("mult"))
async def mult(m):
    if not await allowed(m.from_user.id,"admin"): return
    try: val=float(m.text.split()[1]); assert 0.1<=val<=100
    except: return await m.reply(" /mult 0.1..100")
    await setv("mult",val); await m.reply(f"Множитель: x{val}")
@dp.message(Command("flood"))
async def flood(m):
    if not await allowed(m.from_user.id,"owner"): return
    try: n,s,mu=map(int,m.text.split()[1:4]); assert n>=2 and s>=1 and mu>=1
    except: return await m.reply("/flood количество окно_сек мут_сек")
    await setv("flood_count",n); await setv("flood_seconds",s); await setv("flood_mute",mu); await m.reply("Антифлуд обновлён.")
@dp.message(Command("warnlimit"))
async def warnlimit(m):
    if not await allowed(m.from_user.id,"owner"): return
    try: n=int(m.text.split()[1]); assert n>=1
    except: return await m.reply("/warnlimit число")
    await setv("warn_limit",n); await m.reply("Порог обновлён.")
@dp.message(Command("giftmode"))
async def giftmode(m):
    if not await allowed(m.from_user.id,"owner"): return
    mode=m.text.split()[1].lower() if len(m.text.split())>1 else ""
    if mode not in ("manual","notify"): return await m.reply("/giftmode manual|notify")
    await setv("gift_mode",mode); await m.reply("Режим: ручное подтверждение/уведомление. Автоматическая отправка аккаунтом не реализована.")
@dp.message(Command("addproduct"))
async def addproduct(m):
    if not await allowed(m.from_user.id,"owner"): return
    try: title,desc,price,kind=m.text.partition(" ")[2].split("|"); price=int(price); assert price>0
    except: return await m.reply("/addproduct Название|Описание|Цена|custom")
    c=await db(); await c.execute("INSERT INTO products(title,description,price,kind) VALUES(?,?,?,?)",(title.strip(),desc.strip(),price,kind.strip())); await c.commit(); await m.reply("Товар добавлен.")

@dp.message(Command("addmuteitem"))
async def addmuteitem(m):
    if not await allowed(m.from_user.id,"owner"): return
    try: title,desc,price,mins=m.text.partition(" ")[2].split("|"); price=int(price); mins=int(mins); assert price>0 and mins>0
    except: return await m.reply("/addmuteitem Название|Описание|Цена Stars|Длительность минут")
    c=await db(); await c.execute("INSERT INTO products(title,description,price,kind) VALUES(?,?,?,?)",(title.strip(),desc.strip(),price,f"mute:{mins}")); await c.commit(); await m.reply("Товар мута создан и появится в магазине.")

@dp.message(Command("listproducts"))
async def listproducts(m):
    if not await allowed(m.from_user.id,"owner"): return
    c=await db(); r=await c.execute("SELECT * FROM products"); rows=await r.fetchall()
    await m.reply("\n".join(f"{p['id']}. {p['title']} — {p['price']}⭐ [{p['enabled']}]" for p in rows) or "Товаров нет.")
@dp.message(Command("disableproduct"))
async def disableproduct(m):
    if not await allowed(m.from_user.id,"owner"): return
    try: pid=int(m.text.split()[1])
    except: return await m.reply("/disableproduct ID")
    c=await db(); await c.execute("UPDATE products SET enabled=0 WHERE id=?",(pid,)); await c.commit(); await m.reply("Товар отключён.")
@dp.message(Command("numevent"))
async def numevent(m):
    if not await allowed(m.from_user.id,"admin"): return
    if not await group_ok(m.chat): return
    try: lo,hi,mins=map(int,m.text.split()[1:4]); assert lo<hi and mins>0
    except: return await m.reply("/numevent min max minutes")
    secret=random.randint(lo,hi); payload=f"{lo}|{hi}|{secret}"
    c=await db(); await c.execute("UPDATE events SET active=0 WHERE active=1 AND kind='number'"); await c.execute("INSERT INTO events(kind,payload,target,expires,active) VALUES('number',?,?,?,1)",(payload,m.chat.id,int(time.time())+mins*60)); await c.commit()
    ev_id=(await (await c.execute("SELECT last_insert_rowid()")).fetchone())[0]
    msg=await m.answer(f"🎯 Угадай число от {lo} до {hi}!\nВремя: {mins} минут. Первый верный ответ выигрывает.")
    try: await bot.pin_chat_message(m.chat.id,msg.message_id,disable_notification=True)
    except: pass
    await c.execute("UPDATE events SET message_id=? WHERE id=?",(msg.message_id,ev_id)); await c.commit()
    await setv("number_msg",msg.message_id); await setv("number_event",ev_id)
    asyncio.create_task(expire_event(ev_id,mins*60,m.chat.id,msg.message_id))
async def expire_event(eid,seconds,chat,msgid):
    await asyncio.sleep(max(0,seconds))
    c=await db(); cur=await c.execute("UPDATE events SET active=0 WHERE id=? AND active=1",(eid,)); await c.commit()
    # Timer may fire after a winner or manual stop. In that case do nothing.
    if cur.rowcount != 1: return
    try: await bot.unpin_chat_message(chat,msgid)
    except Exception: pass
    try: await bot.send_message(chat,"⌛ Ивент завершён — победителя нет.")
    except Exception: logging.exception("Event timeout announcement failed: %s",eid)
@dp.message(Command("eventlist"))
async def eventlist(m):
    if not await allowed(m.from_user.id,"admin"): return
    c=await db(); r=await c.execute("SELECT id,kind,target,expires FROM events WHERE active=1 ORDER BY id DESC"); rows=await r.fetchall()
    await m.reply("\n".join(f"#{x['id']} {x['kind']} — chat {x['target']} — до {datetime.fromtimestamp(x['expires']).strftime('%d.%m %H:%M')}" for x in rows) or "Активных ивентов нет.")
@dp.message(Command("eventstop"))
async def eventstop(m):
    if not await allowed(m.from_user.id,"admin"): return
    try: eid=int(m.text.split()[1])
    except: return await m.reply("/eventstop ID")
    c=await db(); cur=await c.execute("SELECT target,message_id FROM events WHERE id=? AND active=1",(eid,)); row=await cur.fetchone()
    if not row: return await m.reply("Активный ивент не найден.")
    await c.execute("UPDATE events SET active=0 WHERE id=?",(eid,)); await c.commit()
    if row['message_id']:
        try: await bot.unpin_chat_message(row['target'],row['message_id'])
        except: pass
    await m.reply(f"Ивент #{eid} завершён.")

@dp.message(Command("customevent"))
async def customevent(m):
    if not await allowed(m.from_user.id,"admin"): return
    if not await group_ok(m.chat): return
    text=m.text.partition(" ")[2]
    if not text: return await m.reply("/customevent текст")
    c=await db(); await c.execute("INSERT INTO events(kind,payload,target,expires,active) VALUES('custom',?,?,?,1)",(text,m.chat.id,int(time.time())+3600)); await c.commit()
    cur=await c.execute("SELECT last_insert_rowid()"); custom_id=(await cur.fetchone())[0]
    msg=await m.answer(text)
    try: await bot.pin_chat_message(m.chat.id,msg.message_id,disable_notification=True)
    except: pass
    await c.execute("UPDATE events SET message_id=? WHERE id=?",(msg.message_id,custom_id)); await c.commit()
    await setv("custom_msg",msg.message_id)
    asyncio.create_task(expire_custom_event(custom_id, 3600, m.chat.id, msg.message_id))

async def expire_custom_event(eid, seconds, chat, msgid):
    await asyncio.sleep(max(0, seconds))
    c=await db(); cur=await c.execute("UPDATE events SET active=0 WHERE id=? AND active=1",(eid,)); await c.commit()
    if cur.rowcount:
        try: await bot.unpin_chat_message(chat,msgid)
        except Exception: pass
        try: await bot.send_message(chat,"⌛ Срок пользовательского события завершён.")
        except Exception: pass

@dp.message(Command("mult_event"))
async def mult_event(m):
    if not await allowed(m.from_user.id,"admin"): return
    try:
        factor,mins=map(float,m.text.split()[1:3])
        if factor <= 0 or mins <= 0 or mins > 10080: raise ValueError
    except Exception: return await m.reply("/mult_event множитель минуты (например: /mult_event 2 60; максимум 7 дней)")
    expires=int(time.time()+mins*60)
    await setv("mult",factor); await setv("mult_expire",expires); await m.reply(f"Множитель x{factor:g} активирован на {mins:g} минут.")
    asyncio.create_task(reset_mult_until(expires))
async def reset_mult(mins):
    await asyncio.sleep(mins*60); await setv("mult",1); await setv("mult_expire",0)

async def reset_mult_until(expires):
    await asyncio.sleep(max(0, int(expires)-int(time.time())))
    if int(await get("mult_expire","0") or 0) == int(expires):
        await setv("mult",1); await setv("mult_expire",0)
async def resolve_target(m, token=None):
    if m.reply_to_message and m.reply_to_message.from_user:
        return m.reply_to_message.from_user.id
    if not token: return None
    token=token.strip()
    if token.startswith("@"):
        c=await db()
        row=await (await c.execute("SELECT uid FROM users WHERE lower(username)=lower(?)",(token.lstrip("@"),))).fetchone()
        return int(row["uid"]) if row else None
    try: return int(token)
    except: return None

async def apply_moderation(m, action, args):
    if not await allowed(m.from_user.id,"mod"):
        return await m.reply("Недостаточно прав.")
    parts=args.strip().split()
    token=None
    if not m.reply_to_message:
        if not parts: return await m.reply("Укажите @username/ID или ответьте на сообщение.")
        token=parts.pop(0)
    uid=await resolve_target(m,token)
    if not uid: return await m.reply("Не удалось определить участника. Ответьте на его сообщение или используйте известный боту @username/ID.")
    if uid==OWNER or await role(uid) in ("owner","admin"):
        return await m.reply("Нельзя применять это действие к владельцу или администратору.")
    gid=int(await get("group",str(GROUP or 0)))
    if action=="mute":
        if not parts: return await m.reply("Формат: мут @username 30м причина (или ответом: мут 30м причина)")
        dur=parts.pop(0)
        mm=re.fullmatch(r"(\d+)(мин|м|ч|д)",dur.lower())
        if not mm: return await m.reply("Время: 10м, 2ч или 1д.")
        mins=int(mm.group(1))*{"м":1,"мин":1,"ч":60,"д":1440}[mm.group(2)]
        if mins<1 or mins>525600: return await m.reply("Недопустимая длительность.")
        reason=" ".join(parts) or "без причины"; until=int(time.time()+mins*60)
        from aiogram.types import ChatPermissions
        try:
            await bot.restrict_chat_member(gid,uid,ChatPermissions(can_send_messages=False),until_date=until)
            await logpun(uid,m.from_user.id,"mute",reason,until)
            return await m.reply(f"🔇 Мут выдан на {dur}. Причина: {html.escape(reason)}")
        except Exception as e: return await m.reply(f"Не удалось выдать мут: {html.escape(str(e))}")
    if action=="ban":
        reason=" ".join(parts) or "без причины"
        try:
            await bot.ban_chat_member(gid,uid); await logpun(uid,m.from_user.id,"ban",reason)
            return await m.reply(f"⛔ Бан выдан. Причина: {html.escape(reason)}")
        except Exception as e: return await m.reply(f"Ошибка: {html.escape(str(e))}")
    if action=="warn":
        reason=" ".join(parts) or "без причины"
        await user_up(uid); c=await db()
        await c.execute("UPDATE users SET warns=warns+1 WHERE uid=?",(uid,)); await c.commit()
        n=(await (await c.execute("SELECT warns FROM users WHERE uid=?",(uid,))).fetchone())["warns"]
        await logpun(uid,m.from_user.id,"warn",reason)
        if n>=int(await get("warn_limit","3")):
            until=int(time.time()+int(await get("flood_mute","300")))
            from aiogram.types import ChatPermissions
            try:
                await bot.restrict_chat_member(gid,uid,ChatPermissions(can_send_messages=False),until_date=until)
                await logpun(uid,m.from_user.id,"auto_mute","лимит предупреждений",until)
                await c.execute("UPDATE users SET warns=0 WHERE uid=?",(uid,)); await c.commit()
            except Exception: logging.exception("warn threshold mute failed")
        return await m.reply(f"⚠️ Предупреждение выдано. Причина: {html.escape(reason)}. Текущие предупреждения: {n}")

@dp.message(Command("ban"))
async def ban(m):
    if m.chat.type not in ("group","supergroup") or not await group_ok(m.chat): return
    await apply_moderation(m,"ban",m.text.partition(" ")[2] if m.text else "")

@dp.message(Command("unban"))
async def unban(m):
    if not await allowed(m.from_user.id,"mod"): return
    try: uid=int(m.text.split()[1])
    except: return await m.reply("/unban ID")
    gid=int(await get("group",GROUP or 0))
    try: await bot.unban_chat_member(gid,uid); await m.reply("Блокировка снята.")
    except Exception as e: await m.reply(f"Ошибка: {e}")
@dp.message(Command("mute"))
async def mute(m):
    if m.chat.type not in ("group","supergroup") or not await group_ok(m.chat): return
    await apply_moderation(m,"mute",m.text.partition(" ")[2] if m.text else "")

@dp.message(Command("unmute"))
async def unmute(m):
    if not await allowed(m.from_user.id,"mod"): return
    try: uid=int(m.text.split()[1])
    except: return await m.reply("/unmute ID")
    gid=int(await get("group",GROUP or 0))
    from aiogram.types import ChatPermissions
    try: await bot.restrict_chat_member(gid,uid,ChatPermissions(can_send_messages=True,can_send_audios=True,can_send_documents=True,can_send_photos=True,can_send_videos=True,can_send_video_notes=True,can_send_voice_notes=True,can_send_polls=True,can_send_other_messages=True,can_add_web_page_previews=True)); await m.reply("Мут снят.")
    except Exception as e: await m.reply(f"Ошибка: {e}")
@dp.message(Command("warn"))
async def warn(m):
    if m.chat.type not in ("group","supergroup") or not await group_ok(m.chat): return
    await apply_moderation(m,"warn",m.text.partition(" ")[2] if m.text else "")

@dp.message(Command("мут"))
async def mute_flexible(m):
    if not await group_ok(m.chat): return
    raw=m.text.partition(" ")[2] if m.text else ""
    await apply_moderation(m,"mute",raw)

@dp.message(Command("бан"))
async def ban_flexible(m):
    if not await group_ok(m.chat): return
    await apply_moderation(m,"ban",m.text.partition(" ")[2] if m.text else "")

@dp.message(Command("варн"))
async def warn_flexible(m):
    if not await group_ok(m.chat): return
    await apply_moderation(m,"warn",m.text.partition(" ")[2] if m.text else "")

@dp.message(Command("history"))
async def history(m):
    if not await allowed(m.from_user.id,"mod"): return
    try: uid=int(m.text.split()[1])
    except: return await m.reply("/history ID")
    c=await db(); r=await c.execute("SELECT kind,reason,created,until FROM punishments WHERE uid=? ORDER BY id DESC LIMIT 15",(uid,)); rows=await r.fetchall()
    await m.reply("\n".join(f"{x['kind']} — {x['reason']} — {datetime.fromtimestamp(x['created']).strftime('%d.%m %H:%M')}" for x in rows) or "История пустая.")
@dp.message(Command("stats"))
async def stats_command(m):
    if not await allowed(m.from_user.id,"owner"): return
    c=await db(); users=(await (await c.execute("SELECT COUNT(*) n FROM users")).fetchone())["n"]
    paid=(await (await c.execute("SELECT COALESCE(SUM(stars),0) n FROM paid_activity")).fetchone())["n"]
    winners=(await (await c.execute("SELECT COUNT(*) n FROM paid_activity WHERE winner=1")).fetchone())["n"]
    payments=(await (await c.execute("SELECT COALESCE(SUM(amount),0) n FROM payments WHERE status='paid'")).fetchone())["n"]
    orders=(await (await c.execute("SELECT COUNT(*) n FROM fulfillment_orders WHERE status='pending'")).fetchone())["n"]
    await m.answer(f"📊 Статистика\nПользователи: {users}\nStars платных сообщений: {paid}\nВыпадений: {winners}\nStars покупок: {payments}\nОткрытых заказов: {orders}")

@dp.message(Command("top"))
async def top(m):
    c=await db(); r=await c.execute("SELECT uid,username,messages FROM users ORDER BY messages DESC LIMIT 10"); rows=await r.fetchall()
    await m.reply("🏆 ТОП активных участников\n"+ "\n".join(f"{i}. {html.escape(x['username'] or str(x['uid']))} — {x['messages']} сообщений" for i,x in enumerate(rows,1)))

@dp.message(Command("ludomans"))
@dp.message(Command("ludoman"))
async def ludomans(m):
    c=await db(); r=await c.execute("SELECT username,uid,prizes,nft,slot_spins FROM ludoman_stats ORDER BY prizes DESC,nft DESC,slot_spins DESC LIMIT 10"); rows=await r.fetchall()
    if not rows: return await m.reply("🎰 Пока нет записей в рейтинге лудоманов.")
    lines=[]
    medals=["🥇","🥈","🥉"]
    for i,x in enumerate(rows,1):
        name=("@"+x["username"].lstrip("@")) if x["username"] else str(x["uid"])
        prefix=medals[i-1] if i<=3 else f"{i}."
        nft_note=f" (из них {x['nft']} NFT)" if x['nft'] else ""
        spins_note=f" · 🎰 {x['slot_spins']} прокрутов" if x['slot_spins'] else ""
        lines.append(f"{prefix} {html.escape(name)}: {x['prizes']} призов{nft_note}{spins_note}")
    top_text="\\n".join(lines)
    template=await get("ludoman_template_text","🎰 <b>ТОП ЛУДОМАНОВ ЧАТА</b>\\n⭐ Самые удачливые участники по количеству выбитых призов:\\n\\n{top}")
    replacements={"{top}":top_text,"{total}":str(sum(x["prizes"] for x in rows)),"{nft}":str(sum(x["nft"] for x in rows))}
    rendered=template
    # Keep Telegram entity offsets (including Premium Emoji) correct when placeholders expand.
    import json
    raw_entities=json.loads(await get("ludoman_template_entities","[]"))
    def u16len(value): return len(value.encode("utf-16-le"))//2
    adjusted=[]
    for raw in raw_entities:
        ent=dict(raw)
        original_offset=int(ent.get("offset",0))
        shift=0
        for token,replacement in replacements.items():
            pos=template.find(token)
            while pos>=0:
                start_u=u16len(template[:pos]); end_u=start_u+u16len(token)
                if end_u<=original_offset:
                    shift += u16len(replacement)-u16len(token)
                pos=template.find(token,pos+len(token))
        ent["offset"]=max(0,original_offset+shift)
        adjusted.append(ent)
    for token,replacement in replacements.items():
        rendered=rendered.replace(token,replacement)
    try:
        from aiogram.types import MessageEntity
        parsed=[MessageEntity(**e) for e in adjusted]
    except Exception:
        parsed=None
    await m.reply(rendered,entities=parsed if parsed else None,parse_mode=None if parsed else "HTML")

@dp.callback_query(F.data=="ludoman_menu")
async def ludoman_menu(q):
    if not await allowed(q.from_user.id,"mod"): return await q.answer("Нет доступа",show_alert=True)
    c=await db(); r=await c.execute("SELECT COUNT(*) n FROM ludoman_stats"); n=(await r.fetchone())["n"]
    await q.message.edit_text(f"🎰 Рейтинг лудоманов\nУчастников с записью: {n}\n\nПубличный вызов в чате: /ludomans\n\nДобавить/обновить статистику: участник ID|username|количество призов|NFT-призы (число NFT, можно 0). Это добавляет значения к текущей статистике.",reply_markup=kb([[ ("➕ Записать выигрыш","ludoman_add")],[ ("📊 Посмотреть рейтинг","ludoman_view")],[ ("✏️ Текст и Premium Emoji","ludoman_template")],[ ("⬅️ Панель","panel")]]))

@dp.callback_query(F.data=="ludoman_template")
async def ludoman_template(q):
    if not await allowed(q.from_user.id,"owner"): return await q.answer("Только владелец",show_alert=True)
    await setv(f"input:{q.from_user.id}","ludoman_template")
    await q.message.answer("Отправьте готовое сообщение-шаблон с Premium Emoji. Используйте {top}, {total}, {nft}. Бот сохранит форматирование Telegram.")
    await q.answer()

@dp.callback_query(F.data=="ludoman_view")
async def ludoman_view(q):
    if not await allowed(q.from_user.id,"mod"): return await q.answer("Нет доступа",show_alert=True)
    c=await db(); r=await c.execute("SELECT username,uid,prizes,nft FROM ludoman_stats ORDER BY prizes DESC,nft DESC LIMIT 10"); rows=await r.fetchall()
    if not rows: return await q.message.answer("Рейтинг пока пуст.")
    lines=[]
    for i,x in enumerate(rows,1):
        name=("@"+x["username"].lstrip("@")) if x["username"] else str(x["uid"])
        lines.append(f"{i}. {html.escape(name)} — {x['prizes']} призов, NFT: {x['nft']}")
    await q.message.answer("🎰 ТОП ЛУДОМАНОВ\n\n"+"\n".join(lines),parse_mode="HTML")

@dp.callback_query(F.data=="ludoman_add")
async def ludoman_add(q):
    if not await allowed(q.from_user.id,"admin"): return await q.answer("Нет доступа",show_alert=True)
    await setv(f"input:{q.from_user.id}","ludoman_add")
    await q.message.answer("Введите: ID|username|призы|NFT\nНапример: 123456789|username|5|1\n(значения призов и NFT будут добавлены к текущим)")


# ---------------- Stage 9: Полная механика бонусного поля 5x5 ----------------
SLOT_PRIZE_LABELS = {"15":"15 ⭐️", "25":"25 ⭐️", "50":"50 ⭐️", "100":"100 ⭐️", "nft":"УНИКАЛЬНЫЙ NFT 💎"}
SLOT_EMOJI_DEFAULTS = {"closed":"🎁", "15":"⭐️", "25":"🎁", "50":"💎", "100":"💯", "nft":"🏆"}

async def slot_chances():
    defaults={"15":"69","25":"25","50":"4.99","100":"1","nft":"0.01"}
    return {k:float(await get("slot_bonus_chance_"+k,v)) for k,v in defaults.items()}

async def slot_choose_prize():
    chances=await slot_chances(); total=sum(chances.values())
    if total>100.0000001:
        logging.error("Slot bonus chances exceed 100%%: %s",total); return "15"
    effective=dict(chances); effective["15"]+=max(0.0,100.0-total)
    roll=random.random()*100.0; cursor=0.0
    for prize in ("nft","100","50","25","15"):
        cursor+=effective[prize]
        if roll<cursor: return prize
    return "15"

async def slot_emoji_html(key):
    return await get("slot_emoji_"+key,SLOT_EMOJI_DEFAULTS[key])

def slot_emoji_fallback(value):
    import re
    return (re.sub(r"<[^>]+>","",value or "").strip()[:32] or "🎁")

async def slot_closed_keyboard(game_id):
    closed=slot_emoji_fallback(await slot_emoji_html("closed"))
    return kb([[(closed,f"slotpick:{game_id}:{row*5+col}") for col in range(5)] for row in range(5)])

async def slot_create_game(chat_id,uid,prize):
    c=await db(); cur=await c.execute("INSERT INTO slot_pending_games(chat_id,uid,prize,created) VALUES(?,?,?,?)",(chat_id,uid,prize,int(time.time()))); await c.commit(); return cur.lastrowid

async def slot_format(template,**values):
    safe={k:html.escape(str(v)) for k,v in values.items()}
    class Safe(dict):
        def __missing__(self,key): return "{"+key+"}"
    try: return template.format_map(Safe(safe))
    except Exception: return template

@dp.callback_query(F.data=="slotgame_menu")
async def slotgame_menu(q):
    if not await allowed(q.from_user.id,"admin"): return await q.answer("Нет доступа",show_alert=True)
    ch=await slot_chances(); total=sum(ch.values()); rem=max(0,100-total)
    txt=("🎁 <b>Механика 777 — поле 5×5</b>\n\nПосле честного броска 🎰 со значением 777 бот заранее определяет приз и показывает 25 закрытых ячеек. Игрок открывает одну ячейку.\n\n"+"\n".join(f"{SLOT_PRIZE_LABELS[k]}: <b>{ch[k]:.4f}%</b>" for k in ("15","25","50","100","nft"))+f"\nОстаток к 15 ⭐: <b>{rem:.4f}%</b>\nСумма настроенных шансов: <b>{total:.4f}%</b>")
    await q.message.edit_text(txt,parse_mode="HTML",reply_markup=kb([[ ("⚙️ Шансы призов","slotchance_menu")],[ ("😀 Premium Emoji поля","slotemoji_menu")],[ ("📝 Тексты игры","slottexts_menu")],[ ("⬅️ Панель","panel")]])); await q.answer()

@dp.callback_query(F.data=="slotchance_menu")
async def slotchance_menu(q):
    if not await allowed(q.from_user.id,"admin"): return await q.answer("Нет доступа",show_alert=True)
    ch=await slot_chances(); total=sum(ch.values())
    txt="⚙️ <b>Шансы бонусного поля</b>\n\n"+"\n".join(f"{SLOT_PRIZE_LABELS[k]}: <b>{ch[k]:.4f}%</b>" for k in ("15","25","50","100","nft"))+f"\n\nВсего: <b>{total:.4f}%</b> (не больше 100%). Остаток автоматически добавляется к 15 ⭐."
    await q.message.edit_text(txt,parse_mode="HTML",reply_markup=kb([[ ("15 ⭐","slotchance:15"),("25 ⭐","slotchance:25")],[ ("50 ⭐","slotchance:50"),("100 ⭐","slotchance:100")],[ ("💎 NFT","slotchance:nft")],[ ("⬅️ Назад","slotgame_menu")]])); await q.answer()

@dp.callback_query(F.data.startswith("slotchance:"))
async def slotchance_start(q):
    if not await allowed(q.from_user.id,"admin"): return await q.answer("Нет доступа",show_alert=True)
    prize=q.data.split(":",1)[1]
    if prize not in SLOT_PRIZE_LABELS: return await q.answer("Неизвестный приз",show_alert=True)
    await setv(f"input:{q.from_user.id}",f"slot_chance:{prize}"); await q.message.answer(f"Введите шанс для {SLOT_PRIZE_LABELS[prize]} в процентах (например 2.5). Сумма всех шансов не должна превышать 100%."); await q.answer()

@dp.callback_query(F.data=="slotemoji_menu")
async def slotemoji_menu(q):
    if not await allowed(q.from_user.id,"admin"): return await q.answer("Нет доступа",show_alert=True)
    lines=[f"{label}: {await slot_emoji_html(key)}" for key,label in (("closed","Закрытая ячейка"),("15","15 ⭐"),("25","25 ⭐"),("50","50 ⭐"),("100","100 ⭐"),("nft","NFT"))]
    await q.message.edit_text("😀 <b>Эмодзи поля</b>\n\n"+"\n".join(lines)+"\n\nВыбери элемент и отправь эмодзи сообщением. Premium Emoji сохраняются в открытом поле.",parse_mode="HTML",reply_markup=kb([[ ("Закрытая ячейка","slotemoji:closed")],[ ("15 ⭐","slotemoji:15"),("25 ⭐","slotemoji:25")],[ ("50 ⭐","slotemoji:50"),("100 ⭐","slotemoji:100")],[ ("💎 NFT","slotemoji:nft")],[ ("⬅️ Назад","slotgame_menu")]])); await q.answer()

@dp.callback_query(F.data.startswith("slotemoji:"))
async def slotemoji_start(q):
    if not await allowed(q.from_user.id,"admin"): return await q.answer("Нет доступа",show_alert=True)
    key=q.data.split(":",1)[1]
    if key not in SLOT_EMOJI_DEFAULTS: return await q.answer("Неизвестный эмодзи",show_alert=True)
    await setv(f"input:{q.from_user.id}",f"slot_emoji:{key}"); await q.message.answer("Отправьте одним сообщением нужный эмодзи (можно Premium Emoji).",reply_markup=kb([[ ("❌ Отмена","slotemoji_menu")]])); await q.answer()

@dp.callback_query(F.data=="slottexts_menu")
async def slottexts_menu(q):
    if not await allowed(q.from_user.id,"admin"): return await q.answer("Нет доступа",show_alert=True)
    await q.message.edit_text("📝 <b>Тексты механики 777</b>\n\nВыберите текст. Переменные: {user_name}, {prize}, {user_id}, {username}. Можно отправить Premium Emoji.",parse_mode="HTML",reply_markup=kb([[ ("🎉 Сообщение после 777","slottext:jackpot")],[ ("🎁 Сообщение с результатом","slottext:result")],[ ("🚨 Уведомление админам","slottext:admin_win")],[ ("⬅️ Назад","slotgame_menu")]])); await q.answer()

@dp.callback_query(F.data.startswith("slottext:"))
async def slottext_start(q):
    if not await allowed(q.from_user.id,"admin"): return await q.answer("Нет доступа",show_alert=True)
    key=q.data.split(":",1)[1]
    if key not in ("jackpot","result","admin_win"): return await q.answer("Неизвестный текст",show_alert=True)
    await setv(f"input:{q.from_user.id}",f"slot_text:{key}"); await q.message.answer("Отправьте новый текст. Форматирование и Premium Emoji будут сохранены. Переменные: {user_name}, {prize}, {user_id}, {username}."); await q.answer()

async def slot_record_prize(uid,username,prize):
    c=await db(); nft=1 if prize=="nft" else 0
    await c.execute("INSERT INTO ludoman_stats(uid,username,prizes,nft,updated,slot_spins) VALUES(?,?,1,?,?,0) ON CONFLICT(uid) DO UPDATE SET username=COALESCE(excluded.username,ludoman_stats.username),prizes=prizes+1,nft=nft+excluded.nft,updated=excluded.updated",(uid,username,nft,int(time.time())))
    await c.commit()

@dp.callback_query(F.data.startswith("slotpick:"))
async def slotpick(q):
    try:
        _,gid_s,cell_s=q.data.split(":"); gid=int(gid_s); cell=int(cell_s)
        if not 0<=cell<25: raise ValueError
    except Exception: return await q.answer("Некорректная ячейка",show_alert=True)
    c=await db(); game=await (await c.execute("SELECT * FROM slot_pending_games WHERE id=?",(gid,))).fetchone()
    if not game: return await q.answer("Игра не найдена",show_alert=True)
    if int(game["uid"])!=q.from_user.id: return await q.answer("Это поле открывает другой игрок",show_alert=True)
    prize=game["prize"]
    if prize not in SLOT_PRIZE_LABELS: return await q.answer("Некорректный приз игры",show_alert=True)
    username=q.from_user.username or ""; user_name=q.from_user.full_name or "Игрок"; now=int(time.time())
    source_ref=f"slot:{gid}"; prize_label=SLOT_PRIZE_LABELS[prize]
    try:
        await c.execute("BEGIN IMMEDIATE")
        cur=await c.execute("UPDATE slot_pending_games SET opened=1,selected_cell=? WHERE id=? AND opened=0",(cell,gid))
        if cur.rowcount != 1:
            await c.rollback(); return await q.answer("Поле уже открыто",show_alert=True)
        nft=1 if prize=="nft" else 0
        await c.execute("INSERT INTO ludoman_stats(uid,username,prizes,nft,updated,slot_spins) VALUES(?,?,1,?,?,0) ON CONFLICT(uid) DO UPDATE SET username=COALESCE(excluded.username,ludoman_stats.username),prizes=prizes+1,nft=nft+excluded.nft,updated=excluded.updated",(q.from_user.id,username,nft,now))
        await c.execute("INSERT OR IGNORE INTO fulfillment_orders(uid,kind,title,amount,details,source_ref,status,created,updated) VALUES(?,?,?,?,?,?,'pending',?,?)",(q.from_user.id,"slot_prize",prize_label,0,f"Бонусное поле 777; игра #{gid}; приз требует ручной выдачи",source_ref,now,now))
        order=await (await c.execute("SELECT id FROM fulfillment_orders WHERE source_ref=?",(source_ref,))).fetchone()
        await c.commit()
    except Exception:
        await c.rollback(); logging.exception("Could not persist slot prize/game %s",gid)
        return await q.answer("Не удалось сохранить результат. Сообщите владельцу.",show_alert=True)
    await notify_owner_order(order["id"],q.from_user.id,prize_label,f"Бонусное поле 777; игра #{gid}; ручная выдача")
    emojis={k:await slot_emoji_html(k) for k in ("15","25","50","100","nft")}
    ch=await slot_chances(); kinds=["15","25","50","100"]; weights=[max(0,ch[k]) for k in kinds]
    if sum(weights)<=0: weights=[1,1,1,1]
    decorative=random.choices(kinds,weights=weights,k=25)
    nft_cell=cell if prize=="nft" else random.choice([i for i in range(25) if i!=cell])
    decorative[nft_cell]="nft"; decorative[cell]=prize
    grid=[]
    for row in range(5):
        parts=[]
        for col in range(5):
            idx=row*5+col; item=decorative[idx]; label=SLOT_PRIZE_LABELS[item]
            parts.append(("🟩 " + f"<b>{emojis[item]} {label}</b>") if idx==cell else f"{emojis[item]} <code>{label}</code>")
        grid.append("   ".join(parts))
    result=await slot_format(await get("slot_text_result"),user_name=user_name,prize=prize_label)
    final=result+"\n\n"+"\n".join(grid)
    try: await q.message.edit_text(final,parse_mode="HTML",reply_markup=None)
    except Exception:
        logging.exception("Failed to render revealed slot grid"); await q.message.answer(final,parse_mode="HTML")
    admin_text=await slot_format(await get("slot_text_admin_win"),user_id=q.from_user.id,user_name=user_name,username=username or "нет",prize=prize_label)
    for aid in await admins():
        if aid==OWNER: continue
        try: await bot.send_message(aid,admin_text,parse_mode="HTML")
        except Exception: logging.exception("Could not notify slot game admin %s",aid)
    await q.answer(f"Твой приз: {prize_label}",show_alert=True)


# Stage 6: ludoman leaderboard
# Stage 5: button-first chat tools, announcements and recurring reminders
@dp.callback_query(F.data=="broadcast")
async def broadcast_menu(q):
    if not await allowed(q.from_user.id,"mod"): return await q.answer("Нет доступа",show_alert=True)
    await setv(f"input:{q.from_user.id}","broadcast_text")
    await q.message.edit_text("📢 Напишите текст публикации. Следующим шагом выберете закрепление.",reply_markup=kb([[ ("❌ Отмена","cancelinput")]]))

@dp.callback_query(F.data=="reminders")
async def reminder_menu(q):
    if not await allowed(q.from_user.id,"mod"): return await q.answer("Нет доступа",show_alert=True)
    status=await get("reminder_enabled","0"); interval=await get("reminder_interval","3600")
    txt=await get("reminder_text","🛍 В чате доступен магазин: можно приобрести префикс и другие бонусы. Откройте бота, чтобы посмотреть предложения.")
    await q.message.edit_text(f"🔔 Автоматические напоминания\nСтатус: {'включено' if status=='1' else 'выключено'}\nИнтервал: {int(interval)//60} мин\nТекст:\n{txt}",reply_markup=kb([[ ("🟢 Включить","rem_on"),("🔴 Выключить","rem_off")],[ ("⏱ Интервал","rem_interval"),("✏️ Текст","rem_text")],[ ("⬅️ Панель","panel")]]))

@dp.callback_query(F.data=="rem_on")
async def rem_on(q):
    if not await allowed(q.from_user.id,"mod"): return await q.answer("Нет доступа",show_alert=True)
    await setv("reminder_enabled","1"); await q.answer("Включено")
    await reminder_menu(q)
@dp.callback_query(F.data=="rem_off")
async def rem_off(q):
    if not await allowed(q.from_user.id,"mod"): return await q.answer("Нет доступа",show_alert=True)
    await setv("reminder_enabled","0"); await q.answer("Выключено")
    await reminder_menu(q)
@dp.callback_query(F.data=="rem_interval")
async def rem_interval(q):
    if not await allowed(q.from_user.id,"mod"): return await q.answer("Нет доступа",show_alert=True)
    await setv(f"input:{q.from_user.id}","rem_interval"); await q.message.answer("Введите интервал в минутах (минимум 10).")
@dp.callback_query(F.data=="rem_text")
async def rem_text(q):
    if not await allowed(q.from_user.id,"mod"): return await q.answer("Нет доступа",show_alert=True)
    await setv(f"input:{q.from_user.id}","rem_text"); await q.message.answer("Отправьте новый текст напоминания.")
@dp.callback_query(F.data=="cancelinput")
async def cancelinput(q):
    await setv(f"input:{q.from_user.id}",""); await q.message.edit_text("Действие отменено.",reply_markup=kb([[ ("⬅️ Панель","panel")]]))
@dp.callback_query(F.data=="leaderboard")
async def leader_cb(q):
    c=await db(); r=await c.execute("SELECT username,uid,messages FROM users ORDER BY messages DESC LIMIT 10"); rows=await r.fetchall()
    text="🏆 <b>Топ-10 активных участников</b>\n\n"+"\n".join(f"{i}. {html.escape(x['username'] or str(x['uid']))} — {x['messages']} сообщений" for i,x in enumerate(rows,1))
    await q.message.edit_text(text,parse_mode="HTML",reply_markup=kb([[ ("⬅️ Панель","panel")]]))
@dp.callback_query(F.data.startswith("ev_") | F.data.startswith("mod_") | F.data.startswith("role_"))
async def event_help_cb(q):
    if not await allowed(q.from_user.id,"admin"): return await q.answer("Нет доступа",show_alert=True)
    texts={"ev_numhelp":"Создание числового события — кнопка «Создать числовой» в меню.","ev_customhelp":"Создание текстового события — кнопка «Создать текстовый» в меню.","ev_list":"Список активных событий открывается кнопкой в меню событий.","mod_historyhelp":"История: /history ID","mod_warnhelp":"Выдать предупреждение: /warn ID причина","mod_mutehelp":"Мут: /mute ID минуты причина; снятие /unmute ID","mod_banhelp":"Бан: /ban ID причина; снять /unban ID","role_addhelp":"Добавление роли: /addadmin ID admin или /addadmin ID mod","role_delhelp":"Удаление роли: /deladmin ID"}
    await q.message.answer(texts.get(q.data,""))

@dp.message(F.chat.type == "private")
async def stage5_input(m):
    if not m.from_user or m.chat.type!="private": return
    state=await get(f"input:{m.from_user.id}","")
    if not state: return
    if state not in ("paidmute_target",) and not state.startswith("mute_custom:") and not await allowed(m.from_user.id,"mod"):
        await setv(f"input:{m.from_user.id}",""); return
    c=await db()
    if state=="product_add_title":
        title=(m.text or "").strip()
        if not title or len(title)>80: return await m.answer("Название должно быть от 1 до 80 символов.")
        await setv(f"draft_product:{m.from_user.id}:title",title); await setv(f"input:{m.from_user.id}","product_add_desc")
        return await m.answer("Отправь описание товара (или точку . если без описания).")
    if state=="product_add_desc":
        desc="" if (m.text or "").strip()=="." else (m.text or "").strip()
        if len(desc)>500: return await m.answer("Описание слишком длинное, максимум 500 символов.")
        await setv(f"draft_product:{m.from_user.id}:desc",desc); await setv(f"input:{m.from_user.id}","product_add_price")
        return await m.answer("Укажи цену целым числом Stars (1–100000).")
    if state=="product_add_price":
        try: price=int((m.text or "").strip()); assert 1<=price<=100000
        except: return await m.answer("Цена должна быть целым числом от 1 до 100000.")
        title=await get(f"draft_product:{m.from_user.id}:title",""); desc=await get(f"draft_product:{m.from_user.id}:desc","")
        await c.execute("INSERT INTO products(title,description,price,kind,enabled) VALUES(?,?,?,'custom',1)",(title,desc,price)); await c.commit()
        await setv(f"input:{m.from_user.id}",""); await setv(f"draft_product:{m.from_user.id}:title",""); await setv(f"draft_product:{m.from_user.id}:desc","")
        return await m.answer(f"✅ Товар «{html.escape(title)}» добавлен за {price}⭐.",parse_mode="HTML",reply_markup=kb([[ ("🛍 К товарам","products")],[ ("⬅️ Панель","panel")]]))
    if state.startswith("product_edit_title:"):
        try: pid=int(state.split(":",1)[1])
        except: await setv(f"input:{m.from_user.id}",""); return await m.answer("Некорректный товар.")
        title=(m.text or "").strip()
        if not title or len(title)>80: return await m.answer("Название должно быть от 1 до 80 символов.")
        await c.execute("UPDATE products SET title=? WHERE id=?",(title,pid)); await c.commit(); await setv(f"input:{m.from_user.id}","")
        return await m.answer("Название обновлено.",reply_markup=kb([[ ("🛍 К товарам","products")]]))
    if state.startswith("product_edit_price:"):
        try: pid=int(state.split(":",1)[1]); price=int((m.text or "").strip()); assert 1<=price<=100000
        except: return await m.answer("Введите целую цену от 1 до 100000 Stars.")
        await c.execute("UPDATE products SET price=? WHERE id=?",(price,pid)); await c.commit(); await setv(f"input:{m.from_user.id}","")
        return await m.answer("Цена обновлена.",reply_markup=kb([[ ("🛍 К товарам","products")]]))
    if state=="event_create_number":
        try:
            lo,hi,mins=map(int,(m.text or "").split("|")); assert 0<=lo<hi<=1000000000 and 1<=mins<=10080
        except: return await m.answer("Формат: минимум|максимум|минуты. Пример: 1|100|30. Время: 1–10080 минут.")
        gid=int(await get("group",str(GROUP or 0)))
        if not gid: return await m.answer("Целевой чат не настроен в GROUP_ID.")
        secret=random.randint(lo,hi); payload=f"{lo}|{hi}|{secret}"; expires=int(time.time())+mins*60
        await c.execute("UPDATE events SET active=0 WHERE active=1 AND kind='number' AND target=?",(gid,))
        await c.execute("INSERT INTO events(kind,payload,target,expires,active) VALUES('number',?,?,?,1)",(payload,gid,expires)); await c.commit()
        eid=(await (await c.execute("SELECT last_insert_rowid()")).fetchone())[0]
        msg=await bot.send_message(gid,f"🎯 <b>Числовой ивент!</b>\nУгадай число от {lo} до {hi}.\nВремя: {mins} минут. Первый верный ответ выигрывает.",parse_mode="HTML")
        try: await bot.pin_chat_message(gid,msg.message_id,disable_notification=True)
        except Exception: pass
        await c.execute("UPDATE events SET message_id=? WHERE id=?",(msg.message_id,eid)); await c.commit(); await setv(f"input:{m.from_user.id}","")
        asyncio.create_task(expire_event(eid,mins*60,gid,msg.message_id))
        return await m.answer(f"✅ Числовой ивент #{eid} опубликован в чате.",reply_markup=kb([[ ("🎉 К ивентам","events")]]))
    if state=="event_create_custom":
        text=(m.html_text or m.text or "").strip()
        if not text or len(text)>4000: return await m.answer("Текст события должен быть от 1 до 4000 символов.")
        await setv(f"draft_event:{m.from_user.id}:text",text)
        await setv(f"input:{m.from_user.id}","event_create_custom_duration")
        return await m.answer("⏱ Укажи длительность события в минутах (1–10080).")
    if state=="event_create_custom_duration":
        try: mins=int((m.text or "").strip()); assert 1<=mins<=10080
        except Exception: return await m.answer("Введи целое число от 1 до 10080 минут.")
        await setv(f"draft_event:{m.from_user.id}:minutes",mins)
        await setv(f"input:{m.from_user.id}","event_create_custom_prize")
        return await m.answer("🏆 Укажи приз или отправь точку . если приза нет.")
    if state=="event_create_custom_prize":
        prize=(m.text or "").strip()
        if prize==".": prize=""
        if len(prize)>200: return await m.answer("Описание приза — максимум 200 символов.")
        await setv(f"draft_event:{m.from_user.id}:prize",prize)
        await setv(f"input:{m.from_user.id}","event_create_custom_button")
        return await m.answer("🔗 Необязательная кнопка: отправь Название|https://ссылка или точку . без кнопки.")
    if state=="event_create_custom_button":
        raw=(m.text or "").strip(); label=url=""
        if raw!=".":
            try: label,url=raw.split("|",1); label=label.strip(); url=url.strip()
            except Exception: return await m.answer("Формат: Название|https://ссылка или точка .")
            if not label or len(label)>64 or not url.startswith("https://"):
                return await m.answer("Название — до 64 символов, ссылка должна начинаться с https://.")
        await setv(f"draft_event:{m.from_user.id}:button_text",label)
        await setv(f"draft_event:{m.from_user.id}:button_url",url)
        await setv(f"input:{m.from_user.id}","event_create_custom_media")
        return await m.answer("🖼 Отправь фото, видео или GIF для события. Если медиа не нужно — отправь точку .")
    if state=="event_create_custom_media":
        media_type=""; media_file_id=""
        if (m.text or "").strip()!=".":
            if m.photo: media_type="photo"; media_file_id=m.photo[-1].file_id
            elif m.video: media_type="video"; media_file_id=m.video.file_id
            elif m.animation: media_type="animation"; media_file_id=m.animation.file_id
            else: return await m.answer("Поддерживаются фото, видео, GIF-анимация или точка . без медиа.")
        text=await get(f"draft_event:{m.from_user.id}:text","")
        mins=int(await get(f"draft_event:{m.from_user.id}:minutes","60"))
        prize=await get(f"draft_event:{m.from_user.id}:prize","")
        button_text=await get(f"draft_event:{m.from_user.id}:button_text","")
        button_url=await get(f"draft_event:{m.from_user.id}:button_url","")
        if media_type and len(text)>1024:
            return await m.answer("Для публикации с медиа текст должен быть не длиннее 1024 символов. Отмени создание и сократи текст.")
        gid=int(await get("group",str(GROUP or 0)))
        if not gid: return await m.answer("Целевой чат не настроен в GROUP_ID.")
        body=text + (f"\n\n🏆 Приз: <b>{html.escape(prize)}</b>" if prize else "")
        markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=button_text,url=button_url)]]) if button_text and button_url else None
        if media_type=="photo": msg=await bot.send_photo(gid,media_file_id,caption=body,parse_mode="HTML",reply_markup=markup)
        elif media_type=="video": msg=await bot.send_video(gid,media_file_id,caption=body,parse_mode="HTML",reply_markup=markup)
        elif media_type=="animation": msg=await bot.send_animation(gid,media_file_id,caption=body,parse_mode="HTML",reply_markup=markup)
        else: msg=await bot.send_message(gid,body,parse_mode="HTML",reply_markup=markup)
        expires=int(time.time())+mins*60
        await c.execute("INSERT INTO events(kind,payload,target,expires,active,message_id,media_type,media_file_id,button_text,button_url,prize) VALUES('custom',?,?,?,1,?,?,?,?,?,?)",
            (text,gid,expires,msg.message_id,media_type,media_file_id,button_text,button_url,prize)); await c.commit()
        eid=(await (await c.execute("SELECT last_insert_rowid()")).fetchone())[0]
        try: await bot.pin_chat_message(gid,msg.message_id,disable_notification=True)
        except Exception: logging.exception("Could not pin custom event %s",eid)
        await setv(f"input:{m.from_user.id}","")
        for key in ("text","minutes","prize","button_text","button_url"): await setv(f"draft_event:{m.from_user.id}:{key}","")
        asyncio.create_task(expire_custom_event(eid,mins*60,gid,msg.message_id))
        return await m.answer(f"✅ Событие #{eid} опубликовано на {mins} мин.",reply_markup=kb([[ ("🎉 К ивентам","events")]]))
    if state.startswith("slot_chance:"):
        prize=state.split(":",1)[1]
        try: value=float(m.text.strip().replace(",",".")); assert 0<=value<=100
        except Exception: return await m.answer("Введите число от 0 до 100.")
        chances=await slot_chances(); total=value+sum(v for k,v in chances.items() if k!=prize)
        if total>100.0000001: return await m.answer(f"Сумма получится {total:.4f}% — больше 100%. Уменьшите значение.")
        await setv("slot_bonus_chance_"+prize,value); await setv(f"input:{m.from_user.id}","")
        return await m.answer(f"✅ Шанс для {SLOT_PRIZE_LABELS[prize]} установлен: {value:.4f}%",reply_markup=kb([[ ("⚙️ К шансам","slotchance_menu")],[ ("🎁 Механика 777","slotgame_menu")]]))
    if state.startswith("slot_emoji:"):
        key=state.split(":",1)[1]
        if not m.html_text: return await m.answer("Отправьте эмодзи текстовым сообщением.")
        await setv("slot_emoji_"+key,m.html_text); await setv(f"input:{m.from_user.id}","")
        return await m.answer("✅ Эмодзи сохранён. Premium Emoji отображаются в открытом поле.",reply_markup=kb([[ ("😀 Эмодзи поля","slotemoji_menu")],[ ("🎁 Механика 777","slotgame_menu")]]))
    if state.startswith("slot_text:"):
        key=state.split(":",1)[1]
        if not m.html_text: return await m.answer("Отправьте текст сообщением.")
        await setv("slot_text_"+key,m.html_text); await setv(f"input:{m.from_user.id}","")
        return await m.answer("✅ Текст сохранён. Поддерживаются форматирование и Premium Emoji.",reply_markup=kb([[ ("📝 Тексты игры","slottexts_menu")],[ ("🎁 Механика 777","slotgame_menu")]]))
    if state.startswith("mute_custom:"):
        try:
            pid=int(state.split(":")[1]); mins=int(m.text.strip())
            min_m=int(await get("mute_min_minutes","5")); max_m=int(await get("mute_max_minutes","1440"))
            if not min_m <= mins <= max_m: raise ValueError
        except Exception:
            return await m.answer(f"Введите целое число от {await get('mute_min_minutes','5')} до {await get('mute_max_minutes','1440')}.")
        p=await (await c.execute("SELECT * FROM products WHERE id=? AND enabled=1",(pid,))).fetchone()
        if not p: await setv(f"input:{m.from_user.id}",""); return await m.answer("Товар больше недоступен.")
        price=mins*int(await get("mute_price_minute","2"))
        if price<1: return await m.answer("Цена за минуту не настроена.")
        payload=f"mutetime:{pid}:{mins}:{m.from_user.id}:{int(time.time())}"
        await setv(f"input:{m.from_user.id}","")
        return await bot.send_invoice(m.chat.id,title=f"Мут на {mins} минут",description=p["description"] or "Покупка мута участника",payload=payload,currency="XTR",prices=[LabeledPrice(label=f"Мут на {mins} минут",amount=price)])
    if state=="ludoman_template":
        if not m.text:
            return await m.answer("Отправьте текстовое сообщение с нужными Premium Emoji.")
        await setv("ludoman_template_text",m.text)
        # entities serialized as JSON
        import json
        await setv("ludoman_template_entities",json.dumps([e.model_dump(mode="json") for e in (m.entities or [])],ensure_ascii=False))
        await setv(f"input:{m.from_user.id}","")
        return await m.answer("Шаблон сохранён. Для публикации используйте /ludomans.")
    if state=="mtprice":
        try: val=int(m.text.strip()); assert 1<=val<=10000
        except: return await m.answer("Введите цену от 1 до 10000 Stars.")
        await setv("mute_price_minute",val); await setv(f"input:{m.from_user.id}","")
        return await m.answer("Цена за минуту обновлена.",reply_markup=kb([[("🔇 Тарифы мута","mutetariffs")]]))
    if state=="mtlimits":
        try:
            mn,mx=map(int,m.text.split("|")); assert 1<=mn<=mx<=525600
        except: return await m.answer("Формат: минимум|максимум, например 5|1440.")
        await setv("mute_min_minutes",mn); await setv("mute_max_minutes",mx); await setv(f"input:{m.from_user.id}","")
        return await m.answer("Ограничения обновлены.",reply_markup=kb([[("🔇 Тарифы мута","mutetariffs")]]))
    if state=="mtadd":
        try: mins=int(m.text.strip()); assert 1<=mins<=525600
        except: return await m.answer("Введите длительность в минутах.")
        await c.execute("INSERT OR IGNORE INTO mute_tariffs(minutes,enabled) VALUES(?,1)",(mins,)); await c.commit(); await setv(f"input:{m.from_user.id}","")
        return await m.answer("Тариф добавлен.",reply_markup=kb([[("🔇 Тарифы мута","mutetariffs")]]))
    if state=="mtdel":
        try: mins=int(m.text.strip())
        except: return await m.answer("Введите длительность тарифа в минутах.")
        await c.execute("DELETE FROM mute_tariffs WHERE minutes=?",(mins,)); await c.commit(); await setv(f"input:{m.from_user.id}","")
        return await m.answer("Тариф удалён.",reply_markup=kb([[("🔇 Тарифы мута","mutetariffs")]]))
    paid_id=await get(f"paidmute:{m.from_user.id}","")
    if paid_id:
        target=None
        if m.forward_origin and getattr(m.forward_origin,"type",None)=="user":
            target=m.forward_origin.sender_user.id
        elif m.text and m.text.strip().startswith("@"):
            target=await resolve_target(m,m.text.strip())
        if not target:
            return await m.answer("Не удалось определить автора. Перешлите обычное сообщение участника (не анонимную пересылку) или укажите известный боту @username.")
        purchase=await (await c.execute("SELECT * FROM mute_purchases WHERE id=? AND buyer=? AND status='pending'",(int(paid_id),m.from_user.id))).fetchone()
        if not purchase:
            await setv(f"paidmute:{m.from_user.id}","")
            return await m.answer("Покупка уже обработана или не найдена.")
        if target==OWNER or await role(target) in ("owner","admin"):
            return await m.answer("Нельзя выбрать владельца или администратора. Перешлите другое сообщение.")
        gid=int(await get("group",str(GROUP or 0)))
        try:
            member=await bot.get_chat_member(gid,target)
            if member.status in ("left","kicked"): return await m.answer("Этот пользователь не состоит в целевом чате.")
            # This release intentionally does NOT apply the mute automatically.
            # The target is attached to the paid request; the owner performs it manually.
            await c.execute("UPDATE mute_purchases SET target=?,status='pending_owner' WHERE id=? AND status='pending'",(target,int(paid_id)))
            await c.execute("UPDATE fulfillment_orders SET details=details || ?,updated=? WHERE source_ref=? AND status='pending'",(f"; Цель: {target}",int(time.time()),purchase["payment_payload"]))
            row=await (await c.execute("SELECT id FROM fulfillment_orders WHERE source_ref=?",(purchase["payment_payload"],))).fetchone()
            await c.commit()
            await setv(f"paidmute:{m.from_user.id}",""); await setv(f"input:{m.from_user.id}","")
            if row: await notify_owner_order(row["id"],m.from_user.id,"Мут",f"Цель: {target}; длительность: {purchase['minutes']} минут; ручное применение")
            return await m.answer(f"✅ Запрос на мут зарегистрирован. Пользователь: {target}. Длительность: {purchase['minutes']} минут. Владелец получил уведомление и выполнит его вручную.")
        except Exception as e:
            return await m.answer(f"Не удалось зарегистрировать цель мута: {e}. Покупка осталась ожидающей; попробуйте ещё раз или обратитесь к администрации.")
    if state=="ludoman_add":
        try:
            uid_s,username,prizes_s,nft_s=m.text.strip().split("|",3)
            uid=int(uid_s.strip()); username=username.strip().lstrip("@"); prizes=int(prizes_s); nft=int(nft_s)
            if uid<=0 or prizes<0 or nft<0 or nft>prizes: raise ValueError
        except Exception: return await m.answer("Формат некорректен. Используйте ID|username|призы|NFT, например 123456789|username|5|1")
        c=await db(); await c.execute("INSERT INTO ludoman_stats(uid,username,prizes,nft,updated) VALUES(?,?,?,?,?) ON CONFLICT(uid) DO UPDATE SET username=CASE WHEN excluded.username='' THEN ludoman_stats.username ELSE excluded.username END,prizes=ludoman_stats.prizes+excluded.prizes,nft=ludoman_stats.nft+excluded.nft,updated=excluded.updated",(uid,username,prizes,nft,int(time.time()))); await c.commit()
        await setv(f"input:{m.from_user.id}",""); return await m.answer("Запись рейтинга обновлена.",reply_markup=kb([[ ("🎰 Рейтинг лудоманов","ludoman_menu")],[ ("⬅️ Панель","panel")]]))
    if state=="broadcast_text":
        if not m.text: return await m.answer("Пока поддерживается текст. Отправьте текст публикации.")
        await setv(f"draft:{m.from_user.id}",m.text); await setv(f"input:{m.from_user.id}","broadcast_pin")
        return await m.answer("Предпросмотр:\n\n"+m.text,reply_markup=kb([[ ("📌 Отправить и закрепить","broadcast_pin_yes"),("📤 Просто отправить","broadcast_pin_no")],[ ("❌ Отмена","cancelinput")]]))
    if state=="rem_interval":
        try: mins=int(m.text); assert mins>=10
        except: return await m.answer("Введите целое число от 10 минут.")
        await setv("reminder_interval",mins*60); await setv(f"input:{m.from_user.id}",""); return await m.answer("Интервал обновлён.",reply_markup=kb([[ ("🔔 Напоминания","reminders")]]))
    if state=="rem_text":
        if not m.text: return await m.answer("Отправьте текст.")
        await setv("reminder_text",m.text[:4000]); await setv(f"input:{m.from_user.id}",""); return await m.answer("Текст сохранён.",reply_markup=kb([[ ("🔔 Напоминания","reminders")]]))
    if state=="broadcast_pin": return await m.answer("Используйте кнопки предпросмотра в предыдущем сообщении.")

@dp.callback_query(F.data.in_({"broadcast_pin_yes","broadcast_pin_no"}))
async def broadcast_send(q):
    if not await allowed(q.from_user.id,"mod"): return await q.answer("Нет доступа",show_alert=True)
    txt=await get(f"draft:{q.from_user.id}",""); gid=int(await get("group",str(GROUP or 0)))
    if not txt or not gid: return await q.answer("Пустое сообщение или чат не настроен",show_alert=True)
    try:
        sent=await bot.send_message(gid,txt)
        if q.data=="broadcast_pin_yes": await bot.pin_chat_message(gid,sent.message_id,disable_notification=True)
        await setv(f"input:{q.from_user.id}",""); await setv(f"draft:{q.from_user.id}","")
        await q.message.edit_text("✅ Сообщение опубликовано"+(" и закреплено." if q.data=="broadcast_pin_yes" else "."))
    except Exception as e:
        logging.exception("broadcast failed"); await q.answer("Не удалось опубликовать: проверьте права бота",show_alert=True)

async def reminder_loop():
    last=0
    while True:
        try:
            if await get("reminder_enabled","0")=="1":
                interval=max(600,int(await get("reminder_interval","3600")))
                now=int(time.time())
                if now-last>=interval:
                    gid=int(await get("group",str(GROUP or 0))); msg=await get("reminder_text","")
                    if gid and msg:
                        sent=await bot.send_message(gid,msg)
                        if await get("reminder_pin","0")=="1": await bot.pin_chat_message(gid,sent.message_id,disable_notification=True)
                    last=now
        except Exception: logging.exception("reminder loop")
        await asyncio.sleep(30)

# Flood and paid-message detection, with basic forward protection for event guesses
flood_cache={}
@dp.my_chat_member()
async def group_access_update(event: ChatMemberUpdated):
    if event.chat.type not in ("group","supergroup"):
        return
    allowed_group=int(await get("group",str(GROUP or 0)))
    new_status=event.new_chat_member.status
    if new_status in ("member","administrator") and event.chat.id != allowed_group:
        try: await bot.leave_chat(event.chat.id)
        except Exception: logging.exception("Failed to leave non-allowlisted group")

@dp.message()
async def group_messages(m):
    if m.chat.type not in ("group","supergroup"): return
    if not await group_ok(m.chat): return
    if not m.from_user or m.from_user.is_bot: return
    uid=m.from_user.id; await user_up(uid,m.from_user.username)
    # Anti-cheat: forwarded Telegram slot-machine dice are forbidden.
    # Other forwarded messages remain allowed and are not deleted or punished.
    if m.forward_origin:
        if m.dice and m.dice.emoji == "🎰":
            try:
                await m.delete()
            except Exception:
                logging.exception("Could not delete forwarded slot dice")
            # Do not ban trusted chat staff/owner; punish ordinary members.
            if not await allowed(uid, "admin"):
                try:
                    await bot.ban_chat_member(m.chat.id, uid)
                    await logpun(uid, 0, "ban", "Пересылка игрового 🎰 — попытка читерства")
                    try:
                        await bot.send_message(m.chat.id, f"⛔ Пользователь <code>{uid}</code> заблокирован за пересылку игрового 🎰.")
                    except Exception:
                        pass
                except Exception:
                    logging.exception("Could not ban user for forwarded slot dice")
        return
    c=await db()
    # Count only genuine, non-forwarded slot rolls. Telegram reports 64 for 777.
    if m.dice and m.dice.emoji == "🎰":
        try:
            spin_insert = await c.execute(
                "INSERT OR IGNORE INTO slot_spin_log(uid,chat_id,value,created,message_id) VALUES(?,?,?,?,?)",
                (uid, m.chat.id, int(m.dice.value), int(time.time()), m.message_id)
            )
            if spin_insert.rowcount == 1:
                await c.execute(
                    "INSERT INTO ludoman_stats(uid,username,prizes,nft,updated,slot_spins) VALUES(?,?,0,0,?,1) "
                    "ON CONFLICT(uid) DO UPDATE SET username=COALESCE(excluded.username,ludoman_stats.username), "
                    "slot_spins=slot_spins+1, updated=excluded.updated",
                    (uid, m.from_user.username, int(time.time()))
                )
            await c.commit()
            if int(m.dice.value) == 64 and spin_insert.rowcount == 1 and await get("bot_active","on") != "off":
                cd=await (await c.execute("SELECT last_play FROM slot_cooldowns WHERE uid=?",(uid,))).fetchone()
                now_ts=int(time.time())
                if not cd or now_ts-int(cd["last_play"])>=3:
                    await c.execute("INSERT INTO slot_cooldowns(uid,last_play) VALUES(?,?) ON CONFLICT(uid) DO UPDATE SET last_play=excluded.last_play",(uid,now_ts)); await c.commit()
                    prize=await slot_choose_prize(); game_id=await slot_create_game(m.chat.id,uid,prize)
                    user_name=m.from_user.first_name or "Игрок"
                    jackpot=await slot_format(await get("slot_text_jackpot"),user_name=user_name)
                    try:
                        sent=await m.reply(jackpot,parse_mode="HTML",reply_markup=await slot_closed_keyboard(game_id))
                        await c.execute("UPDATE slot_pending_games SET message_id=? WHERE id=?",(sent.message_id,game_id)); await c.commit()
                    except Exception: logging.exception("Could not send slot bonus field")
        except Exception:
            logging.exception("Slot spin stats update failed")
    await c.execute("UPDATE users SET messages=messages+1 WHERE uid=?",(uid,)); await c.commit()
    now=time.time(); s=int(await get("flood_seconds","8")); count=int(await get("flood_count","5"))
    arr=[x for x in flood_cache.get(uid,[]) if now-x<=s]; arr.append(now); flood_cache[uid]=arr
    if len(arr)>=count and not await role(uid):
        until=int(now+int(await get("flood_mute","300")))
        from aiogram.types import ChatPermissions
        try: await bot.restrict_chat_member(m.chat.id,uid,ChatPermissions(can_send_messages=False),until_date=until); await logpun(uid,0,"flood_mute","flood",until); flood_cache[uid]=[]
        except Exception: logging.exception("flood mute failed")
    # paid messages, Telegram message paid_star_count
    if m.paid_star_count:
        chance=float(await get("chance","1"))*float(await get("mult","1"))
        chance=max(0,min(100,chance))
        win=random.random()*100<chance
        c=await db(); paid_order_id=None
        try:
            await c.execute("BEGIN IMMEDIATE")
            await c.execute("INSERT INTO paid_activity(uid,stars,winner,chance,created) VALUES(?,?,?,?,?)",(uid,m.paid_star_count,int(win),chance,int(now)))
            if win:
                source=f"paidbear:{m.chat.id}:{m.message_id}"
                await c.execute("INSERT OR IGNORE INTO fulfillment_orders(uid,kind,title,amount,details,source_ref,status,created,updated) VALUES(?,?,?,?,?,?,'pending',?,?)",
                    (uid,"bear","Мишка",m.paid_star_count,f"Платное сообщение: {m.paid_star_count}⭐; шанс с множителем: {chance:.2f}%",source, int(now),int(now)))
                order=await (await c.execute("SELECT id FROM fulfillment_orders WHERE source_ref=?",(source,))).fetchone()
                paid_order_id=order["id"] if order else None
            await c.commit()
        except Exception:
            await c.rollback(); logging.exception("Paid-message result persistence failed for %s",m.message_id)
        if win:
            if paid_order_id: await notify_owner_order(paid_order_id,uid,"Мишка",f"Платное сообщение: {m.paid_star_count}⭐; шанс: {chance:.2f}%")
            try: await m.reply("🐻 Выпал шанс на мишку! Запрос на выдачу отправлен владельцу.")
            except: pass
    # Active number event checking
    c=await db(); r=await c.execute("SELECT * FROM events WHERE kind='number' AND active=1 AND target=? ORDER BY id DESC LIMIT 1",(m.chat.id,)); ev=await r.fetchone()
    if ev and now<=ev["expires"]:
        try:
            lo,hi,secret=map(int,ev["payload"].split("|"))
            guess=int(m.text.strip()) if m.text and m.text.strip().isdigit() else None
            if guess==secret:
                await c.execute("BEGIN IMMEDIATE")
                claimed=await c.execute("UPDATE events SET active=0 WHERE id=? AND active=1 AND expires>=?",(ev["id"],int(now)))
                if claimed.rowcount != 1:
                    await c.rollback(); return
                await c.execute("INSERT INTO event_claims(event_id,uid,created) VALUES(?,?,?)",(ev["id"],uid,int(now)))
                await c.commit()
                try: await bot.unpin_chat_message(m.chat.id,ev["message_id"])
                except: pass
                await m.reply(f"🎉 Победитель: {m.from_user.full_name}!\nЗагаданное число: {secret}")
                for a in await admins():
                    try: await bot.send_message(a,f"Ивент завершён. Победитель {uid} (число {secret}). Вручите приз.")
                    except: pass
        except: pass

async def restore_events():
    """Restore persistent timers for number/custom events and paid-message multiplier."""
    c=await db()
    r=await c.execute("SELECT id,kind,target,expires,message_id FROM events WHERE kind IN ('number','custom') AND active=1")
    rows=await r.fetchall()
    for ev in rows:
        remaining=max(0,int(ev["expires"])-int(time.time()))
        msgid=ev["message_id"] or 0
        if remaining<=0:
            await c.execute("UPDATE events SET active=0 WHERE id=?",(ev["id"],)); await c.commit()
            if msgid:
                try: await bot.unpin_chat_message(ev["target"],msgid)
                except Exception: pass
        elif ev["kind"] == "number":
            asyncio.create_task(expire_event(ev["id"],remaining,ev["target"],msgid))
        else:
            asyncio.create_task(expire_custom_event(ev["id"],remaining,ev["target"],msgid))
    expires=int(await get("mult_expire","0") or 0)
    if expires:
        if expires <= int(time.time()):
            await setv("mult","1"); await setv("mult_expire","0")
        else:
            asyncio.create_task(reset_mult_until(expires))

async def main():
    if not TOKEN: raise RuntimeError("BOT_TOKEN missing")
    await db()
    await restore_events()
    asyncio.create_task(reminder_loop())
    await dp.start_polling(bot,allowed_updates=dp.resolve_used_update_types())
if __name__=="__main__": asyncio.run(main())
