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
    assert '/office/invoices/' in out and '/finance/documents/99' in out
    again = j.close('مواقيد', 1, lambda action: 'RESEND1')
    # 25 Dec 2026: a closed claim whose first send found no group can be sent again (new code, no new claim).
    assert 'سبق تجهيزها' in again and '/finance/documents/99' in again and len(forms) == 1 and 'نفذ RESEND1' in again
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


def test_noura_recognizes_issue_request_and_uses_existing_invoice(monkeypatch):
    from app import virtual_office as vo, command_agent as ca, billing_rules
    from app import prospect_autopilot
    assert vo.route('نورة اصدري فاتورة مواقيد') == ('finance', 'اصدري فاتورة مواقيد')
    assert vo.route('نورة ممكن تصدري فاتورة عابد') == ('finance', 'ممكن تصدري فاتورة عابد')
    monkeypatch.setattr(prospect_autopilot, 'system_user', lambda: 1)
    monkeypatch.setattr(j, 'close', lambda hint, actor, code, group='': 'issued ' + hint + (' → ' + group if group else ''))
    assert ca.tool_shipment_invoice(None, {'action': 'issue', 'job': 'مواقيد'}) == 'issued مواقيد'
    # Request #11: an explicit group name is passed through instead of the search by customer name.
    assert ca.tool_shipment_invoice(None, {'action': 'issue', 'job': '8', 'group': ' ميناء جدة  مكتب آفاق طويق '}) == 'issued 8 → ميناء جدة مكتب آفاق طويق'
    monkeypatch.setattr(billing_rules, 'existing_claim_text', lambda number, kind: 'مطالبة موجودة #42' if number == '475005' else None)
    def no_record(*args, **kwargs):
        raise AssertionError('must reuse existing contract claim')
    monkeypatch.setattr(billing_rules, 'record', no_record)
    assert ca.tool_record_declaration_billing(None, {'number': '475005'}) == 'مطالبة موجودة #42'


def test_closed_reference_reuse_and_ambiguous_matches():
    rows = [
        {'id': 11, 'customer': 'مواقيد', 'ref': 'BL123', 'finance_id': 91, 'status': 'closed'},
        {'id': 12, 'customer': 'مواقيد', 'ref': 'BL456', 'finance_id': 92, 'status': 'closed'},
    ]
    class Rows:
        def fetchall(self): return rows
    class DB:
        def execute(self, *args): return Rows()
    assert j.find_closed(DB(), '') == (None, [])
    assert j.find_closed(DB(), 'مواقيد')[0] is None
    assert j.find_closed(DB(), 'BL123')[0]['id'] == 11
    assert j.find_closed(DB(), '#12')[0]['id'] == 12
    assert '/office/invoices/11.pdf' in j._closed_text(rows[0], [])


def test_existing_contract_invoice_reports_status_without_posting(monkeypatch):
    from contextlib import nullcontext
    from app import billing_rules as b, finance_service as fs, finance_core as fc
    docs = [{'id': 42, 'kind': 'claim', 'status': 'draft', 'counterparty_name': 'Abid', 'amount_minor': 50000, 'currency': 'SAR'},
            {'id': 43, 'kind': 'payable', 'status': 'draft', 'counterparty_name': 'Other', 'amount_minor': 10000, 'currency': 'SAR'}]
    class Rows:
        def fetchone(self): return {'status': 'drafted', 'finance_ids': '[42,43]'}
        def fetchall(self): return docs
    class DB:
        def execute(self, *args): return Rows()
    monkeypatch.setattr(b, 'init', lambda: None)
    monkeypatch.setattr(b, 'db', lambda: nullcontext(DB()))
    monkeypatch.setattr(fs, 'customer_claim_data', lambda doc_id: ({}, {}))
    out = b.existing_claim_text('475005')
    assert 'مسجل سابقًا' in out and 'مسودة' in out and '/finance/documents/42' in out
    assert '/claim.pdf' not in out and '/finance/documents/43' not in out
    docs[0]['status'] = 'posted'
    assert '/finance/documents/42/claim.pdf' in b.existing_claim_text('475005')


