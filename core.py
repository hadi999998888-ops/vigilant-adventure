"""HAZARD STUDIO — общий слой данных для сайта и бота (одна база SQLite). Покупка: перевод по реквизитам → заявка → админ принимает."""
import os, re, hmac, json, uuid, sqlite3, secrets, hashlib, logging
from pathlib import Path
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qsl
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / 'Token.env')
load_dotenv(ROOT / '.env')

BOT_TOKEN = os.getenv('BOT_TOKEN', '').strip()
OWNER_ID = int(os.getenv('OWNER_ID', '0') or 0)
ADMIN_IDS = {int(x) for x in re.split(r'[,\s]+', os.getenv('ADMIN_IDS', '')) if x.strip().isdigit()}
if OWNER_ID: ADMIN_IDS.add(OWNER_ID)
SITE_URL = (os.getenv('SITE_URL') or os.getenv('API_URL') or '').rstrip('/')
DB_PATH = Path(os.getenv('DB_PATH', str(ROOT / 'hazardstudio.sqlite3')))
UPLOAD_DIR = Path(os.getenv('UPLOAD_DIR', str(ROOT / 'uploads')))
RECEIPT_DIR = Path(os.getenv('RECEIPT_DIR', str(ROOT / 'receipts')))
COVER_DIR = UPLOAD_DIR / 'covers'
AVATAR_DIR = UPLOAD_DIR / 'avatars'
for d in (UPLOAD_DIR, RECEIPT_DIR, COVER_DIR, AVATAR_DIR): d.mkdir(parents=True, exist_ok=True)
SESSION_DAYS = int(os.getenv('SESSION_DAYS', '90') or 90)
INITDATA_MAX_AGE = int(os.getenv('INITDATA_MAX_AGE', '86400') or 86400)
log = logging.getLogger('hazard')

def find_asset(stem):
    """Ищет картинку рядом с кодом без учёта регистра: Start.jpg, start.png, LOGO.JPG ..."""
    for f in sorted(ROOT.iterdir()):
        if f.is_file() and f.stem.lower() == stem.lower() and f.suffix.lower() in ('.jpg', '.jpeg', '.png', '.webp'): return f
    return None

class AppError(Exception):
    def __init__(self, status, msg): super().__init__(msg); self.status = status; self.msg = msg

def now(): return datetime.now(timezone.utc)
def iso(dt=None): return (dt or now()).isoformat()
def parse(s):
    if not s: return None
    d = datetime.fromisoformat(s)
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
def is_admin(uid): return bool(uid) and int(uid) in ADMIN_IDS

def connect():
    c = sqlite3.connect(DB_PATH, timeout=30, isolation_level=None)
    c.row_factory = sqlite3.Row
    c.execute('PRAGMA foreign_keys=ON'); c.execute('PRAGMA busy_timeout=30000')
    return c

@contextmanager
def tx(write=True):
    c = connect()
    try:
        c.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
        yield c
        c.execute('COMMIT')
    except BaseException:
        try: c.execute('ROLLBACK')
        except Exception: pass
        raise
    finally: c.close()

def _cols(c, t): return {r['name'] for r in c.execute(f'PRAGMA table_info({t})')}
def _add(c, t, col, ddl):
    if col not in _cols(c, t): c.execute(f'ALTER TABLE {t} ADD COLUMN {col} {ddl}')

