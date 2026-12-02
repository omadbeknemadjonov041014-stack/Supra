"""
Viloyatlararo taksi: Telegram bot + Mini App sayt (index.html) serveri.
O'rnatish: pip install aiogram     (aiohttp u bilan birga o'rnatiladi)
Ishga tushirish: python taxi_bot_v2.py   (index.html shu papkada turishi kerak)

SITE_URL - saytingizning ochiq https manzili (bot shu yerdan index.html ni ochadi).
"""
import asyncio, hashlib, hmac, json, logging, os, sqlite3, time
from urllib.parse import parse_qsl

from aiohttp import web
from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.filters import Command, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (BotCommand, CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup,
                           KeyboardButton, MenuButtonWebApp, Message,
                           ReplyKeyboardMarkup, ReplyKeyboardRemove, WebAppInfo)

BOT_TOKEN = os.environ["BOT_TOKEN"]  # hostingda Variables bo'limiga yoziladi
SITE_URL = os.getenv("SITE_URL", "https://example.com")
HERE = os.path.dirname(os.path.abspath(__file__))

REGIONS = ["Toshkent shahri", "Toshkent viloyati", "Andijon", "Buxoro", "Farg'ona", "Jizzax",
           "Xorazm", "Namangan", "Navoiy", "Qashqadaryo", "Samarqand", "Sirdaryo",
           "Surxondaryo", "Qoraqalpog'iston"]

db = sqlite3.connect(os.path.join(HERE, "taxi.db"), check_same_thread=False)
db.row_factory = sqlite3.Row
db.executescript("""
CREATE TABLE IF NOT EXISTS users(tg_id INTEGER PRIMARY KEY, role TEXT, name TEXT, phone TEXT);
CREATE TABLE IF NOT EXISTS trips(id INTEGER PRIMARY KEY AUTOINCREMENT, driver_id INTEGER, car TEXT,
  seats INTEGER, from_r TEXT, to_r TEXT, lat REAL, lon REAL, price INTEGER, active INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS orders(id INTEGER PRIMARY KEY AUTOINCREMENT, passenger_id INTEGER, people INTEGER,
  from_r TEXT, to_r TEXT, lat REAL, lon REAL, comment TEXT, status TEXT DEFAULT 'new',
  driver_id INTEGER, trip_id INTEGER, rejected TEXT DEFAULT '');
""")
db.commit()
for _t, _c in (("users", "username TEXT"), ("trips", "created_at INTEGER"), ("orders", "created_at INTEGER"),
           ("trips", "from_d TEXT"), ("trips", "to_d TEXT"), ("orders", "from_d TEXT"), ("orders", "to_d TEXT"),
           ("users", "role_at INTEGER")):
    try:  # eski bazaga yangi ustunlarni qo'shamiz
        db.execute(f"ALTER TABLE {_t} ADD COLUMN {_c}"); db.commit()
    except sqlite3.OperationalError:
        pass
for _t in ("trips", "orders"):
    db.execute(f"UPDATE {_t} SET created_at=CAST(strftime('%s','now') AS INTEGER) WHERE created_at IS NULL")
db.execute("UPDATE users SET role_at=CAST(strftime('%s','now') AS INTEGER) WHERE role_at IS NULL AND role IS NOT NULL")
db.commit()
TTL = 24 * 3600  # e'lon va buyurtma 24 soat turadi


def left(ts):
    return max(0, int(ts or time.time()) + TTL - int(time.time()))


def q1(sql, *a): return db.execute(sql, a).fetchone()
def qa(sql, *a): return db.execute(sql, a).fetchall()
def ex(sql, *a):
    cur = db.execute(sql, a); db.commit(); return cur
def money(n): return f"{n:,}".replace(",", " ") + " so'm"
def mention(uid, name): return f'<a href="tg://user?id={uid}">{name}</a>'


bot = Bot(BOT_TOKEN, default=DefaultBotProperties(parse_mode="HTML"))
dp = Dispatcher(storage=MemoryStorage())


