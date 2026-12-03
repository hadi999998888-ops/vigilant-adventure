"""HAZARD STUDIO — веб-сервер (FastAPI). Все права проверяются на сервере по сессии Telegram."""
import os, re, uuid, mimetypes
from pathlib import Path
from fastapi import FastAPI, Request, UploadFile, File, Form, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse, FileResponse, Response
from pydantic import BaseModel, Field
import core
from core import AppError

app = FastAPI(title='HAZARD STUDIO', version='4.0.0', docs_url=None, redoc_url=None, openapi_url=None)
COOKIE = 'hz_session'
COOKIE_SECURE = os.getenv('COOKIE_SECURE', 'auto').lower()
HTML_LIMIT = int(os.getenv('MAX_HTML_MB', '20')) * 1024 * 1024
COVER_LIMIT = int(os.getenv('MAX_COVER_MB', '5')) * 1024 * 1024
RECEIPT_LIMIT = 15 * 1024 * 1024

@app.exception_handler(AppError)
async def app_error(_, e: AppError): return JSONResponse({'detail': e.msg}, status_code=e.status)

@app.middleware('http')
async def security_headers(request: Request, call_next):
    resp = await call_next(request)
    resp.headers.setdefault('X-Content-Type-Options', 'nosniff')
    resp.headers.setdefault('Referrer-Policy', 'same-origin')
    if request.url.path.startswith('/api/'): resp.headers.setdefault('Cache-Control', 'no-store')
    return resp

# ---------- авторизация ----------
def _token(request: Request):
    t = request.cookies.get(COOKIE)
    a = request.headers.get('authorization') or ''
    if not t and a.lower().startswith('bearer '): t = a[7:].strip()
    return t
def uid_or_none(request): return core.session_user(_token(request))
def require_user(request):
    uid = uid_or_none(request)
    if not uid: raise AppError(401, 'Войдите через Telegram')
    u = core.get_user(uid)
    if u and u.get('blocked'): raise AppError(403, 'Аккаунт заблокирован')
    return uid
def require_admin(request):
    uid = require_user(request)
    if not core.is_admin(uid): raise AppError(403, 'Недостаточно прав')
    return uid
def _secure(request):
    if COOKIE_SECURE in ('1', 'true', 'yes'): return True
    if COOKIE_SECURE in ('0', 'false', 'no'): return False
    return request.url.scheme == 'https' or request.headers.get('x-forwarded-proto') == 'https'
def _login_response(request, uid):
    token = core.create_session(uid)
    resp = JSONResponse({'token': token, 'user': profile(uid)})
    resp.set_cookie(COOKIE, token, max_age=core.SESSION_DAYS * 86400, httponly=True, samesite='lax', secure=_secure(request), path='/')
    return resp
def profile(uid):
    u = core.get_user(uid) or {'telegram_id': uid}
    return {'telegram_id': uid, 'username': u.get('username'), 'first_name': u.get('first_name'), 'last_name': u.get('last_name'),
            'created_at': u.get('created_at'), 'is_admin': core.is_admin(uid), 'avatar_url': core.avatar_url(u)}

class InitDataIn(BaseModel): init_data: str = Field(min_length=10, max_length=8192)
class LinkIn(BaseModel): code: str = Field(min_length=4, max_length=12)
class OrderIn(BaseModel): product_id: int
class GrantIn(BaseModel): user_id: int; product_id: int; days: int = Field(default=0, ge=0, le=36500); max_opens: int = Field(default=0, ge=0, le=1000000)
class ReviewIn(BaseModel): action: str; reason: str | None = Field(default=None, max_length=300)
class SettingsIn(BaseModel):
    pay_bank: str | None = None; pay_phone: str | None = None; pay_recipient: str | None = None
    support_username: str | None = None; channel_username: str | None = None; announcement: str | None = None; shop_open: str | None = None
    site_title: str | None = None; site_subtitle: str | None = None; site_counter_label: str | None = None
    site_counter_override: str | None = None; site_counter_enabled: str | None = None
class BlockIn(BaseModel): blocked: bool

@app.post('/api/auth/telegram')
def auth_telegram(data: InitDataIn, request: Request):
    u = core.verify_init_data(data.init_data)
    photo = u.get('photo_url') if str(u.get('photo_url') or '').startswith('https://') else None
    core.upsert_user(u['id'], u.get('username'), u.get('first_name'), u.get('last_name'), photo)
    return _login_response(request, int(u['id']))