def init_db():
    """Безопасная миграция: только CREATE IF NOT EXISTS и ADD COLUMN. Старые данные не трогаются."""
    c = connect()
    try:
        c.execute('PRAGMA journal_mode=WAL')
        c.executescript('''
        CREATE TABLE IF NOT EXISTS products(id INTEGER PRIMARY KEY AUTOINCREMENT,name TEXT NOT NULL,description TEXT NOT NULL DEFAULT '',price INTEGER NOT NULL CHECK(price>=0),file TEXT NOT NULL,active INTEGER NOT NULL DEFAULT 1,created_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS orders(id TEXT PRIMARY KEY,user_id INTEGER NOT NULL,username TEXT,product_id INTEGER NOT NULL,price INTEGER NOT NULL,status TEXT NOT NULL DEFAULT 'pending',receipt_file TEXT,created_at TEXT NOT NULL,reviewed_at TEXT,reviewed_by INTEGER,FOREIGN KEY(product_id) REFERENCES products(id));
        CREATE TABLE IF NOT EXISTS grants(id INTEGER PRIMARY KEY AUTOINCREMENT,user_id INTEGER NOT NULL,product_id INTEGER NOT NULL,order_id TEXT UNIQUE,expires_at TEXT,created_at TEXT NOT NULL,created_by INTEGER,UNIQUE(user_id,product_id),FOREIGN KEY(product_id) REFERENCES products(id));
        CREATE TABLE IF NOT EXISTS link_codes(code TEXT PRIMARY KEY,user_id INTEGER NOT NULL,expires_at TEXT NOT NULL,used INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS web_sessions(token_hash TEXT PRIMARY KEY,user_id INTEGER NOT NULL,expires_at TEXT NOT NULL,created_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS users(telegram_id INTEGER PRIMARY KEY,username TEXT,first_name TEXT,last_name TEXT,created_at TEXT NOT NULL,last_seen TEXT,blocked INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS access_keys(code TEXT PRIMARY KEY,product_id INTEGER NOT NULL,duration_days INTEGER NOT NULL DEFAULT 0,max_activations INTEGER NOT NULL DEFAULT 1,activations_used INTEGER NOT NULL DEFAULT 0,expires_at TEXT,revoked INTEGER NOT NULL DEFAULT 0,note TEXT,created_at TEXT NOT NULL,created_by INTEGER,FOREIGN KEY(product_id) REFERENCES products(id));
        CREATE TABLE IF NOT EXISTS key_activations(id INTEGER PRIMARY KEY AUTOINCREMENT,code TEXT NOT NULL,user_id INTEGER NOT NULL,activated_at TEXT NOT NULL,UNIQUE(code,user_id),FOREIGN KEY(code) REFERENCES access_keys(code));
        CREATE TABLE IF NOT EXISTS view_tickets(token_hash TEXT PRIMARY KEY,user_id INTEGER NOT NULL,product_id INTEGER NOT NULL,expires_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS bot_state(user_id INTEGER PRIMARY KEY,mode TEXT NOT NULL,target TEXT,updated_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS support_map(admin_chat_id INTEGER NOT NULL,admin_message_id INTEGER NOT NULL,user_id INTEGER NOT NULL,created_at TEXT NOT NULL,PRIMARY KEY(admin_chat_id,admin_message_id));
        CREATE TABLE IF NOT EXISTS support_messages(id INTEGER PRIMARY KEY AUTOINCREMENT,user_id INTEGER NOT NULL,direction TEXT NOT NULL,admin_id INTEGER,content TEXT,created_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY,value TEXT NOT NULL);
        ''')
        _add(c, 'products', 'description', "TEXT NOT NULL DEFAULT ''")
        _add(c, 'products', 'price', 'INTEGER NOT NULL DEFAULT 120')
        _add(c, 'products', 'active', 'INTEGER NOT NULL DEFAULT 1')
        _add(c, 'products', 'cover', 'TEXT')
        _add(c, 'products', 'duration_days', 'INTEGER NOT NULL DEFAULT 0')
        _add(c, 'products', 'deleted', 'INTEGER NOT NULL DEFAULT 0')
        _add(c, 'products', 'updated_at', 'TEXT')
        _add(c, 'grants', 'max_opens', 'INTEGER NOT NULL DEFAULT 0')
        _add(c, 'grants', 'opens_used', 'INTEGER NOT NULL DEFAULT 0')
        _add(c, 'grants', 'source', "TEXT NOT NULL DEFAULT 'order'")
        _add(c, 'grants', 'key_code', 'TEXT')
        _add(c, 'grants', 'revoked', 'INTEGER NOT NULL DEFAULT 0')
        _add(c, 'grants', 'starts_at', 'TEXT')
        _add(c, 'orders', 'source', "TEXT NOT NULL DEFAULT 'bot'")
        _add(c, 'orders', 'submitted_at', 'TEXT')
        _add(c, 'orders', 'reject_reason', 'TEXT')
        _add(c, 'users', 'avatar', 'TEXT')
        _add(c, 'users', 'photo_url', 'TEXT')
        c.execute('CREATE INDEX IF NOT EXISTS idx_grants_user ON grants(user_id)')
        c.execute('CREATE INDEX IF NOT EXISTS idx_orders_user ON orders(user_id)')
        # Пользователи, которые уже были в старых таблицах, получают запись в users.
        for t in ('grants', 'orders', 'web_sessions', 'link_codes'):
            c.execute(f'INSERT OR IGNORE INTO users(telegram_id,created_at) SELECT DISTINCT user_id,? FROM {t} WHERE user_id>0', (iso(),))
    finally: c.close()

