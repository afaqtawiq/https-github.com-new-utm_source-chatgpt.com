"""Owner (15 Dec 2026): the departments follow every WhatsApp group with new messages."""
from app import agent_runner, wa_follow


def test_one_unread_read_at_a_time():
    agent_runner.init()
    with agent_runner.db() as c:
        c.execute("DELETE FROM runner_tasks WHERE kind='wa_group_read'")
    tid = wa_follow.tick()
    assert tid
    assert wa_follow.tick() is None  # still queued: no second one
    with agent_runner.db() as c:
        row = c.execute('SELECT params_json FROM runner_tasks WHERE id=%s', (tid,)).fetchone()
    assert '"unread": true' in row['params_json']


def test_management_reads_even_without_unread(monkeypatch):
    from app import mgmt_group
    monkeypatch.setattr(mgmt_group, 'runner_online', lambda: True)
    with agent_runner.db() as c:
        c.execute("DELETE FROM runner_tasks WHERE kind='wa_group_read'")
    tid = wa_follow.management_tick()
    assert tid
    assert wa_follow.management_tick() is None
    with agent_runner.db() as c:
        row = c.execute('SELECT params_json FROM runner_tasks WHERE id=%s', (tid,)).fetchone()
    import json
    params = json.loads(row['params_json'])
    assert mgmt_group.GROUP_TITLE in params['groups']
    assert not params.get('unread')


def test_noura_presence_reply_does_not_need_model():
    from app import mgmt_group
    assert 'معكم في القروب' in mgmt_group.web_answer('نورة هل انتي معنا')
    assert 'نورة' in mgmt_group.web_answer('نورة، هل أنتِ معانا؟')


def test_same_account_manual_presence_not_agent_reply():
    from app import mgmt_group as mg
    from app.storage import db, utcnow
    with db() as c:
        mg.init(c)
        c.execute("DELETE FROM mgmt_group_commands WHERE message_id IN ('mgmt_test_own1','mgmt_test_own2')")
    try:
        assert mg.note_web_observation(mg.GROUP_TITLE, 'mgmt_test_own1', 'نورة هل انتي معنا', utcnow(), True)
        assert not mg.note_web_observation(mg.GROUP_TITLE, 'mgmt_test_own1', 'نورة هل انتي معنا', utcnow(), True)
        assert not mg.note_web_observation(mg.GROUP_TITLE, 'mgmt_test_own2', 'نورة — المحاسبة:\nنعم، معكم في القروب.', utcnow(), True)
        assert not mg.note_web_observation('قروب آخر', 'mgmt_test_own2', 'نورة هل انتي معنا', utcnow(), True)
    finally:
        with db() as c:
            c.execute("DELETE FROM mgmt_group_commands WHERE message_id IN ('mgmt_test_own1','mgmt_test_own2')")


def test_management_whatsapp_localized_dates():
    import datetime as dt
    from app.shadrisi_exchange import management_message_time, RIYADH
    now = dt.datetime(2026, 12, 16, 8, 30, tzinfo=RIYADH)
    expected = now.replace(minute=26)
    assert management_message_time('[٨:٢٦ ص، ١٦/١٢/٢٠٢٦] عضو:', now) == expected
    assert management_message_time('[8:26 AM, 12/16/26] عضو:', now) == expected
    assert management_message_time('[08:26, 2026-12-16] عضو:', now) == expected
    assert management_message_time('', now) is None
