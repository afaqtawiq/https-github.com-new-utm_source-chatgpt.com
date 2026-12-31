"""Owner-delegated management authority of the renamed secretariat WhatsApp group.

Prefer a previously verified WhatsApp group ID. When WhatsApp exposes only
opaque message IDs, bind the owner's unique proof message and recheck its
identity and content before sending or accepting any group command.
"""
import contextvars
import datetime as dt
import hashlib
import hmac
import os
import re

def db():
    # Import shared storage only when an enabled feature actually needs it.
    from app.storage import db as connection
    return connection()

TITLE = 'سكرتارية آفاق طويق'
FORMER = 'حسابات تحاويل الشدريسي'
PURPOSE = 'secretary_group'
TEST_NOTICE = 'تم التحقق من قروب سكرتارية آفاق طويق. هذه رسالة اختبار من الوكيل لتأكيد وصول الرسائل.'
HEADER = 'سكرتارية آفاق طويق — '
AUTHORIZED = contextvars.ContextVar('secretary_group_authority', default=False)
ID_RE = re.compile(r'^(?:waweb:)?(?:true|false)_(\d+(?:-\d+)?@g\.us)_[^_]+(?:_.*)?$')
ANCHOR_RE = re.compile(r'^anchor:([0-9a-f]{64}):([0-9a-f]{64})$')
CONFIRM = re.compile(r'^نفذ\s*[:：]?\s*([0-9A-Fa-f]{6})\s*$')
OFFICE = re.compile(r'^(?:@|يا\s+)?(?:وكيل|الوكيل|مدير المكتب|المدير|المكتب)(?:\s*[:：،]\s*|\s+)(.+)$', re.S)


def enabled():
    return os.getenv('SECRETARY_GROUP_ENABLED', '0') == '1'


def fold(text):
    return ' '.join(str(text or '').translate(str.maketrans('أإآة', 'اااه')).split())


def is_target(name):
    return enabled() and fold(name) == fold(TITLE)


NOTICE_MARK = re.compile(r'سكرتارية\s+[آا]فاق\s+طويق\s*[—-]\s*تنبيه\s+الإدارة|تنبيهات\s+تأخرت\s+بسبب\s+توقف\s+القروب')


def is_notice(text):
    """Request #21 (Hind, 30 Dec 2026): a platform notice posted in the secretariat group (several unrelated alerts in one
    message) was read back as a member's request and handed whole to خالد (transport). A notice — even forwarded or
    quoted — is the platform talking, never a work request for a department."""
    value = str(text or '').lstrip('\u200e\u200f\u061c >*_').strip()
    return bool(value.startswith(HEADER) or NOTICE_MARK.search(value[:400]))


def is_secretariat_name(name):
    """The secretariat group by name, enabled or not (its members' chat is management talk, not client requests)."""
    return fold(name) == fold(TITLE)


def group_id(message_id):
    m = ID_RE.fullmatch(str(message_id or ''))
    return m[1] if m else None


def trusted_id(ids):
    valid = {group_id(i) for i in ids} - {None}
    return next(iter(valid)) if len(valid) == 1 else None


