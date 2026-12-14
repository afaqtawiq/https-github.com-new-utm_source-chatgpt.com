"""Campaign relaunch: the agent contacts a whole segment again, once per company per round.

Owner, 14 Dec 2026: «عايز الوكيل يعيد تشغيل الحملة التسويقية علي كل شركات الشحن البري الاماراتية».
Round «uae_r3» covers every UAE land-freight company the agent knows (carrier directory AE + the Batha campaign
prospects). A company contacted before gets the approved follow-up template («نتابع معكم رسالتنا السابقة…») with the
import-on-our-record offer; a company never contacted gets the approved introduction. No prices.

Never contacted in a round: opt-outs (marketing suppressions or declined consent), companies marked interested or not
interested, companies that replied (their conversation is live with the team), and — inside zernio_whatsapp.send —
anyone the owner wrote to in the last 12 hours. Sunday–Thursday 9:00–20:00 Riyadh, at most RELAUNCH_DAILY_CAP WhatsApp
messages and RELAUNCH_EMAIL_CAP emails a day. An uncertain provider result stops the day; nothing is retried.
Enabled only with the autopilot switches (AUTO_OUTREACH=1 and ENABLE_EXTERNAL_ACTIONS=1).
"""
import datetime as dt
import os
import re

from app.storage import db, utcnow

RIYADH = dt.timezone(dt.timedelta(hours=3))
# Rounds the owner started: key → (segment, label, start date). A new round is a new key.
ROUNDS = {'uae_r3': ('uae', 'إعادة حملة شركات الشحن البري الإماراتية (البطحاء)', dt.date(2026, 12, 14))}
LINE = ('عملاؤكم ما عندهم سجل استيراد أو سابر في السعودية؟ نستورد بضاعتهم على سجلنا التجاري ونصدر سابر ونخلّصها في منفذ '
        'البطحاء وكل المنافذ، ثم ننقلها حتى باب عميلكم. أرسلوا نوع البضاعة والكمية والمدينة ونرد بالعرض في نفس اليوم.')


def _cap(name, default):
    try:
        return max(0, min(200, int(os.getenv(name, str(default)))))
    except ValueError:
        return default


def init():
    with db() as c:
        c.execute('''CREATE TABLE IF NOT EXISTS campaign_relaunch_sends(id BIGSERIAL PRIMARY KEY, round_key TEXT NOT NULL,
            contact TEXT NOT NULL, company_name TEXT NOT NULL, channel TEXT NOT NULL, kind TEXT NOT NULL,
            prospect_id BIGINT, status TEXT NOT NULL, error TEXT, created_at TIMESTAMPTZ NOT NULL, UNIQUE(round_key, contact))''')


def _digits(v):
    d = re.sub(r'\D', '', str(v or ''))
    return d[-9:] if len(d) >= 9 else ''


