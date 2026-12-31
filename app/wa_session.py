"""Health log of the work computer's WhatsApp Web session (request #29, هند/دانة, 31 Dec 2026).

On 30 and 31 Dec 2026 office notices stopped reaching «سكرتارية آفاق طويق» and the office only found out from a member's
report. The outage warning said «لم يتم التحقق من القروب على واتساب ويب» for every cause, and nothing recorded when the
session went down or came back.

Every few minutes `check()` reads what the server already knows (the runner heartbeat, the last WhatsApp Web task and
its last step, the age of the group proof), names ONE state, and stores a row in `wa_session_events` only when the
state changes: that table is the connect/disconnect log. A down state that lasts GRACE_MINUTES alerts the owner once,
with the exact cause and how often it happened in the last 48 hours; the recovery is logged and reported with the
downtime. No message text, phone number or group id is ever stored here.
"""
import datetime as dt

GRACE_MINUTES = 10        # a short blip (runner restart, one failed read) is logged but not alerted
UNVERIFIED_MINUTES = 30   # same window as secretary_group.current_jid
RECENT_HOURS = 2          # older WhatsApp Web tasks say nothing about the session now
RIYADH = dt.timezone(dt.timedelta(hours=3))

OK = 'ok'
REASONS = {
    'runner_offline': 'جهاز العمل غير متصل بالخادم (برنامج الوكيل مغلق أو الجهاز نائم أو بلا إنترنت)',
    'logged_out': 'واتساب ويب خرج من الحساب على جهاز العمل — يلزم مسح رمز QR من جوال رقم الوكيل',
    'browser_closed': 'نافذة كروم الخاصة بالبرنامج أُغلقت أو انهارت أثناء مهمة واتساب ويب',
    'group_missing': 'واتساب ويب مفتوح لكن قروب السكرتارية لم يظهر في قائمة المحادثات',
    'group_unverified': 'واتساب ويب يعمل لكن لم تُقرأ هوية قروب السكرتارية منذ أكثر من 30 دقيقة',
    'task_failing': 'مهام واتساب ويب تفشل على جهاز العمل',
}
FIX = {
    'runner_offline': 'شغّل برنامج الوكيل على جهاز العمل وتأكد من الإنترنت.',
    'logged_out': 'افتح نافذة كروم الخاصة بالبرنامج وامسح رمز QR من جوال رقم الوكيل.',
    'browser_closed': 'أعد تشغيل برنامج الوكيل على جهاز العمل (يفتح كروم من جديد).',
    'group_missing': 'افتح واتساب ويب على جهاز العمل وتأكد أن قروب «سكرتارية آفاق طويق» ظاهر ولم يُؤرشف.',
    'group_unverified': 'افتح قروب السكرتارية في واتساب ويب على جهاز العمل حتى تُقرأ رسائله.',
    'task_failing': 'افتح سجل مهام جهاز العمل وراجع آخر خطوة فاشلة.',
}
# The runner's own failure texts (desktop-runner/afaq_runner.py and secretary_group.PREFLIGHT_BROWSER_CLOSED).
MARKERS = (
    ('logged_out', ('غير مسجّل الدخول', 'غير مسجل الدخول', 'رمز QR')),
    ('browser_closed', ('has been closed', 'Browser closed', 'Target closed')),
    ('group_missing', ('ما لقيت قروب',)),
)


def db():
    from app.storage import db as connection
    return connection()


def classify(runner_online, task_status=None, last_step='', proof_age_minutes=None, secretary_enabled=True):
    """One state from the evidence. Pure, so the order of causes is tested: the deepest known cause wins."""
    if not runner_online:
        return 'runner_offline'
    if task_status in ('failed', 'stopped'):
        text = str(last_step or '')
        for state, marks in MARKERS:
            if any(m in text for m in marks):
                return state
        return 'task_failing'
    if secretary_enabled and (proof_age_minutes is None or proof_age_minutes > UNVERIFIED_MINUTES):
        return 'group_unverified'
    return OK


def init(c):
    c.execute("""CREATE TABLE IF NOT EXISTS wa_session_events(
        id BIGSERIAL PRIMARY KEY, state TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '',
        at TIMESTAMPTZ NOT NULL, alerted BOOLEAN NOT NULL DEFAULT FALSE)""")
    c.execute('CREATE INDEX IF NOT EXISTS wa_session_events_at ON wa_session_events(at)')