def init(c):
    c.execute("""CREATE TABLE IF NOT EXISTS secretary_group_identity(
        singleton INTEGER PRIMARY KEY CHECK(singleton=1), jid TEXT NOT NULL,
        verified_at TIMESTAMPTZ NOT NULL, display_title TEXT NOT NULL DEFAULT 'سكرتارية آفاق طويق')""")
    if not c.execute("SELECT 1 FROM information_schema.columns WHERE table_schema=current_schema() AND table_name='secretary_group_identity' AND column_name='display_title'").fetchone():
        c.execute("ALTER TABLE secretary_group_identity ADD COLUMN IF NOT EXISTS display_title TEXT NOT NULL DEFAULT 'سكرتارية آفاق طويق'")
    c.execute("""CREATE TABLE IF NOT EXISTS secretary_group_outbox(
        id BIGSERIAL PRIMARY KEY, body TEXT NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        state TEXT NOT NULL DEFAULT 'pending', task_id BIGINT, preflight_retries INTEGER NOT NULL DEFAULT 0)""")
    if not c.execute("SELECT 1 FROM information_schema.columns WHERE table_schema=current_schema() AND table_name='secretary_group_outbox' AND column_name='preflight_retries'").fetchone():
        c.execute("ALTER TABLE secretary_group_outbox ADD COLUMN IF NOT EXISTS preflight_retries INTEGER NOT NULL DEFAULT 0")
    if not c.execute("SELECT 1 FROM information_schema.columns WHERE table_schema=current_schema() AND table_name='secretary_group_outbox' AND column_name='attachment_json'").fetchone():
        c.execute("ALTER TABLE secretary_group_outbox ADD COLUMN IF NOT EXISTS attachment_json TEXT")
    c.execute("""CREATE TABLE IF NOT EXISTS secretary_group_commands(
        message_id TEXT PRIMARY KEY, jid TEXT NOT NULL, body TEXT NOT NULL,
        sender_name TEXT NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        state TEXT NOT NULL DEFAULT 'pending', reply TEXT)""")


def challenge_matches(jid, messages):
    """Single-use proof of the intended group, not a WhatsApp login/OTP.
    The owner receives the random phrase privately. Only an exact message in the
    same authenticated group can satisfy the configured SHA-256 challenge.
    It cannot replace a group identity already pinned or verified.
    """
    expected = os.getenv('SECRETARY_GROUP_BIND_SHA256', '').strip().lower()
    if not re.fullmatch(r'[a-f0-9]{64}', expected):
        return False
    for item in messages:
        if not isinstance(item, dict) or group_id(item.get('id')) != jid:
            continue
        body = str(item.get('text') or '').strip()
        if body and hmac.compare_digest(hashlib.sha256(body.encode()).hexdigest(), expected):
            return True
    return False


def sha(value):
    return hashlib.sha256(str(value).encode()).hexdigest()


def anchor_position(anchor, messages):
    match = ANCHOR_RE.fullmatch(str(anchor or ''))
    if not match:
        return None
    # The unique actual message, not a later message repeating the phrase.
    matches = []
    for pos, m in enumerate(messages):
        if not isinstance(m, dict):
            continue
        raw = str(m.get('id') or '')
        if raw and hmac.compare_digest(sha(raw), match[1]):
            text = str(m.get('text') or '')
            # 25 Dec 2026: a moved proof (the office's own post) is hashed in the whitespace-normalized form.
            if (hmac.compare_digest(sha(text.strip()), match[2])
                    or hmac.compare_digest(sha(' '.join(text.split())), match[2])):
                matches.append(pos)
    id_count = sum(1 for m in messages if isinstance(m, dict) and m.get('id') and
                   hmac.compare_digest(sha(m['id']), match[1]))
    return matches[0] if len(matches) == 1 and id_count == 1 else None


def proof_anchor(messages):
    """Bind only the exact owner-provided one-time proof to its opaque message ID."""
    expected = os.getenv('SECRETARY_GROUP_BIND_SHA256', '').strip().lower()
    if not re.fullmatch(r'[a-f0-9]{64}', expected):
        return None
    matches = [m for m in messages if isinstance(m, dict) and
               hmac.compare_digest(sha(str(m.get('text') or '').strip()), expected)]
    if len(matches) != 1:
        return None
    raw = str(matches[0].get('id') or '')
    if not raw or len(raw) > 200 or any(ch.isspace() for ch in raw):
        return None
    anchor = 'anchor:' + sha(raw) + ':' + expected
    return anchor if anchor_position(anchor, messages) is not None else None


def member_after_anchor(anchor, mid, body, messages):
    pos = anchor_position(anchor, messages)
    if pos is None:
        return False
    found = [m for m in messages[pos + 1:] if isinstance(m, dict)
             and 'waweb:' + str(m.get('id') or '') == mid
             and str(m.get('text') or '') == body]
    return len(found) == 1