def open_kb(text="🚖 Saytni ochish"):
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=text, web_app=WebAppInfo(url=SITE_URL))]])


def route(x):
    f = x["from_r"] + (", " + x["from_d"] if x["from_d"] else "")
    t = x["to_r"] + (", " + x["to_d"] if x["to_d"] else "")
    return f"{f} ➜ {t}"


def ready_text(role):
    if role == "driver":
        return ("✨ <b>Tayyor, haydovchi!</b>\n━━━━━━━━━━━━━━\n🚕 Yo'lingizni e'lon qiling\n👥 Yo'lovchilarni tanlang\n"
                "📞 Ular bilan bog'laning\n━━━━━━━━━━━━━━\nPastdagi tugmani bosing 👇")
    return ("✨ <b>Tayyor, yo'lovchi!</b>\n━━━━━━━━━━━━━━\n🔎 Haydovchini tanlang\n📞 U bilan bog'laning\n"
            "🚖 Yo'lga chiqing\n━━━━━━━━━━━━━━\nPastdagi tugmani bosing 👇")


def find_kb(role):
    return open_kb("🔎 Yo'lovchi topish" if role == "driver" else "🔎 Haydovchi topish")


def ready_kb(role):
    kb = find_kb(role)
    kb.inline_keyboard.append([InlineKeyboardButton(text="🔄 Bo'limni o'zgartirish", callback_data="chrole")])
    return kb


def role_kb():
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🙋 Yo'lovchiman", callback_data="role:passenger"),
        InlineKeyboardButton(text="🚕 Haydovchiman", callback_data="role:driver")]])


def cur_role(uid):
    """Tanlangan bo'lim 24 soat eslab qolinadi."""
    u = q1("SELECT role, role_at, phone FROM users WHERE tg_id=?", uid)
    if u and u["role"] and u["phone"] and u["role_at"] and time.time() - u["role_at"] < TTL:
        return u["role"]
    return None


# ============================== BOT (faqat start, rol, telefon, xabarlar)
class Reg(StatesGroup):
    phone = State()


WELCOME = ("🚖 <b>SUPRA TAXI</b>\n<i>Viloyatlararo yo'l hamrohi</i>\n\n━━━━━━━━━━━━━━\n🛣 Viloyatdan viloyatga\n"
           "⚡ Tez va qulay\n📍 Haydovchi yoki yo'lovchi toping\n━━━━━━━━━━━━━━\n\n<b>Siz kimsiz?</b>")


async def show_start(m: Message, state: FSMContext):
    await state.clear()
    role = cur_role(m.from_user.id)
    if role:  # 24 soat ichida qayta so'ramaymiz
        await m.answer(ready_text(role), reply_markup=ready_kb(role))
    else:
        await m.answer(WELCOME, reply_markup=role_kb())


@dp.message(CommandStart())
async def start(m: Message, state: FSMContext):
    await show_start(m, state)


@dp.message(Command("role"))
async def role_cmd(m: Message, state: FSMContext):
    await state.clear()
    await m.answer("🔄 <b>Bo'limni o'zgartirish</b>\n\nQaysi bo'limda ishlaysiz?", reply_markup=role_kb())


@dp.callback_query(F.data == "chrole")
async def chrole(c: CallbackQuery):
    await c.message.answer("🔄 <b>Bo'limni o'zgartirish</b>\n\nQaysi bo'limda ishlaysiz?", reply_markup=role_kb())
    await c.answer()


