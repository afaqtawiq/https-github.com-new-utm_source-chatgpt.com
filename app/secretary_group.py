"""Owner-delegated management authority of the renamed secretariat WhatsApp group.

Only the same WhatsApp group ID previously observed under the former title can
become trusted. No elevation from a display name, phone or arbitrary new group.
"""
import contextvars
import hashlib
import os
import re

def db():
    # Import shared storage only when an enabled feature actually needs it.
    from app.storage import db as connection
    return connection()

TITLE = 'سكرتارية آفاق طويق'
FORMER = 'حسابات تحاويل الشدريسي'
PURPOSE = 'secretary_group'
HEADER = 'سكرتارية آفاق طويق — '
AUTHORIZED = contextvars.ContextVar('secretary_group_authority', default=False)
ID_RE = re.compile(r'^(?:waweb:)?(?:true|false)_(\d+(?:-\d+)?@g\.us)_[^_]+(?:_.*)?$')
CONFIRM = re.compile(r'^نفذ\s*[:：]?\s*([0-9A-Fa-f]{6})\s*$')
OFFICE = re.compile(r'^(?:@|يا\s+)?(?:وكيل|الوكيل|مدير المكتب|المدير|المكتب)(?:\s*[:：،]\s*|\s+)(.+)$', re.S)


def enabled():
    return os.getenv('SECRETARY_GROUP_ENABLED', '0') == '1'


def fold(text):
    return ' '.join(str(text or '').translate(str.maketrans('أإآة', 'اااه')).split())


def is_target(name):
    return enabled() and fold(name) == fold(TITLE)


def group_id(message_id):
    m = ID_RE.fullmatch(str(message_id or ''))
    return m[1] if m else None


def trusted_id(ids):
    valid = {group_id(i) for i in ids} - {None}
    return next(iter(valid)) if len(valid) == 1 else None


def init(c):
    c.execute("""CREATE TABLE IF NOT EXISTS secretary_group_identity(
        singleton INTEGER PRIMARY KEY CHECK(singleton=1), jid TEXT NOT NULL,
        verified_at TIMESTAMPTZ NOT NULL)""")
    c.execute("""CREATE TABLE IF NOT EXISTS secretary_group_outbox(
        id BIGSERIAL PRIMARY KEY, body TEXT NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        state TEXT NOT NULL DEFAULT 'pending', task_id BIGINT)""")
    c.execute("""CREATE TABLE IF NOT EXISTS secretary_group_commands(
        message_id TEXT PRIMARY KEY, jid TEXT NOT NULL, body TEXT NOT NULL,
        sender_name TEXT NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        state TEXT NOT NULL DEFAULT 'pending', reply TEXT)""")


def observe(name, messages):
    """Bind the exact renamed group, using only the authenticated runner's read."""
    if not is_target(name):
        return None
    seen = trusted_id([m.get('id') for m in messages if isinstance(m, dict)])
    if not seen:
        return None
    with db() as c:
        init(c)
        c.execute("SELECT pg_advisory_xact_lock(hashtext('secretary_group_identity'))")
        row = c.execute('SELECT jid FROM secretary_group_identity WHERE singleton=1').fetchone()
        if row:
            expected = row['jid']
        else:
            configured = os.getenv('SECRETARY_GROUP_JID', '').strip()
            if configured and re.fullmatch(r'\d+(?:-\d+)?@g\.us', configured):
                expected = configured
            else:
                rows = c.execute("""SELECT message_id,group_name FROM whatsapp_group_messages
                    WHERE account_id='waweb' AND group_name=%s ORDER BY id DESC LIMIT 1000""",
                    (FORMER,)).fetchall()
                expected = trusted_id([r['message_id'] for r in rows if fold(r['group_name']) == fold(FORMER)])
        if expected != seen:
            print('SECRETARY_GROUP_IDENTITY_UNVERIFIED', flush=True)
            return None
        c.execute("""INSERT INTO secretary_group_identity(singleton,jid,verified_at) VALUES(1,%s,NOW())
            ON CONFLICT(singleton) DO UPDATE SET verified_at=NOW() WHERE secretary_group_identity.jid=EXCLUDED.jid""", (seen,))
    print('SECRETARY_GROUP_IDENTITY_VERIFIED', flush=True)
    return seen


def current_jid(c):
    init(c)
    row = c.execute("""SELECT jid FROM secretary_group_identity WHERE singleton=1
        AND verified_at>NOW()-INTERVAL '30 minutes'""").fetchone()
    return row['jid'] if row else None


def group_chat(jid):
    # No digits: private-phone normalisation must never match this principal.
    key = hashlib.sha256(jid.encode()).hexdigest().translate(str.maketrans('0123456789abcdef','abcdefghijklmnop'))
    return ('secretary-group:' + key, 'secretary-group:' + key)


def addressed(text):
    from app import secretary_requests, virtual_office
    value = str(text or '').strip().lstrip('\u200e\u200f\u061c')
    if not value or value.startswith(HEADER):
        return False
    return bool(CONFIRM.fullmatch(value) or OFFICE.match(value) or secretary_requests.parse(value)
                or virtual_office.route(value))


def receive(jid, mid, body, at, sender_name=''):
    """Fresh explicitly addressed commands only. Group authority is not a private phone role."""
    from app import mgmt_group
    if not enabled() or group_id(mid) != jid or not mgmt_group.is_recent(at) or not addressed(body):
        return False
    with db() as c:
        if current_jid(c) != jid:
            return False
        row = c.execute("""INSERT INTO secretary_group_commands(message_id,jid,body,sender_name)
            VALUES(%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING message_id""",
            (mid, jid, str(body)[:4000], str(sender_name or '')[:120])).fetchone()
    return bool(row)