# ---------- настройки ----------
SETTING_DEFAULTS = {
    'pay_bank': lambda: os.getenv('PAY_BANK', 'Сбербанк'),
    'pay_phone': lambda: os.getenv('SBER_PHONE', ''),
    'pay_recipient': lambda: os.getenv('SBER_RECIPIENT', ''),
    'support_username': lambda: os.getenv('SUPPORT_USERNAME', '').lstrip('@'),
    'channel_username': lambda: os.getenv('CHANNEL_USERNAME', '').lstrip('@'),
    'announcement': lambda: '',
    'site_title': lambda: 'Цифровые продукты без лишних шагов',
    'site_subtitle': lambda: 'Оплати переводом, дождись подтверждения — и открывай продукты прямо в браузере.',
    'site_counter_label': lambda: 'пользователей на сайте',
    'site_counter_override': lambda: '',
    'site_counter_enabled': lambda: '1',
    'shop_open': lambda: '1',
}
def get_settings():
    with tx(False) as c: rows = {r['key']: r['value'] for r in c.execute('SELECT key,value FROM settings')}
    return {k: rows.get(k, f()) for k, f in SETTING_DEFAULTS.items()}
def update_settings(data):
    with tx() as c:
        for k, v in data.items():
            if k in SETTING_DEFAULTS and v is not None:
                c.execute('INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value', (k, str(v)[:500]))
    return get_settings()

# ---------- пользователи ----------
def upsert_user(uid, username=None, first_name=None, last_name=None, photo_url=None):
    uid = int(uid)
    if uid <= 0: raise AppError(400, 'Неверный Telegram ID')
    with tx() as c:
        c.execute('''INSERT INTO users(telegram_id,username,first_name,last_name,created_at,last_seen,photo_url) VALUES(?,?,?,?,?,?,?)
          ON CONFLICT(telegram_id) DO UPDATE SET username=COALESCE(excluded.username,users.username),
          first_name=COALESCE(excluded.first_name,users.first_name),last_name=COALESCE(excluded.last_name,users.last_name),
          photo_url=COALESCE(excluded.photo_url,users.photo_url),last_seen=excluded.last_seen''',
          (uid, (username or None), (first_name or None), (last_name or None), iso(), iso(), (photo_url or None)))
        return dict(c.execute('SELECT * FROM users WHERE telegram_id=?', (uid,)).fetchone())

def avatar_url(u):
    """Аватарка: сохранённая ботом копия, иначе ссылка из Telegram Mini App, иначе None."""
    if not u: return None
    if u.get('avatar'): return f"/media/avatars/{u['avatar']}"
    return u.get('photo_url') or None
def set_avatar(uid, raw):
    name = f'{int(uid)}_{secrets.token_hex(4)}.jpg'
    (AVATAR_DIR / name).write_bytes(raw)
    with tx() as c:
        old = c.execute('SELECT avatar FROM users WHERE telegram_id=?', (int(uid),)).fetchone()
        c.execute('UPDATE users SET avatar=? WHERE telegram_id=?', (name, int(uid)))
    if old and old['avatar'] and old['avatar'] != name: (AVATAR_DIR / old['avatar']).unlink(missing_ok=True)
    return name

def get_user(uid):
    with tx(False) as c:
        r = c.execute('SELECT * FROM users WHERE telegram_id=?', (int(uid),)).fetchone()
    return dict(r) if r else None