def test_posted(c):
    return bool(c.execute("SELECT 1 FROM secretary_group_outbox WHERE body=%s AND state='posted' LIMIT 1",
                          (TEST_NOTICE,)).fetchone())


def identity_diagnostics(messages):
    """Report structural evidence only; never log message contents or identifiers."""
    items = [m for m in messages if isinstance(m, dict)]
    ids = [str(m.get('id') or '') for m in items]
    strict = {group_id(raw) for raw in ids} - {None}
    all_jids = {jid for raw in ids for jid in re.findall(r'\d+(?:-\d+)?@g\.us', raw)}
    expected = os.getenv('SECRETARY_GROUP_BIND_SHA256', '').strip().lower()
    proof = bool(re.fullmatch(r'[a-f0-9]{64}', expected)) and any(
        hmac.compare_digest(hashlib.sha256(str(m.get('text') or '').strip().encode()).hexdigest(), expected)
        for m in items)
    # Record stable service suffix and delimiter structure, not any digits or tokens.
    shapes = set()
    for raw in ids:
        parts = raw.split('_')
        def part_shape(part):
            if part in ('true', 'false'):
                return part
            if part.startswith('waweb:') and part[6:] in ('true', 'false'):
                return 'waweb:' + part[6:]
            for suffix in ('@g.us', '@c.us', '@lid', '@s.whatsapp.net'):
                if part.endswith(suffix):
                    return ('numeric' if re.fullmatch(r'\d+(?:-\d+)?', part[:-len(suffix)]) else 'other') + suffix
            return 'token' if part else 'empty'
        shapes.add('_'.join(part_shape(part) for part in parts[:8]))
    return {'rows': len(items), 'strict_unique': len(strict), 'group_suffix_unique': len(all_jids),
            'proof_seen': proof, 'shapes': sorted(shapes)[:12]}


def observe(name, messages):
    """Bind the exact renamed group, using only the authenticated runner's read."""
    if not is_target(name):
        return None
    ids = [str(m.get('id') or '') for m in messages if isinstance(m, dict)]
    seen = trusted_id(ids)
    # A malformed or conflicting real JID must never be hidden by the anchor fallback.
    opaque = bool(ids) and all(raw and '@' not in raw for raw in ids)
    candidate = proof_anchor(messages) if opaque else None
    if not seen and not candidate and opaque:
        # 30 Dec 2026: once the proof moved to the office's own post, the original phrase is no longer on screen. Without
        # this check every read was refused and no office notice left since 25 Dec 17:44.
        with db() as c:
            stored = pinned_anchor(c)
        if stored and anchor_position(stored, messages) is not None:
            candidate = stored
    if not seen and not candidate:
        # No fallback on title alone: the original proof must remain available.
        print('SECRETARY_GROUP_IDENTITY_UNVERIFIED', 'no_unique_group_id', identity_diagnostics(messages), flush=True)
        return None
    with db() as c:
        init(c)
        c.execute("SELECT pg_advisory_xact_lock(hashtext('secretary_group_identity'))")
        row = c.execute('SELECT jid FROM secretary_group_identity WHERE singleton=1').fetchone()
        if row:
            expected = row['jid']
            if ANCHOR_RE.fullmatch(expected):
                seen = expected if opaque and anchor_position(expected, messages) is not None else None
        else:
            configured = os.getenv('SECRETARY_GROUP_JID', '').strip()
            if configured:
                # A configured binding takes precedence, even if it is malformed.
                expected = configured
            else:
                rows = c.execute("""SELECT message_id,group_name FROM whatsapp_group_messages
                    WHERE account_id='waweb' AND group_name=%s ORDER BY id DESC LIMIT 1000""",
                    (FORMER,)).fetchall()
                historical = [r['message_id'] for r in rows if fold(r['group_name']) == fold(FORMER)]
                expected = trusted_id(historical)
                # Never replace any existing historical JID, including ambiguous ones.
                if expected is None and not any('@g.us' in str(mid) for mid in historical):
                    if seen and challenge_matches(seen, messages):
                        expected = seen
                    elif opaque and candidate:
                        expected = seen = candidate
        if not seen or expected != seen:
            print('SECRETARY_GROUP_IDENTITY_UNVERIFIED', 'different_group_id' if expected else 'missing_historical_identity_or_proof', flush=True)
            return None
        c.execute("""INSERT INTO secretary_group_identity(singleton,jid,verified_at,display_title) VALUES(1,%s,NOW(),%s)
            ON CONFLICT(singleton) DO UPDATE SET verified_at=NOW(),display_title=EXCLUDED.display_title
            WHERE secretary_group_identity.jid=EXCLUDED.jid""", (seen, name))
        if not row:
            # Put a single non-sensitive test ahead of the accumulated notices.
            c.execute('INSERT INTO secretary_group_outbox(body) VALUES(%s)', (TEST_NOTICE,))
    print('SECRETARY_GROUP_IDENTITY_VERIFIED', 'anchor' if ANCHOR_RE.fullmatch(seen) else 'jid', flush=True)
    return seen