def test_legacy_contract_shipment_cannot_be_closed(monkeypatch):
    # Old incorrectly opened shipment: never close it into a second contract claim.
    from contextlib import nullcontext
    from app import finance_service
    monkeypatch.setattr(j, 'init', lambda: None)
    monkeypatch.setattr(j, 'db', lambda: nullcontext(object()))
    monkeypatch.setattr(j, 'find', lambda *args: ({'id': 9, 'customer': 'Abid', 'ref': '475005'}, []))
    monkeypatch.setattr(j, 'contract_customer', lambda name: 'Abid')
    monkeypatch.setattr(finance_service, 'create_document', lambda *args: (_ for _ in ()).throw(AssertionError('double billing')))
    assert 'لم يُنشأ قيد' in j.close('Abid', 1, lambda action: 'BAD')


def test_office_invoice_pdf_requires_admin_and_only_reads(monkeypatch):
    from app import virtual_office as vo
    from fastapi import HTTPException
    monkeypatch.setattr(vo, '_admin', lambda request: {})
    monkeypatch.setattr(j, 'closed_pdf', lambda job_id: b'%PDF' if job_id == 1 else None)
    assert vo.office_invoice_pdf(1, None).body == b'%PDF'
    try:
        vo.office_invoice_pdf(2, None)
        assert False
    except HTTPException as e:
        assert e.status_code == 404
    def deny(request): raise HTTPException(403)
    monkeypatch.setattr(vo, '_admin', deny)
    try:
        vo.office_invoice_pdf(1, None)
        assert False
    except HTTPException as e:
        assert e.status_code == 403


def test_zatca_qr_tlv_has_seller_vat_time_total_and_vat():
    import base64
    import datetime as dt
    from decimal import Decimal
    from app import job_files
    when = dt.datetime(2026, 12, 24, 6, 30, tzinfo=dt.timezone(dt.timedelta(hours=3)))
    raw = base64.b64decode(job_files.zatca_qr(job_files.COMPANY['ar'], job_files.COMPANY_VAT, when, Decimal('5460.75'), Decimal('225')))
    fields, i = {}, 0
    while i < len(raw):
        tag, size = raw[i], raw[i + 1]
        fields[tag] = raw[i + 2:i + 2 + size].decode('utf-8')
        i += 2 + size
    assert fields == {1: 'مؤسسة آفاق طويق للتخليص الجمركي', 2: '300277163600003', 3: '2026-12-24T03:30:00Z',
                      4: '5460.75', 5: '225.00'}


def test_manager_exception_bills_one_flat_rate_shipment(monkeypatch):
    """Owner (24 Dec 2026): مدى التطوير is flat-rate, but this one shipment is invoiced 200/container + 15% VAT."""
    from app import billing_rules, finance_service, command_agent
    from app.team import ROLE
    j.init()
    with j.db() as c:
        c.execute('DELETE FROM job_items'); c.execute('DELETE FROM job_files')
    assert j.open_job('مدى التطوير', '1268670', '', 'نورة').startswith('⛔')
    token = ROLE.set({'name': 'نورة', 'manager': False})
    try:
        out = command_agent.tool_shipment_invoice(None, {'action': 'open', 'customer': 'مدى التطوير', 'ref': '1268670', 'exception': True})
    finally:
        ROLE.reset(token)
    assert out.startswith('⛔')
    token = ROLE.set({'name': 'المدير', 'manager': True})
    try:
        out = command_agent.tool_shipment_invoice(None, {'action': 'open', 'customer': 'مدى التطوير', 'ref': '1268670', 'exception': True})
    finally:
        ROLE.reset(token)
    assert 'فتحت فاتورة' in out
    j.add('مدى التطوير', [{'label': 'تخليص جمركي 5 حاويات × 200', 'amount': '1000', 'kind': 'service'}], 'نورة')
    forms = []
    monkeypatch.setattr(billing_rules, 'owner_id', lambda c: 1)
    monkeypatch.setattr(billing_rules, 'party_id', lambda c, name, actor: 2)
    monkeypatch.setattr(finance_service, 'create_document', lambda form, actor: forms.append(form) or 7)
    out = j.close('مدى التطوير', 1, lambda action: 'MD1234')
    assert 'نفذ MD1234' in out and forms[0]['amount'] == '1150.00'


def test_due_date_and_bank_account_print_on_invoice():
    import datetime as dt
    from app import job_files
    job_files.init()
    out = job_files.open_job('شركة اختبار الاستحقاق', 'DUE-1', actor='t')
    jid = int(__import__('re').search(r'#(\d+)', out).group(1))
    msg = job_files.set_due('#%d' % jid, 20)
    riyadh = dt.timezone(dt.timedelta(hours=3))
    day = dt.datetime.now(riyadh).date() + dt.timedelta(days=20)
    assert day.strftime('%d/%m/%Y') in msg and job_files.AR_DAYS[day.weekday()] in msg
    assert '2027' in job_files.set_due('#%d' % jid, date='2027-01-13') and 'الأربعاء' in job_files.due_text(dt.date(2027, 1, 13))
    from app import transport_platforms
    assert transport_platforms.DEFAULTS['bank_iban'] == 'SA4720000002510823379940'