def verify_init_data(init_data, bot_token=None):
    """Проверка подписи Telegram WebApp initData (HMAC-SHA256). Возвращает dict user."""
    token = bot_token or BOT_TOKEN
    if not token or not init_data: raise AppError(401, 'Нет данных Telegram')
    pairs = dict(parse_qsl(init_data, keep_blank_values=True))
    got = pairs.pop('hash', '')
    dcs = '\n'.join(f'{k}={v}' for k, v in sorted(pairs.items()))
    secret = hmac.new(b'WebAppData', token.encode(), hashlib.sha256).digest()
    calc = hmac.new(secret, dcs.encode(), hashlib.sha256).hexdigest()
    if not got or not hmac.compare_digest(calc, got): raise AppError(401, 'Подпись Telegram не прошла проверку')
    try: auth_date = int(pairs.get('auth_date', '0'))
    except ValueError: auth_date = 0
    if INITDATA_MAX_AGE and now().timestamp() - auth_date > INITDATA_MAX_AGE: raise AppError(401, 'Данные Telegram устарели, перезапустите приложение')
    try: user = json.loads(pairs.get('user', '{}'))
    except ValueError: user = {}
    if not isinstance(user, dict) or not int(user.get('id') or 0): raise AppError(401, 'В данных Telegram нет пользователя')
    return user

# ---------- сессии и коды привязки ----------
def _h(t): return hashlib.sha256(t.encode()).hexdigest()
def create_session(uid):
    token = secrets.token_urlsafe(40)
    with tx() as c:
        c.execute('DELETE FROM web_sessions WHERE expires_at<?', (iso(),))
        c.execute('INSERT INTO web_sessions(token_hash,user_id,expires_at,created_at) VALUES(?,?,?,?)', (_h(token), int(uid), iso(now() + timedelta(days=SESSION_DAYS)), iso()))
    return token
def session_user(token):
    if not token: return None
    with tx(False) as c: r = c.execute('SELECT user_id,expires_at FROM web_sessions WHERE token_hash=?', (_h(token),)).fetchone()
    if not r or now() >= parse(r['expires_at']): return None
    return int(r['user_id'])
def drop_session(token):
    if token:
        with tx() as c: c.execute('DELETE FROM web_sessions WHERE token_hash=?', (_h(token),))

def create_link_code(uid):
    code = secrets.token_hex(3).upper()
    with tx() as c:
        c.execute('DELETE FROM link_codes WHERE expires_at<? OR used=1', (iso(),))
        c.execute('DELETE FROM link_codes WHERE user_id=?', (int(uid),))
        c.execute('INSERT INTO link_codes(code,user_id,expires_at) VALUES(?,?,?)', (code, int(uid), iso(now() + timedelta(minutes=10))))
    return code
def use_link_code(code):
    code = (code or '').strip().upper()
    with tx() as c:
        r = c.execute('SELECT * FROM link_codes WHERE code=? AND used=0', (code,)).fetchone()
        if not r or now() >= parse(r['expires_at']): raise AppError(400, 'Код неверный или истёк. Получите новый в боте: /link')
        c.execute('UPDATE link_codes SET used=1 WHERE code=?', (code,))
        uid = int(r['user_id'])
    upsert_user(uid)
    return uid

# ---------- товары ----------
PUBLIC_PRODUCT_COLS = 'id,name,description,price,cover,duration_days,active,created_at'
def product_public(r):
    d = {k: r[k] for k in r.keys() if k in PUBLIC_PRODUCT_COLS.split(',')}
    d['cover_url'] = f"/media/covers/{r['cover']}" if r['cover'] else None
    d.pop('cover', None)
    return d
def list_products(include_inactive=False):
    q = 'SELECT * FROM products WHERE deleted=0' + ('' if include_inactive else ' AND active=1') + ' ORDER BY id DESC'
    with tx(False) as c: rows = c.execute(q).fetchall()
    if not include_inactive: return [product_public(r) for r in rows]
    out = []
    with tx(False) as c:
        for r in rows:
            d = product_public(r); d['file'] = r['file']
            d['grants'] = c.execute('SELECT COUNT(*) FROM grants WHERE product_id=? AND revoked=0', (r['id'],)).fetchone()[0]
            out.append(d)
    return out
def get_product(pid, any_state=False):
    with tx(False) as c:
        r = c.execute('SELECT * FROM products WHERE id=? AND deleted=0' + ('' if any_state else ' AND active=1'), (int(pid),)).fetchone()
    return r

def create_product(name, description, price, duration_days, file_name, cover_name, active=True):
    with tx() as c:
        cur = c.execute('INSERT INTO products(name,description,price,file,active,created_at,cover,duration_days,updated_at) VALUES(?,?,?,?,?,?,?,?,?)',
                        (name, description, price, file_name, 1 if active else 0, iso(), cover_name, duration_days, iso()))
        return cur.lastrowid
