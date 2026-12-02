"""One-time official email with several attachments: sent once, never repeated."""
import base64

from app import agent_runner, finance_seed, spacemail
from app.storage import db


def test_send_email_once(monkeypatch):
    sent, told = [], []
    monkeypatch.setattr(spacemail, 'send', lambda uid, to, subject, body, att=None, **k: sent.append((to, len(att))) or '<id@x>')
    monkeypatch.setattr(agent_runner, 'notify', lambda t: told.append(t))
    b = {'key': 'test-send-email-1', 'send_email': {'to': 'a@b.com', 'subject': 's', 'body': 'b',
         'files': [{'name': 'a.pdf', 'type': 'application/pdf', 'b64': base64.b64encode(b'%PDF').decode()}] * 2}}
    with db() as c:
        c.execute("CREATE TABLE IF NOT EXISTS system_migrations(key TEXT PRIMARY KEY,applied_at TIMESTAMPTZ NOT NULL)")
        c.execute("DELETE FROM system_migrations WHERE key='test-send-email-1'")
    try:
        r = finance_seed.apply_send_email(b)
        if r.get('error') == 'mailbox_not_connected':
            assert not sent and told
        else:
            assert r['sent'] and sent == [('a@b.com', 2)]
        assert finance_seed.apply_send_email(b) == {'already_applied': True}
    finally:
        with db() as c:
            c.execute("DELETE FROM system_migrations WHERE key='test-send-email-1'")
