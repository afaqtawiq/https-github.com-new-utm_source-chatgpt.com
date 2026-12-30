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


def _db_or_skip():
    try:
        from app.storage import db
        from app import agent_runner, group_files, staff_documents
        agent_runner.init()
        staff_documents.init()
        with group_files.db() as c:  # another test module may have replaced the connection when collected together
            c.execute('SELECT 1')
        return db
    except Exception as exc:
        pytest.skip(f'database unavailable: {type(exc).__name__}')


def _cleanup(db, tids, sender):
    with db() as c:
        c.execute('DELETE FROM staff_documents WHERE sender=%s', (sender,))
        for t in tids:
            c.execute('DELETE FROM runner_files WHERE task_id=%s', (t,))
            c.execute('DELETE FROM runner_steps WHERE task_id=%s', (t,))
            c.execute('DELETE FROM group_file_requests WHERE task_id=%s', (t,))
            c.execute('DELETE FROM runner_tasks WHERE id=%s', (t,))


def test_repeat_call_reports_the_open_task_and_status_by_number(monkeypatch):
    """30 Dec 2026 (هند، سلمى، دانة): 6–8 calls opened 6–8 tasks and none could be followed."""
    db = _db_or_skip()
    from app import group_files
    group = 'قروب اختبار تكرار ' + str(id(monkeypatch))[-5:]
    first = group_files.start(group, 'اجمعي تصديق الغرفة', 'archive', 'هند', 'office:test-gf2')
    tid = int(first.split('#')[1].split(')')[0])
    try:
        assert f'task={tid}' in first
        again = group_files.start(group, 'اجمعي تصديق الغرفة', 'archive', 'هند', 'office:test-gf2')
        assert 'لم أفتح مهمة جديدة' in again and f'#{tid}' in again and 'بالانتظار' in again
        with db() as c:
            assert c.execute("SELECT COUNT(*) n FROM runner_tasks WHERE params_json::jsonb->'groups'->>0=%s", (group,)).fetchone()['n'] == 1
        assert 'بالانتظار' in group_files.status(tid) and 'بالانتظار' in group_files.start('', '', task=tid)
        assert 'ليست مهمة جمع' in group_files.status(999999999)
    finally:
        _cleanup(db, [tid], 'office:test-gf2')


def test_file_never_downloaded_gives_a_clear_answer_and_is_kept(monkeypatch):
    db = _db_or_skip()
    from app import group_files, virtual_office, owner_briefing
    asked = []

    async def deliver(text, urgent=False):
        pass
    monkeypatch.setattr(virtual_office, 'ask', lambda key, text, author, **k: asked.append(text) or 'لم يصل الملف — أرسله هنا')
    monkeypatch.setattr(owner_briefing, 'deliver', deliver)
    group = 'قروب اختبار تنزيل ' + str(id(monkeypatch))[-5:]
    msg = group_files.start(group, 'اجمعي تصديق خطاب الغرفة التجارية 4.pdf', 'finance', 'هند', 'office:test-gf3')
    tid = int(msg.split('#')[1].split(')')[0])
    try:
        raw = json.dumps([{'group': group, 'messages': [{'id': 'false_1', 'meta': '[13:00, 30/12] أحمد', 'media': True}]}],
                         ensure_ascii=False).encode()
        with db() as c:
            c.execute('''INSERT INTO runner_files(task_id,name,mime,size,sha256,verified,data,created_at)
                VALUES(%s,'messages.json','text/plain',%s,%s,true,%s,NOW())''', (tid, len(raw), 'b' * 64, raw))
            c.execute("INSERT INTO runner_steps(task_id,ok,text,created_at) VALUES(%s,FALSE,'تعذر تنزيل الملف: AttributeError',NOW())", (tid,))
            c.execute("UPDATE runner_tasks SET status='done', finished_at=NOW() WHERE id=%s", (tid,))
        reply = group_files.after(tid)
        assert reply == 'لم يصل الملف — أرسله هنا'
        assert 'لا تستدعِ group_files مرة أخرى' in asked[0] and 'AttributeError' in asked[0]
        st = group_files.status(tid)
        assert 'انتهت' in st and 'لم يصل الملف' in st and 'AttributeError' in st
        again = group_files.start(group, 'اجمعي تصديق خطاب الغرفة التجارية 4.pdf', 'finance', 'هند', 'office:test-gf3')
        assert 'لم أفتح مهمة جديدة' in again and 'لم يصل الملف' in again
    finally:
        _cleanup(db, [tid], 'office:test-gf3')


def test_after_never_ends_silently(monkeypatch):
    db = _db_or_skip()
    from app import group_files, virtual_office, owner_briefing
    sent = []

    async def deliver(text, urgent=False):
        sent.append(text)
    monkeypatch.setattr(virtual_office, 'log', lambda *a, **k: None)
    monkeypatch.setattr(owner_briefing, 'deliver', deliver)
    msg = group_files.start('قروب اختبار عطل ' + str(id(monkeypatch))[-5:], 'x', 'finance', 'هند', 'office:test-gf4')
    tid = int(msg.split('#')[1].split(')')[0])
    try:
        monkeypatch.setattr(group_files, '_after', lambda t: (_ for _ in ()).throw(RuntimeError('boom')))
        reply = group_files.after(tid)
        assert 'ما قدرت أجمع' in reply and 'RuntimeError' in reply and sent and 'RuntimeError' in sent[0]
    finally:
        _cleanup(db, [tid], 'office:test-gf4')


def test_collect_finishes_even_if_message_sync_fails(monkeypatch):
    db = _db_or_skip()
    from app import group_files, shadrisi_exchange
    msg = group_files.start('قروب اختبار مزامنة ' + str(id(monkeypatch))[-5:], 'x', 'finance', 'هند', 'office:test-gf5')
    tid = int(msg.split('#')[1].split(')')[0])
    called = []
    try:
        with db() as c:  # unreadable messages file: the message sync fails before it reaches the collection
            c.execute('''INSERT INTO runner_files(task_id,name,mime,size,sha256,verified,data,created_at)
                VALUES(%s,'messages.json','text/plain',3,%s,true,%s,NOW())''', (tid, 'c' * 64, b'\xff\xfe\x00'))
        monkeypatch.setattr(group_files, 'after', lambda t: called.append(t))
        shadrisi_exchange.after_read(tid)
        assert called == [tid]
    finally:
        _cleanup(db, [tid], 'office:test-gf5')