def reanchor(previous, new):
    """Move the group proof to the office's own confirmed post (owner, 25 Dec 2026: the original proof drifted out of
    the runner's reach and every secretary post failed for two days). Only from the exact current proof, which the runner
    found in the same open chat before posting."""
    if not (ANCHOR_RE.fullmatch(str(previous or '')) and ANCHOR_RE.fullmatch(str(new or ''))) or previous == new:
        return False
    with db() as c:
        init(c)
        c.execute("SELECT pg_advisory_xact_lock(hashtext('secretary_group_identity'))")
        row = c.execute("UPDATE secretary_group_identity SET jid=%s, verified_at=NOW() WHERE singleton=1 AND jid=%s RETURNING jid",
                        (new, previous)).fetchone()
    print('SECRETARY_GROUP_REANCHORED' if row else 'SECRETARY_GROUP_REANCHOR_SKIPPED', flush=True)
    return bool(row)


def pinned_anchor(c):
    """Read an already bound proof for a read-only history search even if stale."""
    init(c)
    row = c.execute('SELECT jid FROM secretary_group_identity WHERE singleton=1').fetchone()
    jid = row['jid'] if row else None
    return jid if isinstance(jid, str) and ANCHOR_RE.fullmatch(jid) else None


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


def receive(jid, mid, body, at, sender_name='', *, observed_messages=(), strict_read=False):
    """Fresh explicitly addressed commands only. Group authority is not a private phone role."""
    from app import mgmt_group
    anchor = bool(ANCHOR_RE.fullmatch(jid))
    matched = (strict_read and member_after_anchor(jid, mid, body, observed_messages)) if anchor else group_id(mid) == jid
    if not enabled() or not matched or not mgmt_group.is_recent(at) or not addressed(body):
        return False
    with db() as c:
        if current_jid(c) != jid or (anchor and not test_posted(c)):
            return False
        row = c.execute("""INSERT INTO secretary_group_commands(message_id,jid,body,sender_name)
            VALUES(%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING message_id""",
            (mid, jid, str(body)[:4000], str(sender_name or '')[:120])).fetchone()
    return bool(row)


def post(text='', *, _test=False, **attachment):
    """Queue a post with a stable-ID check enforced by the updated desktop runner."""
    if not enabled() or os.getenv('MGMT_GROUP_POST', '1') != '1':
        return None
    with db() as c:
        jid = current_jid(c)
        row = c.execute('SELECT display_title FROM secretary_group_identity WHERE singleton=1 AND jid=%s', (jid,)).fetchone() if jid else None
        anchor = bool(jid and ANCHOR_RE.fullmatch(jid))
        if anchor and not _test and not test_posted(c):
            return None
    if not jid or not row or not is_target(row['display_title']):
        return None
    from app import agent_runner
    # The anchor guard is a separate task field: an older runner must never claim it.
    identity = {'expected_group_anchor': jid} if anchor else {'expected_group_jid': jid}
    tid, _ = agent_runner.create_task('wa_group_post', {'group': row['display_title'], 'text': str(text)[:3800],
        **attachment, 'purpose': PURPOSE, **identity}, 'سكرتارية آفاق طويق')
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


