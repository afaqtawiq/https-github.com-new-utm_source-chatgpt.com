"""Follow up a customer who got a price from the agent and went quiet (owner, 9 Dec 2026: «اجعل قسم المبيعات ذات كفاءة
عالية في التقفيل… خلّه يقنع العميل يتعامل معنا»).

Two short nudges at most per quote, both inside the customer's 24-hour WhatsApp window (free text only, never a template):
  1) about 2 hours after the quote, 2) about 18 hours after the customer's message.
Never when: a person took over the chat, the customer said stop / not interested, the number belongs to the team,
or the customer has written again since (then the normal reply handles it). No new prices or discounts are invented:
the nudge only refers to what was already offered and asks for one easy next step."""
import json
import os
import re
from datetime import datetime, timedelta, timezone

PRICE = re.compile(r'\d[\d,٬.]*\s*(?:ريال|ر\.س|SAR|SR|درهم|AED)|(?:ريال|SAR|AED|درهم)\s*\d|البوليص[ةه]|bill of lading|\bB/?L\b', re.I)
MONEY = re.compile(r'\d[\d,٬.]*\s*(?:ريال|ر\.س|SAR|SR|درهم|AED|%)|(?:ريال|SAR|AED|درهم)\s*\d', re.I)
STOP = re.compile(r'إيقاف|ايقاف|توقف|لا\s*ترسل|مو\s*مهتم|غير\s*مهتم|ما\s*ابغى|ما\s*أبي|مااحتاج|ما\s*احتاج|لا\s*شكرا|'
                  r'خلاص\s*(?:تعاملت|خلصت|لقيت)|\bstop\b|unsubscribe|not\s+interested|no\s+thanks', re.I)
REASONS = ('natural_answer', 'natural_conversation', 'owner_negotiation')
FIRST_AFTER = timedelta(hours=2)
SECOND_AT = timedelta(hours=18)
WINDOW = timedelta(hours=22)
PER_TICK = 5

PROMPT = '''أنت مسؤول مبيعات في آفاق طويق (تخليص جمركي ونقل، السعودية). العميل أخذ منا عرضًا/ردًا ثم سكت.
اكتب رسالة متابعة واتساب قصيرة جدًا (سطرين، 3 بحد أقصى) بلغة العميل ولهجته ({lang})، بصيغة المذكر، طبيعية كأنها من موظف حقيقي.
{stage}
قواعد صارمة:
- اذكر شحنته أو طلبه بالتحديد (من المحادثة) حتى يحس إنها رسالة له هو، لا رسالة عامة.
- لا تذكر أي سعر جديد ولا خصم ولا عرض لم يُذكر في المحادثة، ولا تعد بمدة فسح، ولا تضغط ولا تلح.
- لا تبدأ بـ«مرحبًا عزيزي العميل» ولا تعرّف بنفسك من جديد ولا تعتذر عن الإزعاج.
- اختم بخطوة واحدة سهلة أو سؤال نعم/لا.
- إذا كانت المحادثة لا تحتوي عرضًا لخدمة لنا (مثلاً هو سائق أو شركة نقل أو المحادثة منتهية أو العميل رفض)، فاكتب فقط: SKIP
اكتب نص الرسالة فقط.'''
STAGES = {1: 'هذه المتابعة الأولى: ذكّره بلطف وأزل أي عائق (مثلاً: لو البوليصة ما وصلته بعد، يرسل رقمها أو صورة الفاتورة ونبدأ التجهيز).',
          2: 'هذه آخر متابعة: لطيفة ومختصرة، اعرض عليه اتصالًا سريعًا من الفريق أو أن يرسل المستندات متى ما جهزت، بدون إلحاح.'}
LANGS = {'en': 'English', 'ur': 'Urdu', 'zh': 'Simplified Chinese', 'hi': 'Hindi', 'ar': 'العربية السعودية'}


def enabled():
    return os.getenv('QUOTE_CHASE', '1') == '1'


def init(c):
    c.execute('''CREATE TABLE IF NOT EXISTS quote_chases(
        job_id BIGINT NOT NULL, stage INT NOT NULL, sender TEXT NOT NULL, status TEXT NOT NULL,
        text TEXT, created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), PRIMARY KEY(job_id, stage))''')


def due(c, now):
    """Latest agent quote per sender that is waiting for a nudge, as (row, stage)."""
    init(c)
    rows = c.execute('''SELECT j.id, j.account_id, j.sender, j.conversation_id, j.created_at, j.completed_at, j.reply_text,
            j.payload, j.diagnostics,
            (SELECT MAX(q.created_at) FROM quote_chases q WHERE q.job_id=j.id AND q.stage=1) AS first_at,
            EXISTS(SELECT 1 FROM quote_chases q WHERE q.job_id=j.id AND q.stage=2) AS second_done
        FROM whatsapp_agent_jobs j
        WHERE j.status='sent' AND j.created_at > %s AND j.completed_at <= %s
          AND NOT EXISTS (SELECT 1 FROM whatsapp_agent_jobs n WHERE n.account_id=j.account_id AND n.sender=j.sender
                          AND n.id > j.id)
        ORDER BY j.id DESC LIMIT 200''', (now - WINDOW, now - FIRST_AFTER)).fetchall()
    out = []
    for r in rows:
        r = dict(r)
        try:
            diag = json.loads(r.get('diagnostics') or '{}')
        except ValueError:
            diag = {}
        if diag.get('model_reason') not in REASONS or not PRICE.search(r.get('reply_text') or ''):
            continue
        if STOP.search(customer_text(r)):
            continue
        if r['first_at'] is None:
            out.append((r, 1))
        elif (not r['second_done'] and r['created_at'] <= now - SECOND_AT
              and r['first_at'] <= now - timedelta(hours=5)):
            out.append((r, 2))
    return out


