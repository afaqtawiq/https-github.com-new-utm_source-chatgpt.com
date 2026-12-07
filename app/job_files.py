"""Open shipment invoice (owner, 3 Dec 2026): «عندنا شحنة مواقيد عايز المحاسبة تفتح لها فاتورة وتسجل اي شي فيه الي ان
يخلص الشحنة نقفل الفاتورة ونرسلها للعميل».

Noura opens one running invoice per shipment, adds every amount as it happens — payments made on the customer's behalf
(customs duties, delivery order, port/terminal, shipping line, storage, SABER…) and Afaq's own services (clearance,
transport, registry…) — and closes it when the shipment is done: one claim (finance draft) + one PDF.
VAT 15% is added on Afaq's services only; amounts paid on the customer's behalf pass through at cost.
The PDF goes to the customer's WhatsApp group only after «نفذ».
"""
import re
import datetime as dt
import uuid
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from io import BytesIO

from app.storage import db, utcnow

CENT = Decimal('0.01')
VAT = Decimal('0.15')
KINDS = {'disbursement': 'مدفوع نيابة عن العميل', 'service': 'خدمة آفاق طويق'}


def init():
    with db() as c:
        c.execute('''CREATE TABLE IF NOT EXISTS job_files(id BIGSERIAL PRIMARY KEY, customer TEXT NOT NULL, ref TEXT NOT NULL DEFAULT '',
            note TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'open', opened_by TEXT NOT NULL DEFAULT '',
            opened_at TIMESTAMPTZ NOT NULL, closed_at TIMESTAMPTZ, finance_id BIGINT, total TEXT)''')
        c.execute('''CREATE TABLE IF NOT EXISTS job_items(id BIGSERIAL PRIMARY KEY, job_id BIGINT NOT NULL REFERENCES job_files(id),
            label TEXT NOT NULL, amount TEXT NOT NULL, kind TEXT NOT NULL, ref TEXT NOT NULL DEFAULT '', added_by TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMPTZ NOT NULL)''')


def money(value):
    try:
        s = str(value if value is not None else '').replace(',', '').replace('٬', '').translate(str.maketrans('٠١٢٣٤٥٦٧٨٩', '0123456789'))
        out = Decimal(s.strip() or 'x')
    except InvalidOperation:
        raise ValueError('مبلغ غير صالح: ' + str(value)) from None
    if out <= 0:
        raise ValueError('المبلغ لازم يكون أكبر من صفر: ' + str(value))
    return out.quantize(CENT, ROUND_HALF_UP)


def _fold(text):
    return str(text or '').replace('أ', 'ا').replace('إ', 'ا').replace('ة', 'ه').replace('ى', 'ي').lower().strip()


def find(c, hint=''):
    """The open invoice by number, customer or shipment ref; with no hint, the only open one."""
    rows = c.execute("SELECT * FROM job_files WHERE status='open' ORDER BY id").fetchall()
    h = _fold(hint).lstrip('#')
    if h.isdigit():
        exact = [r for r in rows if str(r['id']) == h or r['ref'] == h]
        if exact:
            return exact[0], rows
    hits = [r for r in rows if h and (h in _fold(r['customer']) or h in _fold(r['ref']) or _fold(r['customer']) in h)] if h else rows
    return (hits[0] if len(hits) == 1 else None), (hits or rows)


def _which(rows):
    if not rows:
        return 'لا توجد فاتورة مفتوحة. افتحي واحدة: «افتحي فاتورة لشحنة <العميل>».'
    return 'حددي الفاتورة المفتوحة: ' + '، '.join(f"#{r['id']} {r['customer']}" + (f" ({r['ref']})" if r['ref'] else '') for r in rows[:8])