def update_product(pid, **f):
    allowed = {k: v for k, v in f.items() if k in ('name', 'description', 'price', 'duration_days', 'active', 'file', 'cover') and v is not None}
    if not allowed: return
    with tx() as c:
        old = c.execute('SELECT * FROM products WHERE id=? AND deleted=0', (pid,)).fetchone()
        if not old: raise AppError(404, 'Товар не найден')
        sets = ','.join(f'{k}=?' for k in allowed) + ',updated_at=?'
        c.execute(f'UPDATE products SET {sets} WHERE id=?', (*allowed.values(), iso(), pid))
    return dict(old)
def delete_product(pid):
    """Удаление: товар пропадает из каталога и админки; записи о покупках сохраняются для истории."""
    with tx() as c:
        cur = c.execute('UPDATE products SET deleted=1,active=0,updated_at=? WHERE id=? AND deleted=0', (iso(), pid))
        if not cur.rowcount: raise AppError(404, 'Товар не найден')
        c.execute('UPDATE access_keys SET revoked=1 WHERE product_id=?', (pid,))

# ---------- доступы ----------
def grant_status(g):
    if g['revoked']: return 'revoked'
    if g['expires_at'] and now() >= parse(g['expires_at']): return 'expired'
    if g['max_opens'] and g['opens_used'] >= g['max_opens']: return 'exhausted'
    return 'active'
def _grant_view(r):
    d = dict(r); d['status'] = grant_status(r)
    if 'cover' in d: d['cover_url'] = f"/media/covers/{d.pop('cover')}" if r['cover'] else None
    return d

def _upsert_grant(c, uid, pid, days, max_opens, source, by, order_id=None, key_code=None):
    """Выдаёт или продлевает доступ. Если доступ ещё активен — срок прибавляется к оставшемуся."""
    cur = c.execute('SELECT * FROM grants WHERE user_id=? AND product_id=?', (uid, pid)).fetchone()
    base = now()
    if cur and grant_status(cur) == 'active' and cur['expires_at']: base = max(base, parse(cur['expires_at']))
    if days and days > 0: exp = iso(base + timedelta(days=days))
    else: exp = None
    if cur and grant_status(cur) == 'active' and cur['expires_at'] is None: exp = None  # уже бессрочный
    if cur:
        c.execute('''UPDATE grants SET expires_at=?,revoked=0,max_opens=?,opens_used=CASE WHEN ?>0 THEN 0 ELSE opens_used END,source=?,created_by=?,
                     order_id=COALESCE(?,order_id),key_code=COALESCE(?,key_code),starts_at=COALESCE(starts_at,?) WHERE id=?''',
                  (exp, max_opens or 0, max_opens or 0, source, by, order_id, key_code, iso(), cur['id']))
    else:
        c.execute('INSERT INTO grants(user_id,product_id,order_id,expires_at,created_at,created_by,max_opens,opens_used,source,key_code,revoked,starts_at) VALUES(?,?,?,?,?,?,?,0,?,?,0,?)',
                  (uid, pid, order_id, exp, iso(), by, max_opens or 0, source, key_code, iso()))
    return exp

def manual_grant(uid, pid, days, max_opens, admin_id):
    uid, pid = int(uid), int(pid)
    if uid <= 0: raise AppError(400, 'Неверный Telegram ID')
    if days < 0 or max_opens < 0: raise AppError(400, 'Значения не могут быть отрицательными')
    upsert_user(uid)
    with tx() as c:
        if not c.execute('SELECT id FROM products WHERE id=? AND deleted=0', (pid,)).fetchone(): raise AppError(404, 'Товар не найден')
        exp = _upsert_grant(c, uid, pid, days, max_opens, 'manual', admin_id)
    return exp
def revoke_grant(gid):
    with tx() as c:
        cur = c.execute('UPDATE grants SET revoked=1 WHERE id=?', (gid,))
        if not cur.rowcount: raise AppError(404, 'Доступ не найден')
def user_grants(uid):
    with tx(False) as c:
        rows = c.execute('''SELECT g.id grant_id,g.product_id,g.expires_at,g.created_at,g.starts_at,g.max_opens,g.opens_used,g.revoked,g.source,
              p.name,p.description,p.cover,p.active product_active FROM grants g JOIN products p ON p.id=g.product_id
              WHERE g.user_id=? AND p.deleted=0 ORDER BY g.id DESC''', (int(uid),)).fetchall()
    out = []
    for r in rows:
        d = _grant_view(r)
        if not r['product_active'] and d['status'] == 'active': d['status'] = 'disabled'
        out.append(d)
    return out