@dp.callback_query(F.data.startswith("role:"))
async def choose_role(c: CallbackQuery, state: FSMContext):
    role = c.data.split(":")[1]
    await close_old_role(c.from_user.id, role)
    ex("INSERT INTO users(tg_id, role, name, username, role_at) VALUES(?,?,?,?,?) "
       "ON CONFLICT(tg_id) DO UPDATE SET role=excluded.role, name=excluded.name, username=excluded.username, role_at=excluded.role_at",
       c.from_user.id, role, c.from_user.full_name, c.from_user.username, int(time.time()))
    await c.message.edit_text("✅ " + ("Haydovchi 🚕" if role == "driver" else "Yo'lovchi 🙋"))
    if not q1("SELECT phone FROM users WHERE tg_id=?", c.from_user.id)["phone"]:
        await state.set_state(Reg.phone)
        await c.message.answer("Telefon raqamingizni yuboring:", reply_markup=ReplyKeyboardMarkup(
            keyboard=[[KeyboardButton(text="📱 Raqamni yuborish", request_contact=True)]],
            resize_keyboard=True, one_time_keyboard=True))
    else:
        await c.message.answer(ready_text(role), reply_markup=ready_kb(role))
    await c.answer()


@dp.message(Reg.phone, F.contact)
async def got_phone(m: Message, state: FSMContext):
    ex("UPDATE users SET phone=? WHERE tg_id=?", m.contact.phone_number, m.from_user.id)
    await state.clear()
    await m.answer("✅ Raqam saqlandi.", reply_markup=ReplyKeyboardRemove())
    role = q1("SELECT role FROM users WHERE tg_id=?", m.from_user.id)["role"]
    await m.answer(ready_text(role), reply_markup=ready_kb(role))


async def notify_drivers(oid):
    o = q1("SELECT * FROM orders WHERE id=?", oid)
    rej = o["rejected"].split(",")
    for t in qa("SELECT * FROM trips WHERE active=1 AND from_r=? AND to_r=? AND seats>=?",
                o["from_r"], o["to_r"], o["people"]):
        if str(t["driver_id"]) in rej:
            continue
        try:
            await bot.send_message(t["driver_id"],
                                   f"🆕 Yangi yo'lovchi: {route(o)}, {o['people']} kishi",
                                   reply_markup=open_kb("📋 Ko'rish va olish"))
        except Exception as e:
            logging.warning(e)


@dp.callback_query(F.data.startswith("yes:"))
async def pass_yes(c: CallbackQuery):
    oid = int(c.data[4:])
    if ex("UPDATE orders SET status='confirmed' WHERE id=? AND status='offered' AND passenger_id=?",
          oid, c.from_user.id).rowcount == 0:
        return await c.answer("Bu buyurtma endi dolzarb emas.", show_alert=True)
    o = q1("SELECT * FROM orders WHERE id=?", oid)
    p = q1("SELECT * FROM users WHERE tg_id=?", o["passenger_id"])
    await c.message.edit_text(c.message.html_text + "\n\n✅ <b>Tasdiqlandi.</b> Haydovchi siz bilan bog'lanadi.")
    await bot.send_message(o["driver_id"],
        f"🎉 <b>Yo'lovchi sizni tanladi!</b>\n\n👤 {mention(p['tg_id'], p['name'])}\n📞 <code>{p['phone']}</code>\n"
        f"👥 {o['people']} kishi\n🛣 {route(o)}\n💬 {o['comment'] or '—'}\n\n📍 Yo'lovchi turgan joy 👇")
    await bot.send_location(o["driver_id"], o["lat"], o["lon"])
    ex("UPDATE trips SET seats=seats-? WHERE id=?", o["people"], o["trip_id"])
    ex("UPDATE trips SET active=0 WHERE id=? AND seats<=0", o["trip_id"])
    await c.answer()


@dp.callback_query(F.data.startswith("no:"))
async def pass_no(c: CallbackQuery):
    oid = int(c.data[3:])
    o = q1("SELECT * FROM orders WHERE id=? AND status='offered' AND passenger_id=?", oid, c.from_user.id)
    if not o:
        return await c.answer("Bu buyurtma endi dolzarb emas.", show_alert=True)
    rej = (o["rejected"] + "," + str(o["driver_id"])).strip(",")
    ex("UPDATE orders SET status='new', driver_id=NULL, trip_id=NULL, rejected=? WHERE id=?", rej, oid)
    await c.message.edit_text(c.message.html_text + "\n\n🔎 Buyurtmangiz qaytadan haydovchilarga yuborildi.")
    await notify_drivers(oid)
    await c.answer()