def totals(items):
    disb = sum((Decimal(i['amount']) for i in items if i['kind'] == 'disbursement'), Decimal('0'))
    serv = sum((Decimal(i['amount']) for i in items if i['kind'] == 'service'), Decimal('0'))
    vat = (serv * VAT).quantize(CENT, ROUND_HALF_UP)
    return {'disbursements': disb, 'services': serv, 'vat': vat, 'total': disb + serv + vat}


def _items(c, job_id):
    return [dict(r) for r in c.execute('SELECT * FROM job_items WHERE job_id=%s ORDER BY id', (job_id,)).fetchall()]


def _lines(job, items):
    t = totals(items)
    out = [f"🧾 فاتورة مفتوحة #{job['id']} — {job['customer']}" + (f" — {job['ref']}" if job['ref'] else '')]
    for i, it in enumerate(items, 1):
        out.append(f"{i}. {it['label']}: {Decimal(it['amount']):,.2f} ريال ({KINDS.get(it['kind'], it['kind'])})" + (f" — {it['ref']}" if it['ref'] else ''))
    if not items:
        out.append('لا توجد بنود بعد.')
    out.append(f"المدفوع نيابة: {t['disbursements']:,.2f} | خدماتنا: {t['services']:,.2f} | ضريبة 15% على الخدمات: {t['vat']:,.2f}")
    out.append(f"الإجمالي حتى الآن: {t['total']:,.2f} ريال")
    return '\n'.join(out)


def open_job(customer, ref='', note='', actor=''):
    init()
    customer = ' '.join(str(customer or '').split())[:120]
    if not customer:
        return 'اذكري اسم العميل لفتح الفاتورة.'
    with db() as c:
        same = c.execute("SELECT id FROM job_files WHERE status='open' AND customer=%s AND ref=%s", (customer, str(ref or '')[:80])).fetchone()
        if same:
            return f"الفاتورة #{same['id']} مفتوحة أصلًا لـ{customer}؛ أضيفي لها البنود."
        row = c.execute('''INSERT INTO job_files(customer,ref,note,opened_by,opened_at) VALUES(%s,%s,%s,%s,%s) RETURNING id''',
                        (customer, str(ref or '')[:80], str(note or '')[:300], actor, utcnow())).fetchone()
    return (f"✅ فتحت فاتورة #{row['id']} لشحنة {customer}" + (f" ({ref})" if ref else '') +
            '. أرسلي أي مبلغ يُصرف أو خدمة تُقدم وأسجلها فيها، وعند انتهاء الشحنة قولي «اقفلي الفاتورة».')


def add(hint, items, actor=''):
    init()
    clean = []
    for it in items or []:
        it = it if isinstance(it, dict) else {}
        label = ' '.join(str(it.get('label') or '').split())[:120]
        if not label:
            return 'كل بند يحتاج وصفًا (مثل: رسوم جمركية، إذن تسليم، تخليص).'
        kind = it.get('kind') if it.get('kind') in KINDS else 'disbursement'
        clean.append((label, money(it.get('amount')), kind, str(it.get('ref') or '')[:80]))
    if not clean:
        return 'اذكري البند ومبلغه.'
    with db() as c:
        job, rows = find(c, hint)
        if not job:
            return _which(rows)
        for label, amount, kind, ref in clean:
            c.execute('INSERT INTO job_items(job_id,label,amount,kind,ref,added_by,created_at) VALUES(%s,%s,%s,%s,%s,%s,%s)',
                      (job['id'], label, str(amount), kind, ref, actor, utcnow()))
        items = _items(c, job['id'])
    from app import shipment_activity
    for label, amount, kind, ref in clean:
        shipment_activity.record(f"{job['ref']} {ref}", f"💰 نورة سجلت على فاتورة شحنة {job['customer']}: {label} {amount} ريال")
    return '✅ سُجّل.\n' + _lines(job, items)


def show(hint=''):
    init()
    with db() as c:
        job, rows = find(c, hint)
        if not job:
            if not hint and len(rows) > 1:
                return '\n\n'.join(_lines(r, _items(c, r['id'])) for r in rows[:6])
            return _which(rows)
        return _lines(job, _items(c, job['id']))