def _tiny_pdf(text):
    from io import BytesIO
    from reportlab.pdfgen import canvas
    out = BytesIO()
    p = canvas.Canvas(out)
    p.drawString(100, 700, text)
    p.showPage()
    p.save()
    return out.getvalue()


def test_attachments_are_kept_and_merged_after_invoice_and_due_day_reminds_owner():
    import datetime as dt
    import re
    from io import BytesIO
    from pypdf import PdfReader
    from app import job_files
    job_files.init()
    jid = int(re.search(r'#(\d+)', job_files.open_job('شركة المرفقات', 'ATT-1', actor='t')).group(1))
    assert 'عدد المرفقات: 1' in job_files.attach(jid, 'bayan.pdf', _tiny_pdf('one'), 't')
    assert 'عدد المرفقات: 1' in job_files.attach(jid, 'bayan.pdf', _tiny_pdf('one'), 't')  # same file twice = kept once
    assert 'عدد المرفقات: 2' in job_files.attach(jid, 'receipt.pdf', _tiny_pdf('two'), 't')
    try:
        job_files.attach(jid, 'x.pdf', b'not a pdf', 't')
        assert False
    except ValueError:
        pass
    job_files.add('#%d' % jid, [{'label': 'تخليص', 'amount': '100', 'kind': 'service'}], 't')
    job = {'id': jid, 'customer': 'شركة المرفقات', 'ref': 'ATT-1', 'note': '', 'closed_at': None}
    with job_files.db() as c:
        docs = job_files.attachments(c, jid)
    pages = PdfReader(BytesIO(job_files.merged(job_files.pdf(job, job_files._items_list(jid) if hasattr(job_files, '_items_list') else [{'label': 'تخليص', 'amount': '100', 'kind': 'service', 'ref': ''}]), docs))).pages
    assert len(pages) == 3 and 'two' in pages[-1].extract_text()
    day = dt.date(2031, 3, 5)
    with job_files.db() as c:
        c.execute("UPDATE job_files SET status='closed', due_date=%s, total='115' WHERE id=%s", (day, jid))
    text = job_files.due_today_text(day)
    assert f'AFT-{jid:05d}' in text and 'شركة المرفقات' in text and '115.00' in text
    assert job_files.due_today_text(day + dt.timedelta(days=1)) == ''


def test_attach_team_documents_photos_become_pdf(monkeypatch):
    """Owner 25 Dec 2026: container-return receipts sent as photos on WhatsApp are attached to the invoice by number."""
    from io import BytesIO
    from PIL import Image
    from app import staff_documents
    j.init()
    with j.db() as c:
        c.execute('DELETE FROM job_attachments'); c.execute('DELETE FROM job_items'); c.execute('DELETE FROM job_files')
    j.open_job('مدى التطوير', 'BL9', '', 'نورة', True)
    buf = BytesIO(); Image.new('RGB', (60, 90), 'white').save(buf, 'JPEG')
    docs = {340: {'filename': '', 'mime': 'image/jpeg', 'data': buf.getvalue()},
            341: {'filename': 'إيصال إعادة.jpg', 'mime': 'image/jpeg', 'data': buf.getvalue()}}
    monkeypatch.setattr(staff_documents, 'by_id', lambda i: docs.get(int(i)))
    out = j.attach_docs('مدى', [340, 341, 999], 'نورة')
    assert 'مرفق-340.pdf' in out and 'إيصال إعادة.pdf' in out and 'المستند 999 غير موجود' in out
    with j.db() as c:
        job = c.execute("SELECT id FROM job_files WHERE status='open'").fetchone()
        rows = j.attachments(c, job['id'])
    assert len(rows) == 2 and all(bytes(r['data']).startswith(b'%PDF') for r in rows)


