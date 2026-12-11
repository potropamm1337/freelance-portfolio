"""
Telegram-бот для прийому заявок (демо для портфоліо).

Сценарій для клієнта:
  /start → меню: «Послуги та ціни», «Розрахувати вартість», «Залишити заявку», «Контакти»
  Калькулятор: тип ремонту → площа → орієнтовна вартість і термін
  Заявка: ім'я → телефон (кнопкою «Поділитися номером» або текстом) → тип ремонту → підтвердження

Для адміністратора (ADMIN_ID):
  миттєве сповіщення про кожну нову заявку з кнопками «Взяти в роботу» / «Закрити»
  /leads   — останні 10 заявок
  /export  — усі заявки файлом CSV
  /stats   — кількість заявок за статусами

Стек: Python 3.11+, aiogram 3, SQLite (aiosqlite не потрібен: запити дуже короткі).
"""
from __future__ import annotations

import asyncio
import csv
import io
import logging
import os
import re
import sqlite3
from datetime import datetime

from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (BufferedInputFile, CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup,
                           KeyboardButton, Message, ReplyKeyboardMarkup, ReplyKeyboardRemove)


def load_env(path: str = ".env") -> None:
    """Мінімальне читання .env без зайвих залежностей."""
    if not os.path.exists(path):
        return
    for line in open(path, encoding="utf-8"):
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.strip().split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())


load_env()
BOT_TOKEN = os.getenv("BOT_TOKEN", "")
ADMIN_ID = int(os.getenv("ADMIN_ID", "0"))
DB_PATH = os.getenv("DB_PATH", "leads.db")

RATES = {"cosmetic": ("Косметичний", 2900), "capital": ("Капітальний", 6500), "design": ("Дизайнерський", 9800)}
STATUS = {"new": "🆕 нова", "work": "🔧 в роботі", "closed": "✅ закрита"}

router = Router()


# ---------- База даних ----------
def db() -> sqlite3.Connection:
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    return con


def init_db() -> None:
    with db() as con:
        con.execute("""CREATE TABLE IF NOT EXISTS leads(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created TEXT, user_id INTEGER, username TEXT,
            name TEXT, phone TEXT, kind TEXT, status TEXT DEFAULT 'new')""")


def add_lead(user_id: int, username: str | None, name: str, phone: str, kind: str) -> int:
    with db() as con:
        cur = con.execute(
            "INSERT INTO leads(created,user_id,username,name,phone,kind) VALUES(?,?,?,?,?,?)",
            (datetime.now().strftime("%Y-%m-%d %H:%M"), user_id, username or "", name, phone, kind))
        return cur.lastrowid


def set_status(lead_id: int, status: str) -> None:
    with db() as con:
        con.execute("UPDATE leads SET status=? WHERE id=?", (status, lead_id))


# ---------- Клавіатури ----------
def main_menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="💰 Послуги та ціни", callback_data="prices")],
        [InlineKeyboardButton(text="🧮 Розрахувати вартість", callback_data="calc")],
        [InlineKeyboardButton(text="📝 Залишити заявку", callback_data="lead")],
        [InlineKeyboardButton(text="📍 Контакти", callback_data="contacts")],
    ])


def kinds_kb(prefix: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"{title} · від {rate:,} грн/м²".replace(",", " "), callback_data=f"{prefix}:{key}")]
        for key, (title, rate) in RATES.items()
    ])


def back_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="⬅️ Меню", callback_data="menu")]])


def admin_kb(lead_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🔧 Взяти в роботу", callback_data=f"st:work:{lead_id}"),
        InlineKeyboardButton(text="✅ Закрити", callback_data=f"st:closed:{lead_id}"),
    ]])


# ---------- Стани ----------
class Calc(StatesGroup):
    area = State()


class Lead(StatesGroup):
    name = State()
    phone = State()
    kind = State()


