"""Customer / port group matching for Faisal's group messages (no network)."""
from app import customer_groups as cg

FOUND = [('g1', 'مواقيد دافئة - آفاق طويق'), ('g2', 'ميناء جدة - آفاق'), ('g3', 'سلة الرحائب'), ('g4', 'ميناء الدمام')]


def test_keys_drop_boilerplate():
    assert cg.keys('شركة مواقيد دافئة للتجارة شركة شخص واحد') == ['مواقيد']


def test_find_customer_and_port():
    assert cg.find('شركة مواقيد دافئة للتجارة شركة شخص واحد', FOUND) == FOUND[0]
    assert cg.find(cg.port_group_name('JEDDAH, SAUDI ARABIA'), FOUND) == FOUND[1]
    assert cg.find(cg.port_group_name('جدة'), FOUND) == FOUND[1]
    assert cg.find('شركة غير موجودة', FOUND) is None


def test_ambiguous_is_none():
    assert cg.find('مواقيد', FOUND + [('g5', 'مواقيد 2')]) is None


def test_new_declaration_is_printed(monkeypatch):
    import datetime as dt
    from app import fasah_tracking as ft, shipment_files, shipment_workflow as sw
    from app.storage import db, utcnow
    shipment_files.init(); sw.init()
    with db() as c:
        c.execute("DELETE FROM shipment_files WHERE bill_no='TESTPRINT1'")
        c.execute("""INSERT INTO shipment_files(bill_no,customer,created_at,updated_at,eta) VALUES('TESTPRINT1',
            'شركة مواقيد دافئة للتجارة',%s,%s,%s)""", (utcnow(), utcnow(), utcnow() + dt.timedelta(days=1)))
    asked = []
    monkeypatch.setattr(sw, 'request_declaration_print', lambda row, actor='': asked.append(row['declaration_no']) or 'ok')
    try:
        out = ft.print_new_declarations([{'kind': 'import', 'number': '462999', 'old': None, 'new': 'under_review',
                                          'details': 'شركة مواقيد دافئة للتجارة جمرك ميناء جده الاسلامي تحت المعالجة'}])
        assert asked == ['462999'] and out
        with db() as c:
            assert c.execute("SELECT declaration_no FROM shipment_files WHERE bill_no='TESTPRINT1'").fetchone()['declaration_no'] == '462999'
        assert ft.print_new_declarations([{'kind': 'import', 'number': '463000', 'old': 'under_review', 'new': 'duties_due',
                                           'details': 'شركة مواقيد'}]) == []
        with db() as c:  # the draft serial recorded on the file matches the FASAH reference exactly
            c.execute("UPDATE shipment_files SET declaration_no='20261201931429' WHERE bill_no='TESTPRINT1'")
        ft.print_new_declarations([{'kind': 'import', 'number': '463001', 'old': None, 'new': 'under_review',
                                    'details': 'غير معروف', 'ref': '20261201931429'}])
        assert asked == ['462999', '463001']
    finally:
        with db() as c:
            c.execute("DELETE FROM shipment_files WHERE bill_no='TESTPRINT1'")


def test_deliver_pdf_miss_names_what_the_agent_sees(monkeypatch):
    from app import customer_groups as cg, transport_desk
    found = [('c1', 'مجموعة مدي التطوير'), ('c2', 'مجموعة مدي التطوير - المستودع'), ('c3', 'قروب الياسمين')]
    monkeypatch.setattr(transport_desk, 'run_async', lambda f, timeout=0: found)
    out = cg.deliver_pdf(['شركة مدى التطوير الحديث للتجارة'], b'%PDF', 'x.pdf', 'cap', '4', 'المطالبة')
    assert 'لم يُرسل' in out[0] and 'مجموعة مدي التطوير' in out[0]
    out = cg.deliver_pdf(['شركة نجم الشمال'], b'%PDF', 'x.pdf', 'cap', '4', 'المطالبة')
    assert 'يرى 3 قروبًا' in out[0]
