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


def test_file_names_match_whatsapp_spelling():
    from app import group_files as g
    assert g.matches('Shipment Certificate No_ OM-26-2587908.pdf', 'Shipment Certificate No. OM-26-2587908.pdf')
    assert g.matches('COO-361941- Certificate Of Origin Original.pdf', 'COO-361941-Certificate Of Origin Original')
    assert g.matches('2026DEC0000149633.pdf', '2026DEC0000149633.pdf')
    assert not g.matches('CCIS empty return receipt.pdf', 'Shipment Certificate No_ OM-26-2587908.pdf')
    assert not g.matches('2026DEC0000149634.pdf', '2026DEC0000149633.pdf')
    assert g.wanted_files('a.pdf\nShipment Certificate No_ OM-26-2587908.pdf، 2026DEC0000149633.pdf') == [
        'Shipment Certificate No_ OM-26-2587908.pdf', '2026DEC0000149633.pdf']


def _db_or_skip():
    try:
        from app import agent_runner, staff_documents
        agent_runner.init()
        staff_documents.init()
    except Exception as exc:
        pytest.skip(f'database unavailable: {type(exc).__name__}')


def test_named_files_only_and_no_duplicate_reads(monkeypatch):
    _db_or_skip()
    from app.storage import db
    from app import group_files, virtual_office, owner_briefing
    asked, sent = [], []

    async def deliver(text, urgent=False):
        sent.append(text)
    monkeypatch.setattr(virtual_office, 'ask', lambda key, text, author, **k: asked.append(text) or 'تم')
    monkeypatch.setattr(virtual_office, 'log', lambda *a, **k: None)
    monkeypatch.setattr(owner_briefing, 'deliver', deliver)
    want = ['Shipment Certificate No_ OM-26-2587908.pdf', '2026DEC0000149633.pdf']
    msg = group_files.start('قروب اختبار الملفات', 'اربطها بملف الشحنة', 'finance', 'لمى', 'office:test-gf2', files=want)
    tid = int(msg.split('#')[1].split(')')[0])
    again = group_files.start('قروب اختبار الملفات', 'اربطها بملف الشحنة', 'finance', 'لمى', 'office:test-gf2', files=want)
    try:
        assert f'#{tid}' in again and 'لا تكرر' in again
        with db() as c:
            p = json.loads(c.execute('SELECT params_json FROM runner_tasks WHERE id=%s', (tid,)).fetchone()['params_json'])
            assert p['files'] == want and p['collect'] is True
            pdf = b'%PDF-1.4 test %%EOF'
            for name, h in (('Shipment Certificate No. OM-26-2587908.pdf', 'b'), ('CCIS receipt.pdf', 'd')):
                c.execute('''INSERT INTO runner_files(task_id,name,mime,size,sha256,verified,data,created_at)
                    VALUES(%s,%s,'application/pdf',%s,%s,true,%s,NOW())''', (tid, name, len(pdf), h * 64, pdf))
        group_files.after(tid)
        with db() as c:
            kept = [r['filename'] for r in c.execute("SELECT filename FROM staff_documents WHERE sender='office:test-gf2'").fetchall()]
        assert kept == ['Shipment Certificate No. OM-26-2587908.pdf']
        assert 'CCIS' not in asked[0] and '2026DEC0000149633.pdf' in asked[0] and 'لا تستبدلها' in asked[0]
    finally:
        with db() as c:
            c.execute("DELETE FROM staff_documents WHERE sender='office:test-gf2'")
            c.execute('DELETE FROM runner_files WHERE task_id=%s', (tid,))
            c.execute('DELETE FROM group_file_requests WHERE task_id=%s', (tid,))
            c.execute('DELETE FROM runner_tasks WHERE id=%s', (tid,))


def test_named_files_absent_fail_clearly(monkeypatch):
    _db_or_skip()
    from app.storage import db
    from app import group_files, virtual_office, owner_briefing
    asked = []

    async def deliver(text, urgent=False):
        pass
    monkeypatch.setattr(virtual_office, 'ask', lambda *a, **k: asked.append(a) or 'x')
    monkeypatch.setattr(virtual_office, 'log', lambda *a, **k: None)
    monkeypatch.setattr(owner_briefing, 'deliver', deliver)
    msg = group_files.start('قروب اختبار ثاني', 'اقرأها', 'finance', 'لمى', 'office:test-gf3', files=['COO-361941- Certificate Of Origin Original.pdf'])
    tid = int(msg.split('#')[1].split(')')[0])
    try:
        with db() as c:
            pdf = b'%PDF-1.4 test %%EOF'
            c.execute('''INSERT INTO runner_files(task_id,name,mime,size,sha256,verified,data,created_at)
                VALUES(%s,'West Group empty.pdf','application/pdf',%s,%s,true,%s,NOW())''', (tid, len(pdf), 'c' * 64, pdf))
        reply = group_files.after(tid)
        assert 'ما لقيت' in reply and 'COO-361941' in reply and 'West Group empty.pdf' in reply and not asked
    finally:
        with db() as c:
            c.execute("DELETE FROM staff_documents WHERE sender='office:test-gf3'")
            c.execute('DELETE FROM runner_files WHERE task_id=%s', (tid,))
            c.execute('DELETE FROM group_file_requests WHERE task_id=%s', (tid,))
            c.execute('DELETE FROM runner_tasks WHERE id=%s', (tid,))


def test_runner_collects_named_files():
    import pathlib
    path = pathlib.Path(__file__).resolve().parents[1] / 'desktop-runner' / 'afaq_runner.py'
    src = path.read_text(encoding='utf-8')
    assert 'def wa_collect_named' in src and "self.params.get('files')" in src
