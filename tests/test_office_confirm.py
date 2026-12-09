import uuid

import sys
import types

from app import virtual_office as vo
from app.storage import db


def test_office_confirm_runs_code_prepared_on_owner_whatsapp(monkeypatch):
    command_agent = types.SimpleNamespace(CONFIRM_PREFIX='__agent_action__:', OFFICE_CHAT=('office', 'office'),
                                          execute_confirmed=lambda c, raw: 'OK ' + raw)
    monkeypatch.setitem(sys.modules, 'app.command_agent', command_agent)
    import app
    monkeypatch.setattr(app, 'command_agent', command_agent, raising=False)
    monkeypatch.setenv('WHATSAPP_COMMAND_OWNER', '0507665873')
    with db() as c:
        c.execute('''CREATE TABLE IF NOT EXISTS whatsapp_admin_audit(event_id TEXT PRIMARY KEY, sender TEXT NOT NULL,
            conversation_id TEXT NOT NULL, command TEXT NOT NULL, reply TEXT NOT NULL, created_at TIMESTAMPTZ DEFAULT NOW())''')
        c.execute('''CREATE TABLE IF NOT EXISTS whatsapp_voice_pending(token TEXT PRIMARY KEY, sender TEXT NOT NULL,
            conversation_id TEXT NOT NULL, command TEXT NOT NULL, expires_at TIMESTAMPTZ NOT NULL, consumed BOOLEAN DEFAULT FALSE)''')
        c.execute("DELETE FROM whatsapp_admin_audit")
        c.execute("INSERT INTO whatsapp_admin_audit(event_id,sender,conversation_id,command,reply) VALUES(%s,'+966507665873','conv-o','x','y')",
                  (uuid.uuid4().hex,))
    assert vo.owner_chat() == ('+966507665873', 'conv-o')
    token = uuid.uuid4().hex[:6].upper()
    with db() as c:
        c.execute("""INSERT INTO whatsapp_voice_pending(token,sender,conversation_id,command,expires_at)
            VALUES(%s,'966507665873','conv-o',%s,NOW()+interval '1 hour')""", (token, command_agent.CONFIRM_PREFIX + '{"tool":"publish_video","video_id":14}'))
    with db() as c:
        assert vo.confirm(c, token, command_agent.OFFICE_CHAT).startswith('OK ')
        assert 'غير صحيح' in vo.confirm(c, token, command_agent.OFFICE_CHAT)  # one use
