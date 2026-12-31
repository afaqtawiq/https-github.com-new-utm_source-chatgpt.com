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
        from app import agent_runner, staff_documents
        agent_runner.init()
        staff_documents.init()
    except Exception as exc:
        pytest.skip(f'database unavailable: {type(exc).__name__}')


def _cleanup(*tids):
    from app.storage import db
    with db() as c:
        for t in tids:
            c.execute('DELETE FROM group_file_requests WHERE task_id=%s', (t,))
            c.execute('DELETE FROM runner_files WHERE task_id=%s', (t,))
            c.execute('DELETE FROM runner_tasks WHERE id=%s', (t,))


def test_repeat_while_running_does_not_queue_a_new_read(monkeypatch):
    """Lama, 29 Dec 2026 (#12): «Abid fast / Afaq twiq» was asked 7 times — each call queued a new read."""
    _db_or_skip()
    from app import group_files
    first = group_files.start('Abid fast / Afaq twiq', 'اجمع صورة مطالبة 475005', 'finance', 'لمى', 'office:test-gf12')
    tid = int(first.split('#')[1].split(')')[0])
    try:
        again = group_files.start('Abid fast / Afaq twiq', 'اجمع صورة مطالبة 475005', 'finance', 'لمى', 'office:test-gf12')
        assert f'#{tid}' in again and 'لا تكرر' in again
        from app.storage import db
        with db() as c:
            n = c.execute("""SELECT COUNT(*) n FROM runner_tasks WHERE kind='wa_group_read' AND status IN ('queued','running')
                AND params_json LIKE %s""", ('%Abid fast / Afaq twiq%',)).fetchone()['n']
        assert n == 1
    finally:
        _cleanup(tid)


def test_stuck_collection_is_failed_once_with_a_reason(monkeypatch):
    """A read that hangs on a picture is failed by the sweep and the requester is told — never left on «جاري الفتح»."""
    _db_or_skip()
    from app import group_files, owner_briefing, virtual_office
    from app.storage import db
    logged, sent = [], []

    async def deliver(text, urgent=False):
        sent.append(text)
    monkeypatch.setattr(owner_briefing, 'deliver', deliver)
    monkeypatch.setattr(virtual_office, 'log', lambda *a, **k: logged.append(a))
    msg = group_files.start('Abid fast / Afaq twiq', 'اجمع صورة مطالبة 475005', 'finance', 'لمى', 'office:test-gf12')
    tid = int(msg.split('#')[1].split(')')[0])
    try:
        with db() as c:
            c.execute("""UPDATE runner_tasks SET status='running', started_at=NOW()-INTERVAL '40 minutes' WHERE id=%s""", (tid,))
        assert tid in group_files.sweep()
        assert tid not in group_files.sweep()  # reported once only
        with db() as c:
            row = c.execute('SELECT status, result_json FROM runner_tasks WHERE id=%s', (tid,)).fetchone()
        assert row['status'] == 'failed' and 'توقفت القراءة' in row['result_json']
        assert logged and f'#{tid}' in logged[0][-1] and 'توقفت القراءة' in logged[0][-1]
        # the group is free again: a new request queues a fresh read instead of «still running»
        nxt = group_files.start('Abid fast / Afaq twiq', 'اجمع صورة مطالبة 475005', 'finance', 'لمى', 'office:test-gf12')
        tid2 = int(nxt.split('#')[1].split(')')[0])
        assert tid2 != tid and 'لا تكرر' not in nxt
        _cleanup(tid2)
    finally:
        _cleanup(tid)


def test_queued_too_long_is_reported():
    _db_or_skip()
    from app import group_files
    from app.storage import db
    import app.group_files as gf
    msg = group_files.start('Abid fast / Afaq twiq', 'x', 'finance', 'لمى', 'office:test-gf12')
    tid = int(msg.split('#')[1].split(')')[0])
    seen = []
    orig = gf.failed
    gf.failed = lambda t, why='': seen.append((t, why))
    try:
        with db() as c:
            c.execute("UPDATE runner_tasks SET created_at=NOW()-INTERVAL '25 minutes' WHERE id=%s", (tid,))
        group_files.sweep()
        assert seen and seen[0][0] == tid and 'لم يستلم' in seen[0][1]
    finally:
        gf.failed = orig
        _cleanup(tid)


def test_picture_without_caption_shows_its_file_name():
    from app import group_files
    raw = {'data': json.dumps([{'group': 'Abid fast / Afaq twiq', 'messages': [
        {'id': 'false_9', 'meta': '[09:10, 29/12] Abid', 'text': '', 'media': 1, 'file': 'wa-ABCDEF123.jpg'},
        {'id': 'false_10', 'meta': '', 'text': '', 'media': 1}]}], ensure_ascii=False).encode()}
    out = group_files._messages(raw, 'Abid fast / Afaq twiq')
    assert 'صورة بلا نص — الملف wa-ABCDEF123.jpg' in out and '[مرفق]' in out


def test_runner_picture_fetch_cannot_hang():
    import pathlib
    src = (pathlib.Path(__file__).resolve().parents[1] / 'desktop-runner' / 'afaq_runner.py').read_text(encoding='utf-8')
    blob_js = src.split('BLOB_JS = """', 1)[1].split('"""', 1)[0]
    assert 'Promise.race' in blob_js and 'setTimeout' in blob_js
    body = src.split('def wa_fetch_picture', 1)[1].split('\n    def ', 1)[0]
    assert 'media-download' in body and 'screenshot' in body and 'timeout=' in body
    assert '.send' not in body and 'type(' not in body  # read-only: nothing is typed or sent in the group
