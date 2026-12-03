"""HAZARD STUDIO — Telegram-бот. Один «баннер»: /start присылает фото Start.jpg с меню,
дальше кнопки не шлют новые сообщения, а меняют это же сообщение (фото + подпись + кнопки)."""
import asyncio, logging, os, html, re, fcntl
from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import CommandStart, Command
from aiogram.types import (Message, CallbackQuery, InlineKeyboardMarkup as KB, InlineKeyboardButton as Btn, WebAppInfo, FSInputFile,
                           InputMediaPhoto, BotCommand, BotCommandScopeChat, BotCommandScopeDefault, MenuButtonWebApp)
import core
from core import AppError, is_admin

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s %(message)s')
log = logging.getLogger('hazard.bot')
TOKEN = core.BOT_TOKEN
TOKEN_VALID = bool(re.fullmatch(r'\d{5,15}:[A-Za-z0-9_-]{20,}', TOKEN))
SITE = core.SITE_URL
bot = Bot(TOKEN if TOKEN_VALID else '123456:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghi', default=DefaultBotProperties(parse_mode='HTML'))
dp = Dispatcher()
E = html.escape
START_IMG = core.find_asset('Start')
STATUS_RU = {'active': '🟢 активен', 'expired': '⚪ истёк', 'revoked': '🔴 отозван', 'exhausted': '🟠 лимит исчерпан', 'disabled': '⏸ товар отключён'}
LINE = '━━━━━━━━━━━━━━━'

def card(title, body=''): return f'<b>{title}</b>\n{LINE}\n{body}'
def fmt_date(s): return core.parse(s).strftime('%d.%m.%Y') if s else 'бессрочно'
def who(u):
    if not u: return 'пользователь'
    if u.get('username'): return '@' + E(u['username'])
    return E(u.get('first_name') or str(u.get('telegram_id', '')))
def site_btn(text='✨ Открыть HAZARD STUDIO'):
    if SITE.startswith('https://'): return Btn(text=text, web_app=WebAppInfo(url=SITE))
    return Btn(text=text, url=SITE or 'https://t.me')
def b(text, data): return Btn(text=text, callback_data=data)
def menu_btn(): return [b('↩️ В меню', 'menu')]
def reg(u): return core.upsert_user(u.id, u.username, u.first_name, u.last_name)

# ---------- баннер: фото + подпись, которые меняются на месте ----------
_file_ids = {}   # путь к файлу → file_id в Telegram (чтобы не загружать картинку повторно)
def _media(path):
    return _file_ids.get(str(path)) or FSInputFile(path)
def _remember(path, msg):
    if path and msg and getattr(msg, 'photo', None): _file_ids[str(path)] = msg.photo[-1].file_id
def cover_path(p):
    url = p.get('cover_url') if isinstance(p, dict) else None
    if not url: return None
    f = core.COVER_DIR / url.rsplit('/', 1)[1]
    return f if f.is_file() else None

async def show(chat_id, text, kb=None, photo=None, msg: Message | None = None):
    """Показать экран. msg — сообщение-баннер, которое надо изменить (из нажатия кнопки).
    Без msg или если изменить нельзя — отправляется новый баннер. photo: путь к картинке, по умолчанию Start.jpg."""
    photo = photo or START_IMG
    text = text[:1020]
    if msg is not None:
        try:
            if photo and msg.photo:
                r = await bot.edit_message_media(chat_id=chat_id, message_id=msg.message_id,
                                                 media=InputMediaPhoto(media=_media(photo), caption=text, parse_mode='HTML'), reply_markup=kb)
                _remember(photo, r if isinstance(r, Message) else None); return msg
            if not photo and msg.text is not None:
                await bot.edit_message_text(chat_id=chat_id, message_id=msg.message_id, text=text, reply_markup=kb); return msg
        except TelegramBadRequest as e:
            if 'not modified' in str(e): return msg
            log.info('Баннер не изменён (%s), отправляю новый', e)
    if photo:
        try:
            r = await bot.send_photo(chat_id, _media(photo), caption=text, reply_markup=kb); _remember(photo, r); return r
        except TelegramBadRequest:
            _file_ids.pop(str(photo), None)
            r = await bot.send_photo(chat_id, FSInputFile(photo), caption=text, reply_markup=kb); _remember(photo, r); return r
    return await bot.send_message(chat_id, text, reply_markup=kb)