def defer_file(file_name, file_b64):
    """Keep an owner-approved file until the group identity is freshly verified, then post it.

    Request #1 (Hind, 23 Dec 2026): approved statements failed with «قروب السكرتارية لم يُتحقق منه بعد»
    whenever the 30-minute verification had lapsed between two reads. The identity check is unchanged:
    flush() posts the file only through post(), i.e. only to a currently verified group. One pending copy
    per file name; a newer approval replaces the older pending file. Returns the outbox id or None.
    """
    import json
    name = str(file_name or '').strip()[:200]
    if not enabled() or not name or not file_b64:
        return None
    payload = json.dumps({'file_name': name, 'file_b64': file_b64}, ensure_ascii=False)
    caption = 'ملف: ' + name
    with db() as c:
        init(c)
        row = c.execute("""UPDATE secretary_group_outbox SET attachment_json=%s,created_at=NOW()
            WHERE id=(SELECT id FROM secretary_group_outbox WHERE state='pending' AND body=%s
                      AND attachment_json IS NOT NULL ORDER BY id DESC LIMIT 1 FOR UPDATE SKIP LOCKED)
            RETURNING id""", (payload, caption)).fetchone()
        if not row:
            row = c.execute('INSERT INTO secretary_group_outbox(body,attachment_json) VALUES(%s,%s) RETURNING id',
                            (caption, payload)).fetchone()
    try:
        # Ask the work computer to read the group now so the identity is re-verified promptly.
        from app import wa_follow
        wa_follow.secretary_tick()
    except Exception as exc:
        print('SECRETARY_GROUP_REVERIFY_QUEUE_FAILED', type(exc).__name__, flush=True)
    print('SECRETARY_GROUP_FILE_DEFERRED', row['id'], flush=True)
    return row['id']


def attachment_of(row):
    import json
    raw = row.get('attachment_json') if hasattr(row, 'get') else None
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(data, dict) or not data.get('file_name') or not data.get('file_b64'):
        return None
    return {'file_name': str(data['file_name']), 'file_b64': str(data['file_b64'])}


# Task.run installs the browser context routing before entering do_wa_group_post.
# This specific failure proves the send code was never entered; other failures
# (including uncertain delivery after pressing Enter) are never retried here.
PREFLIGHT_BROWSER_CLOSED = 'توقفت المهمة: BrowserContext.route: Target page, context or browser has been closed'


def recover_test_preflight(c):
    """Requeue only the non-sensitive test once, with terminal pre-send evidence."""
    row = c.execute("""UPDATE secretary_group_outbox o
        SET state='pending', task_id=NULL, preflight_retries=o.preflight_retries+1
        FROM runner_tasks t
        WHERE o.task_id=t.id AND o.body=%s
          AND o.state IN ('queued','uncertain') AND o.preflight_retries=0
          AND t.kind='wa_group_post' AND t.status='failed'
          AND t.params_json::jsonb->>'purpose'=%s
          AND t.params_json::jsonb->>'text'=%s
          AND NOT (t.params_json::jsonb ? 'file_b64') AND NOT (t.params_json::jsonb ? 'audio_b64')
          AND EXISTS (SELECT 1 FROM runner_steps s WHERE s.task_id=t.id AND NOT s.ok AND s.text=%s)
          AND NOT EXISTS (SELECT 1 FROM runner_steps s WHERE s.task_id=t.id AND (s.ok OR s.text<>%s))
        RETURNING o.id""", (TEST_NOTICE, PURPOSE, HEADER + 'تنبيه الإدارة\n' + TEST_NOTICE,
                          PREFLIGHT_BROWSER_CLOSED, PREFLIGHT_BROWSER_CLOSED)).fetchone()
    if row:
        print('SECRETARY_GROUP_TEST_PREFLIGHT_REQUEUED', row['id'], flush=True)
    return bool(row)