async def do_cancel(uid, oid):
    o = q1("SELECT * FROM orders WHERE id=? AND passenger_id=? AND status IN ('new','offered','requested','confirmed')", oid, uid)
    if not o:
        return False
    ex("UPDATE orders SET status='cancelled' WHERE id=?", oid)
    if o["status"] == "confirmed":
        ex("UPDATE trips SET seats=seats+? WHERE id=?", o["people"], o["trip_id"])
    if o["driver_id"]:
        try:
            await bot.send_message(o["driver_id"], f"🚫 Yo'lovchi #{oid} buyurtmani bekor qildi.")
        except Exception:
            pass
    return True


@dp.callback_query(F.data.startswith("cancel:"))
async def pass_cancel(c: CallbackQuery):
    ok = await do_cancel(c.from_user.id, int(c.data[7:]))
    await c.message.edit_text("🚫 Buyurtma bekor qilindi." if ok else "Buyurtma topilmadi.")
    await c.answer()


# ============================== API (sayt uchun)
def verify(init: str):
    """Telegram initData imzosini tekshiradi, user id qaytaradi."""
    try:
        d = dict(parse_qsl(init, strict_parsing=True))
        h = d.pop("hash")
        s = "\n".join(f"{k}={v}" for k, v in sorted(d.items()))
        key = hmac.new(b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256).digest()
        if not hmac.compare_digest(hmac.new(key, s.encode(), hashlib.sha256).hexdigest(), h):
            return None
        return json.loads(d["user"])["id"]
    except Exception:
        return None


def err(msg, status=400): return web.json_response({"error": msg}, status=status)


async def auth(req, role=None):
    uid = verify(req.headers.get("X-Init", ""))
    if not uid:
        raise web.HTTPUnauthorized(text=json.dumps({"error": "Telegram orqali oching"}), content_type="application/json")
    u = q1("SELECT * FROM users WHERE tg_id=?", uid)
    cur = u["role"] if u and u["role"] and u["role_at"] and time.time() - u["role_at"] < TTL else None
    if not cur or (role and cur != role):
        raise web.HTTPForbidden(text=json.dumps({"error": "Bo'lim muddati tugadi. Qayta tanlang.", "code": "role"}),
                                content_type="application/json")
    return uid, u


async def api_list(req):
    uid, u = await auth(req)
    await cleanup()
    cond, args = "", []
    for key, col in (("from", "from_r"), ("to", "to_r")):
        if req.query.get(key):
            cond += f" AND {col}=?"; args.append(req.query[key])
    if u["role"] == "driver":
        rows = qa("SELECT id, people, from_r, to_r, from_d, to_d, comment, rejected, created_at FROM orders WHERE status='new'" + cond + " ORDER BY id DESC", *args)
        items = [{"id": r["id"], "people": r["people"], "from_r": r["from_r"], "to_r": r["to_r"],
                  "from_d": r["from_d"], "to_d": r["to_d"], "comment": r["comment"], "left": left(r["created_at"])}
                 for r in rows if str(uid) not in r["rejected"].split(",")]
        mine = q1("SELECT id, car, seats, from_r, to_r, from_d, to_d, price, created_at FROM trips WHERE driver_id=? AND active=1", uid)
    else:
        rows = qa("SELECT t.id, t.car, t.seats, t.from_r, t.to_r, t.from_d, t.to_d, t.price, t.created_at, u.name FROM trips t "
                  "JOIN users u ON u.tg_id=t.driver_id WHERE t.active=1 AND t.seats>0" + cond + " ORDER BY t.id DESC", *args)
        items = [dict(r, left=left(r["created_at"])) for r in rows]
        mine = q1("SELECT id, people, from_r, to_r, from_d, to_d, comment, status, created_at FROM orders WHERE passenger_id=? "
                  "AND status IN ('new','offered','requested','confirmed') ORDER BY id DESC", uid)
    m = dict(mine) if mine else None
    if m:
        m["left"] = left(m["created_at"])
    return web.json_response({"role": u["role"], "name": u["name"], "regions": REGIONS, "items": items, "mine": m})


