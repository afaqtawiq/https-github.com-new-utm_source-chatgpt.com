"""حسابات البوابات — the office signs in to the port/line portals by itself (owner, 31 Dec 2026: «المكتب يسجل دخول بنفسو
ويصدر الفاتورة ويرسلها لي وانا اسدد»).

The owner types each portal's user name and password ONCE on /settings/portals (admin + Authenticator step-up); they are
stored encrypted (Fernet, TOKEN_ENCRYPTION_KEY) and never shown again, logged or sent anywhere except to the work
computer, inside a running task of that portal, at most three times per task. Paying stays with the owner.
"""
import base64
import hashlib
import json
import os

from cryptography.fernet import Fernet
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app.storage import db, utcnow

router = APIRouter()
PATH = '/settings/portals'
PORTALS = {  # key: (Arabic name, login host, runner task kind)
    'odex': ('ODeX — فواتير الخطوط الملاحية', 'online.odexglobal.com', 'odex_invoices'),
    # Saved now (owner, 31 Dec 2026: «نحفظ كل المواقع بنفس الترتيب»); their work-computer tasks come next, one by one.
    'rsgt': ('بوابة البحر الأحمر RSGT — التتبع وفواتير المحطة', 'portal.rsgt.com', 'rsgt_invoices'),
    'dpworld': ('موانئ دبي العالمية — جدة', 'dpworld.sa', 'dpworld_invoices'),
    'mawani': ('الهيئة العامة للموانئ (موانئ)', 'mawani.gov.sa', 'mawani_portal'),
}
MAX_PER_TASK = 3


def init(c):
    c.execute('''CREATE TABLE IF NOT EXISTS portal_accounts(portal TEXT PRIMARY KEY, username_enc TEXT NOT NULL,
        password_enc TEXT NOT NULL, updated_at TIMESTAMPTZ NOT NULL, updated_by TEXT)''')
    c.execute('''CREATE TABLE IF NOT EXISTS portal_account_uses(id BIGSERIAL PRIMARY KEY, portal TEXT NOT NULL, task_id BIGINT NOT NULL,
        device_id BIGINT, created_at TIMESTAMPTZ NOT NULL DEFAULT NOW())''')


def cipher():
    key = os.getenv('TOKEN_ENCRYPTION_KEY', '')
    if not key:
        raise RuntimeError('Portal encryption is not configured')
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(('afaaq-portal-accounts:' + key).encode()).digest()))


def configured(portal):
    with db() as c:
        init(c)
        return bool(c.execute('SELECT 1 FROM portal_accounts WHERE portal=%s', (portal,)).fetchone())


def save(portal, username, password, actor=''):
    if portal not in PORTALS or not (1 <= len(username) <= 200) or not (1 <= len(password) <= 500):
        raise ValueError('bad input')
    f = cipher()
    with db() as c:
        init(c)
        c.execute('''INSERT INTO portal_accounts(portal,username_enc,password_enc,updated_at,updated_by) VALUES(%s,%s,%s,%s,%s)
            ON CONFLICT(portal) DO UPDATE SET username_enc=EXCLUDED.username_enc,password_enc=EXCLUDED.password_enc,
            updated_at=EXCLUDED.updated_at,updated_by=EXCLUDED.updated_by''',
                  (portal, f.encrypt(username.encode()).decode(), f.encrypt(password.encode()).decode(), utcnow(), str(actor)[:80]))


def for_task(c, portal, task, device):
    """Credentials for ONE running task of this portal on its own device; None otherwise."""
    if portal not in PORTALS or task['kind'] != PORTALS[portal][2] or task['status'] != 'running':
        return None
    init(c)
    used = c.execute('SELECT COUNT(*) n FROM portal_account_uses WHERE portal=%s AND task_id=%s', (portal, task['id'])).fetchone()['n']
    if used >= MAX_PER_TASK:
        return None
    row = c.execute('SELECT username_enc,password_enc FROM portal_accounts WHERE portal=%s', (portal,)).fetchone()
    if not row:
        return None
    c.execute('INSERT INTO portal_account_uses(portal,task_id,device_id) VALUES(%s,%s,%s)', (portal, task['id'], device['id']))
    f = cipher()
    return {'username': f.decrypt(row['username_enc'].encode()).decode(), 'password': f.decrypt(row['password_enc'].encode()).decode()}


# ---------- settings page ----------

def _admin(request):
    from app.social_content import auth
    from app.fine_permissions import has_permission
    s = auth(request)
    if s.get('role') != 'admin' or not has_permission(s, 'manage_gmail'):
        raise HTTPException(403)
    return s