def evidence(c, now):
    """(runner_online, last task status, its last step text, proof age in minutes) from the server's own tables."""
    from app import agent_runner, secretary_group
    agent_runner.init()
    seen = c.execute('SELECT MAX(last_seen) s FROM runner_devices WHERE enabled').fetchone()['s']
    online = bool(seen) and (now - seen).total_seconds() < agent_runner.ONLINE_SECONDS
    task = c.execute("""SELECT id,status FROM runner_tasks WHERE kind IN ('wa_group_read','wa_group_post')
        AND status IN ('done','failed','stopped') AND finished_at>%s ORDER BY finished_at DESC LIMIT 1""",
        (now - dt.timedelta(hours=RECENT_HOURS),)).fetchone()
    step = ''
    if task and task['status'] != 'done':
        row = c.execute('SELECT text FROM runner_steps WHERE task_id=%s AND NOT ok ORDER BY id DESC LIMIT 1',
                        (task['id'],)).fetchone()
        step = row['text'] if row else ''
    age = None
    if secretary_group.enabled():
        secretary_group.init(c)
        row = c.execute('SELECT verified_at FROM secretary_group_identity WHERE singleton=1').fetchone()
        if row:
            age = (now - row['verified_at']).total_seconds() / 60
    return online, task['status'] if task else None, step, age, secretary_group.enabled()


def at_text(at):
    return at.astimezone(RIYADH).strftime('%d/%m %H:%M')


def span_text(delta):
    minutes = max(1, int(delta.total_seconds() // 60))
    return f'{minutes} دقيقة' if minutes < 60 else f'{minutes // 60} ساعة و{minutes % 60} دقيقة'


def drops(c, now, hours=48):
    return c.execute("SELECT COUNT(*) n FROM wa_session_events WHERE state<>%s AND at>%s",
                     (OK, now - dt.timedelta(hours=hours))).fetchone()['n']


def check(now=None):
    """Record a state change and return the one alert due now for the owner ('' when nothing is due)."""
    now = now or dt.datetime.now(dt.timezone.utc)
    with db() as c:
        init(c)
        c.execute("SELECT pg_advisory_xact_lock(hashtext('wa_session_events'))")
        online, status, step, age, enabled = evidence(c, now)
        state = classify(online, status, step, age, enabled)
        last = c.execute('SELECT * FROM wa_session_events ORDER BY id DESC LIMIT 1').fetchone()
        if not last or last['state'] != state:
            detail = REASONS.get(state, '') if state != 'task_failing' else REASONS[state] + ': ' + ' '.join(str(step).split())[:160]
            c.execute('INSERT INTO wa_session_events(state,detail,at) VALUES(%s,%s,%s)', (state, detail, now))
            print('WA_SESSION_STATE', last['state'] if last else '-', '->', state, flush=True)
            if state == OK and last and last['alerted']:
                return (f"✅ عاد اتصال واتساب ويب على جهاز العمل ({at_text(now)}) بعد انقطاع {span_text(now - last['at'])}.\n"
                        'التنبيهات المتأخرة تُرسل الآن لقروب السكرتارية.')
            return ''
        if state == OK or last['alerted'] or now - last['at'] < dt.timedelta(minutes=GRACE_MINUTES):
            return ''
        c.execute('UPDATE wa_session_events SET alerted=TRUE WHERE id=%s', (last['id'],))
        count = drops(c, now)
    repeat = f'\nتكرر الانقطاع {count} مرات خلال آخر 48 ساعة.' if count > 1 else ''
    return (f"⚠️ انقطع واتساب ويب على جهاز العمل منذ {at_text(last['at'])}.\n"
            f"السبب: {last['detail'] or REASONS.get(state, state)}.{repeat}\n"
            f"المطلوب: {FIX.get(state, '')}\nتنبيهات المكتب تنتظر في الطابور ولن تضيع.")


def reason(c=None):
    """The current cause in words, for secretary_group.outage(); '' when the log is empty or says ok."""
    try:
        if c is None:
            with db() as conn:
                return reason(conn)
        init(c)
        row = c.execute('SELECT state,detail,at FROM wa_session_events ORDER BY id DESC LIMIT 1').fetchone()
        if not row or row['state'] == OK:
            return ''
        return f"{row['detail'] or REASONS.get(row['state'], row['state'])} (منذ {at_text(row['at'])})"
    except Exception:
        return ''


def history(hours=48, now=None):
    """The connect/disconnect log, newest first: [{'state','detail','at'}]."""
    now = now or dt.datetime.now(dt.timezone.utc)
    with db() as c:
        init(c)
        rows = c.execute('SELECT state,detail,at FROM wa_session_events WHERE at>%s ORDER BY id DESC LIMIT 200',
                         (now - dt.timedelta(hours=hours),)).fetchall()
    return [{'state': r['state'], 'detail': r['detail'], 'at': r['at'].isoformat()} for r in rows]