# ---------- аватарка: сохраняем фото профиля Telegram для сайта ----------
async def fetch_avatar(uid):
    try:
        ph = await bot.get_user_profile_photos(uid, limit=1)
        if not ph.total_count or not ph.photos: return
        sizes = ph.photos[0]; f = sizes[min(1, len(sizes) - 1)]   # ~320px хватает для аватарки
        tg = await bot.get_file(f.file_id); buf = await bot.download_file(tg.file_path)
        core.set_avatar(uid, buf.read())
    except Exception: log.info('Аватарку %s получить не удалось', uid)

# ---------- главное меню ----------
def menu_kb(uid):
    rows = [[site_btn()],
            [b('🛍 Каталог', 'cat:0'), b('👤 Профиль', 'profile')],
            [b('📦 Мои покупки', 'my'), b('💬 Поддержка', 'support_start')],
            [b('🔗 Вход в браузере', 'link')]]
    return KB(inline_keyboard=rows)
def home_text(uid, first_name=''):
    hi = f'Привет, {E(first_name)}! ' if first_name else ''
    role = ''
    return card('⚡ HAZARD STUDIO', f'{hi}Цифровые продукты, которые открываются прямо в браузере.\n\n'
                '🛍 Выбери товар в каталоге\n💳 Оплати переводом на Сбер\n✅ Дождись подтверждения — доступ откроется сам\n\n'
                '👤 Профиль на сайте уже создан — заходи через кнопку ниже.' + role)

@dp.message(CommandStart())
async def start(m: Message):
    reg(m.from_user); core.clear_state(m.from_user.id)
    asyncio.create_task(fetch_avatar(m.from_user.id))
    await show(m.chat.id, home_text(m.from_user.id, m.from_user.first_name), menu_kb(m.from_user.id))
@dp.callback_query(F.data == 'menu')
async def cb_menu(c: CallbackQuery):
    core.clear_state(c.from_user.id)
    await show(c.message.chat.id, home_text(c.from_user.id, c.from_user.first_name), menu_kb(c.from_user.id), msg=c.message); await c.answer()
@dp.message(Command('cancel'))
async def cancel(m: Message):
    core.clear_state(m.from_user.id); await show(m.chat.id, home_text(m.from_user.id), menu_kb(m.from_user.id))

# ---------- профиль / покупки / вход ----------
def profile_screen(u):
    reg(u); g = core.user_grants(u.id); active = sum(1 for x in g if x['status'] == 'active')
    pend = [o for o in core.list_orders(u.id, 20) if o['status'] == 'pending' and (o.get('submitted_at') or o.get('receipt_file'))]
    body = (f'👤 <b>{E(u.full_name)}</b>' + (f' · @{E(u.username)}' if u.username else '') + f'\n🆔 <code>{u.id}</code>\n\n'
            f'📦 Активных доступов: <b>{active}</b>\n⏳ Заявок на проверке: <b>{len(pend)}</b>' + ('\n🛠 Роль: администратор' if is_admin(u.id) else '') +
            '\n\nПрофиль на сайте создан автоматически, аватарка подтягивается из Telegram.')
    kb = KB(inline_keyboard=[[b('📦 Мои покупки', 'my')], [site_btn('🌐 Профиль на сайте')], menu_btn()])
    db = core.get_user(u.id) or {}
    ava = core.AVATAR_DIR / db['avatar'] if db.get('avatar') else None
    return card('👤 ПРОФИЛЬ', body), kb, (ava if ava and ava.is_file() else None)
@dp.message(Command('profile'))
async def cmd_profile(m: Message):
    t, kb, ph = profile_screen(m.from_user); await show(m.chat.id, t, kb, ph)
@dp.callback_query(F.data == 'profile')
async def cb_profile(c: CallbackQuery):
    t, kb, ph = profile_screen(c.from_user); await show(c.message.chat.id, t, kb, ph, msg=c.message); await c.answer()

def my_screen(u):
    reg(u); g = core.user_grants(u.id)
    pend = [o for o in core.list_orders(u.id, 20) if o['status'] == 'pending']
    lines = [f"• <b>{E(x['name'])}</b> — {STATUS_RU.get(x['status'], x['status'])}, до {fmt_date(x['expires_at'])}" for x in g[:15]]
    for o in pend[:5]:
        st = '⏳ ждёт подтверждения' if (o.get('submitted_at') or o.get('receipt_file')) else '💳 ожидает оплату'
        lines.append(f"• <b>{E(o['product_name'])}</b> — {st}")
    body = '\n'.join(lines) if lines else 'Пока пусто. Загляни в каталог ✨'
    rows = [[site_btn('▶️ Открыть на сайте')]] if g else [[b('🛍 Каталог', 'cat:0')]]
    for o in pend[:3]:
        if not (o.get('submitted_at') or o.get('receipt_file')): rows.append([b(f"💳 Оплатить «{o['product_name'][:20]}»", f"pay:{o['id']}")])
    return card('📦 МОИ ПОКУПКИ', body), KB(inline_keyboard=rows + [menu_btn()])