def all_grants(limit=500):
    with tx(False) as c:
        rows = c.execute('''SELECT g.*,p.name product_name,u.username FROM grants g JOIN products p ON p.id=g.product_id
              LEFT JOIN users u ON u.telegram_id=g.user_id ORDER BY g.id DESC LIMIT ?''', (limit,)).fetchall()
    return [_grant_view(r) for r in rows]

def open_product(uid, pid):
    """Проверяет доступ, учитывает активацию (открытие) и выдаёт временный билет на просмотр."""
    with tx() as c:
        g = c.execute('SELECT g.*,p.active,p.deleted FROM grants g JOIN products p ON p.id=g.product_id WHERE g.user_id=? AND g.product_id=?', (int(uid), int(pid))).fetchone()
        if not g or g['deleted']: raise AppError(403, 'У вас нет доступа к этому товару')
        if not g['active']: raise AppError(403, 'Товар временно отключён администратором')
        st = grant_status(g)
        if st == 'expired': raise AppError(403, 'Срок доступа истёк')
        if st == 'revoked': raise AppError(403, 'Доступ отозван')
        if st == 'exhausted': raise AppError(403, 'Лимит активаций исчерпан')
        c.execute('UPDATE grants SET opens_used=opens_used+1 WHERE id=?', (g['id'],))
        t = secrets.token_urlsafe(32)
        c.execute('DELETE FROM view_tickets WHERE expires_at<?', (iso(),))
        c.execute('INSERT INTO view_tickets(token_hash,user_id,product_id,expires_at) VALUES(?,?,?,?)', (_h(t), int(uid), int(pid), iso(now() + timedelta(minutes=30))))
    return t
def resolve_ticket(t):
    with tx(False) as c:
        r = c.execute('''SELECT v.*,p.file,p.active,p.deleted,g.revoked,g.expires_at gexp FROM view_tickets v JOIN products p ON p.id=v.product_id
                         JOIN grants g ON g.user_id=v.user_id AND g.product_id=v.product_id WHERE v.token_hash=?''', (_h(t or ''),)).fetchone()
    if not r or now() >= parse(r['expires_at']): raise AppError(403, 'Ссылка просмотра истекла. Откройте товар заново из профиля')
    if r['deleted'] or not r['active'] or r['revoked'] or (r['gexp'] and now() >= parse(r['gexp'])): raise AppError(403, 'Доступ закрыт')
    return r

# ---------- заказы ----------
def create_order(uid, pid, username='', source='bot'):
    upsert_user(uid, username or None)
    if get_settings().get('shop_open') != '1': raise AppError(403, 'Продажи временно приостановлены')
    with tx() as c:
        p = c.execute('SELECT * FROM products WHERE id=? AND active=1 AND deleted=0', (int(pid),)).fetchone()
        if not p: raise AppError(404, 'Товар не найден или недоступен')
        g = c.execute('SELECT * FROM grants WHERE user_id=? AND product_id=?', (int(uid), int(pid))).fetchone()
        if g and grant_status(g) == 'active' and g['expires_at'] is None: raise AppError(409, 'У вас уже есть бессрочный доступ к этому товару')
        o = c.execute("SELECT * FROM orders WHERE user_id=? AND product_id=? AND status='pending' ORDER BY created_at DESC", (int(uid), int(pid))).fetchone()
        if o: return dict(o) | {'reused': True}
        oid = uuid.uuid4().hex[:16]
        c.execute('INSERT INTO orders(id,user_id,username,product_id,price,status,created_at,source) VALUES(?,?,?,?,?,?,?,?)',
                  (oid, int(uid), (username or '')[:64], p['id'], p['price'], 'pending', iso(), source))
        return dict(c.execute('SELECT * FROM orders WHERE id=?', (oid,)).fetchone()) | {'reused': False}
def get_order(oid):
    with tx(False) as c:
        r = c.execute('SELECT o.*,p.name product_name FROM orders o JOIN products p ON p.id=o.product_id WHERE o.id=?', (oid,)).fetchone()
    return dict(r) if r else None