def remove(hint, item_no):
    init()
    with db() as c:
        job, rows = find(c, hint)
        if not job:
            return _which(rows)
        items = _items(c, job['id'])
        try:
            it = items[int(item_no) - 1]
        except (ValueError, IndexError, TypeError):
            return 'رقم البند غير موجود.'
        c.execute('DELETE FROM job_items WHERE id=%s', (it['id'],))
        return f"حذفت البند «{it['label']}».\n" + _lines(job, _items(c, job['id']))


def close(hint, actor_id, make_code):
    """Close: one finance claim draft + PDF; returns the summary and a «نفذ» code that sends it to the customer group."""
    init()
    from app import billing_rules, finance_service as service
    with db() as c:
        job, rows = find(c, hint)
        if not job:
            return _which(rows)
        items = _items(c, job['id'])
        if not items:
            return 'الفاتورة فاضية؛ ما يتقفل شيء.'
        t = totals(items)
        owner = billing_rules.owner_id(c)
        party = billing_rules.party_id(c, job['customer'], actor_id)
    detail = ' + '.join(f"{i['label']} {i['amount']}" for i in items)
    ref = f"فاتورة شحنة #{job['id']}" + (f" / {job['ref']}" if job['ref'] else '')
    form = {'kind': 'claim', 'currency': 'SAR', 'amount': format(t['total'], 'f'),
            'document_date': dt.date.today().isoformat(), 'amount_basis': 'gross', 'source_role': 'detail',
            'source_verification': 'recorded', 'owner_id': str(owner), 'counterparty_id': str(party),
            'source_ref': 'مطالبة ' + job['customer'] + ': ' + ref, 'source_locator': 'فاتورة الشحنة المفتوحة #' + str(job['id']),
            'economic_ref': 'JOB:' + str(job['id']) + ':CLAIM:SAR',
            'source_amount_raw': format(t['total'], 'f') + ' SAR = ' + detail + f" + VAT {t['vat']}",
            'invoice_ref': '', 'customs_ref': job['ref'] if job['ref'].isdigit() else '',
            'notes': 'فاتورة شحنة مفتوحة أُقفلت: مدفوعات نيابة عن العميل بالتكلفة ' + format(t['disbursements'], 'f') +
                     '، وخدمات آفاق ' + format(t['services'], 'f') + ' + ضريبة 15% ' + format(t['vat'], 'f') + '. مسودة بانتظار المراجعة والترحيل.',
            'idempotency_key': str(uuid.uuid5(uuid.NAMESPACE_URL, 'job-close:' + str(job['id'])))}
    doc_id = service.create_document(form, actor_id)
    with db() as c:
        c.execute("UPDATE job_files SET status='closed',closed_at=%s,finance_id=%s,total=%s WHERE id=%s",
                  (utcnow(), doc_id, str(t['total']), job['id']))
    code = make_code({'tool': 'job_claim_send', 'job': job['id']})
    send = (f'\nلإرسال المطالبة PDF في قروب {job["customer"]} اكتب: نفذ {code}' if code and len(str(code)) <= 8
            else '\n' + str(code))
    return ('🔒 أُقفلت الفاتورة وسُجّلت مطالبة واحدة مسودة في المالية.\n' + _lines(job, items).replace('فاتورة مفتوحة', 'فاتورة', 1) + send)


LOGO = __import__('pathlib').Path(__file__).resolve().parent / 'assets' / 'afaq-logo-official.png'
COMPANY = {'ar': 'مؤسسة آفاق طويق للتخليص الجمركي', 'en': 'AFAQ TWIQ — Customs Clearance & Logistics',
           'lines': ('ترخيص التخليص الجمركي 2513  •  ترخيص النقل 11/00098402',
                     'الرياض  •  جدة  •  منفذ البطحاء  —  نعمل 24 ساعة طوال الأسبوع',
                     'واتساب / اتصال: 0507665873  •  info@afaqtawiqs.net')}


