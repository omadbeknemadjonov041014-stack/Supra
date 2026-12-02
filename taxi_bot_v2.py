"""
Viloyatlararo taksi: Telegram bot + Mini App sayt (index.html) serveri.
O'rnatish: pip install aiogram     (aiohttp u bilan birga o'rnatiladi)
Ishga tushirish: python taxi_bot_v2.py   (index.html shu papkada turishi kerak)

SITE_URL - saytingizning ochiq https manzili (bot shu yerdan index.html ni ochadi).
"""
import asyncio, hashlib, hmac, json, logging, os, sqlite3
from urllib.parse import parse_qsl

from aiohttp import web
from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.filters import CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup,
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


# ============================== BOT (faqat start, rol, telefon, xabarlar)
class Reg(StatesGroup):
    phone = State()


@dp.message(CommandStart())
async def start(m: Message, state: FSMContext):
    await state.clear()
    await m.answer("Assalomu alaykum! 🚖 <b>Viloyatlararo taksi</b>\n\nSiz kimsiz?",
                   reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                       InlineKeyboardButton(text="🙋 Yo'lovchiman", callback_data="role:passenger"),
                       InlineKeyboardButton(text="🚕 Haydovchiman", callback_data="role:driver")]]))


@dp.callback_query(F.data.startswith("role:"))
async def choose_role(c: CallbackQuery, state: FSMContext):
    role = c.data.split(":")[1]
    ex("INSERT INTO users(tg_id, role, name) VALUES(?,?,?) "
       "ON CONFLICT(tg_id) DO UPDATE SET role=excluded.role, name=excluded.name",
       c.from_user.id, role, c.from_user.full_name)
    await c.message.edit_text("✅ " + ("Haydovchi 🚕" if role == "driver" else "Yo'lovchi 🙋"))
    if not q1("SELECT phone FROM users WHERE tg_id=?", c.from_user.id)["phone"]:
        await state.set_state(Reg.phone)
        await c.message.answer("Telefon raqamingizni yuboring:", reply_markup=ReplyKeyboardMarkup(
            keyboard=[[KeyboardButton(text="📱 Raqamni yuborish", request_contact=True)]],
            resize_keyboard=True, one_time_keyboard=True))
    else:
        await c.message.answer("Tayyor! Saytni oching 👇", reply_markup=open_kb())
    await c.answer()


@dp.message(Reg.phone, F.contact)
async def got_phone(m: Message, state: FSMContext):
    ex("UPDATE users SET phone=? WHERE tg_id=?", m.contact.phone_number, m.from_user.id)
    await state.clear()
    await m.answer("✅ Raqam saqlandi.", reply_markup=ReplyKeyboardRemove())
    await m.answer("Endi saytni oching 👇 (pastdagi menyu tugmasidan ham ochiladi)", reply_markup=open_kb())


async def notify_drivers(oid):
    o = q1("SELECT * FROM orders WHERE id=?", oid)
    rej = o["rejected"].split(",")
    for t in qa("SELECT * FROM trips WHERE active=1 AND from_r=? AND to_r=? AND seats>=?",
                o["from_r"], o["to_r"], o["people"]):
        if str(t["driver_id"]) in rej:
            continue
        try:
            await bot.send_message(t["driver_id"],
                                   f"🆕 Yangi yo'lovchi: {o['from_r']} ➜ {o['to_r']}, {o['people']} kishi",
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
        f"👥 {o['people']} kishi\n🛣 {o['from_r']} ➜ {o['to_r']}\n💬 {o['comment'] or '—'}\n\n📍 Yo'lovchi turgan joy 👇")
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
    o = q1("SELECT * FROM orders WHERE id=? AND passenger_id=? AND status IN ('new','offered','confirmed')", oid, uid)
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
    if not u or not u["role"] or (role and u["role"] != role):
        raise web.HTTPForbidden(text=json.dumps({"error": "Avval botda /start bosib rolni tanlang"}), content_type="application/json")
    return uid, u


