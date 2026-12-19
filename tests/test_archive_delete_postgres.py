"""Real transaction + office approval integration; use isolated CI PostgreSQL only."""
import re
import uuid
import hashlib
import os
import pytest


def test_deleted_only_after_explicit_owner_approval(monkeypatch):
    url = os.getenv('OFFICE_ARCHIVE_TEST_URL')
    if not url:
        pytest.skip('isolated OFFICE_ARCHIVE_TEST_URL required')
    monkeypatch.setenv('DATABASE_URL', url)
    monkeypatch.setenv('NOURA_ACCOUNTS_ENABLED', '0')
    from app.storage import db, init_db
    init_db('archive-delete-test@example.invalid', 'isolated-test-password')
    from app import command_agent as ca, client_documents as cd, virtual_office as vo, mgmt_group
    from app.team import ROLE
    cd.init()
    company = 'شركة اختبار حذف ' + uuid.uuid4().hex
    ck = cd.key_of(company)
    with db() as c:
        from app.whatsapp_admin import ensure_admin
        ensure_admin(c)
        ids = []
        for n in range(3):
            data = f'%PDF-1.4 isolated archive {n}'.encode()
            ids.append(c.execute("""INSERT INTO client_documents(company,company_key,doc_type,title,filename,mime,data,sha256,created_at)
                VALUES(%s,%s,'vat_certificate','شهادة ضريبة',%s,'application/pdf',%s,%s,NOW()) RETURNING id""",
                (company, ck, f'version-{n}.pdf', data, hashlib.sha256(data).hexdigest())).fetchone()['id'])
    monkeypatch.setattr(vo, 'snapshot_text', lambda key: '')
    assert all('archive_delete' in vo.scope(k)['tools'] for k in vo.DEPARTMENTS)
    assert vo.route('سلمى احذفي الملف') == ('archive', 'احذفي الملف')
    role = ROLE.set({'name': 'مدير الاختبار', 'manager': True})
    office = ca.OFFICE.set(dict(vo.scope('archive'), channel='المنصة'))
    chat = ca.CHAT.set(ca.OFFICE_CHAT)
    group = mgmt_group.IN_GROUP.set(False)
    code = None
    try:
        with db() as c:
            listing = ca.tool_archive_delete(c, {'action': 'versions', 'company': company})
            assert all(f'رقم {i}' in listing for i in ids)
            result = ca.tool_archive_delete(c, {'action': 'prepare', 'doc_ids': ids[:2]})
            code = re.search(r'نفذ ([0-9A-F]{6})', result).group(1)
            assert c.execute('SELECT COUNT(*) n FROM client_documents WHERE company_key=%s', (ck,)).fetchone()['n'] == 3
        with db() as c:
            out = vo.confirm(c, code, ca.OFFICE_CHAT)
            assert 'تم حذف 2' in out, out
            assert 'غير صحيح' in vo.confirm(c, code, ca.OFFICE_CHAT)
            rows = c.execute('SELECT id FROM client_documents WHERE company_key=%s', (ck,)).fetchall()
            assert [r['id'] for r in rows] == ids[2:]
            assert c.execute("SELECT COUNT(*) n FROM activity WHERE action='office_archive_delete' AND entity_id=ANY(%s)", (ids,)).fetchone()['n'] == 2
        for channel, manager in [('واتساب عميل', True), ('زميل', True), ('المنصة', False)]:
            t = ca.OFFICE.set(dict(vo.scope('archive'), channel=channel))
            r = ROLE.set({'name': 'test', 'manager': manager})
            try:
                with db() as c:
                    refusal = ca.tool_archive_delete(c, {'action': 'prepare', 'doc_ids': [ids[-1]]})
                    assert 'لم يُحذف شيء' in refusal
                    assert 'نفذ' not in refusal
            finally:
                ROLE.reset(r)
                ca.OFFICE.reset(t)
    finally:
        mgmt_group.IN_GROUP.reset(group)
        ca.CHAT.reset(chat)
        ca.OFFICE.reset(office)
        ROLE.reset(role)
        with db() as c:
            if code:
                c.execute('DELETE FROM whatsapp_voice_pending WHERE token=%s', (code,))
            c.execute("DELETE FROM activity WHERE action='office_archive_delete' AND entity_id=ANY(%s)", (ids,))
            c.execute('DELETE FROM client_documents WHERE company_key=%s', (ck,))