def test_amount_raw_fits_the_ledger_limit_with_many_long_items():
    """25 Dec 2026: Mada's invoice #4 (6 long items) could not be closed — source_amount_raw is limited to 200."""
    items = [{'label': 'رسوم موانئ دبي العالمية وتخزين الحاويات الفارغة والممتلئة رقم ' + str(n), 'amount': '1000.00',
              'kind': 'disbursement'} for n in range(6)] + [{'label': 'تخليص', 'amount': '1000', 'kind': 'service'}]
    t = j.totals(items)
    detail = ' + '.join(f"{i['label']} {i['amount']}" for i in items)
    raw = j._amount_raw(t, detail)
    assert len(raw) <= 200 and raw.startswith(format(t['total'], 'f') + ' SAR') and 'VAT' in raw
    short = [{'label': 'تخليص', 'amount': '300', 'kind': 'service'}]
    assert 'تخليص 300' in j._amount_raw(j.totals(short), 'تخليص 300')


def test_issue_with_explicit_group_sends_to_that_group(monkeypatch):
    """Request #11 (28 Dec 2026): invoice #8 (مواقيد) must go to the same group as #5, whose name does not hold the customer."""
    from app import billing_rules, finance_service, customer_groups as cg, transport_desk, statement_groups
    j.init()
    with j.db() as c:
        c.execute('DELETE FROM job_items'); c.execute('DELETE FROM job_files')
    j.open_job('مواقيد', '1301641', '', 'نورة')
    j.add('', [{'label': 'تخليص', 'amount': '300', 'kind': 'service'}], 'نورة')
    monkeypatch.setattr(billing_rules, 'owner_id', lambda c: 1)
    monkeypatch.setattr(billing_rules, 'party_id', lambda c, name, actor: 2)
    monkeypatch.setattr(finance_service, 'create_document', lambda form, actor: 77)
    actions = []
    out = j.close('مواقيد', 1, lambda action: actions.append(action) or 'GR1234', 'ميناء جدة مكتب آفاق طويق')
    assert 'قروب «ميناء جدة مكتب آفاق طويق»' in out and 'نفذ GR1234' in out
    assert actions[0] == {'tool': 'job_claim_send', 'job': actions[0]['job'], 'group': 'ميناء جدة مكتب آفاق طويق'}
    # a repeat on the closed claim accepts a new group without a new claim
    again = j.close('مواقيد', 1, lambda action: actions.append(action) or 'GR5678', 'مكتب آفاق طويق - مواقيد')
    assert 'سبق تجهيزها' in again and actions[-1]['group'] == 'مكتب آفاق طويق - مواقيد'
    # without a group the old behaviour (customer name) stays
    j.close('مواقيد', 1, lambda action: actions.append(action) or 'NG1111')
    assert 'group' not in actions[-1]
    found = [('c1', 'ميناء جدة مكتب آفاق طويق - مواقيد'), ('c2', 'ميناء جدة - آفاق'), ('c3', 'مواقيد دافئة 2'), ('c4', 'مواقيد دافئة')]
    monkeypatch.setattr(transport_desk, 'run_async', lambda f, timeout=0: found if f is statement_groups.groups else f())
    sent = []
    monkeypatch.setattr(statement_groups, 'send_pdf', lambda cid, content, name, caption: sent.append(cid) or 'm1')
    monkeypatch.setattr(j, 'merged', lambda content, docs: b'%PDF')
    monkeypatch.setattr(j, 'pdf', lambda job, items: b'%PDF')
    res = j.execute_send(actions[0])
    assert sent == ['c1'] and 'ميناء جدة مكتب آفاق طويق - مواقيد' in res


def test_find_named_exact_then_unique_contains():
    from app import customer_groups as cg
    found = [('a', 'ميناء جدة مكتب آفاق طويق'), ('b', 'ميناء جدة مكتب آفاق طويق - مواقيد'), ('c', 'قروب الياسمين')]
    assert cg.find_named('ميناء جدة مكتب آفاق طويق', found) == found[0]
    assert cg.find_named('مواقيد', found) == found[1]
    assert cg.find_named('ميناء جدة', found + [('d', 'ميناء جدة - آفاق')]) is None
    assert cg.find_named('', found) is None
    assert cg.find_named('غير موجود', found) is None


def test_deliver_pdf_named_ambiguous_lists_candidates(monkeypatch):
    from app import customer_groups as cg, transport_desk
    found = [('a', 'ميناء جدة مكتب آفاق طويق - 1'), ('b', 'ميناء جدة مكتب آفاق طويق - 2')]
    monkeypatch.setattr(transport_desk, 'run_async', lambda f, timeout=0: found)
    out = cg.deliver_pdf(['ميناء جدة مكتب آفاق طويق'], b'%PDF', 'x.pdf', 'cap', '8', 'المطالبة', named=True)
    assert 'أكثر من قروب' in out[0] and '- 1' in out[0] and '- 2' in out[0]