def _own_pending(c, oid, uid):
    o = c.execute('SELECT * FROM orders WHERE id=?', (oid,)).fetchone()
    if not o or int(o['user_id']) != int(uid): raise AppError(404, 'Заказ не найден')
    if o['status'] != 'pending': raise AppError(409, 'Заявка уже обработана')
    return o
def attach_receipt(oid, uid, fname):
    """Фото чека обязательно: только после загрузки заявка уходит на проверку."""
    with tx() as c:
        o = _own_pending(c, oid, uid)
        old = o['receipt_file']
        c.execute("UPDATE orders SET receipt_file=?,submitted_at=COALESCE(submitted_at,?) WHERE id=? AND status='pending'", (fname, iso(), oid))
    if old and old != fname: (RECEIPT_DIR / old).unlink(missing_ok=True)
def submit_order(oid, uid):
    """Отправка без сохранённого фото чека запрещена."""
    with tx() as c:
        o = _own_pending(c, oid, uid)
        if not o['receipt_file']:
            raise AppError(400, 'Сначала прикрепите фотографию чека')
        first = o['submitted_at'] is None
        if first: c.execute("UPDATE orders SET submitted_at=? WHERE id=? AND status='pending'", (iso(), oid))
    return first
def cancel_order(oid, uid):
    with tx() as c:
        _own_pending(c, oid, uid)
        c.execute("UPDATE orders SET status='cancelled',reviewed_at=? WHERE id=? AND status='pending'", (iso(), oid))
REJECT_REASONS = {'nopay': 'Оплата не поступила на счёт', 'sum': 'Сумма перевода не совпадает с ценой', 'receipt': 'Чек не подтверждает оплату', 'other': 'Решение администратора'}
def review_order(oid, action, admin_id, reason=None):
    if action not in ('approve', 'reject'): raise AppError(400, 'Неизвестное действие')
    reason = REJECT_REASONS.get(reason, (reason or '').strip()[:300] or None) if action == 'reject' else None
    with tx() as c:
        o = c.execute('SELECT o.*,p.duration_days,p.name product_name FROM orders o JOIN products p ON p.id=o.product_id WHERE o.id=?', (oid,)).fetchone()
        if not o: raise AppError(404, 'Заказ не найден')
        if o['status'] != 'pending': return dict(o) | {'already_processed': True}
        exp = None
        if action == 'approve':
            if not o['receipt_file']: raise AppError(400, 'Нельзя подтвердить покупку без фотографии чека')
            exp = _upsert_grant(c, o['user_id'], o['product_id'], o['duration_days'], 0, 'order', admin_id, order_id=oid)
        st = 'approved' if action == 'approve' else 'rejected'
        c.execute('UPDATE orders SET status=?,reviewed_at=?,reviewed_by=?,reject_reason=? WHERE id=?', (st, iso(), admin_id, reason, oid))
        return dict(o) | {'already_processed': False, 'status': st, 'expires_at': exp, 'reject_reason': reason}
def list_requests(status='pending', limit=200):
    """Заявки для админки: обложка товара, ник и аватарка покупателя. pending = только отправленные («Я оплатил» или чек)."""
    q = '''SELECT o.*,p.name product_name,p.cover,u.username u_username,u.first_name,u.last_name,u.avatar,u.photo_url
           FROM orders o JOIN products p ON p.id=o.product_id LEFT JOIN users u ON u.telegram_id=o.user_id'''
    if status == 'pending': q += " WHERE o.status='pending' AND o.receipt_file IS NOT NULL"
    elif status in ('approved', 'rejected'): q += f" WHERE o.status='{status}'"
    else: q += " WHERE o.status!='cancelled' AND (o.receipt_file IS NOT NULL OR o.status!='pending')"
    q += ' ORDER BY COALESCE(o.submitted_at,o.created_at) DESC LIMIT ?'
    with tx(False) as c: rows = [dict(r) for r in c.execute(q, (limit,))]
    for r in rows:
        r['cover_url'] = f"/media/covers/{r.pop('cover')}" if r.get('cover') else None
        r['username'] = r.pop('u_username') or r.get('username') or None
        r['avatar_url'] = avatar_url(r); r.pop('avatar', None); r.pop('photo_url', None)
        r['has_receipt'] = bool(r.pop('receipt_file', None))
    return rows
