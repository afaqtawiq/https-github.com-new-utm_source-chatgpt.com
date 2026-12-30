"""Management group (owner, 9 Dec 2026): «انقل صلاحياتي إلى قروب آفاق طويق الإدارة والمحاسبة — كل الرسائل والأوامر من
القروب بدلًا عني شخصيًا… وكل القروب لهم الصلاحية لأنهم إدارتي الخاصة».

The agent number runs WhatsApp Coexistence, where Meta blocks sending into groups, so:
* every member who writes in the group gets the manager's rights (commands, «نفذ» codes, voice notes privately);
* a group message addressed to the office («وكيل…», «فيصل…», «نفذ…», «@…») is executed as that member's command and the
  answer goes to him privately;
* the manager's notices go to the group members privately instead of the owner (the owner only if no member is
  reachable on WhatsApp right now).
MGMT_GROUP_ENABLED=0 turns it off.
"""
import asyncio
import datetime as dt
import contextvars
import os
import re

from app.storage import db, utcnow
from app import office_conversation

GROUP_TITLE = 'افاق طويق الادارة والمحاسبة'
WEB_PREFIX = 'waweb:'
WEB_REPLY_PURPOSE = 'mgmt_web_reply'
IN_GROUP = contextvars.ContextVar('mgmt_group_reply', default=False)
GROUP_REPLY_GUIDANCE = ('أنت الآن ترد في قروب آفاق طويق الإدارة والمحاسبة نفسه؛ نص إجابتك سيُنشر فيه مرة واحدة باسمك. '
    'إذا طلبوا منك مخاطبة رامي أو أي عضو في هذا القروب برسالة مكتوبة، فاكتب الرسالة مباشرة له كأنك تخاطبه: «رامي، ...»، دون قول انسخها أو اطلب من دانة إرسالها، ولا تحتاج أداة إرسال أخرى. '
    'إذا كان مقصد الرسالة غير واضح فاسأل عن محتواها فقط. لا تدّع أنك ثبّتّ رسالة فعليًا في واجهة واتساب، أو أرسلت رسالة خاصة أو لقروب آخر. '
    'هذا الإذن للكتابة النصية هنا فقط، لا يسمح بعمليات مالية أو نشر بيانات سرية أو إرسال خارج القروب، ولا يغيّر قواعد الاعتماد.')
WEB_MAX_AGE = dt.timedelta(minutes=20)
WEB_PREFIXES = re.compile(r'^\s*(?:@|يا\s*)?(نورة|نوره|مدير\s+المكتب|المدير\s+العام|المدير|المكتب|الوكيل|وكيل)(?=\s|[:،,：]|$)\s*[:،,：]?\s*', re.I)
WEB_READ_ONLY = {
    'finance': {'finance_overview', 'receivables_aging', 'finance_checks', 'office_report'},
    'manager': {'office_report', 'office_scorecard', 'report', 'shipment_status'},
}

ADDRESSED = re.compile(r'^\s*(?:@|يا\s*)?(?:الوكيل|وكيل|المدير|المكتب|فيصل|سارة|سلطان|نورة|نوره|خالد|ريم|لمى|دانة|دانه|هند|نفذ)\b', re.I)


def enabled():
    return os.getenv('MGMT_GROUP_ENABLED', '1') == '1'


def _norm(text):
    t = re.sub(r'[إأآا]', 'ا', str(text or ''))
    return re.sub(r'[ة]', 'ه', t)


def is_mgmt(name):
    n = _norm(name)
    return ' '.join(n.split()) == ' '.join(_norm(GROUP_TITLE).split())


def signed_reply(text):
    raw = str(text or '').strip().lstrip('\u200e\u200f\u061c')
    return bool(re.match(r'^(?:نورة|نوره)\s*[—–-]\s*المحاسبة\s*[:：]|^مدير\s+المكتب\s*[:：]\s*(?:\n|↩️)', raw))


def web_request(text):
    """Only a direct address to Noura or the office manager."""
    raw = str(text or '').strip().lstrip('\u200e\u200f\u061c')
    # Signed employee replies are not new commands, even if WhatsApp mislabels direction.
    if signed_reply(raw):
        return None
    m = WEB_PREFIXES.match(raw)
    if not m:
        return None
    writer = 'finance' if _norm(m.group(1)) == 'نوره' else 'manager'
    return writer, raw[m.end():].strip()