# Runner errors that can only happen BEFORE the send key/button. «تعذّر تأكيد» and «ما ظهر في القروب» are never here.
NOT_SENT = ('Locator.get_attribute: Timeout', 'Locator.click: Timeout 8000ms',
            'لم تُرسل رسالة', 'لم أضغط إرسال', 'لم تُكتب رسالة', 'واتساب ويب غير مسجّل الدخول',
            'ما لقيت قروب', 'ما لقيت خانة إرفاق', 'ما أُرسل الكشف')


def recover_unsent(c):
    """30 Dec 2026: a post that stopped before sending was dropped for good. Requeue it, at most 3 times, only when the
    task's last failed step proves nothing was sent."""
    rows = c.execute("""UPDATE secretary_group_outbox o
        SET state='pending', task_id=NULL, preflight_retries=o.preflight_retries+1
        FROM runner_tasks t
        WHERE o.task_id=t.id AND o.state='uncertain' AND o.preflight_retries<3 AND o.body<>%s
          AND t.kind='wa_group_post' AND t.status='failed' AND t.finished_at>NOW()-INTERVAL '24 hours'
          AND t.params_json::jsonb->>'purpose'=%s
          AND (SELECT NOT s.ok AND s.text LIKE ANY(%s) FROM runner_steps s WHERE s.task_id=t.id ORDER BY s.id DESC LIMIT 1)
        RETURNING o.id""", (TEST_NOTICE, PURPOSE, ['%' + x + '%' for x in NOT_SENT])).fetchall()
    if rows:
        print('SECRETARY_GROUP_UNSENT_REQUEUED', len(rows), flush=True)
    return len(rows)


def report_failed_files(c):
    """A file that will not be retried is reported in the group once; before 30 Dec 2026 it just disappeared."""
    rows = c.execute("""UPDATE secretary_group_outbox o SET state='file_failed' FROM runner_tasks t
        WHERE o.task_id=t.id AND o.state='uncertain' AND o.attachment_json IS NOT NULL AND t.status IN ('failed','stopped')
          AND t.finished_at>NOW()-INTERVAL '24 hours' RETURNING o.body""").fetchall()
    for r in rows:
        c.execute('INSERT INTO secretary_group_outbox(body) VALUES(%s)',
                  (f"⚠️ {r['body']} — ما تأكد وصوله للقروب بعد عدة محاولات من جهاز العمل. راجعوا القروب، وإذا ما وصل اكتبوا: امجد ارسل الكشف للقروب",))
    if rows:
        print('SECRETARY_GROUP_FILE_FAILED', len(rows), flush=True)
    return len(rows)


UNCERTAIN_CONFIRMATION_ERROR = 'توقفت المهمة: كتبت الرسالة لكن تعذّر تأكيد ظهورها في القروب؛ تحقّق قبل إعادة الإرسال.'


