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


def _clean(tids, sender_prefix='office:test-gfd'):
    from app.storage import db
    with db() as c:
        for tid in tids:
            c.execute('DELETE FROM runner_files WHERE task_id=%s', (tid,))
            c.execute('DELETE FROM group_file_requests WHERE task_id=%s', (tid,))
            c.execute('DELETE FROM group_file_followers WHERE task_id=%s', (tid,))
            c.execute('DELETE FROM runner_tasks WHERE id=%s', (tid,))
        c.execute("DELETE FROM staff_documents WHERE sender LIKE %s", (sender_prefix + '%',))


def test_same_group_is_read_once_and_every_requester_gets_the_answer(monkeypatch):
    """هند، 25 ديسمبر 2026: لمى وريم وهند فتحن أربع قراءات لنفس القروب خلال دقائق (#6538 #6546 #6548 #6550)."""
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
    monkeypatch.setattr(virtual_office, 'ask', lambda key, text, author, **k: asked.append((key, author, text)) or f'تم لـ{author}')
    monkeypatch.setattr(owner_briefing, 'deliver', deliver)
    group = 'افاق طويق الادارة والمحاسبة test-gfd'
    first = group_files.start(group, 'شوفي عرض التخزين المجاني', 'finance', 'ريم', 'office:test-gfd-1')
    tid = int(first.split('#')[1].split(')')[0])
    try:
        second = group_files.start('«' + group.upper() + '»', 'رد على عرض التخزين المجاني', 'sales', 'لمى', 'office:test-gfd-2')
        again = group_files.start(group, 'رد على عرض التخزين المجاني', 'sales', 'لمى', 'office:test-gfd-2')
        with db() as c:
            reads = c.execute("""SELECT COUNT(*) n FROM runner_tasks WHERE kind='wa_group_read'
                AND params_json::jsonb->'groups'->>0=%s""", (group,)).fetchone()['n']
            joined = c.execute('SELECT COUNT(*) n FROM group_file_followers WHERE task_id=%s', (tid,)).fetchone()['n']
        assert reads == 1 and joined == 1
        assert f'#{tid}' in second and 'لم أفتح قراءة جديدة' in second and 'ضممت طلبك' in second
        assert f'#{tid}' in again and 'مسجل عليها من قبل' in again
        status = group_files.status(str(tid))
        assert f'#{tid}' in status and 'بانتظار جهاز العمل' in status and 'لمى' in status
        assert f'#{tid}' in group_files.status(group)
        with db() as c:
            raw = json.dumps([{'group': group, 'messages': [{'id': 'false_1', 'meta': '[14:30] عميل', 'text': 'عندكم تخزين مجاني؟'}]}],
                             ensure_ascii=False).encode()
            c.execute('''INSERT INTO runner_files(task_id,name,mime,size,sha256,verified,data,created_at)
                VALUES(%s,'chat.txt','text/plain',%s,%s,true,%s,NOW())''', (tid, len(raw), 'b' * 64, raw))
            c.execute("UPDATE runner_tasks SET status='done', finished_at=NOW() WHERE id=%s", (tid,))
        reply = group_files.after(tid)
        assert reply == 'تم لـريم'
        assert [a[1] for a in asked] == ['ريم', 'لمى'] and all('تخزين مجاني' in a[2] and f'#{tid}' in a[2] for a in asked)
        assert sent == ['تم لـريم', 'تم لـلمى']
        # a request minutes after the read finished is answered from it, not by opening the group again
        import threading
        threads = []
        monkeypatch.setattr(threading, 'Thread', lambda target, args, daemon: threads.append((target, args)) or type('T', (), {'start': lambda self: None})())
        later = group_files.start(group, 'لخصي العرض', 'management', 'هند', 'office:test-gfd-3')
        assert f'#{tid}' in later and 'لن أفتحها مرة ثانية' in later
        threads[0][0](*threads[0][1])
        assert asked[-1][1] == 'هند' and 'عندكم تخزين مجاني' in asked[-1][2]
        with db() as c:
            assert c.execute("""SELECT COUNT(*) n FROM runner_tasks WHERE kind='wa_group_read'
                AND params_json::jsonb->'groups'->>0=%s""", (group,)).fetchone()['n'] == 1
        assert 'انتهت' in group_files.status(str(tid))
    finally:
        _clean([tid])


def test_failed_read_tells_every_requester(monkeypatch):
    try:
        from app import agent_runner, group_files, staff_documents, virtual_office, owner_briefing
        agent_runner.init()
        staff_documents.init()
    except Exception as exc:
        pytest.skip(f'database unavailable: {type(exc).__name__}')
    logged, sent = [], []

    async def deliver(text, urgent=False):
        sent.append(text)
    monkeypatch.setattr(virtual_office, 'log', lambda key, frm, author, title, text: logged.append(author))
    monkeypatch.setattr(owner_briefing, 'deliver', deliver)
    group = 'قروب فشل test-gfd'
    tid = int(group_files.start(group, 'اقرئي', 'finance', 'ريم', 'office:test-gfd-a').split('#')[1].split(')')[0])
    try:
        group_files.start(group, 'اقرئي أنا كمان', 'sales', 'لمى', 'office:test-gfd-b')
        reply = group_files.failed(tid, 'ما لقيت القروب')
        assert logged == ['ريم', 'لمى'] and f'#{tid}' in reply and len(sent) == 1
    finally:
        _clean([tid])


def test_status_of_unknown_read():
    try:
        from app import agent_runner, group_files
        agent_runner.init()
    except Exception as exc:
        pytest.skip(f'database unavailable: {type(exc).__name__}')
    assert 'لا توجد قراءة' in group_files.status('999999999')
