"""Read-only health of the work computer's WhatsApp Web (طلب هند #15، 30 Dec 2026).

The office had no tool to tell «the computer is off» from «WhatsApp Web is logged out» from «the read is still waiting
in the queue». Every department now answers «وش وضع واتساب جهاز العمل؟» from the runner tables themselves:
- the work computer: last contact and online/offline;
- WhatsApp Web: the last group read/post that finished, and whether the latest failure says it is logged out;
- the queue: WhatsApp reads/posts waiting and running, with their age;
- delivery: the last day's reads/posts done vs failed, the latest errors, and the secretary-group notices
  (posted / unconfirmed / waiting).
Nothing is changed, sent or retried here.
"""
import datetime as dt
import json

from app.storage import db

KSA = dt.timezone(dt.timedelta(hours=3))
WA_KINDS = ['wa_group_read', 'wa_group_post']
LOGGED_OUT = 'غير مسجّل الدخول'


def _clock(ts):
    return ts.astimezone(KSA).strftime('%d/%m %H:%M') if ts else '—'


def _ago(ts, now):
    if not ts:
        return 'لم يحدث'
    minutes = int((now - ts).total_seconds() // 60)
    if minutes < 1:
        return 'الآن'
    if minutes < 60:
        return f'قبل {minutes} دقيقة'
    hours = minutes // 60
    return f'قبل {hours} ساعة' if hours < 48 else f'قبل {hours // 24} يوم'


def _error(raw):
    try:
        return str((json.loads(raw or '{}') or {}).get('error') or '').strip()
    except ValueError:
        return ''


def _group(raw):
    try:
        p = json.loads(raw or '{}') or {}
    except ValueError:
        return ''
    return str(p.get('group') or '، '.join(p.get('groups') or []) or ('القروبات النشطة' if p.get('unread') else ''))[:60]


def snapshot(now=None, hours=24):
    """Plain numbers for the report (and the tests)."""
    from app import agent_runner
    agent_runner.init()
    now = now or dt.datetime.now(dt.timezone.utc)
    since = now - dt.timedelta(hours=hours)
    with db() as c:
        seen = c.execute('SELECT MAX(last_seen) s FROM runner_devices WHERE enabled').fetchone()['s']
        queued = c.execute('''SELECT kind, COUNT(*) n, MIN(created_at) oldest FROM runner_tasks
            WHERE status='queued' AND kind = ANY(%s) GROUP BY kind''', (WA_KINDS,)).fetchall()
        running = c.execute('''SELECT id, kind, params_json, started_at FROM runner_tasks
            WHERE status IN ('running','stopping') ORDER BY started_at LIMIT 3''').fetchall()
        counts = c.execute('''SELECT kind, status, COUNT(*) n FROM runner_tasks
            WHERE kind = ANY(%s) AND finished_at>%s GROUP BY kind, status''', (WA_KINDS, since)).fetchall()
        last_ok = c.execute('''SELECT kind, MAX(finished_at) t FROM runner_tasks
            WHERE kind = ANY(%s) AND status='done' GROUP BY kind''', (WA_KINDS,)).fetchall()
        failures = c.execute('''SELECT id, kind, params_json, result_json, finished_at FROM runner_tasks
            WHERE kind = ANY(%s) AND status='failed' AND finished_at>%s ORDER BY finished_at DESC LIMIT 5''',
                             (WA_KINDS, since)).fetchall()
        outbox = []
        if c.execute("SELECT to_regclass('secretary_group_outbox') t").fetchone()['t']:
            outbox = c.execute('''SELECT state, COUNT(*) n, MIN(created_at) oldest FROM secretary_group_outbox
                WHERE created_at>%s GROUP BY state''', (since,)).fetchall()
    done = {(r['kind'], r['status']): r['n'] for r in counts}
    latest_ok = {r['kind']: r['t'] for r in last_ok}
    last_success = max([t for t in latest_ok.values() if t] or [None], key=lambda t: t or dt.datetime.min.replace(tzinfo=dt.timezone.utc))
    logged_out = bool(failures) and LOGGED_OUT in _error(failures[0]['result_json']) and \
        (not last_success or failures[0]['finished_at'] > last_success)
    return {
        'now': now, 'seen': seen,
        'online': bool(seen) and (now - seen).total_seconds() < agent_runner.ONLINE_SECONDS,
        'queued': {r['kind']: (r['n'], r['oldest']) for r in queued},
        'running': [dict(r) for r in running],
        'done': done, 'last_ok': latest_ok, 'logged_out': logged_out,
        'failures': [dict(r) for r in failures],
        'outbox': {r['state']: (r['n'], r['oldest']) for r in outbox},
    }


def verdict(s):
    """One line: what is wrong first, in the order to fix it."""
    now = s['now']
    if not s['online']:
        return ('🔴 جهاز العمل غير متصل (آخر اتصال ' + _clock(s['seen']) + '). لن تُقرأ القروبات ولن تُرسل رسائل حتى يعود: '
                'شغّل «جهاز آفاق طويق» من سطح المكتب وتأكد أن الكمبيوتر ليس في وضع السكون.')
    if s['logged_out']:
        return '🔴 واتساب ويب على جهاز العمل خرج من الحساب: امسح رمز QR من جوال رقم الوكيل في نافذة كروم الخاصة بالبرنامج.'
    for r in s['running']:
        if r['started_at'] and (now - r['started_at']).total_seconds() > 15 * 60:
            return (f"🟠 الجهاز متصل لكنه عالق في المهمة #{r['id']} منذ {_clock(r['started_at'])}؛ "
                    'القراءات التالية تنتظرها. إذا لم تنتهِ خلال دقائق أغلق النافذة السوداء وشغّل البرنامج من جديد.')
    waiting = [v for v in s['queued'].values()]
    oldest = min([o for _, o in waiting if o] or [None], key=lambda t: t or now)
    if oldest and (now - oldest).total_seconds() > 15 * 60:
        return f'🟠 الجهاز متصل لكن قراءات/رسائل واتساب تنتظر في الدور منذ {_clock(oldest)}؛ الدور مزدحم أو الجهاز مشغول بمهمة طويلة.'
    if s['failures'] and not any(s['last_ok'].values()):
        return '🟠 الجهاز متصل لكن لم تنجح أي قراءة أو رسالة واتساب بعد؛ راجع آخر الأخطاء أدناه.'
    return '🟢 جهاز العمل متصل وواتساب ويب يعمل.'


def report(hours=24):
    try:
        s = snapshot(hours=hours)
    except Exception as exc:
        return f'تعذر فحص حالة جهاز العمل الآن ({type(exc).__name__}).'
    now = s['now']
    lines = ['📶 حالة واتساب جهاز العمل', verdict(s), '',
             f"🖥 آخر اتصال للجهاز: {_clock(s['seen'])} ({_ago(s['seen'], now)})"]
    names = {'wa_group_read': 'قراءة القروبات', 'wa_group_post': 'الإرسال في القروبات'}
    for kind, label in names.items():
        ok, bad = s['done'].get((kind, 'done'), 0), s['done'].get((kind, 'failed'), 0)
        lines.append(f"• {label}: آخر نجاح {_clock(s['last_ok'].get(kind))} — آخر {hours} ساعة: ✅ {ok} / ❌ {bad}")
        n, oldest = s['queued'].get(kind, (0, None))
        if n:
            lines.append(f'  ⏳ بالانتظار: {n} (الأقدم {_clock(oldest)})')
    for r in s['running']:
        lines.append(f"▶️ يعمل الآن: المهمة #{r['id']} ({names.get(r['kind'], r['kind'])}"
                     f"{' — ' + _group(r['params_json']) if _group(r['params_json']) else ''}) منذ {_clock(r['started_at'])}")
    if s['failures']:
        lines.append('')
        lines.append('آخر الأخطاء:')
        for f in s['failures']:
            group = _group(f['params_json'])
            lines.append(f"❌ #{f['id']} {_clock(f['finished_at'])}{' «' + group + '»' if group else ''}: "
                         f"{(_error(f['result_json']) or 'بدون سبب مسجل')[:140]}")
    if s['outbox']:
        labels = {'posted': '✅ وصلت', 'uncertain': '⚠️ غير مؤكدة', 'pending': '⏳ تنتظر', 'archived': '🗄 مؤرشفة'}
        parts = [f"{labels.get(k, k)} {n}" for k, (n, _) in sorted(s['outbox'].items())]
        lines.append('')
        lines.append(f'🔔 تنبيهات قروب السكرتارية آخر {hours} ساعة: ' + ' · '.join(parts))
        pending = s['outbox'].get('pending')
        if pending and pending[1]:
            lines.append(f'  أقدم تنبيه لم يُرسل: {_clock(pending[1])}')
    lines.append('')
    lines.append('قراءة فقط — لم يُرسل أو يُعاد شيء.')
    return '\n'.join(lines)