def pdf(job, items):
    """Branded payment request (owner, 3 Dec 2026: «فاتورة احترافية بشعارنا ومعلوماتنا»)."""
    import arabic_reshaper
    from bidi.algorithm import get_display
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfgen import canvas
    from app import finance_claim_pdf as base
    base._fonts()
    font, bold = base._FONT, base._BOLD

    def ar(text):
        return get_display(arabic_reshaper.reshape(str(text if text is not None else '')))

    petrol, gold = colors.HexColor('#0f4c64'), colors.HexColor('#d4a53c')
    ink, pale, line = colors.HexColor('#1d2b33'), colors.HexColor('#f3f7f8'), colors.HexColor('#dbe4e8')
    t = totals(items)
    W, H = A4
    m = 36
    out = BytesIO()
    p = canvas.Canvas(out, pagesize=A4)
    p.setTitle(f"Afaq Twiq — Payment Request {job['id']}")
    today = dt.datetime.now(dt.timezone(dt.timedelta(hours=3))).strftime('%Y-%m-%d')

    vat_no = ''
    try:  # owner, 5 Dec 2026: «لازم يكون فيها خانة الضريبة» — the VAT number from the company profile when saved
        from app import transport_platforms
        vat_no = str((transport_platforms.profile() or {}).get('vat_number') or '').strip()
    except Exception:
        vat_no = ''

    def header():
        p.setFillColor(petrol)
        p.rect(0, H - 130, W, 130, stroke=0, fill=1)
        p.setFillColor(gold)
        p.rect(0, H - 134, W, 4, stroke=0, fill=1)
        if LOGO.is_file():
            p.setFillColor(colors.white)
            p.roundRect(m - 6, H - 122, 100, 114, 8, stroke=0, fill=1)
            p.drawImage(ImageReader(str(LOGO)), m, H - 118, width=88, height=106, preserveAspectRatio=True, mask='auto')
        p.setFillColor(colors.white)
        p.setFont(bold, 17)
        p.drawRightString(W - m, H - 38, ar(COMPANY['ar']))
        p.setFont(bold, 10)
        p.setFillColor(gold)
        p.drawRightString(W - m, H - 54, COMPANY['en'])
        p.setFillColor(colors.white)
        p.setFont(font, 8.5)
        for i, text in enumerate(COMPANY['lines'] + ((f'الرقم الضريبي: {vat_no}',) if vat_no else ())):
            p.drawRightString(W - m, H - 72 - i * 14, ar(text))

    def footer(page):
        p.setStrokeColor(gold)
        p.setLineWidth(1.2)
        p.line(m, 46, W - m, 46)
        p.setFillColor(petrol)
        p.setFont(font, 7.5)
        p.drawRightString(W - m, 33, ar('طلب سداد وليس فاتورة ضريبية — المبالغ المدفوعة نيابة عن العميل بالتكلفة حسب إيصالاتها الرسمية.'))
        p.drawString(m, 33, f'Page {page}  •  afaqtawiqs.net')

    header()
    y = H - 172
    p.setFillColor(petrol)
    p.setFont(bold, 20)
    p.drawRightString(W - m, y, ar('مطالبة مالية'))
    p.setFont(bold, 11)
    p.setFillColor(gold)
    p.drawRightString(W - m - pdfmetrics.stringWidth(ar('مطالبة مالية'), bold, 20) - 12, y + 2, 'PAYMENT REQUEST')
    # info cards: customer (right) / document (left)
    y -= 20
    card_h = 70
    half = (W - 2 * m - 12) / 2
    for x, rows in ((W - m - half, (('العميل', job['customer']), ('الشحنة', job['ref'] or '—'))),
                    (m, (('رقم المطالبة', f"AFT-{int(job['id']):05d}"), ('التاريخ', today)))):
        p.setFillColor(pale)
        p.setStrokeColor(line)
        p.roundRect(x, y - card_h, half, card_h, 6, stroke=1, fill=1)
        p.setFillColor(gold)
        p.rect(x + half - 4, y - card_h, 4, card_h, stroke=0, fill=1)
        for i, (k, v) in enumerate(rows):
            yy = y - 24 - i * 26
            p.setFillColor(colors.HexColor('#6b7d86'))
            p.setFont(font, 8.5)
            p.drawRightString(x + half - 14, yy + 9, ar(k))
            p.setFillColor(ink)
            p.setFont(bold, 11)
            p.drawRightString(x + half - 14, yy - 5, ar(v))
    y -= card_h + 26
    cols = [(26, '#'), (190, 'البيان  Description'), (95, 'النوع  Type'), (80, 'المبلغ  SAR'),
            (72, 'ضريبة 15%  VAT'), (85, 'الإجمالي  Total')]
    scale = (W - 2 * m) / sum(w for w, _ in cols)
    cols = [(w * scale, h) for w, h in cols]

    def table_head():
        nonlocal y
        p.setFillColor(petrol)
        p.rect(m, y - 8, W - 2 * m, 24, stroke=0, fill=1)
        x = W - m
        p.setFillColor(colors.white)
        p.setFont(bold, 9)
        for w, h in cols:
            x -= w
            size = 9
            while size > 6 and pdfmetrics.stringWidth(ar(h), bold, size) > w - 6:
                size -= 0.5
            p.setFont(bold, size)
            p.drawCentredString(x + w / 2, y, ar(h))
        y -= 24

    table_head()
    page = 1
    for i, it in enumerate(items, 1):
        if y < 190:
            footer(page)
            p.showPage()
            page += 1
            header()
            y = H - 170
            table_head()
        if i % 2 == 0:
            p.setFillColor(pale)
            p.rect(m, y - 8, W - 2 * m, 22, stroke=0, fill=1)
        p.setStrokeColor(line)
        p.line(m, y - 8, W - m, y - 8)
        amount = Decimal(it['amount'])
        line_vat = (amount * VAT).quantize(CENT, ROUND_HALF_UP) if it['kind'] == 'service' else Decimal('0')
        cells = [str(i), it['label'] + (f" ({it['ref']})" if it['ref'] else ''), KINDS.get(it['kind'], ''), f"{amount:,.2f}",
                 f"{line_vat:,.2f}" if it['kind'] == 'service' else '0.00', f"{amount + line_vat:,.2f}"]
        x = W - m
        for (w, _), cell in zip(cols, cells):
            x -= w
            face = bold if cell == cells[-1] else font
            size = 9.5
            text = ar(cell)
            while size > 6 and pdfmetrics.stringWidth(text, face, size) > w - 10:
                size -= 0.5
            p.setFillColor(ink)
            p.setFont(face, size)
            p.drawCentredString(x + w / 2, y, text)
        y -= 22
    # totals box (left), bank/notes (right)
    y -= 14
    box_w, rows = 250, (('مدفوعات نيابة عنكم (بالتكلفة)', t['disbursements']), ('خدمات آفاق طويق', t['services']),
                        ('ضريبة القيمة المضافة 15% على الخدمات', t['vat']))
    box_h = 22 * len(rows) + 34
    if y - box_h < 70:
        footer(page)
        p.showPage()
        page += 1
        header()
        y = H - 170
    p.setStrokeColor(line)
    p.setFillColor(colors.white)
    p.roundRect(m, y - box_h, box_w, box_h, 6, stroke=1, fill=1)
    yy = y - 18
    for k, v in rows:
        p.setFillColor(ink)
        p.setFont(font, 9)
        p.drawRightString(m + box_w - 10, yy, ar(k))
        p.setFont(bold, 9.5)
        p.drawString(m + 10, yy, f'{v:,.2f}')
        yy -= 22
    p.setFillColor(petrol)
    p.roundRect(m, y - box_h, box_w, 30, 6, stroke=0, fill=1)
    p.setFillColor(colors.white)
    p.setFont(bold, 11)
    p.drawRightString(m + box_w - 10, y - box_h + 10, ar('الإجمالي المطلوب'))
    p.setFillColor(gold)
    p.setFont(bold, 13)
    p.drawString(m + 10, y - box_h + 10, f"SAR {t['total']:,.2f}")
    # bank transfer details (owner, 7 Dec 2026), from the company profile — never hard-coded in the public code
    bank = {}
    try:
        from app import transport_platforms
        bank = transport_platforms.profile() or {}
    except Exception:
        bank = {}
    iban = str(bank.get('bank_iban') or '').strip()
    bx = m + box_w + 14
    bw = W - m - bx
    if iban:
        lines = [('اسم الحساب', bank.get('bank_account_name') or 'مؤسسة آفاق طويق للتخليص الجمركي'),
                 ('البنك', ' — '.join(x for x in (bank.get('bank_name'), bank.get('bank_branch')) if x)),
                 ('رقم الحساب', bank.get('bank_account_no') or ''), ('الآيبان IBAN', iban)]
        lines = [(k, v) for k, v in lines if v]
        bh = 30 + 18 * len(lines)
        p.setStrokeColor(gold)
        p.setFillColor(pale)
        p.roundRect(bx, y - bh, bw, bh, 6, stroke=1, fill=1)
        p.setFillColor(petrol)
        p.setFont(bold, 10.5)
        p.drawRightString(bx + bw - 10, y - 17, ar('بيانات التحويل البنكي'))
        yy = y - 36
        for k, v in lines:
            p.setFillColor(colors.HexColor('#5b6b73'))
            p.setFont(font, 8.5)
            p.drawRightString(bx + bw - 10, yy, ar(k))
            p.setFillColor(ink)
            p.setFont(bold, 9.5)
            text = str(v)
            if re.search(r'[\u0600-\u06FF]', text):
                size = 9.5
                while size > 6.5 and pdfmetrics.stringWidth(ar(text), bold, size) > bw - 95:
                    size -= 0.5
                p.setFont(bold, size)
                p.drawRightString(bx + bw - 80, yy, ar(text))
            else:
                p.drawString(bx + 10, yy, text)
            yy -= 18
        note_y = y - bh - 16
    else:
        note_y = y - 16
    p.setFillColor(ink)
    p.setFont(font, 9)
    for i, text in enumerate(('يرجى السداد وذكر رقم المطالبة مع الحوالة،', 'وإرسال إشعار السداد في قروب الشحنة على واتساب.',
                              'شكرًا لثقتكم بآفاق طويق.')):
        p.drawRightString(W - m, note_y - i * 16, ar(text))
    footer(page)
    p.save()
    return out.getvalue()


def execute_send(action):
    from app import customer_groups
    init()
    with db() as c:
        job = c.execute('SELECT * FROM job_files WHERE id=%s', (int(action['job']),)).fetchone()
        if not job:
            return 'المطالبة غير موجودة.'
        items = _items(c, job['id'])
    content = pdf(job, items)
    caption = f"مطالبة شحنة {job['customer']}" + (f" — {job['ref']}" if job['ref'] else '') + f" — الإجمالي {Decimal(job['total'] or '0'):,.2f} ريال"
    out = customer_groups.deliver_pdf([job['customer']], content, f"Afaq-Twiq-Payment-Request-AFT-{int(job['id']):05d}.pdf", caption, str(job['id']), 'المطالبة')
    return '\n'.join(out).replace('فيصل أرسل', 'نورة أرسلت') or 'لم يُرسل شيء.'