@dp.message(Command('my'))
async def cmd_my(m: Message): t, kb = my_screen(m.from_user); await show(m.chat.id, t, kb)
@dp.callback_query(F.data == 'my')
async def cb_my(c: CallbackQuery): t, kb = my_screen(c.from_user); await show(c.message.chat.id, t, kb, msg=c.message); await c.answer()

def link_text(u):
    reg(u); code = core.create_link_code(u.id)
    return card('🔗 ВХОД В БРАУЗЕРЕ', f'Одноразовый код: <code>{code}</code>\n\nОткрой {E(SITE)} в браузере, нажми «Войти» и введи код. Действует 10 минут.\n\nВнутри Telegram сайт узнаёт тебя сам.')
@dp.message(Command('link'))
async def cmd_link(m: Message): await show(m.chat.id, link_text(m.from_user), KB(inline_keyboard=[menu_btn()]))
@dp.callback_query(F.data == 'link')
async def cb_link(c: CallbackQuery): await show(c.message.chat.id, link_text(c.from_user), KB(inline_keyboard=[menu_btn()]), msg=c.message); await c.answer()

# ---------- каталог: один товар на экран, листание стрелками ----------
def catalog_screen(i):
    ps = core.list_products()
    if not ps: return card('🛍 КАТАЛОГ', 'Товаров пока нет. Загляни позже ✨'), KB(inline_keyboard=[menu_btn()]), None
    i %= len(ps); p = ps[i]
    dur = f"{p['duration_days']} дн." if p['duration_days'] else 'бессрочно'
    body = f"📦 <b>{E(p['name'])}</b>\n\n{E(p['description'] or '')[:600]}\n\n💳 <b>{p['price']} ₽</b>  ·  ⏳ {dur}"
    rows = [[b(f"🛒 Купить · {p['price']} ₽", f"buy:{p['id']}")]]
    if len(ps) > 1: rows.append([b('◀️', f'cat:{i - 1}'), b(f'{i + 1} / {len(ps)}', 'noop'), b('▶️', f'cat:{i + 1}')])
    return card('🛍 КАТАЛОГ', body), KB(inline_keyboard=rows + [menu_btn()]), cover_path(p)
@dp.message(Command('catalog'))
async def cmd_catalog(m: Message): t, kb, ph = catalog_screen(0); await show(m.chat.id, t, kb, ph)
@dp.callback_query(F.data.startswith('cat:'))
async def cb_catalog(c: CallbackQuery):
    t, kb, ph = catalog_screen(int(c.data.split(':')[1])); await show(c.message.chat.id, t, kb, ph, msg=c.message); await c.answer()
@dp.callback_query(F.data == 'noop')
async def cb_noop(c: CallbackQuery): await c.answer()

# ---------- покупка: реквизиты → «Я оплатил» → ожидание ----------
def pay_screen(o):
    s = core.get_settings(); p = core.get_product(o['product_id'], True)
    body = (f"Товар: <b>{E(p['name'] if p else '')}</b>\nСумма: <b>{o['price']} ₽</b>\n\n"
            f"Переведи ровно эту сумму:\n🏦 {E(s['pay_bank'])}\n📱 <code>{E(s['pay_phone'])}</code>\n👤 {E(s['pay_recipient'])}\n\n"
            'Обязательно отправь сюда фотографию чека (JPG/PNG). Без фото заявку отправить и получить доступ нельзя.')
    kb = KB(inline_keyboard=[[b('❌ Отменить заказ', f"ocancel:{o['id']}")], menu_btn()])
    return card('💳 ОПЛАТА', body), kb, cover_path_for_order(o)
def wait_text(o):
    return card('⏳ ЗАЯВКА ОТПРАВЛЕНА', f"Товар: <b>{E(o.get('product_name') or '')}</b> · {o['price']} ₽\n\n"
                'Подождите, пока вашу заявку примут. Администратор проверит перевод и откроет доступ — '
                'сообщение придёт сюда, в этот чат.')
def wait_kb(): return KB(inline_keyboard=[[b('📦 Мои покупки', 'my')], menu_btn()])

