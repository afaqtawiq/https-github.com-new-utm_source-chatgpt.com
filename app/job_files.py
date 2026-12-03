"""Open shipment invoice (owner, 3 Dec 2026): «عندنا شحنة مواقيد عايز المحاسبة تفتح لها فاتورة وتسجل اي شي فيه الي ان
يخلص الشحنة نقفل الفاتورة ونرسلها للعميل».

Noura opens one running invoice per shipment, adds every amount as it happens — payments made on the customer's behalf
(customs duties, delivery order, port/terminal, shipping line, storage, SABER…) and Afaq's own services (clearance,
transport, registry…) — and closes it when the shipment is done: one claim (finance draft) + one PDF.
VAT 15% is added on Afaq's services only; amounts paid on the customer's behalf pass through at cost.
The PDF goes to the customer's WhatsApp group only after «نفذ».
"""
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


def pdf(job, items):
    import arabic_reshaper
    from bidi.algorithm import get_display
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas
    from app import finance_claim_pdf as base
    base._fonts()
    font, bold = base._FONT, base._BOLD

    def ar(text):
        return get_display(arabic_reshaper.reshape(str(text if text is not None else '')))

    t = totals(items)
    width, height = A4
    m = 40
    out = BytesIO()
    p = canvas.Canvas(out, pagesize=A4)
    p.setTitle('Shipment claim')
    ink, pale = colors.HexColor('#17354b'), colors.HexColor('#f0f6f7')
    p.setFillColor(ink)
    p.setFont(bold, 18)
    p.drawRightString(width - m, height - 50, ar('مطالبة مالية — ' + job['customer']))
    p.setFont(font, 10)
    p.drawRightString(width - m, height - 68, ar('مؤسسة آفاق طويق للتخليص الجمركي — ترخيص 2513 — info@afaqtawiqs.net'))
    p.drawRightString(width - m, height - 84, ar(f"رقم المطالبة: {job['id']}" + (f"   الشحنة: {job['ref']}" if job['ref'] else '') +
                                                f"   التاريخ: {dt.datetime.now(dt.timezone(dt.timedelta(hours=3))).strftime('%Y-%m-%d')}"))
    y = height - 120
    cols = [(30, '#'), (260, 'البيان'), (130, 'النوع'), (95, 'المبلغ (ريال)')]

    def row(cells, face=font, fill=None):
        nonlocal y
        x = width - m
        for (w, _), cell in zip(cols, cells):
            x -= w
            if fill is not None:
                p.setFillColor(fill)
                p.rect(x, y - 6, w, 20, stroke=0, fill=1)
            p.setStrokeColor(colors.HexColor('#d9e3e7'))
            p.rect(x, y - 6, w, 20, stroke=1, fill=0)
            p.setFillColor(ink)
            p.setFont(face, 10)
            p.drawCentredString(x + w / 2, y, ar(cell))
        y -= 20

    row([h for _, h in cols], bold, pale)
    for i, it in enumerate(items, 1):
        if y < 140:
            p.showPage()
            y = height - 60
        row([i, it['label'] + (f" ({it['ref']})" if it['ref'] else ''), KINDS.get(it['kind'], ''), f"{Decimal(it['amount']):,.2f}"])
    y -= 14
    p.setFont(bold, 11)
    for text in (f"مدفوعات نيابة عنكم (بالتكلفة): {t['disbursements']:,.2f} ريال", f"خدمات آفاق طويق: {t['services']:,.2f} ريال",
                 f"ضريبة القيمة المضافة 15% على الخدمات: {t['vat']:,.2f} ريال", f"الإجمالي المطلوب: {t['total']:,.2f} ريال"):
        p.drawRightString(width - m, y, ar(text))
        y -= 18
    p.setFont(font, 8)
    p.drawRightString(width - m, max(y - 6, 30), ar('طلب سداد وليس فاتورة ضريبية. يرجى ذكر رقم المطالبة عند السداد.'))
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
    out = customer_groups.deliver_pdf([job['customer']], content, f"Afaq-Claim-{job['id']}.pdf", caption, str(job['id']), 'المطالبة')
    return '\n'.join(out).replace('فيصل أرسل', 'نورة أرسلت') or 'لم يُرسل شيء.'