@app.post('/api/auth/link')
@app.post('/api/link')
def auth_link(data: LinkIn, request: Request):
    return _login_response(request, core.use_link_code(data.code))
@app.post('/api/auth/logout')
def logout(request: Request):
    core.drop_session(_token(request))
    r = JSONResponse({'ok': True}); r.delete_cookie(COOKIE, path='/'); return r

# ---------- публичное ----------
@app.get('/', response_class=HTMLResponse)
def home():
    return HTMLResponse((core.ROOT / 'index.html').read_text(encoding='utf-8'), headers={'Cache-Control': 'no-cache'})
def _img(path):
    if not path: raise HTTPException(404)
    return FileResponse(path, headers={'Cache-Control': 'public, max-age=3600'})
@app.get('/logo.jpg')
def logo(): return _img(core.find_asset('Logo'))
@app.get('/favicon.ico')
def favicon(): return _img(core.find_asset('Logo'))
@app.get('/media/avatars/{name}')
def avatar(name: str):
    if not re.fullmatch(r'\d+_[a-f0-9]{8}\.jpg', name): raise HTTPException(404)
    p = core.AVATAR_DIR / name
    if not p.is_file(): raise HTTPException(404)
    return FileResponse(p, headers={'Cache-Control': 'public, max-age=31536000, immutable'})
@app.get('/health')
def health(): return {'status': 'ok', 'service': 'hazard-studio', 'bot_configured': bool(core.BOT_TOKEN), 'admins': len(core.ADMIN_IDS)}
@app.get('/api/config')
def config():
    s = core.get_settings()
    st = core.stats()
    override = (s.get('site_counter_override') or '').strip()
    counter = int(override) if override.isdigit() else st['users']
    return {'support_username': s['support_username'], 'channel_username': s['channel_username'], 'announcement': s['announcement'],
            'site_title': s['site_title'], 'site_subtitle': s['site_subtitle'],
            'site_counter_label': s['site_counter_label'], 'site_counter': counter,
            'site_counter_enabled': s['site_counter_enabled'] == '1',
            'shop_open': s['shop_open'] == '1', 'bot_username': os.getenv('BOT_USERNAME', '').lstrip('@')}
@app.get('/api/products')
def products(): return core.list_products()
@app.get('/api/products/{pid}')
def product(pid: int):
    p = core.get_product(pid)
    if not p: raise AppError(404, 'Товар не найден')
    return core.product_public(p)
@app.get('/media/covers/{name}')
def cover(name: str):
    if not re.fullmatch(r'[a-f0-9]{32}\.(jpg|png|webp)', name): raise HTTPException(404)
    p = core.COVER_DIR / name
    if not p.is_file(): raise HTTPException(404)
    return FileResponse(p, headers={'Cache-Control': 'public, max-age=31536000, immutable'})

# ---------- пользователь ----------
@app.get('/api/me')
def me(request: Request):
    uid = require_user(request)
    return profile(uid) | {'user_id': uid, 'products': core.user_grants(uid), 'orders': core.list_orders(uid, 50)}
@app.post('/api/products/{pid}/open')
def open_product(pid: int, request: Request):
    uid = require_user(request)
    t = core.open_product(uid, pid)
    return {'url': f'/view/{t}'}
@app.get('/view/{ticket}')
def view(ticket: str):
    try: r = core.resolve_ticket(ticket)
    except AppError as e:
        return HTMLResponse(f'<!doctype html><meta charset=utf-8><body style="background:#0a0a0b;color:#ddd;font:16px system-ui;display:grid;place-items:center;height:100vh;margin:0">{e.msg}</body>', status_code=e.status)
    path = core.UPLOAD_DIR / r['file']
    if not path.is_file(): return HTMLResponse('Файл товара не найден на сервере', status_code=404)
    mt = mimetypes.guess_type(path.name)[0] or 'application/octet-stream'
    if path.suffix.lower() in ('.html', '.htm'): mt = 'text/html; charset=utf-8'
    # sandbox без allow-same-origin: продукт работает в изолированном origin и не видит cookie/сессию сайта
    return Response(path.read_bytes(), media_type=mt, headers={
        'Content-Security-Policy': "sandbox allow-scripts allow-forms allow-modals allow-popups allow-pointer-lock; frame-ancestors 'self'",
        'Cache-Control': 'no-store, private', 'X-Robots-Tag': 'noindex, nofollow', 'Content-Disposition': 'inline'})