async def api_list(req):
    uid, u = await auth(req)
    cond, args = "", []
    for key, col in (("from", "from_r"), ("to", "to_r")):
        if req.query.get(key):
            cond += f" AND {col}=?"; args.append(req.query[key])
    if u["role"] == "driver":
        rows = qa("SELECT id, people, from_r, to_r, comment, rejected FROM orders WHERE status='new'" + cond + " ORDER BY id DESC", *args)
        items = [{k: r[k] for k in ("id", "people", "from_r", "to_r", "comment")}
                 for r in rows if str(uid) not in r["rejected"].split(",")]
        mine = q1("SELECT id, car, seats, from_r, to_r, price FROM trips WHERE driver_id=? AND active=1", uid)
    else:
        rows = qa("SELECT t.id, t.car, t.seats, t.from_r, t.to_r, t.price, u.name FROM trips t "
                  "JOIN users u ON u.tg_id=t.driver_id WHERE t.active=1 AND t.seats>0" + cond + " ORDER BY t.id DESC", *args)
        items = [dict(r) for r in rows]
        mine = q1("SELECT id, people, from_r, to_r, comment, status FROM orders WHERE passenger_id=? "
                  "AND status IN ('new','offered','confirmed') ORDER BY id DESC", uid)
    return web.json_response({"role": u["role"], "name": u["name"], "regions": REGIONS,
                              "items": items, "mine": dict(mine) if mine else None})


async def api_post(req):
    uid, u = await auth(req)
    d = await req.json()
    try:
        fr, to = d["from"], d["to"]
        lat, lon = float(d["lat"]), float(d["lon"])
        assert fr in REGIONS and to in REGIONS and fr != to
    except Exception:
        return err("Ma'lumotlar to'liq emas (yo'nalish va joylashuvni tekshiring)")
    if u["role"] == "driver":
        try:
            seats, price = int(d["seats"]), int("".join(c for c in str(d["price"]) if c.isdigit()))
            car = str(d["car"]).strip()[:60]
            assert 1 <= seats <= 8 and price > 0 and car
        except Exception:
            return err("Mashina, o'rin yoki narx noto'g'ri")
        ex("UPDATE trips SET active=0 WHERE driver_id=?", uid)
        ex("INSERT INTO trips(driver_id, car, seats, from_r, to_r, lat, lon, price) VALUES(?,?,?,?,?,?,?,?)",
           uid, car, seats, fr, to, lat, lon, price)
    else:
        if q1("SELECT 1 FROM orders WHERE passenger_id=? AND status IN ('new','offered')", uid):
            return err("Sizda faol buyurtma bor. Avval uni yoping.")
        try:
            people = int(d["people"]); assert 1 <= people <= 8
        except Exception:
            return err("Odam soni noto'g'ri")
        cur = ex("INSERT INTO orders(passenger_id, people, from_r, to_r, lat, lon, comment) VALUES(?,?,?,?,?,?,?)",
                 uid, people, fr, to, lat, lon, str(d.get("comment", ""))[:300])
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
        f"🚗 Mashina: {t['car']}\n👥 Bo'sh o'rin: {t['seats']}\n🛣 {t['from_r']} ➜ {t['to_r']}\n"
        f"💵 Narx: {money(t['price'])} (1 kishi)\n📍 Hozirgi manzili: yuqoridagi lokatsiya\n\n"
        "<b>Siz shu haydovchini tanladingizmi?</b>", reply_markup=kb)
    return web.json_response({"ok": True})


async def api_close(req):
    uid, u = await auth(req)
    if u["role"] == "driver":
        ex("UPDATE trips SET active=0 WHERE driver_id=?", uid)
    else:
        o = q1("SELECT id FROM orders WHERE passenger_id=? AND status IN ('new','offered','confirmed') ORDER BY id DESC", uid)
        if o:
            await do_cancel(uid, o["id"])
    return web.json_response({"ok": True})


async def index(req):
    return web.FileResponse(os.path.join(HERE, "index.html"))


async def main():
    logging.basicConfig(level=logging.INFO)
    app = web.Application()
    app.add_routes([web.get("/", index), web.get("/api/list", api_list), web.post("/api/post", api_post),
                    web.post("/api/take", api_take), web.post("/api/close", api_close)])
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", int(os.getenv("PORT", 8080))).start()
    try:  # botning pastki menyusida sayt tugmasi
        await bot.set_chat_menu_button(menu_button=MenuButtonWebApp(text="🚖 Taksi", web_app=WebAppInfo(url=SITE_URL)))
    except Exception as e:
        logging.warning("Menyu tugmasi o'rnatilmadi (SITE_URL https bo'lishi kerak): %s", e)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