async def api_post(req):
    uid, u = await auth(req)
    d = await req.json()
    try:
        fr, to = d["from"], d["to"]
        lat, lon = float(d["lat"]), float(d["lon"])
        assert fr in REGIONS and to in REGIONS and fr != to
    except Exception:
        return err("Ma'lumotlar to'liq emas (yo'nalish va joylashuvni tekshiring)")
    fd, td = str(d.get("from_d", "")).strip()[:60], str(d.get("to_d", "")).strip()[:60]
    if u["role"] == "driver":
        try:
            seats, price = int(d["seats"]), int("".join(c for c in str(d["price"]) if c.isdigit()))
            car = str(d["car"]).strip()[:60]
            assert 1 <= seats <= 8 and price > 0 and car
        except Exception:
            return err("Mashina, o'rin yoki narx noto'g'ri")
        ex("UPDATE trips SET active=0 WHERE driver_id=?", uid)
        ex("INSERT INTO trips(driver_id, car, seats, from_r, to_r, from_d, to_d, lat, lon, price, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
           uid, car, seats, fr, to, fd, td, lat, lon, price, int(time.time()))
    else:
        if q1("SELECT 1 FROM orders WHERE passenger_id=? AND status IN ('new','offered','requested')", uid):
            return err("Sizda faol buyurtma bor. Avval uni yoping.")
        try:
            people = int(d["people"]); assert 1 <= people <= 8
        except Exception:
            return err("Odam soni noto'g'ri")
        cur = ex("INSERT INTO orders(passenger_id, people, from_r, to_r, from_d, to_d, lat, lon, comment, created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                 uid, people, fr, to, fd, td, lat, lon, str(d.get("comment", ""))[:300], int(time.time()))
        asyncio.create_task(notify_drivers(cur.lastrowid))
    return web.json_response({"ok": True})


async def api_take(req):
    uid, _ = await auth(req, "driver")
    oid = int((await req.json())["order_id"])
    t = q1("SELECT * FROM trips WHERE driver_id=? AND active=1", uid)
    if not t:
        return err("Avval o'z yo'lingizni e'lon qiling")
    o = q1("SELECT * FROM orders WHERE id=?", oid)
    if o and o["people"] > t["seats"]:
        return err("Sizda bo'sh o'rin yetarli emas")
    if ex("UPDATE orders SET status='offered', driver_id=?, trip_id=? WHERE id=? AND status='new'",
          uid, t["id"], oid).rowcount == 0:
        return err("Bu buyurtma allaqachon olingan yoki bekor qilingan", 409)
    o = q1("SELECT * FROM orders WHERE id=?", oid)
    d = q1("SELECT * FROM users WHERE tg_id=?", uid)
    await bot.send_message(o["passenger_id"], "🚖 <b>Sizga haydovchi topildi!</b>")
    await bot.send_location(o["passenger_id"], t["lat"], t["lon"])
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Ha, tanladim", callback_data=f"yes:{oid}")],
        [InlineKeyboardButton(text="🔎 Yo'q, hali tanlamadim", callback_data=f"no:{oid}")],
        [InlineKeyboardButton(text="🚫 Buyurtmani bekor qilish", callback_data=f"cancel:{oid}")]])
    await bot.send_message(o["passenger_id"],
        f"👤 Haydovchi: {mention(d['tg_id'], d['name'])}\n📞 Telefon: <code>{d['phone']}</code>\n"
        f"🚗 Mashina: {t['car']}\n👥 Bo'sh o'rin: {t['seats']}\n🛣 {route(t)}\n"
        f"💵 Narx: {money(t['price'])} (1 kishi)\n📍 Hozirgi manzili: yuqoridagi lokatsiya\n\n"
        "<b>Siz shu haydovchini tanladingizmi?</b>", reply_markup=kb)
    return web.json_response({"ok": True})


