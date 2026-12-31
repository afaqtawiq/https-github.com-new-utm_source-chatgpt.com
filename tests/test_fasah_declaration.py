import base64
from unittest.mock import patch

from app import agent_runner as ar
from app import fasah_declaration as fd


SHEET = {'customs': 'ميناء الملك عبد الله', 'importer': 'شركة الحياة الاستثمارية', 'invoice_number': '2022-2806',
         'invoice_total': '224,000.00', 'currency': 'aed', 'exporter': 'اي ام اي للانظمة المائية ذ م م',
         'description': 'فلتر مياه', 'carrier': 'MSC', 'bill_of_lading': 'MEDU1234567', 'bill_date': '16/12/2026'}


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


def test_charcoal_needs_no_saber_items_from_invoice():
    """Owner 21 Dec 2026: «فيصل الى يومنا ما يعرف ان الفحم مستثنى من سابر»."""
    from app import fasah_declaration as fd, saber_exemptions as se
    for text in ('فحم نشارة خشب مضغوط', 'Sawdust briquette charcoal', '440290000000', 'فحم شيشة'):
        assert se.match(text), text
    assert not se.match('فحم حجري')
    a = {'goods': 'Sawdust briquette charcoal', 'hs': '44029000', 'quantity': '2,850', 'goods_value': '20,092.50',
         'gross': '28500', 'packages': '2850', 'origin': 'فيتنام'}
    items, err = fd.exempt_item(a, 'فحم نشارة خشب مضغوط')
    assert not err and items[0]['h'] == '440290000000' and items[0]['q'] == 2850 and items[0]['v'] == 20092.5 and items[0]['g'] == 28500
    items, err = fd.exempt_item({'goods': 'charcoal'}, 'فحم')
    assert 'مستثناة من سابر' in err and 'goods_value' in err
    assert fd.exempt_item({'goods': 'LED lamps'}, 'لمبات') is None


def test_charcoal_exemption_agrees_with_tariff_line():
    """Hind, 31 Dec 2026: the SABER exception list and the tariff line for briquette charcoal / compressed sawdust
    contradicted each other. Charcoal (incl. sawdust charcoal briquettes) = 4402 and exempt; non-carbonized
    compressed sawdust (4401) is not charcoal and not exempt."""
    from app import fasah_declaration as fd, saber_exemptions as se
    for text in ('فحم بريكيت', 'بريكيت فحم', 'فحم من نشارة الخشب المضغوطة', 'BBQ briquettes', 'sawdust briquette charcoal'):
        assert se.match(text), text
    for text in ('نشارة خشب مضغوط', 'sawdust briquettes', 'wood briquettes', 'wood pellets', '440131', '440139000000'):
        assert not se.match(text), text
    office = se.match('فحم نشارة خشب مضغوط')
    assert se.hs_conflict(office, '440290000000') == '' and se.hs_conflict(office, '') == ''
    assert '4401' in se.hs_conflict(office, '4401.39') and se.hs_conflict(None, '440139') == ''
    a = {'goods': 'Sawdust briquette charcoal', 'hs': '440139000000', 'quantity': '100', 'goods_value': '500',
         'gross': '1000', 'origin': 'فيتنام'}
    items, err = fd.exempt_item(a, 'فحم نشارة خشب مضغوط')
    assert items == [] and 'تعارض' in err and '4402.90' in err
    assert fd.exempt_item(dict(a, goods='Sawdust briquettes'), 'نشارة خشب مضغوط') is None
    items, err = fd.exempt_item(dict(a, goods='Sawdust briquettes', hs='44029000'), 'قوالب')
    assert not err and items[0]['h'] == '440290000000'
    from app import virtual_office
    role = virtual_office.DEPARTMENTS['clearance']['role']
    assert '4401' in role and 'نشارة خشب مضغوط،' not in role


AIR = {'customs': 'مطار الملك خالد', 'importer': 'شركة علي شار للمقاولات', 'invoice_type': 'EXW', 'invoice_number': 'F5723-2026-02',
       'invoice_total': '80,001.78', 'currency': 'eur', 'exporter': 'SERIMAX SAS', 'description': 'قطع غيار معدات لحام',
       'delivery_order': '85848726', 'manifest': '199876', 'manifest_year': '2026', 'freight': '1,182.96'}