def test_amend_reissues_draft_claim_with_new_clearance(monkeypatch):
    """Owner 28 Dec 2026: «الفاتورتين عدولهم التخليص ٣٠٠» — an issued (draft) claim is voided and re-issued."""
    from app import billing_rules, finance_service
    j.init()
    with j.db() as c:
        c.execute('DELETE FROM job_items'); c.execute('DELETE FROM job_files')
    j.open_job('مواقيد', '1301641', '', 'نورة')
    j.add('', [{'label': 'رسوم جمركية', 'amount': '169.83', 'kind': 'disbursement'},
               {'label': 'أتعاب التخليص', 'amount': '500', 'kind': 'service'}], 'نورة')
    forms, voided, docs = [], [], {}
    monkeypatch.setattr(billing_rules, 'owner_id', lambda c: 1)
    monkeypatch.setattr(billing_rules, 'party_id', lambda c, name, actor: 2)
    monkeypatch.setattr(finance_service, 'create_document', lambda form, actor: forms.append(form) or 100 + len(forms))
    monkeypatch.setattr(finance_service, 'void_document', lambda doc_id, actor, form: voided.append((doc_id, form['reason'])))
    j.close('مواقيد', 1, lambda action: 'AB12CD')
    with j.db() as c:
        job_id = c.execute('SELECT id FROM job_files').fetchone()['id']
    monkeypatch.setattr(j, '_claim_status', lambda c, doc_id: 'draft')
    out = j.amend('#' + str(job_id), [{'label': 'تخليص', 'amount': '٣٠٠'}], 'المالك', 1, lambda action: 'NEW123')
    assert voided and voided[0][0] == 101 and 'تخليص' in voided[0][1]
    assert len(forms) == 2 and forms[1]['amount'] == '514.83' and forms[1]['idempotency_key'] != forms[0]['idempotency_key']
    assert 'من 500.00 إلى 300.00' in out and 'نفذ NEW123' in out
    with j.db() as c:
        row = c.execute('SELECT status,revision,finance_id FROM job_files WHERE id=%s', (job_id,)).fetchone()
    assert row['status'] == 'closed' and row['revision'] == 1 and row['finance_id'] == 102


def test_amend_refuses_posted_claim_and_ambiguous_item(monkeypatch):
    from app import billing_rules, finance_service
    j.init()
    with j.db() as c:
        c.execute('DELETE FROM job_items'); c.execute('DELETE FROM job_files')
    j.open_job('مواقيد', '777', '', 'نورة')
    j.add('', [{'label': 'تخليص جمركي', 'amount': '500', 'kind': 'service'}, {'label': 'تخليص إضافي', 'amount': '50', 'kind': 'service'}], 'نورة')
    assert 'أكثر من بند' in j.amend('777', [{'label': 'تخليص', 'amount': '300'}], 'المالك', 1, None)
    out = j.amend('777', [{'label': 'تخليص جمركي', 'amount': '300'}], 'المالك', 1, None)
    assert 'من 500.00 إلى 300.00' in out
    monkeypatch.setattr(j, '_claim_status', lambda c, doc_id: 'posted')
    monkeypatch.setattr(billing_rules, 'owner_id', lambda c: 1)
    monkeypatch.setattr(billing_rules, 'party_id', lambda c, name, actor: 2)
    monkeypatch.setattr(finance_service, 'create_document', lambda form, actor: 55)
    monkeypatch.setattr(finance_service, 'void_document', lambda *a: (_ for _ in ()).throw(AssertionError('posted must not be voided')))
    j.close('777', 1, lambda action: 'X1')
    assert 'مرحّلة' in j.amend('777', [{'label': 'تخليص جمركي', 'amount': '250'}], 'المالك', 1, None)


def test_amend_is_manager_only(monkeypatch):
    from app import command_agent as ca, prospect_autopilot
    monkeypatch.setattr(prospect_autopilot, 'system_user', lambda: 1)
    monkeypatch.setattr(ca, '_member', lambda: {'name': 'نورة'})
    assert 'المدير فقط' in ca.tool_shipment_invoice(None, {'action': 'amend', 'job': '#8', 'items': [{'label': 'تخليص', 'amount': '300'}]})