async def api_close(req):
    uid, u = await auth(req)
    if u["role"] == "driver":
        ex("UPDATE trips SET active=0 WHERE driver_id=?", uid)
    else:
        o = q1("SELECT id FROM orders WHERE passenger_id=? AND status IN ('new','offered','requested','confirmed') ORDER BY id DESC", uid)
        if o:
            await do_cancel(uid, o["id"])
    return web.json_response({"ok": True})


async def close_old_role(uid, new_role):
    """Bo'lim almashganda eski rolning faol e'lon/buyurtmasini yopadi."""
    u = q1("SELECT role FROM users WHERE tg_id=?", uid)
    old = u["role"] if u else None
    if not old or old == new_role:
        return
    if old == "driver":
        ex("UPDATE trips SET active=0 WHERE driver_id=?", uid)
    else:
        o = q1("SELECT id FROM orders WHERE passenger_id=? AND status IN ('new','offered','requested','confirmed') ORDER BY id DESC", uid)
        if o:
            await do_cancel(uid, o["id"])


async def api_role(req):
    uid = verify(req.headers.get("X-Init", ""))
    if not uid:
        return err("Telegram orqali oching", 401)
    try:
        role = (await req.json())["role"]
        assert role in ("driver", "passenger")
    except Exception:
        return err("Bo'lim tanlanmadi")
    u = q1("SELECT * FROM users WHERE tg_id=?", uid)
    if not u or not u["phone"]:
        return err("Avval botda /start bosib, telefon raqamingizni yuboring", 403)
    await close_old_role(uid, role)
    ex("UPDATE users SET role=?, role_at=? WHERE tg_id=?", role, int(time.time()), uid)
    return web.json_response({"ok": True})


async def api_driver(req):
    await auth(req, "passenger")
    try:
        tid = int(req.query.get("id", 0))
    except ValueError:
        tid = 0
    t = q1("SELECT t.id, t.car, t.seats, t.from_r, t.to_r, t.from_d, t.to_d, t.price, t.created_at, u.name, u.phone, u.username FROM trips t "
           "JOIN users u ON u.tg_id=t.driver_id WHERE t.id=? AND t.active=1", tid)
    if not t:
        return err("Bu yo'l yopilgan yoki topilmadi", 404)
    return web.json_response(dict(t, left=left(t["created_at"])))


async def api_passenger(req):
    await auth(req, "driver")
    try:
        oid = int(req.query.get("id", 0))
    except ValueError:
        oid = 0
    o = q1("SELECT o.id, o.people, o.from_r, o.to_r, o.from_d, o.to_d, o.comment, o.created_at, u.name, u.phone, u.username FROM orders o "
           "JOIN users u ON u.tg_id=o.passenger_id WHERE o.id=? AND o.status='new'", oid)
    if not o:
        return err("Bu buyurtma olingan yoki bekor qilingan", 404)
    return web.json_response(dict(o, left=left(o["created_at"])))