def test_air_declaration_links_delivery_order_and_customs_manifest():
    params, err = fd.plan(AIR)
    assert err is None and params['customs'] == '23'
    assert params['transport'] == {'mode': 'do', 'do': '85848726', 'manifest': '199876', 'year': '2026', 'sub': False}
    assert params['invoice']['type'] == 'X-FACTORY' and params['invoice']['freight'] == '1182.96'
    no_manifest = dict(AIR, manifest='')
    params, err = fd.plan(no_manifest)
    assert params is None and 'مانيفست الجمارك' in err and 'سال' in err
    head, err = ar._clean_declaration(dict(fd.plan(AIR)[0], attachments=[]))
    assert err is None and head['transport']['mode'] == 'do' and head['invoice']['freight'] == '1182.96'


def test_sea_declaration_needs_carrier_bill_and_date_or_manifest():
    base = {k: v for k, v in SHEET.items() if k not in ('carrier', 'bill_of_lading', 'bill_date')}
    params, err = fd.plan(base)
    assert params is None and 'شركة النقل' in err
    params, err = fd.plan(dict(base, bill_of_lading='MEDU1234567', carrier='MSC', bill_date='2026-12-16'))
    assert err is None and params['transport'] == {'mode': 'bill', 'bill': 'MEDU1234567', 'carrier': 'MSC', 'date': '16-12-2026'}
    params, err = fd.plan(dict(base, manifest='123456', manifest_year='2026'))
    assert err is None and params['transport']['mode'] == 'bill' and params['transport']['manifest'] == '123456'
    assert fd.plan(dict(base, bill_link='later'))[0]['transport']['mode'] == 'none'


def test_land_and_named_offices():
    params, err = fd.plan(dict(SHEET, customs='البطحاء'))
    assert err is None and params['customs'] == '31' and params['transport']['mode'] == 'none'
    params, err = fd.plan(dict(SHEET, customs='ميناء جده الاسلامي'))
    assert err is None and params['customs'] == 'ميناء جده الاسلامي'
    head, err = ar._clean_declaration(dict(params, attachments=[]))
    assert err is None and head['customs'] == 'ميناء جده الاسلامي'


def test_invoice_lines_keep_only_this_shipment_with_invoice_quantities():
    from app import fasah_items as fi
    items = [{'o': 'CHINA', 'h': '8421', 'd': 'فلتر', 'q': 500, 'v': 5000.0, 'i': 0, 'model': 'AB-100', 'g': 1, 'c': 1},
             {'o': 'CHINA', 'h': '8421', 'd': 'فلتر', 'q': 300, 'v': 3000.0, 'i': 1, 'model': 'AB-200', 'g': 1, 'c': 1},
             {'o': 'CHINA', 'h': '8481', 'd': 'محبس', 'q': 80, 'v': 800.0, 'i': 0, 'model': 'V9', 'g': 1, 'c': 1}]
    out, notes = fi.apply_invoice(items, 'AB-200 | 120 | 1200\nV9 | 80 | 800', total_gross='100', total_cartons='10')
    assert [(x['model'], x['q'], x['v'], x['i']) for x in out] == [('AB-200', 120, 1200.0, 1), ('V9', 80, 800.0, 0)]
    assert round(sum(x['g'] for x in out), 3) == 100 and sum(x['c'] for x in out) == 10
    assert any('AB-200' in n for n in notes)
    out, notes = fi.apply_invoice(items, 'ZZ | 1 | 1')
    assert out == [] and 'ZZ' in notes[0]


def test_runner_sets_invoice_quantity_after_saber_link_and_links_step2():
    import pathlib
    src = (pathlib.Path(__file__).resolve().parents[1] / 'desktop-runner' / 'afaq_runner.py').read_text(encoding='utf-8')
    assert 'it.itemQunitity = q; it.internationalQuantity = q;' in src
    body = src[src.index('def fd_transport'):src.index('def fd_close_modal')]
    assert 'رقم مانيفست الجمارك' in body and 'إضافة بوليصة شحن' in body and "'تقديم" not in body
    copy = src[src.index('def do_fasah_copy'):src.index('def find_row')]
    assert 'إنشاء نسخة' in copy and 'تقديم' not in copy.replace('«تقديم»', '') and 'إلغاء البيان' not in copy.replace('«إلغاء البيان»', '')


def test_copy_task_validates_number():
    assert ar.KINDS.get('fasah_copy')