def writer_name(writer):
    return 'نورة — المحاسبة' if writer == 'finance' else 'مدير المكتب'


def is_recent(at, now=None):
    if at is None or not getattr(at, 'tzinfo', None):
        return False
    return -dt.timedelta(minutes=2) <= (now or utcnow()) - at <= WEB_MAX_AGE


def presence_reply(writer, request):
    check = re.sub(r'[\u064b-\u065f\u0670؟?!،,.]', '', _norm(request)).strip()
    if re.fullmatch(r'(?:هل\s+)?(?:انت|انتي|انتم)\s+(?:معنا|معانا|موجوده|موجود|هنا)', check):
        return ('نعم، معكم في القروب. أنا نورة من المحاسبة، تفضلوا بطلباتكم.' if writer == 'finance'
                else 'نعم، معكم في القروب. أنا مدير المكتب، تفضلوا بطلباتكم.')
    return ''


def note_web_observation(name, message_id, text, at, mine=False):
    """A read from the exact authorised group, including an owner's manual message
    on the connected number. No phone identity or manager role is inferred.
    Outgoing messages are only accepted when explicitly addressed and not our replies.
    Idempotent even after the same group is read again.
    """
    targeted = web_request(text)
    if not enabled() or not is_mgmt(name) or not targeted or not message_id:
        return False
    writer, request = targeted
    # Our own response has a signed header; never process it again.
    if request.startswith(('—', '↩️')) or not request:
        return False
    if mine and not (presence_reply(writer, request) or re.match(
            r'^(?:هل|كم|كيف|وين|متى|وش|ايش|شنو|ما|اعطني|اعطيني|ارسل|ارسلي|اعرض|اعرضي|راجع|راجعي|شوف|شوفي|مطلوب|المطلوب|اعاده|اعد|رتب|رتبي|نظم|نظمي|طور|طوري|عايز|عايزك|عايزاك|ابغى|ابي|كمل|كملي|تمام|قصدي|اكتب|اكتبي|ابعث|ابعتي|بلّغ|بلغ|بلغي|خاطب|خاطبي|قولي|قول|وجه|وجهي|ارسليها|ارسلها|نزلي|نزل)\b', _norm(request))):
        return False
    if not is_recent(at):
        print('MGMT_GROUP_CANDIDATE_STALE', writer, bool(mine), flush=True)
        return False
    try:
        with db() as c:
            init(c)
            row = queue_web(c, name, message_id, text)
        if row:
            print('MGMT_GROUP_DIRECT_REQUEST', writer, 'same_account' if mine else 'incoming', flush=True)
        return bool(row)
    except Exception as exc:
        print('MGMT_GROUP_NOTE_OBSERVATION', type(exc).__name__, flush=True)
        return False


def queue_web(c, name, message_id, text):
    # Serialize repeated identical read-only observations (even if a client emits a new ID).
    # Keep a short window so a fresh request can be made again later.
    sender, body = WEB_PREFIX + GROUP_TITLE, str(text).strip()[:4000]
    c.execute('SELECT pg_advisory_xact_lock(hashtext(%s))', (sender + '\\n' + body,))
    duplicate = c.execute("""SELECT message_id FROM mgmt_group_commands
        WHERE sender LIKE 'waweb:%%' AND trim(text)=%s AND created_at > now() - interval '90 seconds'
        LIMIT 1""", (body,)).fetchone()
    if duplicate:
        return None
    return c.execute('''INSERT INTO mgmt_group_commands(message_id,sender,text,created_at) VALUES(%s,%s,%s,%s)
        ON CONFLICT DO NOTHING RETURNING message_id''',
        (str(message_id), WEB_PREFIX + str(name), body, utcnow())).fetchone()


def wire_command(text):
    targeted = web_request(text)
    if not targeted:
        return text
    writer, request = targeted
    if writer == 'finance':
        return 'نورة: ' + (request or 'وش وضع الحسابات اليوم؟')
    return 'وكيل ' + (request or 'وش وضع المكتب اليوم؟')


def _digits(phone):
    return re.sub(r'\D', '', str(phone or ''))