def render(s, note=''):
    from app.social_content import e, page
    from app.social_publishing import hidden_csrf
    from app.mfa_stepup import recent_stepup
    body = ['<h1>حسابات البوابات</h1>',
            '<p>المكتب يسجّل الدخول بنفسه من جهاز العمل ويصدر الفواتير ويرسلها لك؛ السداد يبقى عندك. '
            'كلمة المرور تُحفظ مشفّرة ولا تظهر مرة أخرى، ولا تُستخدم إلا داخل مهمة البوابة نفسها على جهاز العمل.</p>']
    if note:
        body.append('<p role="status">' + e(note) + '</p>')
    with db() as c:
        init(c)
        rows = {r['portal']: r for r in c.execute('SELECT portal,updated_at,updated_by FROM portal_accounts').fetchall()}
    stepped = recent_stepup(s['id'])
    for key, (name, host, _) in PORTALS.items():
        r = rows.get(key)
        body.append(f'<h2>{e(name)}</h2><p dir="ltr">{e(host)}</p><p>الحالة: '
                    + (f'محفوظ ✅ (آخر تحديث {e(str(r["updated_at"])[:16])})' if r else 'غير محفوظ') + '</p>')
        if stepped:
            body.append(f'<form method="post" action="{PATH}/{key}">' + hidden_csrf(s)
                        + '<label>اسم المستخدم / البريد<input name="username" autocomplete="off" required maxlength="200" dir="ltr"></label>'
                        + '<label>كلمة المرور<input type="password" name="password" autocomplete="new-password" required maxlength="500"></label>'
                        + '<button>حفظ</button></form>')
    if not stepped:
        body.append(f'<p><a href="/mfa/step-up?next={PATH}">التحقق عبر Authenticator لإدخال أو تغيير الحسابات</a></p>')
    return HTMLResponse(page('\n'.join(body)), headers={'Cache-Control': 'no-store'})


@router.get(PATH, response_class=HTMLResponse)
def settings(request: Request):
    return render(_admin(request))


@router.post(PATH + '/{portal}')
async def store(portal: str, request: Request):
    from app.mfa_stepup import recent_stepup
    from app.spacemail import form
    s = _admin(request)
    if portal not in PORTALS or not recent_stepup(s['id']):
        raise HTTPException(403)
    data = await form(request, s)
    try:
        save(portal, str(data.get('username') or '').strip(), str(data.get('password') or ''), s.get('name') or s.get('email') or '')
    except ValueError:
        return render(s, 'البيانات غير مكتملة؛ لم يُحفظ شيء.')
    print('PORTAL_ACCOUNT_SAVED', portal, flush=True)
    return RedirectResponse(PATH, 303)


# ---------- invoices found by the work computer ----------

def odex_after(tid):
    """New ODeX invoices → the owner (number, B/L, customer, amount, SADAD), once per invoice."""
    with db() as c:
        f = c.execute('SELECT data FROM runner_files WHERE task_id=%s AND verified ORDER BY id DESC LIMIT 1', (tid,)).fetchone()
        c.execute('''CREATE TABLE IF NOT EXISTS portal_invoices(portal TEXT NOT NULL, number TEXT NOT NULL, bill TEXT, kind TEXT,
            amount TEXT, currency TEXT, sadad TEXT, customer TEXT, paid BOOLEAN NOT NULL DEFAULT FALSE, invoice_date TEXT,
            seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), paid_at TIMESTAMPTZ, PRIMARY KEY(portal, number))''')
    try:
        rows = json.loads(bytes(f['data']).decode('utf-8')) if f else []
    except Exception:
        rows = []
    new, paid = [], []
    for r in rows if isinstance(rows, list) else []:
        number = str(r.get('number') or '').strip()
        if not number:
            continue
        paid_col = str(r.get('paid') or '').replace(',', '').strip()
        is_paid = bool(str(r.get('confirmed') or '').strip()) or (paid_col not in ('', '0', '0.00', '-'))
        with db() as c:
            got = c.execute('''INSERT INTO portal_invoices(portal,number,bill,kind,amount,currency,sadad,customer,paid,invoice_date)
                VALUES('odex',%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(portal,number) DO NOTHING RETURNING number''',
                (number, r.get('bill'), r.get('type'), r.get('amount'), r.get('currency'), r.get('sadad'), r.get('customer'),
                 is_paid, r.get('date'))).fetchone()
            if not got and is_paid:
                if c.execute('''UPDATE portal_invoices SET paid=TRUE,paid_at=NOW() WHERE portal='odex' AND number=%s AND NOT paid
                        RETURNING number''', (number,)).fetchone():
                    paid.append(r)
        if got and not is_paid:
            new.append(r)
    lines = []
    if new:
        lines.append('🧾 سلطان — فواتير جديدة على ODeX تنتظر سدادك:')
        for r in new:
            lines.append(f"• {r.get('type') or 'فاتورة'} {r.get('number')} — البوليصة {r.get('bill')} — {r.get('customer') or ''}\n"
                         f"  المبلغ: {r.get('amount')} {r.get('currency') or 'SAR'} — رقم سداد: {r.get('sadad') or 'غير ظاهر'} — بتاريخ {r.get('date') or ''}")
    if paid:
        lines.append('✅ انعكس السداد على ODeX: ' + '، '.join(f"{r.get('number')} ({r.get('bill')})" for r in paid))
    print('ODEX_AFTER', tid, len(rows), len(new), len(paid), flush=True)
    if lines:
        from app.agent_runner import notify
        notify('\n'.join(lines))
    return lines


def queue_odex(actor='متابعة تلقائية سلطان'):
    """Open bills → one ODeX task (when the account is saved). Called with each FASAH check round."""
    if not configured('odex'):
        return None
    import datetime as dt
    from app import do_chain, agent_runner
    now = dt.datetime.now(do_chain.RIYADH)
    with db() as c:
        bills = [r['bill_no'] for r in do_chain.open_files(c, now) if r.get('bill_no')]
        busy = c.execute("SELECT 1 FROM runner_tasks WHERE kind='odex_invoices' AND status IN ('queued','running')").fetchone()
    if busy:
        return None
    tid, msg = agent_runner.create_task('odex_invoices', {'bills': bills}, actor)
    print('ODEX_QUEUED', tid, len(bills), msg or '', flush=True)
    return tid