@dp.callback_query(F.data.startswith('buy:'))
async def cb_buy(c: CallbackQuery):
    reg(c.from_user)
    try: o = core.create_order(c.from_user.id, int(c.data.split(':')[1]), c.from_user.username or '', 'bot')
    except AppError as e: return await c.answer(e.msg, show_alert=True)
    if o.get('submitted_at') or o.get('receipt_file'):
        o = core.get_order(o['id']); await show(c.message.chat.id, wait_text(o), wait_kb(), cover_path_for_order(o), msg=c.message)
        return await c.answer('Заявка уже на проверке')
    core.set_state(c.from_user.id, 'receipt', o['id'])
    t, kb, ph = pay_screen(o); await show(c.message.chat.id, t, kb, ph, msg=c.message); await c.answer()
@dp.callback_query(F.data.startswith('pay:'))
async def cb_pay(c: CallbackQuery):
    o = core.get_order(c.data.split(':', 1)[1])
    if not o or o['user_id'] != c.from_user.id or o['status'] != 'pending': return await c.answer('Заказ уже не активен', show_alert=True)
    core.set_state(c.from_user.id, 'receipt', o['id'])
    t, kb, ph = pay_screen(o); await show(c.message.chat.id, t, kb, ph, msg=c.message); await c.answer()
def cover_path_for_order(o):
    p = core.get_product(o['product_id'], True)
    return cover_path(core.product_public(p)) if p else None
@dp.callback_query(F.data.startswith('paid:'))
async def cb_paid(c: CallbackQuery):
    oid = c.data.split(':', 1)[1]
    try: first = core.submit_order(oid, c.from_user.id)
    except AppError as e: return await c.answer(e.msg, show_alert=True)
    core.clear_state(c.from_user.id)
    o = core.get_order(oid)
    await show(c.message.chat.id, wait_text(o), wait_kb(), cover_path_for_order(o), msg=c.message)
    if first: await notify_request(oid, tell_user=False)
    await c.answer('Заявка отправлена')
@dp.callback_query(F.data.startswith('ocancel:'))
async def cb_ocancel(c: CallbackQuery):
    try: core.cancel_order(c.data.split(':', 1)[1], c.from_user.id)
    except AppError as e: return await c.answer(e.msg, show_alert=True)
    core.clear_state(c.from_user.id)
    await show(c.message.chat.id, home_text(c.from_user.id), menu_kb(c.from_user.id), msg=c.message); await c.answer('Заказ отменён')

async def handle_receipt(m: Message, oid):
    if not m.photo: return await m.answer('Нужно отправить именно фотографию чека. Документы и сообщение без фото не принимаются. Отмена: /cancel')
    f = m.photo[-1]
    if (f.file_size or 0) > 15 * 1024 * 1024: return await m.answer('Файл больше 15 МБ.')
    try:
        tg = await bot.get_file(f.file_id); buf = await bot.download_file(tg.file_path); raw = buf.read()
        ext = '.png' if raw[:4] == b'\x89PNG' else ('.webp' if raw[:4] == b'RIFF' else '.jpg')
        name = core.uuid.uuid4().hex + ext; (core.RECEIPT_DIR / name).write_bytes(raw)
        was = core.get_order(oid)
        try: core.attach_receipt(oid, m.from_user.id, name)
        except Exception: (core.RECEIPT_DIR / name).unlink(missing_ok=True); raise
    except AppError as e: return await m.answer('⚠️ ' + e.msg)
    except Exception:
        log.exception('receipt'); return await m.answer('Не удалось сохранить чек. Попробуй ещё раз.')
    core.clear_state(m.from_user.id)
    o = core.get_order(oid)
    await show(m.chat.id, wait_text(o), wait_kb(), cover_path_for_order(o))
    await notify_request(oid, tell_user=False, receipt_added=bool(was and was.get('submitted_at')))

# ---------- заявки: админам приходит карточка, пользователю — «подождите» ----------
def request_caption(o, u):
    src = 'сайт' if o.get('source') == 'site' else 'бот'
    return card('🧾 НОВАЯ ЗАЯВКА', f"Пользователь {who(u)}\nкупил товар: <b>«{E(o['product_name'])}»</b>\n\n"
                f"💳 {o['price']} ₽ · {src} · {'чек приложен' if o.get('receipt_file') else 'без чека'}\n"
                f"🆔 <code>{o['user_id']}</code>\n\n⏳ <i>ждёт, пока разрешат доступ</i>")