def init(c):
    c.execute('''CREATE TABLE IF NOT EXISTS mgmt_group_members(phone TEXT PRIMARY KEY, name TEXT NOT NULL DEFAULT '',
        conversation_id TEXT NOT NULL DEFAULT '', last_seen TIMESTAMPTZ NOT NULL)''')
    c.execute('''CREATE TABLE IF NOT EXISTS mgmt_group_commands(message_id TEXT PRIMARY KEY, sender TEXT NOT NULL,
        text TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending', reply TEXT, created_at TIMESTAMPTZ NOT NULL)''')


def note(conversation_id, name, message_id, direction, sender, sender_name, text, received_at=None):
    """Called for every new stored group message. Never raises."""
    try:
        if not enabled() or direction != 'incoming' or not is_mgmt(name) or signed_reply(text):
            return False
        phone = _digits(sender)
        if len(phone) < 9:
            # WA Web has a display name, not an authenticated phone. Never grant manager rights.
            if (str(conversation_id) != WEB_PREFIX + str(name) or not sender_name
                    or not web_request(text) or not is_recent(received_at)):
                return False
            with db() as c:
                init(c)
                queue_web(c, name, message_id, text)
            print('MGMT_GROUP_DIRECT_REQUEST', web_request(text)[0], flush=True)
            return True
        with db() as c:
            init(c)
            c.execute('''INSERT INTO mgmt_group_members(phone,name,conversation_id,last_seen) VALUES(%s,%s,%s,%s)
                ON CONFLICT(phone) DO UPDATE SET name=COALESCE(NULLIF(EXCLUDED.name,''),mgmt_group_members.name),
                conversation_id=EXCLUDED.conversation_id, last_seen=EXCLUDED.last_seen''',
                      (phone, str(sender_name or '')[:120], str(conversation_id), utcnow()))
            if web_request(text) or ADDRESSED.search(str(text or '')):
                c.execute('''INSERT INTO mgmt_group_commands(message_id,sender,text,created_at) VALUES(%s,%s,%s,%s)
                    ON CONFLICT DO NOTHING''', (str(message_id), phone, str(text)[:4000], utcnow()))
        return True
    except Exception as exc:
        print('MGMT_GROUP_NOTE', type(exc).__name__, str(exc)[:120], flush=True)
        return False


def members():
    """Phones (digits) of the management group's members, for team() and notices."""
    if not enabled():
        return []
    try:
        with db() as c:
            init(c)
            return [dict(r) for r in c.execute('SELECT phone, name FROM mgmt_group_members ORDER BY last_seen DESC').fetchall()]
    except Exception:
        return []


def _payload(phone, text):
    account = os.getenv('WHATSAPP_COMMAND_ACCOUNT_ID', '')
    return {'id': 'mgmt-' + phone + '-' + str(abs(hash(text)) % 10 ** 9),
            'account': {'accountId': account, 'platform': 'whatsapp'},
            'conversation': {'id': 'mgmt-group', 'participantId': '+' + phone, 'isGroup': False},
            'message': {'direction': 'incoming', 'text': text, 'sender': {'phoneNumber': '+' + phone}, 'attachments': []}}


def _run_command(phone, text):
    from app import team
    token = IN_GROUP.set(True)
    try:
        with db() as c:
            return asyncio.run(team.route_reply(c, _payload(phone, wire_command(text))))
    finally:
        IN_GROUP.reset(token)


def web_history(c, sender, message_id, writer):
    if not sender or not sender.startswith(WEB_PREFIX) or not is_mgmt(sender[len(WEB_PREFIX):]) or not message_id:
        return []
    rows = c.execute("""SELECT text,reply FROM mgmt_group_commands
        WHERE sender=%s AND message_id<>%s AND status='queued_in_group'
        AND reply IS NOT NULL AND reply<>'' AND created_at > now()-interval '2 hours'
        AND created_at <= COALESCE((SELECT created_at FROM mgmt_group_commands WHERE message_id=%s), now())
        ORDER BY created_at DESC LIMIT 24""", (sender, message_id, message_id)).fetchall()
    history = []
    for row in rows:
        targeted = web_request(row['text'])
        if targeted and targeted[0] == writer and targeted[1]:
            history.append({'command': targeted[1], 'reply': row['reply']})
    return list(reversed(history[:6]))


