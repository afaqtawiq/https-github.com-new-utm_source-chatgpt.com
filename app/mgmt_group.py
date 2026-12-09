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
import os
import re

from app.storage import db, utcnow

ADDRESSED = re.compile(r'^\s*(?:@|يا\s*)?(?:الوكيل|وكيل|المدير|المكتب|فيصل|سلطان|نورة|نوره|خالد|ريم|لمى|دانة|دانه|هند|نفذ)\b', re.I)


def enabled():
    return os.getenv('MGMT_GROUP_ENABLED', '1') == '1'


def _norm(text):
    t = re.sub(r'[إأآا]', 'ا', str(text or ''))
    return re.sub(r'[ة]', 'ه', t)


def is_mgmt(name):
    n = _norm(name)
    return 'الاداره' in n and 'المحاسبه' in n


def _digits(phone):
    return re.sub(r'\D', '', str(phone or ''))


def init(c):
    c.execute('''CREATE TABLE IF NOT EXISTS mgmt_group_members(phone TEXT PRIMARY KEY, name TEXT NOT NULL DEFAULT '',
        conversation_id TEXT NOT NULL DEFAULT '', last_seen TIMESTAMPTZ NOT NULL)''')
    c.execute('''CREATE TABLE IF NOT EXISTS mgmt_group_commands(message_id TEXT PRIMARY KEY, sender TEXT NOT NULL,
        text TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending', reply TEXT, created_at TIMESTAMPTZ NOT NULL)''')


def note(conversation_id, name, message_id, direction, sender, sender_name, text):
    """Called for every new stored group message. Never raises."""
    try:
        if not enabled() or direction != 'incoming' or not is_mgmt(name):
            return False
        phone = _digits(sender)
        if len(phone) < 9:
            return False
        with db() as c:
            init(c)
            c.execute('''INSERT INTO mgmt_group_members(phone,name,conversation_id,last_seen) VALUES(%s,%s,%s,%s)
                ON CONFLICT(phone) DO UPDATE SET name=COALESCE(NULLIF(EXCLUDED.name,''),mgmt_group_members.name),
                conversation_id=EXCLUDED.conversation_id, last_seen=EXCLUDED.last_seen''',
                      (phone, str(sender_name or '')[:120], str(conversation_id), utcnow()))
            if ADDRESSED.search(str(text or '')):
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
    with db() as c:
        return asyncio.run(team.route_reply(c, _payload(phone, text)))


async def process(limit=3):
    """Execute pending group commands; each answer goes privately to its sender. Never raises."""
    if not enabled():
        return 0
    from starlette.concurrency import run_in_threadpool
    from app import zernio_whatsapp as z

    def pending():
        with db() as c:
            init(c)
            return [dict(r) for r in c.execute('''SELECT * FROM mgmt_group_commands WHERE status='pending'
                AND created_at > now() - interval '2 hours' ORDER BY created_at LIMIT %s''', (limit,)).fetchall()]
    done = 0
    for row in await run_in_threadpool(pending):
        def mark(status, reply=''):
            with db() as c:
                c.execute('UPDATE mgmt_group_commands SET status=%s, reply=%s WHERE message_id=%s',
                          (status, str(reply)[:4000], row['message_id']))
        await run_in_threadpool(mark, 'running')
        try:
            result = await run_in_threadpool(_run_command, row['sender'], row['text'])
            answer = str((result or {}).get('message') or '') if isinstance(result, dict) else ''
        except Exception as exc:
            print('MGMT_GROUP_RUN', type(exc).__name__, str(exc)[:160], flush=True)
            answer = ''
        if not answer:
            await run_in_threadpool(mark, 'no_answer')
            continue
        if await run_in_threadpool(post, f'↩️ رد على: «{row["text"][:80]}»\n\n{answer}', 'reply'):
            await run_in_threadpool(mark, 'posted_in_group', answer)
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


def post(text, kind='notice'):
    """Write in the group itself through WhatsApp Web on the work computer (owner, 9 Dec 2026: «الوكيل أدمن القروب —
    خلّه يكتب في القروب»). Coexistence cannot post in groups through the API, the logged-in WhatsApp Web can.
    Returns the task id, or None when the work computer is not connected."""
    if os.getenv('MGMT_GROUP_POST', '1') != '1' or not runner_online():
        return None
    from app import agent_runner
    tid, _ = agent_runner.create_task('wa_group_post', {'group': 'المحاسبة', 'text': str(text)[:3800], 'kind': kind}, 'تلقائي')
    return tid


def fallback(params):
    """A group post failed: send the same text privately (thread context)."""
    try:
        asyncio.run(notify(str((params or {}).get('text') or ''), allow_group=False))
    except Exception as exc:
        print('MGMT_GROUP_FALLBACK', type(exc).__name__, str(exc)[:120], flush=True)


async def notify(text, allow_group=True):
    """A manager notice: in the group through WhatsApp Web when the work computer is on; otherwise to the members
    privately (owner excluded). True if it was handed over."""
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