def review_kb(oid, has_receipt):
    rows = [[b('❌ Отклонить', f'rj:{oid}')]]
    if has_receipt: rows[0].append(b('✅ Принять', f'ap:{oid}'))
    if has_receipt: rows.append([b('🧾 Показать чек', f'rcpt:{oid}')])
    return KB(inline_keyboard=rows)
async def notify_request(oid, tell_user=True, receipt_added=False):
    o = core.get_order(oid)
    if not o or o['status'] != 'pending': return
    u = core.get_user(o['user_id']) or {}
    if tell_user:
        try: await show(o['user_id'], wait_text(o), wait_kb(), cover_path_for_order(o))
        except Exception: log.info('Пользователь %s не запускал бота', o['user_id'])
    cap = request_caption(o, u)
    if receipt_added: cap = cap.replace('🧾 НОВАЯ ЗАЯВКА', '🧾 К ЗАЯВКЕ ДОБАВЛЕН ЧЕК')
    for aid in core.ADMIN_IDS:
        try: await show(aid, cap, review_kb(oid, bool(o.get('receipt_file'))), cover_path_for_order(o))
        except Exception: log.exception('Заявка админу %s не отправлена', aid)
async def notify_request_from_site(oid): await notify_request(oid, tell_user=True)

async def notify_reviewed(r):
    uid = r['user_id']; o = core.get_order(r['id']) or r
    ph = cover_path_for_order(o)
    try:
        if r['status'] == 'approved':
            await show(uid, card('✅ ЗАЯВКА ПРИНЯТА', f"Вашу заявку приняли, заходите и пользуйтесь! 🎉\n\n📦 <b>{E(r['product_name'])}</b>\n⏳ Доступ до: {fmt_date(r.get('expires_at'))}\n\n"
                       'Продукт открывается на сайте в разделе «Профиль».'), KB(inline_keyboard=[[site_btn('▶️ Открыть и пользоваться')], menu_btn()]), ph)
        else:
            reason = r.get('reject_reason') or core.REJECT_REASONS['other']
            await show(uid, card('❌ ЗАЯВКА ОТКЛОНЕНА', f"Заявку на «{E(r['product_name'])}» не приняли.\n\n📝 Причина: <i>{E(reason)}</i>\n\n"
                       'Если деньги списались — напишите в поддержку и приложите чек, мы разберёмся. Можно оформить заказ заново.'),
                       KB(inline_keyboard=[[b('💬 Написать в поддержку', 'support_start')], [b('🔁 Оформить заново', f"buy:{r['product_id']}")], menu_btn()]), ph)
    except Exception: log.exception('Покупатель не уведомлён')

def _reviewed_caption(c: CallbackQuery, r, extra):
    o = core.get_order(r['id']); u = core.get_user(o['user_id']) or {}
    base = request_caption(o, u).replace('🧾 НОВАЯ ЗАЯВКА', '🧾 ЗАЯВКА').replace('⏳ <i>ждёт, пока разрешат доступ</i>', extra)
    return base + f'\n👮 {E(c.from_user.full_name)}'
@dp.callback_query(F.data.startswith('ap:'))
async def cb_approve(c: CallbackQuery):
    if not is_admin(c.from_user.id): return await c.answer('Нет доступа', show_alert=True)
    order = core.get_order(c.data.split(':', 1)[1])
    if not order or not order.get('receipt_file'): return await c.answer('Нельзя подтвердить без фото чека', show_alert=True)
    try: r = core.review_order(c.data.split(':', 1)[1], 'approve', c.from_user.id)
    except AppError as e: return await c.answer(e.msg, show_alert=True)
    if r.get('already_processed'): return await c.answer('Заявка уже обработана', show_alert=True)
    await notify_reviewed(r)
    await show(c.message.chat.id, _reviewed_caption(c, r, '✅ <b>Принята — доступ выдан</b>'), KB(inline_keyboard=[[b('🧾 Другие заявки', 'areq:0')]]),
               cover_path_for_order(r), msg=c.message)
    await c.answer('Принято, пользователь уведомлён')
@dp.callback_query(F.data.startswith('rj:'))
async def cb_reject_ask(c: CallbackQuery):
    if not is_admin(c.from_user.id): return await c.answer('Нет доступа', show_alert=True)
    oid = c.data.split(':', 1)[1]
    rows = [[b('💸 ' + t, f'rjr:{oid}:{k}')] for k, t in core.REJECT_REASONS.items()] + [[b('↩️ Назад', f'rjb:{oid}')]]
    try: await c.message.edit_reply_markup(reply_markup=KB(inline_keyboard=rows))
    except TelegramBadRequest: pass
    await c.answer('Выберите причину')
