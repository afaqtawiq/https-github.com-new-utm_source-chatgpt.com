"""طلب هند #15 (30 Dec 2026): a read-only check of the work computer's WhatsApp Web and its delivery log."""
import datetime as dt
import json

import pytest

NOW = dt.datetime(2026, 12, 30, 9, 0, tzinfo=dt.timezone.utc)


def _base(**over):
    s = {'now': NOW, 'seen': NOW - dt.timedelta(seconds=10), 'online': True, 'queued': {}, 'running': [],
         'done': {}, 'last_ok': {'wa_group_read': NOW - dt.timedelta(minutes=3)}, 'logged_out': False,
         'failures': [], 'outbox': {}}
    s.update(over)
    return s


def test_verdict_names_the_first_thing_to_fix():
    from app import wa_status
    assert wa_status.verdict(_base()).startswith('🟢')
    off = wa_status.verdict(_base(online=False, seen=NOW - dt.timedelta(hours=2)))
    assert off.startswith('🔴') and 'جهاز العمل غير متصل' in off
    assert 'QR' in wa_status.verdict(_base(logged_out=True))
    stuck = wa_status.verdict(_base(running=[{'id': 10267, 'kind': 'wa_group_read', 'params_json': '{}',
                                              'started_at': NOW - dt.timedelta(minutes=40)}]))
    assert '#10267' in stuck and 'عالق' in stuck
    waiting = wa_status.verdict(_base(queued={'wa_group_read': (7, NOW - dt.timedelta(minutes=50))}))
    assert 'تنتظر في الدور' in waiting


def test_report_reads_the_runner_tables():
    try:
        from app.storage import db
        from app import agent_runner, wa_status
        agent_runner.init()
    except Exception as exc:
        pytest.skip(f'database unavailable: {type(exc).__name__}')
    now = dt.datetime.now(dt.timezone.utc)
    with db() as c:
        ids = [r['id'] for r in (
            c.execute('''INSERT INTO runner_tasks(kind,params_json,status,created_by,result_json,created_at,started_at,finished_at)
                VALUES('wa_group_read',%s,'failed','test-wa-status',%s,%s,%s,%s) RETURNING id''',
                      (json.dumps({'groups': ['تخليص معاملات الديار']}, ensure_ascii=False),
                       json.dumps({'error': 'واتساب ويب غير مسجّل الدخول على جهاز العمل'}, ensure_ascii=False),
                       now, now, now)).fetchone(),
            c.execute('''INSERT INTO runner_tasks(kind,params_json,status,created_by,created_at)
                VALUES('wa_group_read',%s,'queued','test-wa-status',%s) RETURNING id''',
                      (json.dumps({'groups': ['افاق طويق لوجستيك']}, ensure_ascii=False), now - dt.timedelta(minutes=30))).fetchone())]
    try:
        text = wa_status.report()
        s = wa_status.snapshot()
    finally:
        with db() as c:
            c.execute('DELETE FROM runner_tasks WHERE id = ANY(%s)', (ids,))
    assert 'حالة واتساب جهاز العمل' in text and 'قراءة فقط' in text
    assert f'#{ids[0]}' in text and 'تخليص معاملات الديار' in text
    assert s['queued']['wa_group_read'][0] >= 1


def test_every_department_has_the_tool():
    from app import command_agent, virtual_office
    assert 'whatsapp_status' in command_agent.HANDLERS
    assert 'whatsapp_status' in virtual_office.COMMON
    assert 'whatsapp_status' not in command_agent.EXTERNAL