def web_answer(text, sender=None, message_id=None):
    """Unverified member: only read operations, no execution, codes or private chat history."""
    targeted = web_request(text)
    if not targeted:
        return ''
    writer, request = targeted
    if not request:
        return 'تفضل، كيف أقدر أساعدك؟'
    quick = presence_reply(writer, request)
    if quick:
        return quick
    from app import command_agent
    from app.team import ROLE, CONTEXT
    with db() as c:
        history = web_history(c, sender, message_id, writer)
    scope = {
        'key': 'finance' if writer == 'finance' else 'admin',
        'tools': WEB_READ_ONLY[writer],
        'history': history,
        'system': ('\nأنت ' + writer_name(writer) + '. ' + GROUP_REPLY_GUIDANCE + ' '
                   'تحدث كموظف مسؤول بلغة عربية طبيعية. افهم الهدف ثم قدّم جوابًا أو خطة واضحة، لا قائمة أدوات. '
                   'سياق المجموعة مشترك، وليس دليلًا على هوية المرسل؛ استخدم رسائل القسم السابقة من القروب نفسه فقط، ولا تعتبر الموافقة العامة تفويضًا. '
                   'لا تكشف كلمات مرور أو رموز تأكيد أو بيانات بنكية أو معلومات شخصية. '
                   'هوية المرسل الفردية غير موثقة؛ صلاحيتك هنا الاستعلام والتوضيح والكتابة النصية داخل القروب فقط. '
                   'لا تنفذ أي تعديل أو سداد أو إصدار فاتورة أو إرسال خارجي؛ للأوامر التنفيذية اطلب من عضو الإدارة إرسال الطلب من رقمه الموثق للوكيل. '
                   'لا تخترع أرقامًا ولا تدّع أن إجراءً تم.'),
    }
    role = ROLE.set({'name': 'عضو قروب الإدارة والمحاسبة', 'manager': False})
    ctx = CONTEXT.set({'history': []})
    token = command_agent.OFFICE.set(scope)
    try:
        with db() as c:
            answer = command_agent.run_agent(c, request)
        if writer == 'finance' and office_conversation.menu_reply(answer):
            answer = office_conversation.finance_plan(request) or answer
        return office_conversation.whatsapp_format(answer or 'لم أتمكن من التحقق من المطلوب الآن. يرجى إعادة الطلب بعد قليل.')
    finally:
        command_agent.OFFICE.reset(token)
        CONTEXT.reset(ctx)
        ROLE.reset(role)


async def process(limit=3, web_only=False):
    """Execute pending group commands; each answer goes privately to its sender. Never raises."""
    if not enabled():
        return 0
    from starlette.concurrency import run_in_threadpool
    from app import zernio_whatsapp as z

    def pending():
        with db() as c:
            init(c)
            return [dict(r) for r in c.execute('''SELECT * FROM mgmt_group_commands WHERE status='pending'
                AND created_at > now() - interval '2 hours' AND (%s = FALSE OR sender LIKE 'waweb:%%')
                ORDER BY created_at LIMIT %s''', (web_only, limit)).fetchall()]
    done = 0
    for row in await run_in_threadpool(pending):
        def mark(status, reply=''):
            with db() as c:
                c.execute('UPDATE mgmt_group_commands SET status=%s, reply=%s WHERE message_id=%s',
                          (status, str(reply)[:4000], row['message_id']))
        def claim():
            # The direct-read worker and periodic worker may race; one atomic claimant only.
            with db() as c:
                return bool(c.execute("""UPDATE mgmt_group_commands SET status='running'
                    WHERE message_id=%s AND status='pending' RETURNING message_id""",
                    (row['message_id'],)).fetchone())
        if row['sender'].startswith(WEB_PREFIX):
            target = row['sender'][len(WEB_PREFIX):]
            if not is_mgmt(target) or not web_request(row['text']):
                await run_in_threadpool(mark, 'no_answer')
                continue
            if not runner_online() or os.getenv('MGMT_GROUP_POST', '1') != '1':
                continue
            if not await run_in_threadpool(claim):
                continue
            try:
                answer = await run_in_threadpool(web_answer, row['text'], row['sender'], row['message_id'])
                writer = web_request(row['text'])[0]
                tid = await run_in_threadpool(post, f'{writer_name(writer)}:\n{answer}', 'reply', target, WEB_REPLY_PURPOSE)
                await run_in_threadpool(mark, 'queued_in_group' if tid else 'group_post_unavailable', answer)
                print('MGMT_GROUP_REPLY_QUEUED', writer, tid or 'unavailable', flush=True)
                done += bool(tid)
            except Exception as exc:
                print('MGMT_GROUP_WEB_REPLY', type(exc).__name__, flush=True)
                await run_in_threadpool(mark, 'no_answer')
            continue
        if not await run_in_threadpool(claim):
            continue
        try:
            result = await run_in_threadpool(_run_command, row['sender'], row['text'])
            answer = str((result or {}).get('message') or '') if isinstance(result, dict) else ''
        except Exception as exc:
            print('MGMT_GROUP_RUN', type(exc).__name__, str(exc)[:160], flush=True)
            answer = ''
        if not answer:
            await run_in_threadpool(mark, 'no_answer')
            continue
        addressed = web_request(row['text'])
        label = (writer_name(addressed[0]) + ':\n') if addressed else ''
        if await run_in_threadpool(post, f'{label}↩️ رد على: «{row["text"][:80]}»\n\n{answer}', 'reply'):
            await run_in_threadpool(mark, 'queued_in_group', answer)
            done += 1
            continue
        try:
            await z.send('+' + row['sender'], answer)
            await run_in_threadpool(mark, 'sent', answer)
        except Exception as exc:
            print('MGMT_GROUP_REPLY', type(exc).__name__, str(exc)[:120], flush=True)
            from app.owner_briefing import send_now
            await send_now(f'↩️ رد على أمر من القروب ({row["text"][:80]}):\n{answer}')
            await run_in_threadpool(mark, 'sent_to_group_contacts', answer)
        done += 1
    return done