@dp.callback_query(F.data.startswith('rjb:'))
async def cb_reject_back(c: CallbackQuery):
    o = core.get_order(c.data.split(':', 1)[1])
    try: await c.message.edit_reply_markup(reply_markup=review_kb(o['id'], bool(o.get('receipt_file'))))
    except TelegramBadRequest: pass
    await c.answer()
@dp.callback_query(F.data.startswith('rjr:'))
async def cb_reject(c: CallbackQuery):
    if not is_admin(c.from_user.id): return await c.answer('Нет доступа', show_alert=True)
    _, oid, reason = c.data.split(':', 2)
    try: r = core.review_order(oid, 'reject', c.from_user.id, reason)
    except AppError as e: return await c.answer(e.msg, show_alert=True)
    if r.get('already_processed'): return await c.answer('Заявка уже обработана', show_alert=True)
    await notify_reviewed(r)
    await show(c.message.chat.id, _reviewed_caption(c, r, f"❌ <b>Отклонена</b>: {E(r['reject_reason'])}"), KB(inline_keyboard=[[b('🧾 Другие заявки', 'areq:0')]]),
               cover_path_for_order(r), msg=c.message)
    await c.answer('Отклонено, пользователь уведомлён')
@dp.callback_query(F.data.startswith('rcpt:'))
async def cb_receipt_show(c: CallbackQuery):
    if not is_admin(c.from_user.id): return await c.answer('Нет доступа', show_alert=True)
    o = core.get_order(c.data.split(':', 1)[1])
    if not o or not o['receipt_file']: return await c.answer('Чека нет', show_alert=True)
    p = core.RECEIPT_DIR / o['receipt_file']
    try:
        if p.suffix in ('.jpg', '.png', '.webp'): await bot.send_photo(c.message.chat.id, FSInputFile(p), caption=f"Чек к заявке {o['id']}")
        else: await bot.send_document(c.message.chat.id, FSInputFile(p), caption=f"Чек к заявке {o['id']}")
    except Exception: return await c.answer('Файл чека недоступен', show_alert=True)
    await c.answer()

# ---------- админ-панель в боте ----------
def admin_screen():
    s = core.stats()
    body = (f"👥 Пользователи: <b>{s['users']}</b>\n📦 Товары: {s['products_active']} из {s['products']}\n🟢 Активные доступы: {s['grants_active']}\n"
            f"⏳ Заявок ждут: <b>{s['requests_pending']}</b>\n✅ Принято: {s['orders_approved']} · выручка {s['revenue']} ₽")
    kb = KB(inline_keyboard=[[b(f"🧾 Заявки ({s['requests_pending']})", 'areq:0')], [b('📦 Товары', 'a_products'), b('🎁 Выдать доступ', 'a_granthelp')],
                             [site_btn('🖥 Полная админ-панель на сайте')], menu_btn()])
    return card('🛠 АДМИН-ПАНЕЛЬ', body), kb
@dp.message(Command('admin'))
@dp.message(Command('stats'))
async def cmd_admin(m: Message):
    if not is_admin(m.from_user.id): return await m.answer('Эта команда доступна только администратору.')
    reg(m.from_user); t, kb = admin_screen(); await show(m.chat.id, t, kb)
@dp.callback_query(F.data == 'admin')
async def cb_admin(c: CallbackQuery):
    if not is_admin(c.from_user.id): return await c.answer('Нет доступа', show_alert=True)
    t, kb = admin_screen(); await show(c.message.chat.id, t, kb, msg=c.message); await c.answer()
@dp.callback_query(F.data.startswith('areq:'))
async def cb_requests(c: CallbackQuery):
    if not is_admin(c.from_user.id): return await c.answer('Нет доступа', show_alert=True)
    rs = core.list_requests('pending')
    if not rs:
        await show(c.message.chat.id, card('🧾 ЗАЯВКИ', 'Новых заявок нет — всё обработано ✨'), KB(inline_keyboard=[[b('🛠 Админ-панель', 'admin')]]), msg=c.message)
        return await c.answer()
    i = int(c.data.split(':')[1]) % len(rs); r = rs[i]; o = core.get_order(r['id'])
    kb = review_kb(r['id'], r['has_receipt']).inline_keyboard
    if len(rs) > 1: kb.append([b('◀️', f'areq:{i - 1}'), b(f'{i + 1} / {len(rs)}', 'noop'), b('▶️', f'areq:{i + 1}')])
    kb.append([b('🛠 Админ-панель', 'admin')])
    await show(c.message.chat.id, request_caption(o, core.get_user(o['user_id']) or {}).replace('НОВАЯ ЗАЯВКА', 'ЗАЯВКА'), KB(inline_keyboard=kb),
               cover_path_for_order(o), msg=c.message)
    await c.answer()
