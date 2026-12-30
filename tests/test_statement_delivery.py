"""30 Dec 2026: «أمجد أصلًا ما قاعد يرسل كشف الحساب» — a statement is retried when nothing left, and reported when it fails."""
import os

import pytest

os.environ.setdefault('DATABASE_URL', 'postgresql://unused@localhost/unused')


def test_statement_is_retried_then_reported_once(monkeypatch):
    from app import agent_runner, mgmt_group, secretary_group as sg, wa_follow
    monkeypatch.setenv('SECRETARY_GROUP_ENABLED', '1')
    monkeypatch.delenv('SECRETARY_GROUP_NEW_NOTICES_SINCE', raising=False)
    try:
        agent_runner.init()
        from app.storage import db
        with db() as c:
            sg.init(c)
            c.execute('DELETE FROM secretary_group_outbox')
            c.execute('DELETE FROM secretary_group_identity')
            c.execute("INSERT INTO secretary_group_identity(singleton,jid,verified_at,display_title) VALUES(1,'120363@g.us',NOW(),%s)", (sg.TITLE,))
    except Exception as exc:
        pytest.skip(f'database unavailable: {type(exc).__name__}')
    monkeypatch.setattr(mgmt_group, 'runner_online', lambda: True)
    monkeypatch.setattr(wa_follow, 'secretary_tick', lambda: None)
    assert sg.defer_file('كشف الشدريسي 2026-12.pdf', 'QUJD' * 40)

    def fail(text):
        with db() as c:
            row = c.execute("SELECT task_id FROM secretary_group_outbox WHERE attachment_json IS NOT NULL AND state='queued'").fetchone()
            if not row:
                return False
            c.execute("UPDATE runner_tasks SET status='failed', finished_at=NOW() WHERE id=%s", (row['task_id'],))
            c.execute("INSERT INTO runner_steps(task_id,text,ok,created_at) VALUES(%s,%s,FALSE,NOW())", (row['task_id'], text))
            c.execute("UPDATE secretary_group_outbox SET state='uncertain' WHERE task_id=%s", (row['task_id'],))
        return True
    tries = 0
    for _ in range(6):
        sg.flush()
        tries += fail('توقفت المهمة: ما ظهر زر الإرسال في معاينة الملف؛ ما أُرسل الكشف. عناصر الصفحة: x')
    with db() as c:
        rows = c.execute('SELECT body, state, attachment_json IS NOT NULL AS file FROM secretary_group_outbox ORDER BY id').fetchall()
        c.execute('DELETE FROM secretary_group_outbox')
    assert tries == 4 and [r['state'] for r in rows if r['file']] == ['file_failed']
    notes = [r['body'] for r in rows if not r['file']]
    assert len(notes) == 1 and 'امجد ارسل الكشف' in notes[0]

    sg.defer_file('كشف الشدريسي 2026-12.pdf', 'QUJD' * 40)  # it may have arrived: reported, never sent twice
    sg.flush()
    assert fail('توقفت المهمة: أرفقت ملف الكشف لكن ما ظهر في القروب')
    sg.flush()
    with db() as c:
        assert c.execute("SELECT state FROM secretary_group_outbox WHERE attachment_json IS NOT NULL").fetchone()['state'] == 'file_failed'
        for t in ('secretary_group_outbox', 'secretary_group_identity'):
            c.execute(f'DELETE FROM {t}')
