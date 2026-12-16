import base64
from unittest.mock import patch

from app import agent_runner as ar
from app import fasah_declaration as fd


SHEET = {'customs': 'ميناء الملك عبد الله', 'importer': 'شركة الحياة الاستثمارية', 'invoice_number': '2022-2806',
         'invoice_total': '224,000.00', 'currency': 'aed', 'exporter': 'اي ام اي للانظمة المائية ذ م م',
         'description': 'فلتر مياه'}


def test_entry_sheet_port_names_map_to_fasah_codes_and_cif_default():
    params, err = fd.plan(SHEET)
    assert err is None
    assert params['customs'] == '75' and params['invoice']['type'] == 'CIF'
    assert params['invoice']['total'] == '224000.00' and params['invoice']['currency'] == 'AED'
    assert fd.plan(dict(SHEET, customs='96'))[0]['customs'] == '96'


def test_missing_entry_fields_are_named():
    params, err = fd.plan({'customs': 'جدة؟'})
    assert params is None
    for word in ('رمز الجمرك', 'المستورد', 'رقم الفاتورة', 'العملة', 'المصدّر'):
        assert word in err


def test_attachment_names_fit_fasah_25_char_limit():
    assert fd.short_name('bl', '2026DEC0000085200').endswith('.pdf')
    assert len(fd.short_name('bl', '2026DEC0000085200')) <= 25
    assert fd.short_name('inv', '2022/2806') == 'inv_20222806.pdf'


def _valid(**over):
    p = {'customs': '75', 'importer': 'شركة', 'invoice': {'type': 'CIF', 'number': '1', 'total': '5', 'currency': 'AED', 'exporter': 'x'},
         'attachments': [{'where': 'invoice', 'type': 'فاتورة', 'name': 'inv_1.pdf', 'b64': base64.b64encode(b'%PDF').decode()}]}
    p.update(over)
    return p


def test_runner_validation_keeps_declaration_and_refuses_unknown_attachments():
    head, err = ar._clean_declaration(_valid())
    assert err is None and head['customs'] == '75' and head['attachments'][0]['number'] == '1'
    assert ar._clean_declaration(_valid(attachments=[{'where': 'page9', 'type': 'فاتورة', 'name': 'a.pdf', 'b64': 'x'}]))[1]
    assert ar._clean_declaration(_valid(attachments=[{'where': 'page1', 'type': 'بوليصة شحن', 'name': 'a_very_long_file_name_over.pdf', 'b64': 'x'}]))[1]
    assert ar._clean_declaration(_valid(invoice={'type': 'DDP', 'number': '1', 'total': '5', 'currency': 'AED', 'exporter': 'x'}))[1]


def test_declaration_without_items_is_allowed_but_items_task_needs_them():
    assert ar._clean_items([], required=False) == ([], None)
    assert ar._clean_items([], required=True)[0] is None


def test_runner_never_submits():
    import pathlib
    src = (pathlib.Path(__file__).resolve().parents[1] / 'desktop-runner' / 'afaq_runner.py').read_text(encoding='utf-8')
    body = src[src.index('def do_fasah_declaration'):src.index('def do_fasah_fill')]
    assert "fd_click(page, 'تقديم" not in body and "'تقديم الطلب'" not in body
    assert 'set_input_files' in src[src.index('def fd_attach'):src.index('def fd_close_modal')]


def test_shipment_pdfs_are_classified_by_content():
    with patch.object(fd, '_pdf_text', return_value='COMMERCIAL INVOICE  Total AED 224,000'):
        assert fd.classify(b'%PDF-1.4') == 'فاتورة'
    with patch.object(fd, '_pdf_text', return_value='Customs Declaration  بيان جمركي'):
        assert fd.classify(b'%PDF-1.4') == 'بيان جمركي/تصدير'
    with patch.object(fd, '_pdf_text', return_value='BILL OF LADING No MEDU1'):
        assert fd.classify(b'%PDF-1.4') == 'بوليصة شحن'
    with patch.object(fd, '_pdf_text', return_value=''):
        assert 'ممسوح' in fd.classify(b'%PDF-1.4')
    assert fd.classify(b'\xff\xd8\xff') != 'فاتورة'


def test_team_documents_lists_every_sender_with_numbers():
    import datetime
    from app import staff_documents
    rows = [{'id': 251, 'filename': '', 'data': b'%PDF-1', 'created_at': datetime.datetime(2026, 12, 16, 19, 29)},
            {'id': 250, 'filename': 'inv.pdf', 'data': b'%PDF-2', 'created_at': datetime.datetime(2026, 12, 16, 19, 28)}]
    with patch.object(staff_documents, 'recent_all', return_value=rows), patch.object(fd, 'classify', return_value='فاتورة'):
        text = fd.team_documents_text()
    assert '#251' in text and '#250' in text and 'بدون اسم' in text


def test_faisal_reads_team_documents_before_saying_they_did_not_arrive():
    from app import virtual_office
    role = virtual_office.DEPARTMENTS['clearance']['role']
    assert 'team_documents' in role and 'doc_id' in role
    assert 'team_documents' in virtual_office.DEPARTMENTS['clearance']['tools']
