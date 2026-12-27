"""SABER shipment certificate read from its own text layer (synthetic certificate, no customer data)."""
import datetime as dt
from io import BytesIO

from app import saber_certificate as s

HEAD = ('Shipment certificate for imported products (commercial products)\n'
        'We ...... Example Conformity LLC - Dubai branch ...... acceptance ...... 01234 ......\n'
        'Certificate Number      CN-26-0000001      Issue Date     24/11/2026      Expire Date     22/02/2027\n'
        'Certificate Type      Shipment Conformity Certificate for Imported Products      Commercial Registration No.     1010000000\n'
        'Shipment Country     China\n')


def pages():
    return [
        HEAD + 'Product Certificate No.     64508-063-26-0000001\nModal Name      KB-1      Trademark     Brand\n'
               'Product Name      Keyboard\nHS Code      847160000002\nTechnical Regulation      Technical Regulation for IT Devices\n'
               'Manufacturer Name      Maker Ltd\n',
        'منتج غير خاضع للوائح الفنية\n' + HEAD + 'Modal Name      PS-15      Trademark     Brand\nProduct Name      Projection screens\n'
               'HS Code      901060000000\nManufacturer Name      Maker Ltd\n',
        HEAD + 'HS Code       847160000002\nProduct Name      Model Name      KB-1\nQuantity      1108      Unit      UNIT\n'
               'Product invoices supplement\nInvoice Number    Invoice Date    The amount of the item on the invoice   Invoices Currency\n'
               '   06112026462      06/11/2026      23676      US Dollar\n',
    ]


def test_parse_and_summary():
    cert = s.parse(pages())
    assert cert['number'] == 'CN-26-0000001' and cert['expiry'] == '22/02/2027' and cert['acceptance'] == '01234'
    assert 'Example Conformity LLC' in cert['body']
    assert [p['hs'] for p in cert['products']] == ['847160000002', '901060000000']
    assert cert['products'][0]['pc'] == '64508-063-26-0000001' and cert['products'][1]['not_regulated']
    text = s.summary(cert, dt.date(2026, 11, 25))
    assert '✅ سارية حتى 22/02/2027 (باقي 89 يوم)' in text
    assert 'Keyboard (KB-1) — بند 847160000002 — شهادة منتج PC 64508-063-26-0000001 — الكمية 1108 UNIT' in text
    assert 'Projection screens (PS-15) — بند 901060000000 — غير خاضع للوائح الفنية' in text
    assert '06112026462 بتاريخ 06/11/2026' in text
    assert '⛔ منتهية' in s.summary(cert, dt.date(2027, 3, 1))


def test_reads_a_real_pdf_text_layer_and_ignores_other_pdfs():
    from reportlab.pdfgen import canvas

    def pdf(lines):
        out = BytesIO()
        c = canvas.Canvas(out)
        y = 800
        for line in lines:
            c.drawString(30, y, line)
            y -= 16
        c.save()
        return out.getvalue()
    saber = pdf(['Shipment certificate for imported products (commercial products)', 'Certificate Number    CN-26-0000002',
                 'Issue Date    01/11/2026', 'Expire Date    01/02/2027', 'Product Name    Mouse', 'HS Code    847160000001',
                 'Technical Regulation    IT', 'Manufacturer Name    Maker'])
    text = s.read(saber, dt.date(2026, 11, 25))
    assert 'CN-26-0000002' in text and 'Mouse' in text and '847160000001' in text
    assert s.read(pdf(['PACKING LIST', 'Invoice Number 123'])) == ''
    assert s.read(b'not a pdf') == ''


def _pdf(pages_lines):
    from reportlab.pdfgen import canvas
    out = BytesIO()
    c = canvas.Canvas(out)
    for lines in pages_lines:
        y = 800
        for line in lines:
            c.drawString(30, y, line)
            y -= 16
        c.showPage()
    c.save()
    return out.getvalue()


HEAD_LINES = ['Shipment certificate for imported products (commercial products)', 'Certificate Number    OM-26-0000009',
              'Issue Date    01/12/2026', 'Expire Date    01/03/2027']
PART1 = _pdf([HEAD_LINES + ['Product Certificate No.    64508-1', 'Modal Name    AB-100    Trademark    X',
                            'Product Name    Lamp', 'HS Code    940540000000', 'Technical Regulation    Lighting',
                            'Manufacturer Name    Maker Ltd', 'Country of origin    OMAN']])
# Faisal, 27 Dec 2026: parts 3/4 carry only quantity pages — no certificate title, no product page.
PART3 = _pdf([['HS Code    940540000000', 'Product Name    Model Name    AB-100', 'Quantity    500    Unit    UNIT',
               'Invoice Number    Invoice Date    The amount    Invoices Currency', '   INV77    01/12/2026    2500    US Dollar']])


def test_split_certificate_part_is_read_with_its_other_parts():
    assert s.part_of('سابر-OM-26-0000009-جزء3.pdf') == (s.part_of('سابر-OM-26-0000009-جزء1.pdf')[0], 3)
    assert s.is_saber_part('\n'.join(s.pdf_pages(PART3))) and not s.is_saber('\n'.join(s.pdf_pages(PART3)))
    alone = s.read(PART3, dt.date(2026, 12, 27), siblings=[])
    assert 'عدد المنتجات: 0' in alone and 'جزء من شهادة مقسومة' in alone
    sib = [('سابر-OM-26-0000009-جزء1.pdf', PART1), ('other.pdf', _pdf([['PACKING LIST']]))]
    text = s.read(PART3, dt.date(2026, 12, 27), filename='سابر-OM-26-0000009-جزء3.pdf', siblings=sib)
    assert 'OM-26-0000009' in text and 'Lamp (AB-100' in text and 'الكمية 500 UNIT' in text and 'باقي أجزاء' in text


def test_split_certificate_gives_fasah_items():
    from app import fasah_items
    sib = [('سابر-OM-26-0000009-جزء1.pdf', PART1)]
    items, notes = fasah_items.build(PART3, 'إنارة', 100, 10, filename='سابر-OM-26-0000009-جزء3.pdf', siblings=sib)
    assert len(items) == 1 and items[0]['h'] == '940540000000' and items[0]['q'] == 500 and items[0]['o'] == 'OMAN', notes
    items, notes = fasah_items.build(PART3, 'إنارة', 100, 10, filename='سابر-OM-26-0000009-جزء3.pdf', siblings=[])
    assert not items


def test_whole_certificate_wins_over_parts():
    whole = _pdf([HEAD_LINES + ['Product Name    Lamp', 'HS Code    940540000000', 'Technical Regulation    L',
                                'Manufacturer Name    M'], ['x'], ['y']])
    pages = s.merged_pages('سابر-OM-26-0000009-جزء3.pdf', PART3,
                           [('Shipment Certificate No_ OM-26-0000009.pdf', whole), ('سابر-OM-26-0000009-جزء1.pdf', PART1)])
    assert len(pages) == 3 and 'Certificate Number' in pages[0]