def post(text='', **attachment):
    """Queue a post with a stable-ID check enforced by the updated desktop runner."""
    if not enabled() or os.getenv('MGMT_GROUP_POST', '1') != '1':
        return None
    with db() as c:
        jid = current_jid(c)
    if not jid:
        return None
    from app import agent_runner
    tid, _ = agent_runner.create_task('wa_group_post', {'group': TITLE, 'text': str(text)[:3800],
        'purpose': PURPOSE, 'expected_group_jid': jid, **attachment}, 'سكرتارية آفاق طويق')
    return tid


def notice(text):
    """Persist owner notices even when the runner is offline; never fall back to private WhatsApp."""
    body = str(text or '').strip()
    body = re.sub(r'((?:password|passcode|api[_ -]?key|access[_ -]?token|OTP|كلمة\s*(?:ال)?(?:مرور|سر)|رمز\s*(?:ال)?(?:تحقق|دخول))\s*[:=：]\s*)[^\r\n]+',
                  r'\1[محجوب]', body, flags=re.I)
    if not body:
        return False
    with db() as c:
        init(c)
        for offset in range(0, len(body), 3600):
            c.execute('INSERT INTO secretary_group_outbox(body) VALUES(%s)', (body[offset:offset+3600],))
    return True


def flush(limit=5):
    from app import mgmt_group
    if not enabled() or not mgmt_group.runner_online():
        return 0
    sent = 0
    for _ in range(limit):
        with db() as c:
            if not current_jid(c):
                break
            row = c.execute("""SELECT id,body FROM secretary_group_outbox WHERE state='pending'
                ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED""").fetchone()
            if not row:
                break
            # Never blindly repeat a task if the process stops after the external queue accepts it.
            c.execute("UPDATE secretary_group_outbox SET state='dispatching' WHERE id=%s", (row['id'],))
        try:
            tid = post(HEADER + 'تنبيه الإدارة\n' + row['body'])
            state = 'queued' if tid else 'pending'
        except Exception:
            tid, state = None, 'uncertain'
        with db() as c:
            c.execute('UPDATE secretary_group_outbox SET state=%s,task_id=%s WHERE id=%s', (state, tid, row['id']))
        sent += bool(tid)
        if not tid:
            break
    return sent


def answer(row):
    from app import command_agent, mgmt_group, secretary_requests
    from app.team import ROLE, CONTEXT
    chat = group_chat(row['jid'])
    role = ROLE.set({'name': 'إدارة سكرتارية آفاق طويق', 'manager': True})
    context = CONTEXT.set({'history': []})
    token = command_agent.CHAT.set(chat)
    grp = mgmt_group.IN_GROUP.set(True)
    auth = AUTHORIZED.set(True)
    try:
        with db() as c:
            if current_jid(c) != row['jid']:
                return 'تعذر التحقق من هوية القروب. لم يُنفذ الطلب.'
            text = row['body'].strip()
            result = secretary_requests.handle(c, text, chat[0], row['sender_name'] or TITLE,
                'قروب السكرتارية', row['message_id'], manager=True)
            if result is not None:
                return result
            if match := CONFIRM.fullmatch(text):
                pending = c.execute("""UPDATE whatsapp_voice_pending SET consumed=TRUE WHERE token=%s
                    AND sender=%s AND conversation_id=%s AND NOT consumed AND expires_at>NOW()
                    RETURNING command""", (match[1].upper(), *chat)).fetchone()
                if not pending or not pending['command'].startswith(command_agent.CONFIRM_PREFIX):
                    return 'الرمز ليس صالحًا لهذا القروب، أو انتهت صلاحيته، أو سبق استخدامه.'
                return command_agent.execute_confirmed(c, pending['command'][len(command_agent.CONFIRM_PREFIX):])
            if match := OFFICE.match(text):
                text = match[1]
            return command_agent.run_agent(c, text) or 'تعذر الحصول على رد. يرجى إعادة الطلب.'
    finally:
        AUTHORIZED.reset(auth)
        mgmt_group.IN_GROUP.reset(grp)
        command_agent.CHAT.reset(token)
        CONTEXT.reset(context)
        ROLE.reset(role)


def process(limit=3):
    from app import mgmt_group
    if not enabled() or not mgmt_group.runner_online():
        return 0
    done = 0
    for _ in range(limit):
        with db() as c:
            jid = current_jid(c)
            if not jid:
                break
            row = c.execute("""UPDATE secretary_group_commands SET state='running' WHERE message_id=(
                SELECT message_id FROM secretary_group_commands WHERE state='pending' AND jid=%s
                AND created_at>NOW()-INTERVAL '20 minutes' ORDER BY created_at LIMIT 1 FOR UPDATE SKIP LOCKED)
                RETURNING *""", (jid,)).fetchone()
        if not row:
            break
        try:
            reply = str(answer(row))[:6000]
            notice(reply)
            state = 'answered'
        except Exception as exc:
            print('SECRETARY_GROUP_COMMAND_FAILED', type(exc).__name__, flush=True)
            reply, state = '', 'failed'
        with db() as c:
            c.execute('UPDATE secretary_group_commands SET state=%s,reply=%s WHERE message_id=%s',
                (state, reply, row['message_id']))
        done += 1
    return done
