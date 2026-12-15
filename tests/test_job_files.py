"""Owner (3 Dec 2026): running invoice per shipment (Mawaqid), closed into one claim and sent to the customer."""
from decimal import Decimal

from app import job_files as j


def test_totals_vat_on_services_only():
    items = [{'amount': '169.83', 'kind': 'disbursement'}, {'amount': '1200', 'kind': 'disbursement'},
             {'amount': '300', 'kind': 'service'}]
    t = j.totals(items)
    assert t['disbursements'] == Decimal('1369.83') and t['services'] == Decimal('300')
    assert t['vat'] == Decimal('45.00') and t['total'] == Decimal('1714.83')


def test_open_add_show_and_pdf(monkeypatch):
    j.init()
    with j.db() as c:
        c.execute('DELETE FROM job_items'); c.execute('DELETE FROM job_files')
    assert 'فتحت فاتورة' in j.open_job('مواقيد', 'BL123', '', 'نورة')
    assert 'مفتوحة أصلًا' in j.open_job('مواقيد', 'BL123', '', 'نورة')
    out = j.add('مواقيد', [{'label': 'رسوم جمركية', 'amount': '169.83', 'kind': 'disbursement', 'ref': 'بيان 1'},
                          {'label': 'تخليص', 'amount': '300', 'kind': 'service'}], 'نورة')
    assert 'الإجمالي حتى الآن: 514.83' in out
    assert 'رسوم جمركية' in j.show('')
    with j.db() as c:
        job = c.execute('SELECT * FROM job_files').fetchone()
        items = j._items(c, job['id'])
    assert j.pdf(job, items).startswith(b'%PDF')
    assert 'حذفت البند' in j.remove('مواقيد', 2)


def test_close_creates_one_claim_and_send_code(monkeypatch):
    from app import billing_rules, finance_service
    j.init()
    with j.db() as c:
        c.execute('DELETE FROM job_items'); c.execute('DELETE FROM job_files')
    j.open_job('مواقيد', '', '', 'نورة')
    j.add('', [{'label': 'رسوم جمركية', 'amount': '169.83', 'kind': 'disbursement'},
               {'label': 'تخليص', 'amount': '300', 'kind': 'service'}], 'نورة')
    forms = []
    monkeypatch.setattr(billing_rules, 'owner_id', lambda c: 1)
    monkeypatch.setattr(billing_rules, 'party_id', lambda c, name, actor: 2)
    monkeypatch.setattr(finance_service, 'create_document', lambda form, actor: forms.append(form) or 99)
    out = j.close('مواقيد', 1, lambda action: 'AB12CD')
    assert 'نفذ AB12CD' in out and forms[0]['amount'] == '514.83' and forms[0]['kind'] == 'claim'
    assert 'لا توجد فاتورة مفتوحة' in j.show('')


def test_contract_customers_never_get_a_shipment_invoice(monkeypatch):
    """Owner (15 Dec 2026): Noura opened a shipment invoice for Abid 475005 — the customs fees would be billed twice."""
    from app import billing_rules
    monkeypatch.setattr(billing_rules, 'flat_rates', lambda: [])
    j.init()
    with j.db() as c:
        c.execute('DELETE FROM job_items'); c.execute('DELETE FROM job_files')
    for name in ('Abid Fast Cargo', 'abid', 'عابد', 'الياسمين', 'عمران', 'سلة الرحائب'):
        out = j.open_job(name, '475005', '', 'نورة')
        assert out.startswith('⛔') and 'عميل عقد' in out, name
    assert 'فتحت فاتورة' in j.open_job('مواقيد', 'BL1', '', 'نورة')
    assert 'ألغيت فاتورة الشحنة' in j.cancel('مواقيد', 'نورة')
    assert 'لا توجد فاتورة مفتوحة' in j.show('')