@app.post('/api/orders')
async def new_order(data: OrderIn, request: Request):
    uid = require_user(request)
    u = core.get_user(uid) or {}
    o = core.create_order(uid, data.product_id, u.get('username') or '', 'site')
    s = core.get_settings()
    return {'order': o, 'payment': {'bank': s['pay_bank'], 'phone': s['pay_phone'], 'recipient': s['pay_recipient'], 'amount': o['price']}}
@app.post('/api/orders/{oid}/receipt')
async def site_receipt(oid: str, request: Request, file: UploadFile = File(...)):
    uid = require_user(request)
    if not (file.content_type or '').startswith('image/'):
        raise AppError(400, 'Нужно прикрепить именно фотографию чека (JPG, PNG или WEBP)')
    name = await save_receipt(file)
    try: core.attach_receipt(oid, uid, name)
    except Exception: (core.RECEIPT_DIR / name).unlink(missing_ok=True); raise
    await core.notify('request', oid)
    return {'ok': True}
@app.post('/api/orders/{oid}/submit')
async def site_submit(oid: str, request: Request):
    uid = require_user(request)
    if core.submit_order(oid, uid): await core.notify('request', oid)
    return {'ok': True}
@app.post('/api/orders/{oid}/cancel')
def site_cancel(oid: str, request: Request):
    core.cancel_order(oid, require_user(request)); return {'ok': True}

# ---------- загрузка файлов ----------
async def _read_limited(f: UploadFile, limit):
    data = await f.read(limit + 1)
    if len(data) > limit: raise AppError(413, f'Файл больше {limit // 1048576} МБ')
    if not data: raise AppError(400, 'Пустой файл')
    return data
def _write(folder: Path, ext, data):
    name = uuid.uuid4().hex + ext
    (folder / name).write_bytes(data); return name
async def save_html(f: UploadFile):
    ext = Path(f.filename or '').suffix.lower()
    if ext not in ('.html', '.htm'): raise AppError(400, 'Файл продукта должен быть .html')
    data = await _read_limited(f, HTML_LIMIT)
    try: data.decode('utf-8')
    except UnicodeDecodeError:
        try: data.decode('cp1251')
        except UnicodeDecodeError: raise AppError(400, 'HTML должен быть текстовым файлом (UTF-8)')
    return _write(core.UPLOAD_DIR, '.html', data)
def _image_ext(data):
    if data[:3] == b'\xff\xd8\xff': return '.jpg'
    if data[:8] == b'\x89PNG\r\n\x1a\n': return '.png'
    if data[:4] == b'RIFF' and data[8:12] == b'WEBP': return '.webp'
    return None
async def save_cover(f: UploadFile):
    data = await _read_limited(f, COVER_LIMIT)
    ext = _image_ext(data)
    if not ext: raise AppError(400, 'Обложка: только JPG, PNG или WEBP')
    return _write(core.COVER_DIR, ext, data)
async def save_receipt(f: UploadFile):
    data = await _read_limited(f, RECEIPT_LIMIT)
    ext = _image_ext(data)
    if not ext: raise AppError(400, 'Нужна фотография чека в формате JPG, PNG или WEBP')
    return _write(core.RECEIPT_DIR, ext, data)

# ---------- админ ----------
@app.get('/api/admin/stats')
def a_stats(request: Request): require_admin(request); return core.stats()
@app.get('/api/admin/products')
def a_products(request: Request): require_admin(request); return core.list_products(True)
def _int(v, name, lo=0, hi=10_000_000):
    try: v = int(str(v).strip())
    except Exception: raise AppError(400, f'Поле «{name}» должно быть числом')
    if not lo <= v <= hi: raise AppError(400, f'Поле «{name}» вне допустимого диапазона')
    return v
@app.post('/api/admin/products')
async def a_create(request: Request, name: str = Form(...), description: str = Form(''), price: str = Form(...), duration_days: str = Form('0'),
                   active: str = Form('1'), file: UploadFile = File(...), cover: UploadFile | None = File(None)):
    require_admin(request)
    name = name.strip()[:100]
    if not name: raise AppError(400, 'Укажите название')
    pr, dd = _int(price, 'Стоимость'), _int(duration_days, 'Срок доступа', 0, 36500)
    html_name = await save_html(file)
    cover_name = await save_cover(cover) if cover and cover.filename else None
    pid = core.create_product(name, description.strip()[:3000], pr, dd, html_name, cover_name, active in ('1', 'true', 'on'))
    return {'ok': True, 'id': pid}