# ---------- Клієнтська частина ----------
@router.message(CommandStart())
async def start(m: Message, state: FSMContext) -> None:
    await state.clear()
    await m.answer(
        f"Вітаю, {m.from_user.first_name}! 👋\n"
        "Я бот компанії <b>МайстерДім</b>: ремонт квартир під ключ у Запоріжжі.\n\n"
        "Тут можна дізнатися ціни, порахувати вартість ремонту й залишити заявку на безкоштовний замір.",
        reply_markup=main_menu())


@router.callback_query(F.data == "menu")
async def menu(c: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await c.message.edit_text("Оберіть, що вас цікавить:", reply_markup=main_menu())
    await c.answer()


@router.callback_query(F.data == "prices")
async def prices(c: CallbackQuery) -> None:
    lines = [f"• <b>{t}</b>: від {r:,} грн/м²".replace(",", " ") for t, r in RATES.values()]
    await c.message.edit_text("Ціни на роботи (без матеріалів):\n\n" + "\n".join(lines) +
                              "\n\nЗамір і кошторис безкоштовні. Гарантія 2 роки.", reply_markup=back_kb())
    await c.answer()


@router.callback_query(F.data == "contacts")
async def contacts(c: CallbackQuery) -> None:
    await c.message.edit_text("📍 Запоріжжя, працюємо по місту та області\n🕘 Пн–Сб, 9:00–19:00\n\n"
                              "Найшвидше: залиште заявку тут, і ми передзвонимо.", reply_markup=back_kb())
    await c.answer()


@router.callback_query(F.data == "calc")
async def calc_start(c: CallbackQuery) -> None:
    await c.message.edit_text("Який ремонт плануєте?", reply_markup=kinds_kb("ck"))
    await c.answer()


@router.callback_query(F.data.startswith("ck:"))
async def calc_kind(c: CallbackQuery, state: FSMContext) -> None:
    await state.update_data(kind=c.data.split(":")[1])
    await state.set_state(Calc.area)
    await c.message.edit_text("Вкажіть площу квартири в м² (наприклад, <b>54</b>):")
    await c.answer()


@router.message(Calc.area)
async def calc_area(m: Message, state: FSMContext) -> None:
    try:
        area = float(m.text.replace(",", "."))
        assert 10 <= area <= 500
    except (ValueError, AssertionError, AttributeError):
        await m.answer("Введіть число від 10 до 500, наприклад <b>54</b>.")
        return
    kind = (await state.get_data())["kind"]
    title, rate = RATES[kind]
    total = int(area * rate)
    days = round((35 if rate > 6000 else 15) + area * (0.75 if rate > 9000 else 0.45))
    await state.clear()
    total_s = f"{total:,}".replace(",", " ")
    await m.answer(
        f"🧮 <b>{title} ремонт, {area:g} м²</b>\n\n"
        f"Орієнтовна вартість робіт: <b>{total_s} грн</b>\n"
        f"Термін: близько <b>{days} днів</b>\n\nТочну ціну фіксуємо в договорі після безкоштовного заміру.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="📝 Записатися на замір", callback_data="lead")],
            [InlineKeyboardButton(text="⬅️ Меню", callback_data="menu")]]))


@router.callback_query(F.data == "lead")
async def lead_start(c: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(Lead.name)
    await c.message.answer("Як до вас звертатися?")
    await c.answer()


@router.message(Lead.name)
async def lead_name(m: Message, state: FSMContext) -> None:
    if not m.text or len(m.text.strip()) < 2:
        await m.answer("Напишіть, будь ласка, ім'я.")
        return
    await state.update_data(name=m.text.strip()[:60])
    await state.set_state(Lead.phone)
    kb = ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="📱 Поділитися номером", request_contact=True)]],
                             resize_keyboard=True, one_time_keyboard=True)
    await m.answer("Залиште номер телефону: натисніть кнопку нижче або напишіть його.", reply_markup=kb)