def list_orders(uid=None, limit=300):
    q = 'SELECT o.*,p.name product_name FROM orders o JOIN products p ON p.id=o.product_id'
    args = ()
    if uid: q += ' WHERE o.user_id=?'; args = (int(uid),)
    with tx(False) as c: return [dict(r) for r in c.execute(q + ' ORDER BY o.created_at DESC LIMIT ?', (*args, limit))]

# ---------- пользователи / статистика ----------
def list_users(q='', limit=500):
    sql = '''SELECT u.*,(SELECT COUNT(*) FROM grants g WHERE g.user_id=u.telegram_id AND g.revoked=0) grants,
             (SELECT COUNT(*) FROM orders o WHERE o.user_id=u.telegram_id) orders FROM users u'''
    args = []
    if q:
        sql += ' WHERE CAST(u.telegram_id AS TEXT) LIKE ? OR u.username LIKE ? OR u.first_name LIKE ?'; args = [f'%{q}%'] * 3
    with tx(False) as c: rows = [dict(r) for r in c.execute(sql + ' ORDER BY COALESCE(u.last_seen,u.created_at) DESC LIMIT ?', (*args, limit))]
    for r in rows: r['is_admin'] = is_admin(r['telegram_id']); r['avatar_url'] = avatar_url(r)
    return rows
def stats():
    with tx(False) as c:
        one = lambda q, *a: c.execute(q, a).fetchone()[0]
        n = iso()
        return {
            'users': one('SELECT COUNT(*) FROM users'),
            'products': one('SELECT COUNT(*) FROM products WHERE deleted=0'),
            'products_active': one('SELECT COUNT(*) FROM products WHERE deleted=0 AND active=1'),
            'grants_active': one('SELECT COUNT(*) FROM grants WHERE revoked=0 AND (expires_at IS NULL OR expires_at>?)', n),
            'orders_pending': one("SELECT COUNT(*) FROM orders WHERE status='pending'"),
            'requests_pending': one("SELECT COUNT(*) FROM orders WHERE status='pending' AND (submitted_at IS NOT NULL OR receipt_file IS NOT NULL)"),
            'orders_rejected': one("SELECT COUNT(*) FROM orders WHERE status='rejected'"),
            'orders_approved': one("SELECT COUNT(*) FROM orders WHERE status='approved'"),
            'revenue': one("SELECT COALESCE(SUM(price),0) FROM orders WHERE status='approved'"),
            'support_messages': one('SELECT COUNT(*) FROM support_messages'),
        }

# ---------- состояние бота (переживает перезапуск) ----------
def set_state(uid, mode, target=None):
    with tx() as c: c.execute('INSERT INTO bot_state(user_id,mode,target,updated_at) VALUES(?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET mode=excluded.mode,target=excluded.target,updated_at=excluded.updated_at', (int(uid), mode, None if target is None else str(target), iso()))
def get_state(uid):
    with tx(False) as c: r = c.execute('SELECT mode,target FROM bot_state WHERE user_id=?', (int(uid),)).fetchone()
    return (r['mode'], r['target']) if r else (None, None)
def clear_state(uid):
    with tx() as c: c.execute('DELETE FROM bot_state WHERE user_id=?', (int(uid),))
def map_support(admin_chat, admin_msg, uid):
    with tx() as c: c.execute('INSERT OR REPLACE INTO support_map(admin_chat_id,admin_message_id,user_id,created_at) VALUES(?,?,?,?)', (admin_chat, admin_msg, int(uid), iso()))
def support_target(admin_chat, admin_msg):
    with tx(False) as c: r = c.execute('SELECT user_id FROM support_map WHERE admin_chat_id=? AND admin_message_id=?', (admin_chat, admin_msg)).fetchone()
    return int(r['user_id']) if r else None
def log_support(uid, direction, content, admin_id=None):
    with tx() as c: c.execute('INSERT INTO support_messages(user_id,direction,admin_id,content,created_at) VALUES(?,?,?,?,?)', (int(uid), direction, admin_id, (content or '')[:4000], iso()))

# ---------- уведомления (бот регистрирует обработчики при импорте) ----------
HOOKS = {}
async def notify(name, *args, **kw):
    fn = HOOKS.get(name)
    if not fn: return
    try: await fn(*args, **kw)
    except Exception: log.exception('Уведомление %s не отправлено', name)

init_db()