@dp.callback_query(F.data == 'a_products')
async def cb_products(c: CallbackQuery):
    if not is_admin(c.from_user.id): return await c.answer('Нет доступа', show_alert=True)
    ps = core.list_products(True)
    t = '\n'.join(f"#{p['id']} {'🟢' if p['active'] else '⏸'} <b>{E(p['name'])}</b> — {p['price']} ₽" for p in ps[:25]) or 'Товаров нет.'
    await show(c.message.chat.id, card('📦 ТОВАРЫ', t + '\n\nСоздание и редактирование — на сайте во вкладке «Админ».'), KB(inline_keyboard=[[b('🛠 Админ-панель', 'admin')]]), msg=c.message)
    await c.answer()
@dp.callback_query(F.data == 'a_granthelp')
async def cb_granthelp(c: CallbackQuery):
    if not is_admin(c.from_user.id): return await c.answer('Нет доступа', show_alert=True)
    await show(c.message.chat.id, card('🎁 ВЫДАТЬ ДОСТУП', 'Команда:\n<code>/grant TELEGRAM_ID ID_ТОВАРА [ДНЕЙ] [ОТКРЫТИЙ]</code>\n0 или пусто = бессрочно / без лимита.\n\nПример: <code>/grant 123456789 2 30</code>'),
               KB(inline_keyboard=[[b('🛠 Админ-панель', 'admin')]]), msg=c.message)
    await c.answer()

async def notify_granted(uid, pid, exp):
    p = core.get_product(pid, True)
    try: await show(uid, card('🎁 ВАМ ВЫДАН ДОСТУП', f"Товар: <b>{E(p['name'] if p else '#' + str(pid))}</b>\nДо: {fmt_date(exp)}\n\nЗаходите и пользуйтесь!"),
                    KB(inline_keyboard=[[site_btn('▶️ Открыть')], menu_btn()]), cover_path(core.product_public(p)) if p else None)
    except Exception: log.info('Пользователь %s не получил уведомление (не запускал бота?)', uid)
@dp.message(Command('grant'))
async def cmd_grant(m: Message):
    if not is_admin(m.from_user.id): return await m.answer('Эта команда доступна только администратору.')
    a = (m.text or '').split()[1:]
    if len(a) < 2: return await m.answer('Формат: <code>/grant TELEGRAM_ID ID_ТОВАРА [ДНЕЙ] [ОТКРЫТИЙ]</code>')
    try:
        uid, pid = int(a[0]), int(a[1]); days = int(a[2]) if len(a) > 2 else 0; opens = int(a[3]) if len(a) > 3 else 0
        exp = core.manual_grant(uid, pid, days, opens, m.from_user.id)
    except ValueError: return await m.answer('Параметры должны быть числами.')
    except AppError as e: return await m.answer('⚠️ ' + e.msg)
    await notify_granted(uid, pid, exp)
    await m.answer(f'✅ Доступ выдан пользователю <code>{uid}</code> до: {fmt_date(exp)}')

# ---------- поддержка ----------
SUPPORT_TEXT = card('💬 ПОДДЕРЖКА', 'Напиши вопрос следующим сообщением — текст, фото, видео, голосовое или файл. Ответ менеджера придёт сюда же.')
@dp.message(Command('support'))
async def cmd_support(m: Message):
    reg(m.from_user); core.set_state(m.from_user.id, 'support'); await show(m.chat.id, SUPPORT_TEXT, KB(inline_keyboard=[menu_btn()]))
@dp.callback_query(F.data == 'support_start')
async def cb_support(c: CallbackQuery):
    reg(c.from_user); core.set_state(c.from_user.id, 'support')
    await show(c.message.chat.id, SUPPORT_TEXT, KB(inline_keyboard=[menu_btn()]), msg=c.message); await c.answer('Поддержка открыта')
@dp.callback_query(F.data.startswith('support_reply:'))
async def cb_reply(c: CallbackQuery):
    if not is_admin(c.from_user.id): return await c.answer('Нет доступа', show_alert=True)
    uid = int(c.data.split(':', 1)[1]); core.set_state(c.from_user.id, 'reply', uid)
    await c.message.reply(f'✍️ Следующее сообщение уйдёт пользователю <code>{uid}</code>. Отмена: /cancel\nМожно просто ответить (Reply) на его сообщение.'); await c.answer()