def runner_online(seconds=45):
    try:
        from app import agent_runner
        agent_runner.init()
        with db() as c:
            seen = c.execute('SELECT MAX(last_seen) s FROM runner_devices WHERE enabled').fetchone()['s']
        return bool(seen) and (utcnow() - seen).total_seconds() < seconds
    except Exception:
        return False


def post(text, kind='notice', group=None, purpose=''):
    """Write in the group itself through WhatsApp Web on the work computer (owner, 9 Dec 2026: «الوكيل أدمن القروب —
    خلّه يكتب في القروب»). Coexistence cannot post in groups through the API, the logged-in WhatsApp Web can.
    Returns the task id, or None when the work computer is not connected."""
    if os.getenv('MGMT_GROUP_POST', '1') != '1' or not runner_online():
        return None
    # Full title only, never a broad search term that could match a client group.
    if not group:
        try:
            with db() as c:
                names = c.execute('SELECT DISTINCT group_name FROM whatsapp_group_messages').fetchall()
            matches = {r['group_name'] for r in names if is_mgmt(r['group_name'])}
            group = next(iter(matches)) if len(matches) == 1 else GROUP_TITLE if not matches else ''
        except Exception:
            group = GROUP_TITLE
    if not is_mgmt(group):
        return None
    from app import agent_runner
    tid, _ = agent_runner.create_task('wa_group_post', {'group': group, 'text': str(text)[:3800], 'purpose': purpose}, 'تلقائي')
    return tid


def fallback(params):
    """A group post failed: send the same text privately (thread context)."""
    if (params or {}).get('purpose') in (WEB_REPLY_PURPOSE, 'secretary_group', 'client_group'):
        return
    try:
        asyncio.run(notify(str((params or {}).get('text') or ''), allow_group=False))
    except Exception as exc:
        print('MGMT_GROUP_FALLBACK', type(exc).__name__, str(exc)[:120], flush=True)


async def notify(text, allow_group=True):
    """A manager notice: in the group through WhatsApp Web when the work computer is on; otherwise to the members
    privately (owner excluded). True if it was handed over."""
    from app import secretary_group
    if secretary_group.enabled():
        from starlette.concurrency import run_in_threadpool
        return await run_in_threadpool(secretary_group.notice, text)
    if allow_group and members():
        from starlette.concurrency import run_in_threadpool
        if await run_in_threadpool(post, text):
            return True
    from app import zernio_whatsapp as z
    owner = _digits(os.getenv('WHATSAPP_COMMAND_OWNER', ''))[-9:]
    reached = False
    for m in members():
        if owner and m['phone'][-9:] == owner:
            continue
        try:
            await z.send('+' + m['phone'], text)
            reached = True
        except Exception as exc:
            print('MGMT_GROUP_NOTIFY', m['phone'][-4:], type(exc).__name__, flush=True)
    return reached
