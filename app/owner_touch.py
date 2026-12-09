"""Owner, 8 Dec 2026: «مجرد ما انا ابدأ اتواصل مع عميل محتمل الوكيل يتوقف ومايرسل له رسايل».

Messages the owner types on the agent's number from the WhatsApp Business app (coexistence) reach Zernio's inbox with
direction=outgoing and sentVia other than 'api' (everything the platform sends carries sentVia='api'). Every few
minutes the recent conversations are read; such a message pauses that conversation (the same pause as the inbox
button: no agent replies), marks the contact's prospect rows «owner_handling» (no campaign or follow-up messages), and
tells the owner once. Resume from the conversations inbox. Read-only towards the customer: nothing is sent to him.
"""
import datetime as dt
import os
import re

import httpx

from app.storage import db, utcnow

POLL_SECONDS = int(os.getenv('OWNER_TOUCH_POLL_SECONDS', '120'))
LOOKBACK = dt.timedelta(hours=6)
_LAST = {'at': None}


def enabled():
    return os.getenv('OWNER_TOUCH_PAUSE', '1') == '1' and bool(os.getenv('ZERNIO_API_KEY'))


def is_human(msg):
    """An outgoing message not sent by the platform (typed in the WhatsApp Business app or the Zernio inbox)."""
    if not isinstance(msg, dict) or msg.get('direction') != 'outgoing':
        return False
    meta = msg.get('metadata') if isinstance(msg.get('metadata'), dict) else {}
    if str(meta.get('source') or '').lower() == 'whatsapp_business_app':
        return True  # typed in the WhatsApp Business app: sentVia is null, metadata.source names the app (8 Dec 2026)
    via = str(msg.get('sentVia') or meta.get('sentVia') or '').strip().lower()
    return bool(via) and via != 'api'


def _digits(phone):
    return re.sub(r'\D', '', str(phone or ''))[-9:]


def init(c):
    c.execute('''CREATE TABLE IF NOT EXISTS owner_phone_touches(message_id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL,
        phone TEXT NOT NULL, sent_via TEXT NOT NULL, paused BOOLEAN NOT NULL, prospects INTEGER NOT NULL, created_at TIMESTAMPTZ NOT NULL)''')


def internal(phone):
    """True for the owner and every team / management-group number: a person writing to a colleague from the agent's
    phone is not «the owner took over a customer» (9 Dec 2026: the owner's own chat was paused, so his «نفذ» and every
    alert to him were silently dropped)."""
    digits = _digits(phone)[-9:]
    if not digits:
        return False
    if _digits(os.getenv('WHATSAPP_COMMAND_OWNER', ''))[-9:] == digits:
        return True
    try:
        from app import team
        return any(_digits(n)[-9:] == digits for n in team.team())
    except Exception as exc:
        print('OWNER_TOUCH_TEAM', type(exc).__name__, flush=True)
        return False


def apply(conversation_id, phone, message_id, via, account_id):
    """Pause one conversation and its prospect rows. Returns a notice for the owner, or None if already handled."""
    from app import whatsapp_takeover as takeover
    with db() as c:
        init(c)
        if c.execute('SELECT 1 FROM owner_phone_touches WHERE message_id=%s', (message_id,)).fetchone():
            return None
        already = c.execute('SELECT 1 FROM owner_phone_touches WHERE conversation_id=%s', (conversation_id,)).fetchone()
        prospects = c.execute('''UPDATE daily_prospects SET status='owner_handling', outcome_note='المدير يتواصل بنفسه من جواله',
            decided_at=%s, updated_at=%s WHERE right(regexp_replace(phone,'\\D','','g'),9)=%s
            AND status IN ('pending','approved','contacted','interested','no_answer')''', (utcnow(), utcnow(), _digits(phone))).rowcount \
            if c.execute("SELECT to_regclass('daily_prospects') t").fetchone()['t'] else 0
    paused = False
    try:
        state = takeover.read_state(account_id, conversation_id)
        if not state['paused']:
            takeover.set_paused(account_id, conversation_id, True, 'owner-phone', state['generation'], sender=phone)
            paused = True
    except Exception as exc:
        print('OWNER_TOUCH_PAUSE', type(exc).__name__, str(exc)[:120], flush=True)
    with db() as c:
        c.execute('''INSERT INTO owner_phone_touches(message_id,conversation_id,phone,sent_via,paused,prospects,created_at)
            VALUES(%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING''', (message_id, conversation_id, phone, via, paused, prospects, utcnow()))
    if already or not (paused or prospects):
        return None
    return (f'🤫 أوقفت الوكيل مع {phone}: تواصلت معه بنفسك من الجوال. لن يرد عليه الوكيل ولن تصله رسائل الحملة أو المتابعة.'
            + ' للاستئناف: صندوق المحادثات ← استئناف الرد الآلي.')