def audience(segment='uae'):
    """Every company of the segment once (by phone, else email), with whether it was contacted before."""
    from app.daily_prospects import email_address, whatsapp_number
    if segment != 'uae':
        return []
    with db() as c:
        prospects = [dict(r) for r in c.execute('''SELECT id, company_name, phone, email, city, status FROM daily_prospects
            WHERE segment='uae_carrier' ORDER BY id''').fetchall()]
        carriers = [dict(r) for r in c.execute('''SELECT id, company_name, phone, email, city, COALESCE(contact_consent,'unknown') consent
            FROM carrier_companies WHERE country='AE' ORDER BY id''').fetchall()] \
            if c.execute("SELECT to_regclass('carrier_companies') t").fetchone()['t'] else []
        suppressed = [dict(r) for r in c.execute('SELECT channel, recipient FROM marketing_suppressions').fetchall()] \
            if c.execute("SELECT to_regclass('marketing_suppressions') t").fetchone()['t'] else []
        replied = {r['prospect_id'] for r in c.execute('SELECT DISTINCT prospect_id FROM prospect_replies').fetchall()} \
            if c.execute("SELECT to_regclass('prospect_replies') t").fetchone()['t'] else set()
        touched = [dict(r) for r in c.execute('''SELECT phone, email FROM daily_prospects
            WHERE status IN ('contacted','no_answer','interested','not_interested') OR outcome_note LIKE 'campaign:%%' ''').fetchall()]
    stop_phones = {_digits(s['recipient']) for s in suppressed if s['channel'] == 'whatsapp'} - {''}
    stop_mails = {str(s['recipient']).lower().strip() for s in suppressed if s['channel'] == 'email'}
    seen_phones = {_digits(t['phone']) for t in touched} - {''}
    seen_mails = {str(t['email']).lower().strip() for t in touched if t['email']}
    hold_phones, hold_mails = set(), set()
    for p in prospects:
        if p['status'] in ('interested', 'not_interested') or p['id'] in replied:
            hold_phones.add(_digits(p['phone']))
            hold_mails.add(str(p['email'] or '').lower().strip())
        elif p['status'] in ('pending', 'approved'):  # the daily autopilot introduces these itself
            hold_phones.add(_digits(p['phone']))
            hold_mails.add(str(p['email'] or '').lower().strip())
    hold_phones.discard('')
    hold_mails.discard('')
    out, keys = [], set()
    rows = [dict(p, source='prospect') for p in prospects if p['status'] not in ('rejected',)] + \
           [dict(k, source='carrier', status='') for k in carriers if k['consent'] != 'declined']
    for r in rows:
        phone, email = whatsapp_number(r.get('phone')), email_address(r.get('email'))
        d = _digits(phone)
        mail = (email or '').lower()
        if d and (d in stop_phones or d in hold_phones):
            continue
        if mail and (mail in stop_mails or mail in hold_mails):
            continue
        key = d or mail
        if not key or key in keys:
            continue
        keys.add(key)
        out.append({'company_name': ' '.join(str(r['company_name'] or '').split())[:80] or 'شركتكم',
                    'phone': phone or '', 'email': email or '', 'contact': key,
                    'prospect_id': r['id'] if r['source'] == 'prospect' else None,
                    'before': bool((d and d in seen_phones) or (mail and mail in seen_mails))})
    return out


def in_hours(now):
    local = now.astimezone(RIYADH)
    return local.weekday() not in (4, 5) and 9 <= local.hour < 20


def _sent_today(c, round_key, channel, now):
    start = now.astimezone(RIYADH).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(dt.timezone.utc)
    return c.execute('''SELECT COUNT(*) n FROM campaign_relaunch_sends WHERE round_key=%s AND channel=%s AND created_at>=%s
        AND status IN ('sent','uncertain')''', (round_key, channel, start)).fetchone()['n']


