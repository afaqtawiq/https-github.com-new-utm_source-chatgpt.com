"""Invite every driver on the agent's WhatsApp list to register in «سوق آفاق طويق» (owner, 5 Dec 2026: «ارسلها»).

Drivers with an open 24h window get the text at once; the others get it through the approved Meta template
afaaq_transport_driver_app_invite_v1_ar (submitted here once; until Meta approves it they stay pending and are
retried each round). Each driver gets the invitation once; nothing is retried after an uncertain send.
Rounds run from no_wait.tick outside quiet hours and stop 72 hours after the start.
"""
import asyncio
import os
import re

from app.storage import db, utcnow

TEMPLATE = 'afaaq_transport_driver_app_invite_v1_ar'
URL = os.getenv('MARKET_APP_URL', 'https://app.afaqtawiqs.net').rstrip('/') + '/market/'
TEXT = ('السلام عليكم، معك آفاق طويق للنقل.\n'
        'حمولاتنا صارت تنزل أول بأول في تطبيق «سوق آفاق طويق».\n'
        'سجّل برقم جوالك فقط وتصلك كل حمولة جديدة: ' + URL + '\n'
        'وتبقى عروضنا تصلك هنا على الواتساب كالعادة.')
SPEC = {'name': TEMPLATE, 'language': 'ar', 'category': 'MARKETING', 'components': [{'type': 'body', 'text': TEXT}]}


def init(c):
    c.execute('''CREATE TABLE IF NOT EXISTS driver_app_invites(phone TEXT PRIMARY KEY, driver_id BIGINT, status TEXT NOT NULL,
        error TEXT, sent_at TIMESTAMPTZ, created_at TIMESTAMPTZ NOT NULL)''')
    c.execute('CREATE TABLE IF NOT EXISTS driver_app_invite_runs(id BIGSERIAL PRIMARY KEY, started_at TIMESTAMPTZ NOT NULL, '
              'template_submitted BOOLEAN NOT NULL DEFAULT FALSE)')


def start(phones=None):
    """Queue all current drivers (consenting, available) once, or only the given phones (drivers the owner
    collected from other apps, 5 Dec 2026). Returns the number queued."""
    from app import load_broadcast
    load_broadcast.init()
    rows = ([{'id': None, 'whatsapp_phone': p} for p in phones] if phones else load_broadcast.drivers('all'))
    n = 0
    with db() as c:
        init(c)
        if not c.execute('SELECT 1 FROM driver_app_invite_runs').fetchone():
            c.execute('INSERT INTO driver_app_invite_runs(started_at) VALUES(%s)', (utcnow(),))
        for d in rows:
            phone = re.sub(r'\D', '', str(d['whatsapp_phone'] or ''))
            if len(phone) < 9:
                continue
            n += bool(c.execute("INSERT INTO driver_app_invites(phone,driver_id,status,created_at) VALUES(%s,%s,'pending',%s) "
                                'ON CONFLICT DO NOTHING RETURNING phone', (phone, d['id'], utcnow())).fetchone())
    print('DRIVER_APP_INVITE_QUEUED', n, flush=True)
    return n


async def _submit_template():
    from app import zernio_whatsapp as z
    async with z.client() as c:
        listing = await z.templates(c)
        hit = next((t for t in listing if t.get('name') == TEMPLATE and t.get('language') == 'ar'), None)
        if hit:
            return str(hit.get('status') or '')
        r = await c.post(z.BASE + '/whatsapp/templates', json={'accountId': z.account_id(), **SPEC})
        return 'SUBMITTED' if r.is_success else f'HTTP {r.status_code}'