@app.post('/api/admin/products/{pid}')
async def a_update(pid: int, request: Request, name: str | None = Form(None), description: str | None = Form(None), price: str | None = Form(None),
                   duration_days: str | None = Form(None), active: str | None = Form(None), file: UploadFile | None = File(None), cover: UploadFile | None = File(None)):
    require_admin(request)
    if not core.get_product(pid, True): raise AppError(404, 'Товар не найден')
    f = {}
    if name is not None:
        if not name.strip(): raise AppError(400, 'Название не может быть пустым')
        f['name'] = name.strip()[:100]
    if description is not None: f['description'] = description.strip()[:3000]
    if price not in (None, ''): f['price'] = _int(price, 'Стоимость')
    if duration_days not in (None, ''): f['duration_days'] = _int(duration_days, 'Срок доступа', 0, 36500)
    if active is not None: f['active'] = 1 if active in ('1', 'true', 'on') else 0
    if file and file.filename: f['file'] = await save_html(file)
    if cover and cover.filename: f['cover'] = await save_cover(cover)
    old = core.update_product(pid, **f)
    if old and 'cover' in f and old.get('cover'): (core.COVER_DIR / old['cover']).unlink(missing_ok=True)
    return {'ok': True}
@app.delete('/api/admin/products/{pid}')
def a_delete(pid: int, request: Request): require_admin(request); core.delete_product(pid); return {'ok': True}


@app.post('/api/admin/grant')
async def a_grant(data: GrantIn, request: Request):
    aid = require_admin(request)
    exp = core.manual_grant(data.user_id, data.product_id, data.days, data.max_opens, aid)
    await core.notify('granted', data.user_id, data.product_id, exp)
    return {'ok': True, 'expires_at': exp}
@app.get('/api/admin/grants')
def a_grants(request: Request): require_admin(request); return core.all_grants()
@app.post('/api/admin/grants/{gid}/revoke')
def a_grant_revoke(gid: int, request: Request): require_admin(request); core.revoke_grant(gid); return {'ok': True}

@app.get('/api/admin/users')
def a_users(request: Request, q: str = ''): require_admin(request); return core.list_users(q.strip()[:64])
@app.get('/api/admin/users/{uid}')
def a_user(uid: int, request: Request):
    require_admin(request)
    u = core.get_user(uid)
    if not u: raise AppError(404, 'Пользователь не найден')
    return u | {'is_admin': core.is_admin(uid), 'grants': core.user_grants(uid), 'orders': core.list_orders(uid)}
@app.post('/api/admin/users/{uid}/block')
def a_block(uid: int, data: BlockIn, request: Request):
    require_admin(request)
    if core.is_admin(uid): raise AppError(400, 'Нельзя заблокировать администратора')
    with core.tx() as c: c.execute('UPDATE users SET blocked=? WHERE telegram_id=?', (1 if data.blocked else 0, uid))
    return {'ok': True}

@app.get('/api/admin/orders')
def a_orders(request: Request): require_admin(request); return core.list_orders()
@app.get('/api/admin/requests')
def a_requests(request: Request, status: str = 'pending'): require_admin(request); return core.list_requests(status)
@app.get('/api/admin/receipt/{oid}')
def a_receipt(oid: str, request: Request):
    require_admin(request)
    o = core.get_order(oid)
    if not o or not o['receipt_file']: raise AppError(404, 'Чек не найден')
    p = core.RECEIPT_DIR / o['receipt_file']
    if not p.is_file(): raise AppError(404, 'Файл чека отсутствует')
    return FileResponse(p, headers={'Cache-Control': 'no-store', 'Content-Disposition': 'inline'})
@app.post('/api/admin/orders/{oid}/review')
async def a_review(oid: str, data: ReviewIn, request: Request):
    aid = require_admin(request)
    r = core.review_order(oid, data.action, aid, data.reason)
    if not r.get('already_processed'): await core.notify('reviewed', r)
    return r

@app.get('/api/admin/settings')
def a_settings(request: Request):
    require_admin(request)
    return core.get_settings() | {'_env': {'admin_ids': sorted(core.ADMIN_IDS), 'site_url': core.SITE_URL, 'bot_token_set': bool(core.BOT_TOKEN), 'db_path': str(core.DB_PATH)}}
@app.post('/api/admin/settings')
def a_settings_save(data: SettingsIn, request: Request): require_admin(request); return core.update_settings(data.model_dump())