async def run(now=None):
    from app import prospect_autopilot as ap, prospect_followups as pf
    stats = {'enabled': ap.enabled(), 'whatsapp': 0, 'email': 0, 'skipped': 0}
    now = now or utcnow()
    if not stats['enabled'] or not in_hours(now):
        return stats
    init()
    from starlette.concurrency import run_in_threadpool
    from app import zernio_whatsapp as wa
    from app.daily_prospects import SEGMENTS
    from app.spacemail import send as mail_send
    pitch = next(p for k, _, _, _, p in SEGMENTS if k == 'uae_carrier')
    try:
        intro_status = await ap.ensure_template()
        follow_status = await pf.ensure_template()
    except Exception as exc:
        stats['template'] = 'ERROR_' + type(exc).__name__
        return stats
    try:
        uid = ap.system_user()  # the official mailbox owner, for email
    except Exception:
        uid = None
    for round_key, (segment, _label, start) in ROUNDS.items():
        if now.astimezone(RIYADH).date() < start:
            continue
        people = await run_in_threadpool(audience, segment)
        with db() as c:
            done = {r['contact'] for r in c.execute('SELECT contact FROM campaign_relaunch_sends WHERE round_key=%s',
                                                    (round_key,)).fetchall()}
            wa_room = _cap('RELAUNCH_DAILY_CAP', 40) - _sent_today(c, round_key, 'whatsapp', now)
            mail_room = _cap('RELAUNCH_EMAIL_CAP', 10) - _sent_today(c, round_key, 'email', now)
        for p in people:
            if p['contact'] in done:
                continue
            channel = 'whatsapp' if p['phone'] else 'email'
            if (channel == 'whatsapp' and wa_room <= 0) or (channel == 'email' and (mail_room <= 0 or not uid)):
                continue
            if channel == 'whatsapp':
                if p['before']:
                    if follow_status != 'APPROVED':
                        continue
                    kind, text = 'followup', pf.body(p['company_name'], LINE)
                else:
                    text = ap.sendable(ap._approved, ap.message_options(p['company_name'], pitch)) if intro_status == 'APPROVED' else None
                    if not text:
                        continue
                    kind = 'intro'
            else:
                kind, text = ('followup' if p['before'] else 'intro'), ap.standard_message(p['company_name'], pitch)
            with db() as c:
                if not c.execute('''INSERT INTO campaign_relaunch_sends(round_key,contact,company_name,channel,kind,prospect_id,status,created_at)
                        VALUES(%s,%s,%s,%s,%s,%s,'sending',%s) ON CONFLICT DO NOTHING RETURNING id''',
                                 (round_key, p['contact'], p['company_name'], channel, kind, p['prospect_id'], utcnow())).fetchone():
                    continue
            status, error = 'sent', None
            try:
                if channel == 'whatsapp':
                    await wa.send(p['phone'], text, template_prefix='afaaq_marketing_')
                    wa_room -= 1
                    stats['whatsapp'] += 1
                else:
                    await run_in_threadpool(mail_send, uid, p['email'], ap.SUBJECT, text)
                    mail_room -= 1
                    stats['email'] += 1
            except wa.WhatsAppBlocked as exc:
                status, error = 'blocked', str(exc)[:200]
                stats['skipped'] += 1
            except Exception as exc:  # uncertain: stop for the day, never retry this company
                status, error = 'uncertain', type(exc).__name__
                stats['stopped'] = error
            with db() as c:
                c.execute('UPDATE campaign_relaunch_sends SET status=%s,error=%s WHERE round_key=%s AND contact=%s',
                          (status, error, round_key, p['contact']))
            if status == 'uncertain':
                return stats
    return stats


def report(round_key='uae_r3'):
    init()
    segment, label, start = ROUNDS[round_key]
    people = audience(segment)
    with db() as c:
        rows = c.execute('''SELECT channel, status, COUNT(*) n FROM campaign_relaunch_sends WHERE round_key=%s GROUP BY 1,2''',
                         (round_key,)).fetchall()
    got = {(r['channel'], r['status']): r['n'] for r in rows}
    sent = got.get(('whatsapp', 'sent'), 0) + got.get(('email', 'sent'), 0)
    done = sum(got.values())
    left = max(0, len(people) - done)
    cap = _cap('RELAUNCH_DAILY_CAP', 40) + _cap('RELAUNCH_EMAIL_CAP', 10)
    return (f"📣 {label} — بدأت {start}:\n"
            f"الجمهور {len(people)} شركة (سبق التواصل معها {sum(p['before'] for p in people)}، جديدة {sum(not p['before'] for p in people)})\n"
            f"أُرسل: واتساب {got.get(('whatsapp', 'sent'), 0)} · بريد {got.get(('email', 'sent'), 0)} — المجموع {sent}\n"
            f"تعذّر/محجوب {got.get(('whatsapp', 'blocked'), 0) + got.get(('email', 'blocked'), 0)} · غير مؤكد {got.get(('whatsapp', 'uncertain'), 0)}\n"
            f"الباقي {left} — بمعدل حتى {cap} يوميًا (الأحد–الخميس 9ص–8م).\n"
            'المستثنون: من طلب الإيقاف، والمهتم أو غير المهتم، ومن رد على رسائلنا (محادثته مع الفريق).')


def register_worker(app):
    import asyncio

    async def loop():
        await asyncio.sleep(330)
        while True:
            try:
                stats = await run()
                if stats.get('whatsapp') or stats.get('email') or stats.get('stopped') or stats.get('template'):
                    print('CAMPAIGN_RELAUNCH', stats, flush=True)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                print('CAMPAIGN_RELAUNCH_ERROR', type(exc).__name__, str(exc)[:160], flush=True)
            await asyncio.sleep(900)

    @app.on_event('startup')
    async def start():
        init()
        app.state.campaign_relaunch_worker = asyncio.create_task(loop())
