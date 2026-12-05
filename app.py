"""
GuildBid — webapp quản lý bid vật phẩm theo ngày (mobile-first)
================================================================

Bản web của file Google Sheet "Quản lý bid": người chơi mở link trên điện
thoại, xem danh sách bid của ngày, thêm / sửa / xoá bid của chính mình.
Admin có dashboard thống kê, quản lý danh sách guild + vật phẩm, khoá ngày,
và (tuỳ chọn) đồng bộ sang Google Sheet.

    bid.xaibk.org  ->  Cloudflare Tunnel  ->  localhost:5123  (app này)

Không cần đăng nhập cho người chơi
----------------------------------
Mỗi trình duyệt được cấp một "mã thiết bị" ngẫu nhiên (cookie httpOnly
`bid_owner`). Bid lưu kèm sha256 của mã đó. Chỉ trình duyệt có đúng mã
(hoặc admin) mới sửa / xoá được bid. Người khác vẫn xem được, nhưng không
đụng vào được. Muốn dùng chung giữa 2 trình duyệt (vd. trình duyệt trong
Zalo và Chrome) thì copy mã thiết bị sang (menu "Thiết bị của tôi").

Lưu trữ
-------
SQLite ở data/bid.db (tự tạo). Google Sheet chỉ là bản sao (mirror) để
admin xem / xuất. Danh sách GuildInfo / ItemInfo có thể lấy từ Sheet.

Cấu hình: config/config.json (xem config/config.example.json). Đồng bộ
Google Sheet chỉ bật khi config có mục "google" + file service account.

Chạy:  python app.py          (mặc định 0.0.0.0:5123)
Lưu ý: chạy 1 process (không dùng nhiều worker gunicorn) vì scheduler và
sync chạy bằng thread nền trong process.
"""

import os
import re
import sys
import csv
import io
import json
import time
import hmac
import sqlite3
import secrets
import hashlib
import threading
from datetime import datetime, timedelta, date
from functools import wraps
from zoneinfo import ZoneInfo

from flask import Flask, render_template, jsonify, request, session, g, Response
from werkzeug.middleware.proxy_fix import ProxyFix


# ============================================================
# config
# ============================================================

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.environ.get('BID_CONFIG', os.path.join(BASE_DIR, 'config', 'config.json'))
DATA_DIR = os.environ.get('BID_DATA', os.path.join(BASE_DIR, 'data'))
os.makedirs(DATA_DIR, exist_ok=True)
DB_PATH = os.path.join(DATA_DIR, 'bid.db')


def _load_config():
    if not os.path.exists(CONFIG_PATH):
        return {}
    with open(CONFIG_PATH, encoding='utf-8') as f:
        return json.load(f)


CONFIG = _load_config()

APP_TITLE = CONFIG.get('app_title', 'Bid Guild')
TZ = ZoneInfo(CONFIG.get('timezone', 'Asia/Ho_Chi_Minh'))
PORT = int(os.environ.get('PORT') or CONFIG.get('port') or 5123)
ADMIN_PASSWORD = os.environ.get('ADMIN_PASSWORD') or CONFIG.get('admin_password') or ''

# Bố cục sheet ngày — giống hệt bản Apps Script để 2 bên dùng chung được
GUILD_SHEET = 'GuildInfo'      # A: Ingame Nickname, B: Zalo Name
ITEM_SHEET = 'ItemInfo'        # A: Tên vật phẩm
COLUMNS = ['Nick Ingame', 'Zalo Name', 'Tên vật phẩm']
HEADER_ROWS = 4                # 1: tiêu đề, 2-3: thông báo, 4: tên cột
FIRST_DATA_ROW = 5

MAX_NICK = 64
MAX_ZALO = 64
MAX_ITEM = 120
MAX_NOTICE = 2000


# ============================================================
# debug logging (stderr)
# ============================================================

APP_DEBUG = os.environ.get("APP_DEBUG", "1") not in ("0", "false", "False", "")
_QUIET_PATHS = {'/api/day', '/api/lists', '/api/admin/sync', '/healthz'}


def _log(*a):
    if APP_DEBUG:
        ts = datetime.now().strftime("%H:%M:%S")
        print(f"[app {ts}]", *a, file=sys.stderr, flush=True)


# ============================================================
# time helpers
# ============================================================

ISO_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')


def now_local():
    return datetime.now(TZ)


def now_iso():
    return now_local().isoformat(timespec='seconds')


def today_str(offset=0):
    return (now_local().date() + timedelta(days=offset)).isoformat()


def valid_day(d):
    if not d or not ISO_RE.match(d):
        return False
    try:
        date.fromisoformat(d)
        return True
    except ValueError:
        return False


def display_date(iso):
    y, m, d = iso.split('-')
    return f'{d}-{m}-{y}'


# ============================================================
# Flask app
# ============================================================

def _secret_key():
    k = os.environ.get('SECRET_KEY') or CONFIG.get('secret_key')
    if k:
        return k
    p = os.path.join(DATA_DIR, 'secret.key')
    if os.path.exists(p):
        with open(p) as f:
            return f.read().strip()
    k = secrets.token_hex(32)
    with open(p, 'w') as f:
        f.write(k)
    return k


app = Flask(__name__)
# Cloudflare Tunnel đứng trước: tin X-Forwarded-* để biết request là https
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
app.secret_key = _secret_key()
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE='Lax',
    SESSION_COOKIE_SECURE=bool(CONFIG.get('cookie_secure', False)),
    PERMANENT_SESSION_LIFETIME=timedelta(days=30),
)
app.json.ensure_ascii = False
ASSET_V = str(int(time.time()))


@app.before_request
def _log_request_in():
    request._t0 = time.time()
    if request.path.startswith('/api') and request.path not in _QUIET_PATHS:
        _log(f"→ {request.method} {request.full_path}")