async def api_choose(req):
    """Yo'lovchi o'zi haydovchini tanlaydi -> haydovchiga so'rov ketadi."""
    uid, _ = await auth(req, "passenger")
    try:
        tid = int((await req.json())["trip_id"])
    except Exception:
        return err("Haydovchi tanlanmadi")
    o = q1("SELECT * FROM orders WHERE passenger_id=? AND status IN ('new','offered','requested') ORDER BY id DESC", uid)
    if not o:
        return err("Avval «Buyurtma berish» orqali buyurtma joylang, keyin haydovchini tanlang.")
    if o["status"] != "new":
        return err("Buyurtmangiz hozir boshqa haydovchi javobini kutmoqda.")
    t = q1("SELECT * FROM trips WHERE id=? AND active=1", tid)
    if not t:
        return err("Bu yo'l yopilgan", 404)
    if t["seats"] < o["people"]:
        return err("Haydovchida bo'sh o'rin yetarli emas")
    if str(t["driver_id"]) in o["rejected"].split(","):
        return err("Bu haydovchi buyurtmangizni rad etgan")
    if ex("UPDATE orders SET status='requested', driver_id=?, trip_id=? WHERE id=? AND status='new'",
          t["driver_id"], t["id"], o["id"]).rowcount == 0:
        return err("Buyurtma holati o'zgargan, qayta urining", 409)
    p = q1("SELECT * FROM users WHERE tg_id=?", uid)
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Qabul qilish", callback_data=f"acc:{o['id']}"),
        InlineKeyboardButton(text="❌ Rad etish", callback_data=f"rej:{o['id']}")]])
    await bot.send_message(t["driver_id"],
        f"🙋 <b>Yo'lovchi sizni tanladi!</b> (#{o['id']})\n\n👤 {mention(p['tg_id'], p['name'])}\n"
        f"📞 <code>{p['phone']}</code>\n👥 {o['people']} kishi\n🛣 {route(o)}\n"
        f"💬 {o['comment'] or '—'}", reply_markup=kb)
    await bot.send_location(t["driver_id"], o["lat"], o["lon"])
    return web.json_response({"ok": True})


@dp.callback_query(F.data.startswith("acc:"))
async def drv_accept(c: CallbackQuery):
    oid = int(c.data[4:])
    o = q1("SELECT * FROM orders WHERE id=? AND status='requested' AND driver_id=?", oid, c.from_user.id)
    if not o:
        return await c.answer("Bu so'rov endi dolzarb emas.", show_alert=True)
    t = q1("SELECT * FROM trips WHERE id=? AND active=1", o["trip_id"])
    if not t or t["seats"] < o["people"]:
        return await c.answer("Yo'l yopilgan yoki bo'sh o'rin yetarli emas.", show_alert=True)
    ex("UPDATE orders SET status='confirmed' WHERE id=?", oid)
    ex("UPDATE trips SET seats=seats-? WHERE id=?", o["people"], t["id"])
    ex("UPDATE trips SET active=0 WHERE id=? AND seats<=0", t["id"])
    d = q1("SELECT * FROM users WHERE tg_id=?", c.from_user.id)
    await c.message.edit_text(c.message.html_text + "\n\n✅ <b>Qabul qildingiz.</b> Yo'lovchi bilan bog'laning.")
    await bot.send_message(o["passenger_id"],
        f"🎉 <b>Haydovchi buyurtmangizni qabul qildi!</b>\n\n👤 {mention(d['tg_id'], d['name'])}\n"
        f"📞 <code>{d['phone']}</code>\n🚗 {t['car']}\n🛣 {route(t)}\n"
        f"💵 {money(t['price'])} (1 kishi)\n📍 Haydovchining hozirgi joyi 👇")
    await bot.send_location(o["passenger_id"], t["lat"], t["lon"])
    await c.answer()


@dp.callback_query(F.data.startswith("rej:"))
async def drv_reject(c: CallbackQuery):
    oid = int(c.data[4:])
    o = q1("SELECT * FROM orders WHERE id=? AND status='requested' AND driver_id=?", oid, c.from_user.id)
    if not o:
        return await c.answer("Bu so'rov endi dolzarb emas.", show_alert=True)
    rej = (o["rejected"] + "," + str(c.from_user.id)).strip(",")
    ex("UPDATE orders SET status='new', driver_id=NULL, trip_id=NULL, rejected=? WHERE id=?", rej, oid)
    await c.message.edit_text(c.message.html_text + "\n\n❌ Rad etildi.")
    await bot.send_message(o["passenger_id"], "😔 Tanlangan haydovchi buyurtmangizni rad etdi. Buyurtmangiz ochiq turibdi: "
                           "boshqa haydovchini tanlang yoki haydovchilar o'zi olishini kuting.")
    await notify_drivers(oid)
    await c.answer()