async def round_(limit=10):
    """One sending round. Safe to call often; returns (sent, waiting)."""
    if os.getenv('ENABLE_EXTERNAL_ACTIONS', '0') != '1':
        return 0, 0
    with db() as c:
        init(c)
        run = c.execute('SELECT * FROM driver_app_invite_runs ORDER BY id LIMIT 1').fetchone()
        last = c.execute('SELECT MAX(created_at) t FROM driver_app_invites').fetchone()['t']
        if not run or not last or (utcnow() - last).total_seconds() > 72 * 3600:
            return 0, 0
        # a rate-limit preflight proves nothing was sent: those drivers go back in the queue (5 Dec 2026, 429s)
        c.execute("UPDATE driver_app_invites SET status='pending' WHERE status='failed' AND error LIKE 'تعذر التحقق من إعداد واتساب%%'")
        pending = c.execute("SELECT phone FROM driver_app_invites WHERE status='pending' ORDER BY created_at, phone LIMIT %s",
                            (limit,)).fetchall()
    if not pending:
        return 0, 0
    from app import zernio_whatsapp as z
    if run['template_submitted']:
        # Until Meta approves the template every send pages all conversations just to find no window, which burns
        # Zernio's rate limit and holds the live agent's sends (5 Dec 2026): check the template once per round instead.
        try:
            state = await _submit_template()
        except Exception as exc:
            state = type(exc).__name__
        if state != 'APPROVED':
            print('DRIVER_APP_INVITE_WAITING_TEMPLATE', state, flush=True)
            return 0, len(pending)
    if not run['template_submitted']:
        try:
            state = await _submit_template()
            print('DRIVER_APP_INVITE_TEMPLATE', state, flush=True)
            with db() as c:
                c.execute('UPDATE driver_app_invite_runs SET template_submitted=TRUE WHERE id=%s', (run['id'],))
        except Exception as exc:
            print('DRIVER_APP_INVITE_TEMPLATE_FAILED', type(exc).__name__, str(exc)[:120], flush=True)
    sent = waiting = 0
    for row in pending:
        with db() as c:
            if not c.execute("UPDATE driver_app_invites SET status='sending' WHERE phone=%s AND status='pending' RETURNING phone",
                             (row['phone'],)).fetchone():
                continue
        status, error = 'sent', None
        try:
            await z.send(row['phone'], TEXT)
        except z.WhatsAppPreflightBlocked as exc:  # rate limit / provider check before sending: retry next round
            with db() as c:
                c.execute("UPDATE driver_app_invites SET status='pending',error=%s WHERE phone=%s", (str(exc)[:200], row['phone']))
            waiting += 1
            print('DRIVER_APP_INVITE_PAUSED', str(getattr(exc, 'diagnostic', ''))[:160], flush=True)
            break
        except z.WhatsAppBlocked as exc:
            # no open window and the template not approved yet: try again next round
            status, error = ('pending' if 'قالب معتمد' in str(exc) else 'failed'), str(exc)[:200]
        except Exception as exc:  # uncertain: never resent
            status, error = 'uncertain', str(exc)[:200]
        with db() as c:
            c.execute('UPDATE driver_app_invites SET status=%s,error=%s,sent_at=%s WHERE phone=%s',
                      (status, error, utcnow() if status == 'sent' else None, row['phone']))
        sent += status == 'sent'
        waiting += status == 'pending'
        await asyncio.sleep(float(os.getenv('DRIVER_INVITE_DELAY', '5')))  # leave Zernio room for live replies
    with db() as c:
        counts = {r['status']: r['n'] for r in c.execute('SELECT status, COUNT(*) n FROM driver_app_invites GROUP BY status').fetchall()}
    print('DRIVER_APP_INVITE_ROUND', sent, waiting, counts, flush=True)
    return sent, waiting


def status_text():
    with db() as c:
        init(c)
        counts = {r['status']: r['n'] for r in c.execute('SELECT status, COUNT(*) n FROM driver_app_invites GROUP BY status').fetchall()}
    if not counts:
        return 'دعوة السائقين للتطبيق: لم تبدأ.'
    return (f"دعوة السائقين لسوق آفاق طويق: وصلت {counts.get('sent', 0)}، تنتظر اعتماد قالب Meta {counts.get('pending', 0)}، "
            f"تعذرت {counts.get('failed', 0) + counts.get('uncertain', 0)}.")
