"""One-time send of owner-named PDFs: sent once, never repeated; a closed window is reported to the owner."""
import base64
import contextlib

from app import agent_runner, finance_seed, zernio_whatsapp as z
from app.storage import db


def test_send_files_once(monkeypatch):
    sent, told = [], []

    class C:
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False

    async def open_conv(c, target): return 'conv-1'

    async def send(target, content, name, caption='', **kw):
        sent.append((target, name, kw['expected_conversation']))
        return {'status': 'accepted'}
    monkeypatch.setattr(z, 'client', lambda: C())
    monkeypatch.setattr(z, 'open_conversation', open_conv)
    monkeypatch.setattr(z, 'send_document', send)
    monkeypatch.setattr(z, 'account_id', lambda: 'acc')
    monkeypatch.setattr(z, 'dispatch_guard', lambda cb: contextlib.nullcontext())
    monkeypatch.setattr(agent_runner, 'notify', lambda t: told.append(t))
    b = {'key': 'test-send-files-1', 'send_files': {'to': '+966530130435', 'label': 'x',
         'files': [{'name': 'a.pdf', 'b64': base64.b64encode(b'%PDF-1.4 x').decode()}]}}
    with db() as c:
        c.execute("CREATE TABLE IF NOT EXISTS system_migrations(key TEXT PRIMARY KEY,applied_at TIMESTAMPTZ NOT NULL)")
        c.execute("DELETE FROM system_migrations WHERE key='test-send-files-1'")
    try:
        r = finance_seed.apply_send_files(b)
        assert r['sent'] == ['a.pdf'] and sent and not told
        assert finance_seed.apply_send_files(b) == {'already_applied': True} and len(sent) == 1
    finally:
        with db() as c:
            c.execute("DELETE FROM system_migrations WHERE key='test-send-files-1'")