async def poll(now=None, deliver=None):
    """Read the recently active conversations; never raises."""
    if not enabled():
        return []
    now = now or utcnow()
    if _LAST['at'] and (now - _LAST['at']).total_seconds() < POLL_SECONDS:
        return []
    _LAST['at'] = now
    from starlette.concurrency import run_in_threadpool
    from app import zernio_whatsapp as z
    notices = []
    try:
        owner = _digits(os.getenv('WHATSAPP_COMMAND_OWNER', ''))
        async with httpx.AsyncClient(timeout=20, headers={'Authorization': 'Bearer ' + os.environ['ZERNIO_API_KEY']}) as cl:
            r = await cl.get(z.BASE + '/inbox/conversations', params={'accountId': z.account_id(), 'platform': 'whatsapp', 'limit': 30})
            if not r.is_success:
                return []
            for conv in r.json().get('data') or []:
                if conv.get('isGroup') or conv.get('accountId') not in (None, z.account_id()):
                    continue
                stamp = conv.get('lastMessageAt') or conv.get('updatedAt') or ''
                try:
                    if stamp and now - dt.datetime.fromisoformat(str(stamp).replace('Z', '+00:00')) > LOOKBACK:
                        continue
                except ValueError:
                    pass
                phone = z.phone(conv.get('participantId'))
                if not phone or _digits(phone) == owner or internal(phone):
                    continue
                m = await cl.get(z.BASE + '/inbox/conversations/' + str(conv.get('id')) + '/messages',
                                 params={'accountId': z.account_id(), 'sortOrder': 'desc', 'limit': 10})
                if not m.is_success:
                    continue
                for msg in m.json().get('messages') or []:
                    if not is_human(msg):
                        continue
                    try:
                        at = dt.datetime.fromisoformat(str(msg.get('sentAt') or msg.get('createdAt')).replace('Z', '+00:00'))
                    except ValueError:
                        continue
                    if now - at > LOOKBACK:
                        continue
                    via = str(msg.get('sentVia') or (msg.get('metadata') or {}).get('sentVia')
                              or (msg.get('metadata') or {}).get('source'))
                    note = await run_in_threadpool(apply, str(conv.get('id')), phone, str(msg.get('id')), via, z.account_id())
                    if note:
                        notices.append(note)
                    break
    except Exception as exc:
        print('OWNER_TOUCH_POLL', type(exc).__name__, str(exc)[:160], flush=True)
    if notices and deliver:
        for n in notices:
            try:
                await deliver(n)
            except Exception as exc:
                print('OWNER_TOUCH_NOTICE', type(exc).__name__, flush=True)
    return notices


async def step_back(conversation_id, phone, human):
    """Called by the send path when it finds the owner's own message in the conversation. Never raises."""
    try:
        from starlette.concurrency import run_in_threadpool
        from app import zernio_whatsapp as z
        note = await run_in_threadpool(apply, conversation_id, phone, human['id'], human['via'], z.account_id())
        if note:
            from app.owner_briefing import deliver
            await deliver(note)
    except Exception as exc:
        print('OWNER_TOUCH_STEP_BACK', type(exc).__name__, str(exc)[:120], flush=True)