def accept_owner_confirmed_test(c, jid):
    """Recognize an already-delivered test after explicit owner evidence.

    The operator sets the exact task ID only after seeing the test in WhatsApp.
    Keep the original failed task audit intact, and never use this for a real notice.
    """
    task_id = os.getenv('SECRETARY_GROUP_OWNER_CONFIRMED_TEST_TASK_ID', '').strip()
    if not re.fullmatch(r'[1-9][0-9]{0,17}', task_id) or not ANCHOR_RE.fullmatch(jid):
        return False
    row = c.execute("""UPDATE secretary_group_outbox o
        SET state='posted'
        FROM runner_tasks t
        WHERE o.task_id=t.id AND t.id=%s AND o.body=%s AND o.state='uncertain'
          AND t.kind='wa_group_post' AND t.status='failed'
          AND t.params_json::jsonb->>'purpose'=%s
          AND t.params_json::jsonb->>'expected_group_anchor'=%s
          AND t.params_json::jsonb->>'text'=%s
          AND NOT (t.params_json::jsonb ? 'file_b64') AND NOT (t.params_json::jsonb ? 'audio_b64')
          AND EXISTS (SELECT 1 FROM runner_steps s WHERE s.task_id=t.id AND NOT s.ok AND s.text=%s)
        RETURNING o.id""", (int(task_id), TEST_NOTICE, PURPOSE, jid,
                            HEADER + 'تنبيه الإدارة\n' + TEST_NOTICE,
                            UNCERTAIN_CONFIRMATION_ERROR)).fetchone()
    if row:
        print('SECRETARY_GROUP_TEST_OWNER_CONFIRMED', task_id, 'visual_evidence', flush=True)
    return bool(row)


def archive_old_notices(c):
    """Keep pre-cutoff notices for audit; do not send or retry them.

    A notice already being sent or of uncertain delivery is never canceled,
    reset, or retried. Only still-pending notices and unclaimed queued
    outbox tasks are eligible; the test/commands are not affected.
    """
    cutoff = os.getenv('SECRETARY_GROUP_NEW_NOTICES_SINCE', '').strip()
    if not enabled() or not cutoff:
        return
    try:
        since = dt.datetime.fromisoformat(cutoff.replace('Z', '+00:00'))
        if since.tzinfo is None:
            raise ValueError('timezone required')
    except ValueError:
        print('SECRETARY_GROUP_NOTICE_CUTOFF_INVALID', flush=True)
        return
    init(c)
    c.execute("""WITH stopped AS (
        UPDATE runner_tasks t SET status='stopped',finished_at=NOW(),
            result_json='{"error":"تنبيه قديم؛ اختارت الإدارة الرسائل الجديدة فقط"}'
        FROM secretary_group_outbox o
        WHERE o.task_id=t.id AND o.created_at<%s AND o.body<>%s
          AND o.state='queued' AND t.status='queued' AND t.kind='wa_group_post'
          AND t.params_json::jsonb->>'purpose'='secretary_group'
        RETURNING t.id
    )
    UPDATE secretary_group_outbox SET state='archived_old'
    WHERE (state='pending' AND created_at<%s AND body<>%s)
       OR task_id IN (SELECT id FROM stopped)""", (since, TEST_NOTICE, since, TEST_NOTICE))


STALE_HOURS = 6
OUTAGE_MINUTES = 45


def bundle_stale(c):
    """After an outage: notices older than 6 hours become ONE summary, so today's news is not buried under old ones.
    Files and the test are untouched; the originals stay in the table as 'bundled'."""
    rows = c.execute("""SELECT id,body,created_at FROM secretary_group_outbox
        WHERE state='pending' AND attachment_json IS NULL AND body<>%s
          AND created_at<NOW()-make_interval(hours=>%s) ORDER BY id FOR UPDATE SKIP LOCKED""",
        (TEST_NOTICE, STALE_HOURS)).fetchall()
    if len(rows) < 2:
        return 0
    heads = []
    for r in reversed(rows):
        # An owner digest holds several updates; each one starts with ▫️.
        for part in reversed([p for p in str(r['body']).split('▫️')[1:]] or [str(r['body'])]):
            line = next((x.strip() for x in part.splitlines() if x.strip()), '')[:110]
            if line and line not in heads:
                heads.append(line)
    text = (f'📦 تنبيهات تأخرت بسبب توقف القروب ({len(rows)} رسالة). أحدثها أولًا، وأي رمز «نفذ» قديم فيها غير صالح:\n'
            + '\n'.join('• ' + h for h in heads[:25]) + (f'\n… و{len(heads) - 25} تنبيهًا أقدم.' if len(heads) > 25 else ''))
    c.execute("UPDATE secretary_group_outbox SET state='bundled' WHERE id=ANY(%s)", ([r['id'] for r in rows],))
    c.execute('INSERT INTO secretary_group_outbox(body) VALUES(%s)', (text[:3600],))
    print('SECRETARY_GROUP_STALE_BUNDLED', len(rows), flush=True)
    return len(rows)