@app.after_request
def _log_request_out(resp):
    if request.path.startswith('/api') and request.path not in _QUIET_PATHS:
        dt = (time.time() - getattr(request, '_t0', time.time())) * 1000
        _log(f"← {resp.status_code} {request.method} {request.path}  {dt:.0f}ms")
    return resp


# ============================================================
# SQLite
# ============================================================

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS members (
  nick  TEXT PRIMARY KEY COLLATE NOCASE,
  zalo  TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS items (
  name  TEXT PRIMARY KEY COLLATE NOCASE
);
CREATE TABLE IF NOT EXISTS days (
  day        TEXT PRIMARY KEY,
  notice     TEXT NOT NULL DEFAULT '',
  locked     INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS bids (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  day        TEXT NOT NULL,
  nick       TEXT NOT NULL,
  zalo       TEXT NOT NULL DEFAULT '',
  item       TEXT NOT NULL,
  owner_hash TEXT NOT NULL,
  multi      INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_bid ON bids(day, nick COLLATE NOCASE, item COLLATE NOCASE);
CREATE INDEX IF NOT EXISTS ix_bid_day ON bids(day);
CREATE TABLE IF NOT EXISTS deleted_bids (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  bid_id       INTEGER NOT NULL,
  day          TEXT NOT NULL,
  nick         TEXT NOT NULL,
  zalo         TEXT NOT NULL DEFAULT '',
  item         TEXT NOT NULL,
  multi        INTEGER NOT NULL DEFAULT 0,
  owner_hash   TEXT NOT NULL,
  created_at   TEXT NOT NULL,
  deleted_at   TEXT NOT NULL,
  deleted_by   TEXT NOT NULL,            -- 'owner' | 'admin'
  after_cutoff INTEGER NOT NULL DEFAULT 0,
  restored_at  TEXT
);
CREATE INDEX IF NOT EXISTS ix_del_day ON deleted_bids(day);
CREATE TABLE IF NOT EXISTS settings (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
"""


def connect():
    c = sqlite3.connect(DB_PATH, timeout=15, check_same_thread=False)
    c.row_factory = sqlite3.Row
    return c


def db():
    if 'db' not in g:
        g.db = connect()
    return g.db


@app.teardown_appcontext
def _close_db(exc):
    d = g.pop('db', None)
    if d is not None:
        d.close()


def init_db():
    c = connect()
    try:
        c.executescript(SCHEMA)
        # nâng cấp DB cũ: cột multi = người bid đã xác nhận "vật phẩm có nhiều món"
        cols = {r['name'] for r in c.execute('PRAGMA table_info(bids)')}
        if 'multi' not in cols:
            c.execute('ALTER TABLE bids ADD COLUMN multi INTEGER NOT NULL DEFAULT 0')
        c.commit()
    finally:
        c.close()


# ============================================================
# settings (sửa được trên trang admin; config.json chỉ là mặc định)
# ============================================================

DEFAULT_SETTINGS = {
    'auto_enabled': bool(CONFIG.get('auto_create', True)),
    'auto_hour': int(CONFIG.get('auto_create_hour', 6)),
    'precreate_tomorrow': bool(CONFIG.get('precreate_tomorrow', False)),
    'notice': str(CONFIG.get('default_notice', 'Hạn chót nhập: 20h.')),
    'max_bids_per_nick': int(CONFIG.get('max_bids_per_nick', 0)),
    # sau giờ này của chính ngày đó thì người chơi không thêm / sửa bid nữa (0 = tắt)
    'cutoff_hour': int(CONFIG.get('cutoff_hour', 21)),
}


def get_settings(conn):
    s = dict(DEFAULT_SETTINGS)
    for r in conn.execute('SELECT key, value FROM settings'):
        if r['key'] in s:
            try:
                s[r['key']] = json.loads(r['value'])
            except ValueError:
                pass
    return s


def _clean_settings(body, cur):
    s = dict(cur)
    if 'auto_enabled' in body:
        s['auto_enabled'] = bool(body['auto_enabled'])
    if 'auto_hour' in body:
        h = int(body['auto_hour'])
        if not 0 <= h <= 23:
            raise ValueError('Giờ tạo phải từ 0 đến 23.')
        s['auto_hour'] = h
    if 'precreate_tomorrow' in body:
        s['precreate_tomorrow'] = bool(body['precreate_tomorrow'])
    if 'notice' in body:
        s['notice'] = str(body['notice'])[:MAX_NOTICE]
    if 'max_bids_per_nick' in body:
        n = int(body['max_bids_per_nick'])
        if not 0 <= n <= 100:
            raise ValueError('Giới hạn bid mỗi nick phải từ 0 đến 100 (0 = không giới hạn).')
        s['max_bids_per_nick'] = n
    if 'cutoff_hour' in body:
        h = int(body['cutoff_hour'])
        if not 0 <= h <= 23:
            raise ValueError('Giờ hạn chót phải từ 1 đến 23 (0 = không có hạn chót).')
        s['cutoff_hour'] = h
    return s


def save_settings(conn, s):
    for k, v in s.items():
        conn.execute(
            """INSERT INTO settings(key, value) VALUES (?, ?)
               ON CONFLICT(key) DO UPDATE SET value = excluded.value""",
            (k, json.dumps(v, ensure_ascii=False)),
        )
    conn.commit()


# ============================================================
# danh tính không cần đăng nhập: cookie "mã thiết bị"
# ============================================================

OWNER_COOKIE = 'bid_owner'
OWNER_RE = re.compile(r'^[A-Za-z0-9_-]{20,100}$')


def _hash(tok):
    return hashlib.sha256(tok.encode('utf-8')).hexdigest()


@app.before_request
def _identify_owner():
    tok = request.cookies.get(OWNER_COOKIE) or ''
    g.new_owner = None
    if not OWNER_RE.match(tok):
        tok = secrets.token_urlsafe(24)
        g.new_owner = tok
    g.owner_token = tok
    g.owner_hash = _hash(tok)


@app.after_request
def _set_owner_cookie(resp):
    tok = getattr(g, 'set_owner', None) or getattr(g, 'new_owner', None)
    if tok:
        resp.set_cookie(OWNER_COOKIE, tok, max_age=5 * 365 * 86400,
                        httponly=True, samesite='Lax', secure=request.is_secure)
    return resp


def is_admin():
    return session.get('admin') is True


def require_admin(f):
    @wraps(f)
    def wrapper(*a, **kw):
        if not is_admin():
            return err('Cần đăng nhập admin.', 401)
        return f(*a, **kw)
    return wrapper


def err(msg, code=400):
    return jsonify({'ok': False, 'error': msg}), code


def body_json():
    return request.get_json(silent=True) or {}


# ============================================================
# domain helpers
# ============================================================

def find_member(conn, nick):
    nick = (nick or '').strip()
    if not nick:
        return None
    return conn.execute('SELECT nick, zalo FROM members WHERE nick = ?', (nick,)).fetchone()


def find_item(conn, name):
    name = (name or '').strip()
    if not name:
        return None
    return conn.execute('SELECT name FROM items WHERE name = ?', (name,)).fetchone()


def day_row(conn, d):
    return conn.execute('SELECT day, notice, locked, created_at FROM days WHERE day = ?', (d,)).fetchone()


def ensure_day(conn, d, notice=None):
    """Tạo "sheet" cho ngày d nếu chưa có. Trả về True nếu vừa tạo."""
    if day_row(conn, d):
        return False
    if notice is None:
        notice = get_settings(conn)['notice']
    conn.execute('INSERT OR IGNORE INTO days(day, notice, locked, created_at) VALUES (?, ?, 0, ?)',
                 (d, notice, now_iso()))
    conn.commit()
    SYNC.mark_dirty(d)
    _log(f"đã mở ngày {d}")
    return True


def user_days(conn):
    """Các ngày người chơi được xem: hôm nay (luôn có tab) + ngày mai nếu đã mở."""
    t0, t1 = today_str(), today_str(1)
    out = [{'date': t0, 'label': f'Hôm nay {display_date(t0)[:5]}'}]
    if day_row(conn, t1):
        out.append({'date': t1, 'label': f'Ngày mai {display_date(t1)[:5]}'})
    return out


def can_view(d):
    return is_admin() or d in (today_str(), today_str(1))


def count_nick_bids(conn, d, nick, exclude_id=None):
    q = 'SELECT COUNT(*) FROM bids WHERE day = ? AND nick = ? COLLATE NOCASE'
    p = [d, nick]
    if exclude_id is not None:
        q += ' AND id <> ?'
        p.append(exclude_id)
    return conn.execute(q, p).fetchone()[0]


def deadline_of(d, s):
    """Hạn chót bid của ngày d (datetime có múi giờ) hoặc None nếu tắt."""
    h = int(s.get('cutoff_hour') or 0)
    if not h:
        return None
    y, m, dd = map(int, d.split('-'))
    return datetime(y, m, dd, h, 0, tzinfo=TZ)


def past_cutoff(d, s):
    dl = deadline_of(d, s)
    return bool(dl and now_local() >= dl)


def cutoff_error(d, s):
    return err(f'Đã quá {int(s["cutoff_hour"]):02d}:00, hết giờ bid cho ngày {display_date(d)}.', 423)


def item_holders(conn, d, item, nick, exclude_id=None):
    """Những nick KHÁC đã bid cùng vật phẩm trong ngày d."""
    q = ('SELECT nick, zalo FROM bids WHERE day = ? AND item = ? COLLATE NOCASE '
         'AND nick <> ? COLLATE NOCASE')
    p = [d, item, nick]
    if exclude_id is not None:
        q += ' AND id <> ?'
        p.append(exclude_id)
    return [{'nick': r['nick'], 'zalo': r['zalo']} for r in conn.execute(q + ' ORDER BY id', p)]


def item_taken_response(item, holders):
    """409 + danh sách người đang giữ món: client hỏi người dùng có xác nhận "nhiều món" không."""
    who = ', '.join(f'{h["nick"]} (Zalo: @{h["zalo"] or "chưa có"})' for h in holders)
    contacts = ', '.join(f'@{h["zalo"]}' for h in holders if h['zalo'])
    msg = f'Vật phẩm "{item}" đã có người bid: {who}.'
    if contacts:
        msg += f' Hãy liên hệ Zalo {contacts} để thương lượng.'
    return jsonify({'ok': False, 'code': 'item_taken', 'error': msg,
                    'item': item, 'holders': holders, 'copies': len(holders) + 1}), 409


def replace_lists(conn, members, items):
    """Thay toàn bộ danh sách guild / vật phẩm. None = giữ nguyên danh sách đó."""
    if members is not None:
        conn.execute('DELETE FROM members')
        conn.executemany('INSERT OR IGNORE INTO members(nick, zalo) VALUES (?, ?)', members)
    if items is not None:
        conn.execute('DELETE FROM items')
        conn.executemany('INSERT OR IGNORE INTO items(name) VALUES (?)', [(i,) for i in items])
    conn.commit()


def clean_members(rows):
    out, seen = [], set()
    for r in rows:
        nick = str(r.get('nick', '') if isinstance(r, dict) else (r[0] if r else '')).strip()[:MAX_NICK]
        zalo = str(r.get('zalo', '') if isinstance(r, dict) else (r[1] if len(r) > 1 else '')).strip()[:MAX_ZALO]
        if nick and nick.lower() not in seen:
            seen.add(nick.lower())
            out.append((nick, zalo))
    return out


def clean_items(rows):
    out, seen = [], set()
    for r in rows:
        name = str(r).strip()[:MAX_ITEM]
        if name and name.lower() not in seen:
            seen.add(name.lower())
            out.append(name)
    return out


# ============================================================
# pages
# ============================================================

@app.route('/')
def index():
    return render_template('index.html', title=APP_TITLE, v=ASSET_V)


@app.route('/admin')
def admin_page():
    return render_template('admin.html', title=APP_TITLE, v=ASSET_V)


@app.route('/healthz')
def healthz():
    return jsonify({'ok': True})


# ============================================================
# public API (người chơi)
# ============================================================

@app.get('/api/lists')
def api_lists():
    conn = db()
    members = [{'nick': r['nick'], 'zalo': r['zalo']}
               for r in conn.execute('SELECT nick, zalo FROM members ORDER BY nick COLLATE NOCASE')]
    items = [r['name'] for r in conn.execute('SELECT name FROM items ORDER BY name COLLATE NOCASE')]
    s = get_settings(conn)
    return jsonify({'members': members, 'items': items,
                    'max_bids_per_nick': s['max_bids_per_nick']})


@app.get('/api/day')
def api_day():
    d = request.args.get('date') or today_str()
    if not valid_day(d):
        return err('Ngày không hợp lệ.')
    if not can_view(d):
        return err('Chỉ xem được bid hôm nay và ngày mai.', 403)
    conn = db()
    row = day_row(conn, d)
    admin = is_admin()
    s = get_settings(conn)
    locked = bool(row['locked']) if row else False
    closed = past_cutoff(d, s)
    dl = deadline_of(d, s)
    bids = []
    if row:
        for r in conn.execute('SELECT id, nick, zalo, item, owner_hash, multi, created_at, updated_at '
                              'FROM bids WHERE day = ? ORDER BY id', (d,)):
            mine = hmac.compare_digest(r['owner_hash'], g.owner_hash)
            bids.append({
                'id': r['id'], 'nick': r['nick'], 'zalo': r['zalo'], 'item': r['item'],
                'multi': bool(r['multi']),
                'created_at': r['created_at'], 'updated_at': r['updated_at'],
                'mine': mine,
                # sau hạn chót: chủ bid vẫn xoá (rút) được, nhưng không sửa được
                'can_edit': admin or (mine and not locked and not closed),
                'can_delete': admin or (mine and not locked),
            })
    # lịch sử bid đã xoá của ngày này (công khai cho mọi người cùng theo dõi)
    deleted = []
    if row:
        deleted = [dict(r) for r in conn.execute(
            'SELECT nick, zalo, item, created_at, deleted_at, deleted_by, after_cutoff '
            'FROM deleted_bids WHERE day = ? AND restored_at IS NULL ORDER BY id DESC LIMIT 200', (d,))]
    return jsonify({
        'deleted': deleted,
        'today': today_str(),
        'days': user_days(conn),
        'is_admin': admin,
        'day': {
            'date': d, 'label': display_date(d), 'exists': bool(row),
            'notice': row['notice'] if row else '',
            'locked': locked,
            'cutoff': f'{dl.hour:02d}:00' if dl else None,
            'closed_by_time': closed,
        },
        'bids': bids,
    })


@app.post('/api/bids')
def api_bid_add():
    b = body_json()
    d = (b.get('day') or today_str()).strip()
    admin = is_admin()
    if not valid_day(d):
        return err('Ngày không hợp lệ.')
    if not can_view(d):
        return err('Chỉ bid được cho hôm nay hoặc ngày mai.', 403)
    conn = db()
    day = day_row(conn, d)
    if not day:
        return err('Admin chưa mở bid cho ngày này.', 404)
    if day['locked'] and not admin:
        return err('Ngày này đã khoá, không thêm bid được nữa.', 423)
    s = get_settings(conn)
    if not admin and past_cutoff(d, s):
        return cutoff_error(d, s)
    m = find_member(conn, b.get('nick'))
    if not m:
        return err('Nick không có trong danh sách guild.')
    it = find_item(conn, b.get('item'))
    if not it:
        return err('Vật phẩm không có trong danh sách.')
    limit = s['max_bids_per_nick']
    if limit > 0 and not admin and count_nick_bids(conn, d, m['nick']) >= limit:
        return err(f'Mỗi nick chỉ được bid tối đa {limit} vật phẩm mỗi ngày.')
    if conn.execute('SELECT 1 FROM bids WHERE day = ? AND nick = ? COLLATE NOCASE AND item = ? COLLATE NOCASE',
                    (d, m['nick'], it['name'])).fetchone():
        return err(f'"{m["nick"]}" đã bid "{it["name"]}" trong ngày này rồi.', 409)
    # trùng vật phẩm với người khác: mặc định chặn, trừ khi xác nhận "món này có nhiều cái"
    holders = item_holders(conn, d, it['name'], m['nick'])
    if holders and not b.get('confirm_multi'):
        return item_taken_response(it['name'], holders)
    ts = now_iso()
    try:
        cur = conn.execute(
            'INSERT INTO bids(day, nick, zalo, item, owner_hash, multi, created_at, updated_at) '
            'VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
            (d, m['nick'], m['zalo'], it['name'], g.owner_hash, 1 if holders else 0, ts, ts))
        conn.commit()
    except sqlite3.IntegrityError:
        return err(f'"{m["nick"]}" đã bid "{it["name"]}" trong ngày này rồi.', 409)
    SYNC.mark_dirty(d)
    return jsonify({'ok': True, 'id': cur.lastrowid})


def _load_editable_bid(conn, bid_id, editing=False):
    """(row, error_response). editing=True: sửa (bị chặn sau hạn chót); False: xoá."""
    row = conn.execute('SELECT * FROM bids WHERE id = ?', (bid_id,)).fetchone()
    if not row:
        return None, err('Không tìm thấy bid.', 404)
    admin = is_admin()
    if admin:
        return row, None
    if not hmac.compare_digest(row['owner_hash'], g.owner_hash):
        return None, err('Chỉ người tạo bid (hoặc admin) mới sửa / xoá được.', 403)
    day = day_row(conn, row['day'])
    if day and day['locked']:
        return None, err('Ngày này đã khoá, không sửa / xoá được nữa.', 423)
    if row['day'] not in (today_str(), today_str(1)):
        return None, err('Chỉ sửa được bid của hôm nay và ngày mai.', 403)
    if editing:
        s = get_settings(conn)
        if past_cutoff(row['day'], s):
            return None, cutoff_error(row['day'], s)
    return row, None


@app.put('/api/bids/<int:bid_id>')
def api_bid_edit(bid_id):
    conn = db()
    row, e = _load_editable_bid(conn, bid_id, editing=True)
    if e:
        return e
    b = body_json()
    m = find_member(conn, b.get('nick', row['nick']))
    if not m:
        return err('Nick không có trong danh sách guild.')
    it = find_item(conn, b.get('item', row['item']))
    if not it:
        return err('Vật phẩm không có trong danh sách.')
    limit = get_settings(conn)['max_bids_per_nick']
    if (limit > 0 and not is_admin() and m['nick'].lower() != row['nick'].lower()
            and count_nick_bids(conn, row['day'], m['nick'], exclude_id=bid_id) >= limit):
        return err(f'Nick "{m["nick"]}" đã đủ {limit} bid trong ngày này.')
    holders = item_holders(conn, row['day'], it['name'], m['nick'], exclude_id=bid_id)
    item_changed = it['name'].lower() != row['item'].lower()
    if holders and item_changed and not b.get('confirm_multi'):
        return item_taken_response(it['name'], holders)
    multi = 1 if holders else 0
    try:
        conn.execute('UPDATE bids SET nick = ?, zalo = ?, item = ?, multi = ?, updated_at = ? WHERE id = ?',
                     (m['nick'], m['zalo'], it['name'], multi, now_iso(), bid_id))
        conn.commit()
    except sqlite3.IntegrityError:
        return err(f'"{m["nick"]}" đã bid "{it["name"]}" trong ngày này rồi.', 409)
    SYNC.mark_dirty(row['day'])
    return jsonify({'ok': True})


@app.delete('/api/bids/<int:bid_id>')
def api_bid_delete(bid_id):
    conn = db()
    row, e = _load_editable_bid(conn, bid_id)
    if e:
        return e
    # lưu lại lịch sử trước khi xoá để admin tracking / khôi phục
    conn.execute(
        'INSERT INTO deleted_bids(bid_id, day, nick, zalo, item, multi, owner_hash, created_at, '
        'deleted_at, deleted_by, after_cutoff) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
        (row['id'], row['day'], row['nick'], row['zalo'], row['item'], row['multi'], row['owner_hash'],
         row['created_at'], now_iso(), 'admin' if is_admin() else 'owner',
         1 if past_cutoff(row['day'], get_settings(conn)) else 0))
    conn.execute('DELETE FROM bids WHERE id = ?', (bid_id,))
    conn.commit()
    SYNC.mark_dirty(row['day'])
    return jsonify({'ok': True})


@app.get('/api/me')
def api_me():
    return jsonify({'key': g.owner_token, 'is_admin': is_admin()})


@app.post('/api/me/import')
def api_me_import():
    key = str(body_json().get('key', '')).strip()
    if not OWNER_RE.match(key):
        return err('Mã thiết bị không hợp lệ.')
    g.set_owner = key
    return jsonify({'ok': True})


# ============================================================
# admin API
# ============================================================

@app.get('/api/admin/me')
def api_admin_me():
    return jsonify({'is_admin': is_admin(), 'configured': bool(ADMIN_PASSWORD)})


@app.post('/api/admin/login')
def api_admin_login():
    if not ADMIN_PASSWORD:
        return err('Chưa đặt admin_password trong config/config.json.', 503)
    pw = str(body_json().get('password', ''))
    if hmac.compare_digest(pw.encode('utf-8'), ADMIN_PASSWORD.encode('utf-8')):
        session.permanent = True
        session['admin'] = True
        _log("admin đăng nhập")
        return jsonify({'ok': True})
    time.sleep(1)   # làm chậm dò mật khẩu
    return err('Sai mật khẩu.', 401)


@app.post('/api/admin/logout')
def api_admin_logout():
    session.pop('admin', None)
    return jsonify({'ok': True})


@app.get('/api/admin/days')
@require_admin
def api_admin_days():
    rows = db().execute("""
        SELECT d.day, d.notice, d.locked,
               COUNT(b.id) AS bids, COUNT(DISTINCT lower(b.nick)) AS people
        FROM days d LEFT JOIN bids b ON b.day = d.day
        GROUP BY d.day ORDER BY d.day DESC LIMIT 180
    """).fetchall()
    return jsonify({'today': today_str(), 'days': [dict(r) for r in rows]})


@app.post('/api/admin/days')
@require_admin
def api_admin_day_create():
    b = body_json()
    d = b.get('date') or today_str(int(b.get('offset', 0)))
    if not valid_day(d):
        return err('Ngày không hợp lệ.')
    created = ensure_day(db(), d)
    return jsonify({'ok': True, 'date': d, 'created': created})


@app.patch('/api/admin/days/<d>')
@require_admin
def api_admin_day_update(d):
    conn = db()
    if not day_row(conn, d):
        return err('Ngày này chưa được mở.', 404)
    b = body_json()
    if 'notice' in b:
        notice = str(b['notice'])[:MAX_NOTICE]
        conn.execute('UPDATE days SET notice = ? WHERE day = ?', (notice, d))
        if b.get('as_default'):
            s = get_settings(conn)
            s['notice'] = notice
            save_settings(conn, s)
    if 'locked' in b:
        conn.execute('UPDATE days SET locked = ? WHERE day = ?', (1 if b['locked'] else 0, d))
    conn.commit()
    SYNC.mark_dirty(d)
    return jsonify({'ok': True})


def _range_args():
    f = request.args.get('from') or '0000-01-01'
    t = request.args.get('to') or '9999-12-31'
    if f != '0000-01-01' and not valid_day(f):
        f = '0000-01-01'
    if t != '9999-12-31' and not valid_day(t):
        t = '9999-12-31'
    return f, t


@app.get('/api/admin/stats')
@require_admin
def api_admin_stats():
    conn = db()
    p = _range_args()
    where = 'WHERE day BETWEEN ? AND ?'

    breakdown = {}
    for r in conn.execute(f"""
            SELECT nick, item, COUNT(*) AS c FROM bids {where}
            GROUP BY nick COLLATE NOCASE, item COLLATE NOCASE ORDER BY c DESC, item""", p):
        breakdown.setdefault(r['nick'].lower(), []).append({'item': r['item'], 'count': r['c']})

    by_nick = [{
        'nick': r['nick'], 'zalo': r['zalo'], 'bids': r['bids'], 'days': r['days'],
        'items': breakdown.get(r['nick'].lower(), []),
    } for r in conn.execute(f"""
            SELECT nick, MAX(zalo) AS zalo, COUNT(*) AS bids, COUNT(DISTINCT day) AS days
            FROM bids {where} GROUP BY nick COLLATE NOCASE ORDER BY bids DESC, nick""", p)]

    by_item = [dict(r) for r in conn.execute(f"""
            SELECT item, COUNT(*) AS bids, COUNT(DISTINCT lower(nick)) AS people
            FROM bids {where} GROUP BY item COLLATE NOCASE ORDER BY bids DESC, item""", p)]

    by_day = [dict(r) for r in conn.execute(f"""
            SELECT day, COUNT(*) AS bids, COUNT(DISTINCT lower(nick)) AS people
            FROM bids {where} GROUP BY day ORDER BY day DESC LIMIT 60""", p)]

    tot = conn.execute(f"""
            SELECT COUNT(*) AS bids, COUNT(DISTINCT lower(nick)) AS people,
                   COUNT(DISTINCT lower(item)) AS items, COUNT(DISTINCT day) AS days
            FROM bids {where}""", p).fetchone()

    return jsonify({'totals': dict(tot), 'by_nick': by_nick, 'by_item': by_item, 'by_day': by_day})


@app.get('/api/admin/export.csv')
@require_admin
def api_admin_export():
    p = _range_args()
    buf = io.StringIO()
    buf.write('﻿')   # BOM để Excel đọc đúng tiếng Việt
    w = csv.writer(buf)
    w.writerow(['Ngày', 'Nick Ingame', 'Zalo Name', 'Tên vật phẩm', 'Thời gian tạo'])
    for r in db().execute('SELECT day, nick, zalo, item, created_at FROM bids '
                          'WHERE day BETWEEN ? AND ? ORDER BY day, id', p):
        w.writerow([display_date(r['day']), r['nick'], r['zalo'], r['item'], r['created_at']])
    return Response(buf.getvalue(), mimetype='text/csv; charset=utf-8',
                    headers={'Content-Disposition': 'attachment; filename="bids.csv"'})


@app.get('/api/admin/deleted')
@require_admin
def api_admin_deleted():
    """Lịch sử bid bị xoá, mới nhất trước. ?day=YYYY-MM-DD để lọc theo ngày bid."""
    d = request.args.get('day') or ''
    q = ('SELECT id, bid_id, day, nick, zalo, item, multi, created_at, deleted_at, deleted_by, '
         'after_cutoff, restored_at FROM deleted_bids')
    p = []
    if valid_day(d):
        q += ' WHERE day = ?'
        p.append(d)
    rows = [dict(r) for r in db().execute(q + ' ORDER BY id DESC LIMIT 500', p)]
    return jsonify({'items': rows})


@app.post('/api/admin/deleted/<int:log_id>/restore')
@require_admin
def api_admin_restore(log_id):
    """Khôi phục bid đã xoá (giữ nguyên người tạo, nên chủ cũ vẫn sửa / xoá được)."""
    conn = db()
    r = conn.execute('SELECT * FROM deleted_bids WHERE id = ?', (log_id,)).fetchone()
    if not r:
        return err('Không tìm thấy bản ghi.', 404)
    if r['restored_at']:
        return err('Bid này đã được khôi phục rồi.', 409)
    if not day_row(conn, r['day']):
        return err('Ngày của bid này chưa được mở.', 409)
    try:
        conn.execute(
            'INSERT INTO bids(day, nick, zalo, item, owner_hash, multi, created_at, updated_at) '
            'VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
            (r['day'], r['nick'], r['zalo'], r['item'], r['owner_hash'], r['multi'],
             r['created_at'], now_iso()))
    except sqlite3.IntegrityError:
        return err(f'"{r["nick"]}" đã có bid "{r["item"]}" trong ngày này, không khôi phục được.', 409)
    conn.execute('UPDATE deleted_bids SET restored_at = ? WHERE id = ?', (now_iso(), log_id))
    conn.commit()
    SYNC.mark_dirty(r['day'])
    return jsonify({'ok': True})


@app.get('/api/admin/settings')
@require_admin
def api_admin_settings_get():
    return jsonify(get_settings(db()))


@app.put('/api/admin/settings')
@require_admin
def api_admin_settings_put():
    conn = db()
    try:
        s = _clean_settings(body_json(), get_settings(conn))
    except (ValueError, TypeError) as e:
        return err(str(e))
    save_settings(conn, s)
    return jsonify({'ok': True, 'settings': s})


@app.get('/api/admin/lists')
@require_admin
def api_admin_lists_get():
    conn = db()
    return jsonify({
        'members': [dict(r) for r in conn.execute('SELECT nick, zalo FROM members ORDER BY nick COLLATE NOCASE')],
        'items': [r['name'] for r in conn.execute('SELECT name FROM items ORDER BY name COLLATE NOCASE')],
        'from_sheet': SYNC.lists_from_sheet,
    })


@app.put('/api/admin/lists')
@require_admin
def api_admin_lists_put():
    if SYNC.lists_from_sheet:
        return err('Danh sách đang lấy từ Google Sheet: hãy sửa trong sheet GuildInfo / ItemInfo.', 409)
    b = body_json()
    members = clean_members(b['members']) if isinstance(b.get('members'), list) else None
    items = clean_items(b['items']) if isinstance(b.get('items'), list) else None
    replace_lists(db(), members, items)
    SYNC.mark_lists_dirty()
    return jsonify({'ok': True,
                    'members': len(members) if members is not None else None,
                    'items': len(items) if items is not None else None})


@app.get('/api/admin/sync')
@require_admin
def api_admin_sync_status():
    return jsonify(SYNC.public_status())


@app.post('/api/admin/sync')
@require_admin
def api_admin_sync_now():
    if not SYNC.enabled:
        return err(SYNC.status['reason'] or 'Chưa bật đồng bộ Google Sheet.', 409)
    since = today_str(-7)
    days = [r['day'] for r in db().execute('SELECT day FROM days WHERE day >= ?', (since,))]
    SYNC.trigger(days=days)
    return jsonify({'ok': True, 'status': SYNC.public_status()})


@app.errorhandler(404)
def _not_found(e):
    if request.path.startswith('/api/'):
        return err('Không tìm thấy.', 404)
    return e


# ============================================================
# Google Sheet sync (tuỳ chọn)
# ============================================================
#
# Đồng bộ MỘT CHIỀU: web → Google Sheet. Web là dữ liệu gốc, Sheet chỉ là bản
# sao để xem / xuất. App không bao giờ đọc dữ liệu từ Sheet về web.
#
#   - Sheet ngày (tên dd-MM-yyyy, cùng bố cục bản Apps Script): mỗi khi có thay
#     đổi, sau vài giây app ghi lại toàn bộ vùng A5:C của sheet ngày đó.
#   - GuildInfo / ItemInfo: ghi đè từ danh sách trên trang admin mỗi khi admin
#     lưu danh sách (và 1 lần khi app khởi động).

def _rgb(hexstr):
    h = hexstr.lstrip('#')
    return {'red': int(h[0:2], 16) / 255, 'green': int(h[2:4], 16) / 255, 'blue': int(h[4:6], 16) / 255}


class SheetSync:
    def __init__(self, cfg):
        self.cfg = cfg if isinstance(cfg, dict) else {}
        cred = self.cfg.get('service_account_file', 'config/service_account.json')
        self.cred_path = cred if os.path.isabs(cred) else os.path.join(BASE_DIR, cred)
        self.spreadsheet_id = str(self.cfg.get('spreadsheet_id', '')).strip()
        self.lists_source = 'web'   # một chiều: danh sách luôn sửa trên web
        self.debounce = max(3, int(self.cfg.get('push_debounce_seconds', 10)))

        reason = None
        if not self.cfg:
            reason = 'Chưa cấu hình mục "google" trong config/config.json.'
        elif self.cfg.get('enabled', True) is False:
            reason = 'Đồng bộ đang tắt (google.enabled = false).'
        elif not self.spreadsheet_id:
            reason = 'Thiếu google.spreadsheet_id.'
        elif not os.path.exists(self.cred_path):
            reason = f'Không thấy file service account: {self.cred_path}'
        else:
            try:
                import gspread  # noqa: F401
            except ImportError:
                reason = 'Chưa cài thư viện gspread (pip install gspread).'
        self.enabled = reason is None

        self._lock = threading.Lock()
        self._event = threading.Event()
        self._dirty_days = set()
        self._lists_dirty = True    # ghi GuildInfo / ItemInfo 1 lần khi khởi động
        self._sh = None
        self.status = {
            'enabled': self.enabled, 'reason': reason, 'lists_source': self.lists_source,
            'running': False, 'last_push': None,
            'last_error': None, 'last_error_at': None, 'warning': None,
        }

    # ---- API cho phần còn lại của app ----

    @property
    def lists_from_sheet(self):
        return False    # không bao giờ lấy danh sách từ Sheet

    def public_status(self):
        with self._lock:
            st = dict(self.status)
            st['pending_days'] = sorted(self._dirty_days)
        return st

    def mark_dirty(self, d):
        if not self.enabled:
            return
        with self._lock:
            self._dirty_days.add(d)
        self._event.set()

    def mark_lists_dirty(self):
        if not self.enabled:
            return
        with self._lock:
            self._lists_dirty = True
        self._event.set()

    def trigger(self, days=()):
        """Ghi lại các ngày được chỉ định + danh sách guild / vật phẩm xuống Sheet."""
        if not self.enabled:
            return
        with self._lock:
            self._dirty_days.update(days)
            self._lists_dirty = True
        self._event.set()

    # ---- vòng lặp nền ----

    def _sheet(self):
        if self._sh is None:
            import gspread
            gc = gspread.service_account(filename=self.cred_path)
            self._sh = gc.open_by_key(self.spreadsheet_id)
        return self._sh

    def loop(self):
        _log(f"[sync] bật đồng bộ web → Google Sheet {self.spreadsheet_id}")
        c = connect()
        try:
            for d in (today_str(), today_str(1)):
                if day_row(c, d):
                    self._dirty_days.add(d)
        finally:
            c.close()
        self._event.set()
        while True:
            self._event.wait(timeout=self.debounce)
            self._event.clear()
            time.sleep(2)   # gom các thay đổi liên tiếp thành 1 lần ghi
            with self._lock:
                days = self._dirty_days
                self._dirty_days = set()
                lists = self._lists_dirty
                self._lists_dirty = False
            if not (days or lists):
                continue
            self.status['running'] = True
            try:
                if lists:
                    self._push_lists()
                for d in sorted(days):
                    self._push_day(d)
                self.status['last_push'] = now_iso()
                self.status['last_error'] = None
            except Exception as e:   # mạng / quota / quyền: giữ lại để thử lại sau
                _log(f"[sync] lỗi: {e!r}")
                self.status['last_error'] = str(e)[:300]
                self.status['last_error_at'] = now_iso()
                self._sh = None
                with self._lock:
                    self._dirty_days |= days
                    self._lists_dirty = self._lists_dirty or lists
                self._event.set()
                time.sleep(30)
            finally:
                self.status['running'] = False

    # ---- ghi danh sách ----

    def _push_lists(self):
        import gspread
        sh = self._sheet()
        c = connect()
        try:
            members = [[r['nick'], r['zalo']] for r in c.execute('SELECT nick, zalo FROM members ORDER BY nick COLLATE NOCASE')]
            items = [[r['name']] for r in c.execute('SELECT name FROM items ORDER BY name COLLATE NOCASE')]
        finally:
            c.close()
        for title, header, rows in ((GUILD_SHEET, ['Ingame Nickname', 'Zalo Name'], members),
                                    (ITEM_SHEET, ['Tên vật phẩm'], items)):
            try:
                ws = sh.worksheet(title)
            except gspread.WorksheetNotFound:
                ws = sh.add_worksheet(title=title, rows=max(100, len(rows) + 20), cols=len(header))
            ws.clear()
            ws.update(range_name='A1', values=[header] + rows)
            try:
                ws.format(f'A1:{chr(64 + len(header))}1',
                          {'textFormat': {'bold': True}, 'backgroundColor': _rgb('#d9e1f2')})
                ws.freeze(rows=1)
            except Exception:
                pass

    # ---- ghi sheet ngày ----

    def _push_day(self, d):
        import gspread
        c = connect()
        try:
            day = day_row(c, d)
            rows = [[r['nick'], r['zalo'], r['item']]
                    for r in c.execute('SELECT nick, zalo, item FROM bids WHERE day = ? ORDER BY id', (d,))]
        finally:
            c.close()
        if not day:
            return
        sh = self._sheet()
        title = display_date(d)
        try:
            ws = sh.worksheet(title)
            created = False
        except gspread.WorksheetNotFound:
            ws = sh.add_worksheet(title=title, rows=max(200, len(rows) + 50), cols=3, index=0)
            created = True
            self._format_new_day(ws, title, day['notice'])
        if not created:
            try:   # header có thể đang bị khoá (protected) bởi bản Apps Script → bỏ qua
                ws.update(range_name='A2', values=[[day['notice']]])
            except Exception:
                pass
        need = HEADER_ROWS + len(rows) + 20
        if ws.row_count < need:
            ws.add_rows(need - ws.row_count)
        ws.batch_clear([f'A{FIRST_DATA_ROW}:C'])
        if rows:
            ws.update(range_name=f'A{FIRST_DATA_ROW}:C{FIRST_DATA_ROW + len(rows) - 1}', values=rows)
        _log(f"[sync] đã ghi sheet {title} ({len(rows)} bid)")

    def _format_new_day(self, ws, title, notice):
        ws.update(range_name='A1:C4', values=[
            [f'DANH SÁCH BID NGÀY {title}', '', ''],
            [notice, '', ''],
            ['', '', ''],
            COLUMNS,
        ])
        try:
            ws.merge_cells('A1:C1')
            ws.merge_cells('A2:C3')
            ws.format('A1:C1', {
                'backgroundColor': _rgb('#1f4e79'), 'horizontalAlignment': 'CENTER',
                'textFormat': {'bold': True, 'fontSize': 14, 'foregroundColor': _rgb('#ffffff')},
            })
            ws.format('A2:C3', {
                'backgroundColor': _rgb('#fff2cc'), 'wrapStrategy': 'WRAP',
                'verticalAlignment': 'MIDDLE', 'textFormat': {'bold': True},
            })
            ws.format('A4:C4', {'backgroundColor': _rgb('#d9e1f2'), 'textFormat': {'bold': True}})
            ws.freeze(rows=HEADER_ROWS)
        except Exception as e:
            _log(f"[sync] không định dạng được sheet {title}: {e!r}")


SYNC = SheetSync(CONFIG.get('google'))


# ============================================================
# scheduler: tự mở ngày mới
# ============================================================

def scheduler_loop():
    while True:
        try:
            c = connect()
            try:
                s = get_settings(c)
                if s['auto_enabled'] and now_local().hour >= s['auto_hour']:
                    ensure_day(c, today_str())
                    if s['precreate_tomorrow']:
                        ensure_day(c, today_str(1))
            finally:
                c.close()
        except Exception as e:
            _log(f"[scheduler] lỗi: {e!r}")
        time.sleep(30)


_bg_started = False


def start_background():
    global _bg_started
    if _bg_started:
        return
    _bg_started = True
    threading.Thread(target=scheduler_loop, name='scheduler', daemon=True).start()
    if SYNC.enabled:
        threading.Thread(target=SYNC.loop, name='sheet-sync', daemon=True).start()
    else:
        _log(f"[sync] tắt: {SYNC.status['reason']}")


init_db()
if os.environ.get('BID_NO_BACKGROUND') != '1':
    start_background()


if __name__ == '__main__':
    if not ADMIN_PASSWORD:
        _log("CẢNH BÁO: chưa đặt admin_password → trang /admin không đăng nhập được.")
    try:
        from waitress import serve
        _log(f"waitress đang chạy trên 0.0.0.0:{PORT}")
        serve(app, host='0.0.0.0', port=PORT, threads=8)
    except ImportError:
        # threaded=True để 1 request chậm không chặn cả server.
        # use_reloader=False để thread nền không bị chạy 2 lần.
        app.run(host='0.0.0.0', port=PORT, debug=False, threaded=True, use_reloader=False)