def customer_text(row):
    try:
        payload = json.loads(row.get('payload') or '{}')
    except ValueError:
        payload = {}
    return str(payload.get('conversation_text') or payload.get('question') or payload.get('voice_text') or '')


def conversation(c, row):
    rows = c.execute('''SELECT payload, reply_text FROM whatsapp_agent_jobs WHERE account_id=%s AND sender=%s
        AND status='sent' AND created_at > %s ORDER BY id DESC LIMIT 6''',
                     (row['account_id'], row['sender'], row['created_at'] - timedelta(hours=48))).fetchall()
    lines = []
    for r in reversed([dict(x) for x in rows]):
        said = customer_text(r)
        if said:
            lines.append('العميل: ' + said[:800])
        if r.get('reply_text'):
            lines.append('آفاق: ' + r['reply_text'][:1200])
    return '\n'.join(lines)[-6000:]


def blocked(row):
    """True when the chat is with a person on our side, paused, or is a team number."""
    try:
        from app import team
        if team.phone('+' + str(row['sender']).lstrip('+')) in team.team():
            return True
    except Exception as exc:
        print('QUOTE_CHASE_TEAM', type(exc).__name__, flush=True)
    try:
        from app import whatsapp_takeover
        state = whatsapp_takeover.read_recipient_state(row['account_id'], row['sender'])
        if state and state.get('paused'):
            return True
    except Exception as exc:
        print('QUOTE_CHASE_TAKEOVER', type(exc).__name__, flush=True)
        return True
    return False


async def write(convo, stage, lang):
    import httpx
    key = os.getenv('ANTHROPIC_API_KEY', '')
    if not key:
        return None
    from app.whatsapp_natural import model, clean_script
    system = PROMPT.format(lang=LANGS.get(lang, LANGS['ar']), stage=STAGES[stage])
    async with httpx.AsyncClient(timeout=40) as client:
        r = await client.post('https://api.anthropic.com/v1/messages',
                              headers={'x-api-key': key, 'anthropic-version': '2023-06-01'},
                              json={'model': model(), 'max_tokens': 300, 'system': system,
                                    'messages': [{'role': 'user', 'content': convo}]})
    if r.status_code != 200:
        print('QUOTE_CHASE_MODEL', r.status_code, r.text[:120], flush=True)
        return None
    text = ''.join(p.get('text', '') for p in r.json().get('content', []) if isinstance(p, dict)).strip()
    if not text or 'SKIP' in text.upper()[:10] or len(text) > 600 or MONEY.search(text):
        return None  # no new figures: a nudge never carries a price
    return clean_script(text)


async def round_(now=None, send=None):
    """One pass from the no-wait tick (outside quiet hours). Returns the number of nudges sent."""
    if not enabled():
        return 0
    from starlette.concurrency import run_in_threadpool
    from app.storage import db
    now = now or datetime.now(timezone.utc)

    def load():
        with db() as c:
            items = due(c, now)[:PER_TICK]
            return [(r, stage, conversation(c, r)) for r, stage in items]
    sent = 0
    for row, stage, convo in await run_in_threadpool(load):
        if await run_in_threadpool(blocked, row):
            await run_in_threadpool(mark, row, stage, 'skipped', None)
            continue
        try:
            from app.reply_language import customer_language
            lang = await run_in_threadpool(customer_language, {'conversation_id': row['conversation_id'], 'payload': {}})
        except Exception:
            lang = 'ar'
        try:
            text = await write(convo, stage, lang)
        except Exception as exc:
            print('QUOTE_CHASE_WRITE', type(exc).__name__, str(exc)[:120], flush=True)
            text = None
        if not text:
            await run_in_threadpool(mark, row, stage, 'skipped', None)
            continue
        try:
            if send is None:
                from app import zernio_whatsapp as z
                await z.send('+' + str(row['sender']).lstrip('+'), text)  # free text only inside the 24h window
            else:
                await send(row, text)
            await run_in_threadpool(mark, row, stage, 'sent', text)
            sent += 1
            print('QUOTE_CHASE sent', row['id'], stage, flush=True)
        except Exception as exc:
            print('QUOTE_CHASE_SEND', type(exc).__name__, str(exc)[:160], flush=True)
            await run_in_threadpool(mark, row, stage, 'blocked', text)
    return sent


def mark(row, stage, status, text):
    from app.storage import db
    with db() as c:
        init(c)
        c.execute('''INSERT INTO quote_chases(job_id,stage,sender,status,text) VALUES(%s,%s,%s,%s,%s)
            ON CONFLICT DO NOTHING''', (row['id'], stage, str(row['sender']), status, text))