async def cleanup():
    """24 soatdan oshgan e'lon va buyurtmalarni o'chiradi."""
    old = int(time.time()) - TTL
    for t in qa("SELECT id, driver_id FROM trips WHERE active=1 AND created_at<?", old):
        ex("UPDATE trips SET active=0 WHERE id=?", t["id"])
        try:
            await bot.send_message(t["driver_id"], "⌛ E'loningiz 24 soat o'tgani uchun o'chirildi. Kerak bo'lsa, qaytadan e'lon qiling.")
        except Exception:
            pass
    for o in qa("SELECT id, passenger_id FROM orders WHERE status IN ('new','offered','requested') AND created_at<?", old):
        ex("UPDATE orders SET status='expired' WHERE id=?", o["id"])
        try:
            await bot.send_message(o["passenger_id"], f"⌛ Buyurtma #{o['id']} 24 soat o'tgani uchun o'chirildi. Kerak bo'lsa, qaytadan bering.")
        except Exception:
            pass


async def cleaner():
    while True:
        try:
            await cleanup()
        except Exception as e:
            logging.warning("cleanup: %s", e)
        await asyncio.sleep(300)


async def api_sendcontact(req):
    """Haydovchi ma'lumotini yo'lovchining bot chatiga yuboradi (bosib yozish uchun)."""
    uid, _ = await auth(req, "passenger")
    try:
        tid = int((await req.json())["trip_id"])
    except Exception:
        return err("Haydovchi tanlanmadi")
    t = q1("SELECT t.car, t.from_r, t.to_r, t.from_d, t.to_d, t.price, t.driver_id, u.name, u.phone FROM trips t "
           "JOIN users u ON u.tg_id=t.driver_id WHERE t.id=? AND t.active=1", tid)
    if not t:
        return err("Bu yo'l yopilgan", 404)
    await bot.send_message(uid, f"🚗 <b>{t['car']}</b>\n👤 {mention(t['driver_id'], t['name'])} (ismini bosib yozing)\n"
                                f"📞 <code>{t['phone']}</code>\n🛣 {route(t)}\n💵 {money(t['price'])} (1 kishi)")
    return web.json_response({"ok": True})


async def index(req):
    return web.FileResponse(os.path.join(HERE, "index.html"), headers={"Cache-Control": "no-store"})


@dp.message(StateFilter(None))
async def fallback(m: Message, state: FSMContext):
    await show_start(m, state)


async def main():
    logging.basicConfig(level=logging.INFO)
    app = web.Application()
    app.add_routes([web.get("/", index), web.get("/api/list", api_list), web.post("/api/post", api_post),
                    web.post("/api/take", api_take), web.post("/api/close", api_close),
                    web.get("/api/driver", api_driver),
                    web.post("/api/choose", api_choose), web.post("/api/role", api_role), web.post("/api/sendcontact", api_sendcontact), web.get("/api/passenger", api_passenger)])
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", int(os.getenv("PORT", 8080))).start()
    asyncio.create_task(cleaner())
    try:
        await bot.set_my_commands([BotCommand(command="start", description="🚖 Boshlash"),
                                   BotCommand(command="role", description="🔄 Bo'limni o'zgartirish")])
    except Exception as e:
        logging.warning("Buyruqlar o'rnatilmadi: %s", e)
    try:  # botning pastki menyusida sayt tugmasi
        await bot.set_chat_menu_button(menu_button=MenuButtonWebApp(text="🚖 Taksi", web_app=WebAppInfo(url=SITE_URL)))
    except Exception as e:
        logging.warning("Menyu tugmasi o'rnatilmadi (SITE_URL https bo'lishi kerak): %s", e)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