async def forward_support(m: Message):
    u = m.from_user
    head = (f"💬 <b>Обращение в поддержку</b>\n👤 {E(u.full_name)} {('@' + E(u.username)) if u.username else ''}\n🆔 <code>{u.id}</code>\n"
            '<i>Ответь (Reply) на это или следующее сообщение — ответ уйдёт пользователю.</i>')
    kb = KB(inline_keyboard=[[b('↩️ Ответить', f'support_reply:{u.id}')]])
    sent = 0
    for aid in core.ADMIN_IDS:
        if aid == u.id: continue
        try:
            h = await bot.send_message(aid, head, reply_markup=kb); core.map_support(aid, h.message_id, u.id)
            cp = await bot.copy_message(aid, m.chat.id, m.message_id); core.map_support(aid, cp.message_id, u.id)
            sent += 1
        except Exception: log.exception('Обращение админу %s не доставлено', aid)
    core.log_support(u.id, 'in', m.text or m.caption or f'[{m.content_type}]')
    await m.reply('✅ Передано менеджеру. Можешь дописать ещё или /cancel.' if sent else '⚠️ Сейчас менеджер недоступен, попробуй позже.')
async def admin_send(m: Message, target):
    try:
        await bot.copy_message(target, m.chat.id, m.message_id)
        core.log_support(target, 'out', m.text or m.caption or f'[{m.content_type}]', m.from_user.id)
        await m.reply(f'✅ Отправлено пользователю <code>{target}</code>')
    except Exception:
        log.exception('reply'); await m.reply('❌ Не доставлено: пользователь мог заблокировать бота.')

# ---------- все остальные сообщения ----------
@dp.message()
async def router(m: Message):
    if not m.from_user or m.chat.type != 'private': return
    uid = m.from_user.id
    if is_admin(uid):
        if m.reply_to_message:
            t = core.support_target(m.chat.id, m.reply_to_message.message_id)
            if t: return await admin_send(m, t)
        mode, target = core.get_state(uid)
        if mode == 'reply' and target:
            core.clear_state(uid); return await admin_send(m, int(target))
    mode, target = core.get_state(uid)
    if mode == 'receipt' and target: return await handle_receipt(m, target)
    if mode == 'support': return await forward_support(m)
    if m.photo or m.document:
        pend = [o for o in core.list_orders(uid, 5) if o['status'] == 'pending']
        if pend: return await handle_receipt(m, pend[0]['id'])
    await show(m.chat.id, home_text(uid, m.from_user.first_name), menu_kb(uid))

core.HOOKS.update({'request': notify_request_from_site, 'reviewed': notify_reviewed, 'granted': notify_granted})

async def setup_commands():
    base = [BotCommand(command='start', description='Главное меню'), BotCommand(command='catalog', description='Каталог'),
            BotCommand(command='profile', description='Профиль'), BotCommand(command='my', description='Мои покупки'),
            BotCommand(command='support', description='Поддержка'), BotCommand(command='link', description='Код входа для браузера'),
            BotCommand(command='cancel', description='Отменить действие')]
    await bot.set_my_commands(base, scope=BotCommandScopeDefault())
    # Административные команды не публикуются в меню команд; серверные проверки ролей остаются включены.
    if SITE.startswith('https://'):
        try: await bot.set_chat_menu_button(menu_button=MenuButtonWebApp(text='HAZARD', web_app=WebAppInfo(url=SITE)))
        except Exception: log.warning('Не удалось установить кнопку Mini App')

async def main():
    if not TOKEN_VALID: raise RuntimeError('Заполните BOT_TOKEN в Token.env')
    if not core.ADMIN_IDS: raise RuntimeError('Заполните ADMIN_IDS в Token.env')
    if not START_IMG: log.warning('Start.jpg не найден рядом с bot.py — меню будет без баннера')
    lock = open(core.ROOT / 'bot.polling.lock', 'w')
    try: fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError: log.error('Другой процесс уже запустил polling'); return
    me = await bot.get_me(); os.environ.setdefault('BOT_USERNAME', me.username or '')
    log.info('Бот @%s запущен, администраторы: %s', me.username, sorted(core.ADMIN_IDS))
    await bot.delete_webhook(drop_pending_updates=False)
    await setup_commands()
    await dp.start_polling(bot, close_bot_session=False)
if __name__ == '__main__': asyncio.run(main())