@router.message(Lead.phone)
async def lead_phone(m: Message, state: FSMContext) -> None:
    raw = m.contact.phone_number if m.contact else (m.text or "")
    digits = re.sub(r"\D", "", raw)
    if len(digits) == 10 and digits.startswith("0"):
        digits = "38" + digits
    if not (len(digits) == 12 and digits.startswith("380")):
        await m.answer("Схоже, номер неповний. Приклад: <b>067 123 45 67</b>")
        return
    phone = f"+{digits[:2]} ({digits[2:5]}) {digits[5:8]}-{digits[8:10]}-{digits[10:]}"
    await state.update_data(phone=phone)
    await state.set_state(Lead.kind)
    await m.answer("Дякую! ✅", reply_markup=ReplyKeyboardRemove())
    await m.answer("Який ремонт вас цікавить?", reply_markup=kinds_kb("lk"))


@router.callback_query(Lead.kind, F.data.startswith("lk:"))
async def lead_kind(c: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    data = await state.get_data()
    kind = RATES[c.data.split(":")[1]][0]
    lead_id = add_lead(c.from_user.id, c.from_user.username, data["name"], data["phone"], kind)
    await state.clear()
    await c.message.edit_text(
        f"🎉 Заявку №{lead_id} прийнято!\n\n<b>{data['name']}</b>, {data['phone']}\nРемонт: {kind}\n\n"
        "Менеджер передзвонить протягом 15 хвилин у робочий час.", reply_markup=back_kb())
    await c.answer()
    if ADMIN_ID:
        user = f"@{c.from_user.username}" if c.from_user.username else f"id {c.from_user.id}"
        await bot.send_message(
            ADMIN_ID,
            f"🔔 <b>Нова заявка №{lead_id}</b>\n\n👤 {data['name']} ({user})\n📞 {data['phone']}\n🏠 {kind}",
            reply_markup=admin_kb(lead_id))


# ---------- Адмінська частина ----------
admin = Router()
admin.message.filter(F.from_user.id == ADMIN_ID)
admin.callback_query.filter(F.from_user.id == ADMIN_ID)


@admin.callback_query(F.data.startswith("st:"))
async def change_status(c: CallbackQuery) -> None:
    _, status, lead_id = c.data.split(":")
    set_status(int(lead_id), status)
    await c.message.edit_text(c.message.html_text + f"\n\nСтатус: {STATUS[status]}",
                              reply_markup=None if status == "closed" else admin_kb(int(lead_id)))
    await c.answer("Статус оновлено")


@admin.message(Command("leads"))
async def leads(m: Message) -> None:
    with db() as con:
        rows = con.execute("SELECT * FROM leads ORDER BY id DESC LIMIT 10").fetchall()
    if not rows:
        await m.answer("Заявок поки немає.")
        return
    await m.answer("\n\n".join(
        f"<b>№{r['id']}</b> · {r['created']} · {STATUS[r['status']]}\n{r['name']}, {r['phone']}, {r['kind']}"
        for r in rows))


@admin.message(Command("stats"))
async def stats(m: Message) -> None:
    with db() as con:
        rows = con.execute("SELECT status, COUNT(*) n FROM leads GROUP BY status").fetchall()
    total = sum(r["n"] for r in rows)
    await m.answer(f"📊 Усього заявок: <b>{total}</b>\n" +
                   "\n".join(f"{STATUS[r['status']]}: {r['n']}" for r in rows))


@admin.message(Command("export"))
async def export(m: Message) -> None:
    with db() as con:
        rows = con.execute("SELECT id,created,name,phone,kind,status,username FROM leads ORDER BY id").fetchall()
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow(["№", "Дата", "Ім'я", "Телефон", "Ремонт", "Статус", "Telegram"])
    w.writerows([tuple(r) for r in rows])
    data = buf.getvalue().encode("utf-8-sig")
    await m.answer_document(BufferedInputFile(data, f"leads_{datetime.now():%Y%m%d}.csv"),
                            caption=f"Заявок: {len(rows)}")


async def main() -> None:
    from aiogram.client.default import DefaultBotProperties
    from aiogram.enums import ParseMode

    if not BOT_TOKEN:
        raise SystemExit("Вкажіть BOT_TOKEN у файлі .env (див. .env.example)")
    logging.basicConfig(level=logging.INFO)
    init_db()
    bot = Bot(BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher()
    dp.include_routers(admin, router)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
