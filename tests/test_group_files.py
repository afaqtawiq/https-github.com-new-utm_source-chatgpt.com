"""Owner, 15 Dec 2026: نورة collects the files of «مدى التطوير» from WhatsApp and finishes the request with them."""
import json

import pytest


def test_collect_then_finish_the_request(monkeypatch):
    try:
        from app.storage import db
        from app import agent_runner, group_files, staff_documents, virtual_office, owner_briefing
        agent_runner.init()
        staff_documents.init()
    except Exception as exc:
        pytest.skip(f'database unavailable: {type(exc).__name__}')
    asked, sent = [], []

    async def deliver(text, urgent=False):
        sent.append(text)
    monkeypatch.setattr(virtual_office, 'ask', lambda key, text, author, **k: asked.append((key, text, k.get('owner'))) or 'تم ✅')
    monkeypatch.setattr(owner_briefing, 'deliver', deliver)
    msg = group_files.start('مدى التطوير', 'افتحي فاتورة وسجلي كل الفواتير والمدفوعات', 'finance', 'المدير', 'office:test-gf')
    tid = int(msg.split('#')[1].split(')')[0])
    with db() as c:
        task = c.execute('SELECT kind, params_json FROM runner_tasks WHERE id=%s', (tid,)).fetchone()
        assert task['kind'] == 'wa_group_read' and json.loads(task['params_json'])['collect'] is True
        pdf = b'%PDF-1.4 test %%EOF'
        c.execute('''INSERT INTO runner_files(task_id,name,mime,size,sha256,verified,data,created_at)
            VALUES(%s,'476001.pdf','application/pdf',%s,%s,true,%s,NOW())''', (tid, len(pdf), 'a' * 64, pdf))
    reply = group_files.after(tid)
    with db() as c:
        kept = c.execute("SELECT filename FROM staff_documents WHERE sender='office:test-gf'").fetchall()
        c.execute("DELETE FROM staff_documents WHERE sender='office:test-gf'")
        c.execute('DELETE FROM runner_files WHERE task_id=%s', (tid,))
        c.execute('DELETE FROM group_file_requests WHERE task_id=%s', (tid,))
        c.execute('DELETE FROM runner_tasks WHERE id=%s', (tid,))
    assert [k['filename'] for k in kept] == ['476001.pdf']
    assert asked and asked[0][0] == 'finance' and '476001.pdf' in asked[0][1] and 'سجلي' in asked[0][1]
    assert reply == 'تم ✅' and sent == ['تم ✅']


def test_messages_text_for_the_department():
    import json
    from app import group_files
    raw = {'data': json.dumps([{'group': 'مدى التطوير', 'messages': [
        {'id': 'false_1', 'meta': '[10:01, 15/12] أحمد', 'text': 'البيان 475005 جاهز'},
        {'id': 'true_2', 'meta': '[10:05, 15/12]', 'text': 'تمام', 'mine': True},
        {'id': 'false_3', 'meta': '', 'voice': True}]}], ensure_ascii=False).encode()}
    out = group_files._messages(raw, 'مدى التطوير')
    assert 'البيان 475005 جاهز' in out and 'نحن: تمام' in out and '[رسالة صوتية]' in out
    assert group_files._messages(None, 'x') == ''
