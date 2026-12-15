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