def outage(now=None):
    """A short warning when notices have waited over 45 minutes, at most once per 3 hours. It never carries the notices."""
    if not enabled():
        return ''
    now = now or dt.datetime.now(dt.timezone.utc)
    with db() as c:
        init(c)
        row = c.execute("SELECT COUNT(*) n, MIN(created_at) oldest FROM secretary_group_outbox WHERE state='pending'").fetchone()
        if not row['n'] or (now - row['oldest']).total_seconds() < OUTAGE_MINUTES * 60:
            return ''
        c.execute('CREATE TABLE IF NOT EXISTS secretary_group_outages(singleton INTEGER PRIMARY KEY CHECK(singleton=1), warned_at TIMESTAMPTZ NOT NULL)')
        if not c.execute("""INSERT INTO secretary_group_outages(singleton,warned_at) VALUES(1,%s)
            ON CONFLICT(singleton) DO UPDATE SET warned_at=EXCLUDED.warned_at
            WHERE secretary_group_outages.warned_at<=EXCLUDED.warned_at-INTERVAL '3 hours' RETURNING warned_at""", (now,)).fetchone():
            return ''
    from app import mgmt_group
    why = 'جهاز العمل غير متصل' if not mgmt_group.runner_online() else 'لم يتم التحقق من القروب على واتساب ويب'
    return (f"⚠️ تنبيهات المكتب متوقفة: {row['n']} تنبيه لم يصل لقروب السكرتارية منذ "
            f"{row['oldest'].astimezone(dt.timezone(dt.timedelta(hours=3))).strftime('%d/%m %H:%M')}.\n"
            f'السبب: {why}.\nافتح واتساب ويب على جهاز العمل وتأكد أن القروب ظاهر.')


def flush(limit=5):
    from app import mgmt_group
    if not enabled() or not mgmt_group.runner_online():
        return 0
    sent = 0
    for _ in range(limit):
        with db() as c:
            archive_old_notices(c)
            jid = current_jid(c)
            if not jid:
                break
            accept_owner_confirmed_test(c, jid)
            recover_test_preflight(c)
            recover_unsent(c)
            report_failed_files(c)
            bundle_stale(c)
            row = c.execute("""SELECT id,body,attachment_json FROM secretary_group_outbox WHERE state='pending'
                ORDER BY (body=%s) DESC,(attachment_json IS NOT NULL),id LIMIT 1 FOR UPDATE SKIP LOCKED""", (TEST_NOTICE,)).fetchone()
            if not row:
                break
            if ANCHOR_RE.fullmatch(jid) and row['body'] != TEST_NOTICE and not test_posted(c):
                break
            # Never blindly repeat a task if the process stops after the external queue accepts it.
            c.execute("UPDATE secretary_group_outbox SET state='dispatching' WHERE id=%s", (row['id'],))
        try:
            attachment = attachment_of(row)
            if attachment:
                # Owner, 16 Dec 2026: the statement goes as the PDF only, never as text.
                tid = post('', **attachment)
            else:
                tid = post(HEADER + 'تنبيه الإدارة\n' + row['body'], _test=row['body'] == TEST_NOTICE)
            state = 'queued' if tid else 'pending'
        except Exception:
            tid, state = None, 'uncertain'
        with db() as c:
            c.execute('UPDATE secretary_group_outbox SET state=%s,task_id=%s WHERE id=%s', (state, tid, row['id']))
        if tid:
            print('SECRETARY_GROUP_OUTBOX_QUEUED', tid, 'test' if row['body'] == TEST_NOTICE else 'file' if attachment else 'notice', flush=True)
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
