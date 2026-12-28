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
        c.execute('ALTER TABLE job_files ADD COLUMN IF NOT EXISTS due_date DATE')
        # Owner 28 Dec 2026: «الفاتورتين عدولهم التخليص ٣٠٠» — an amended claim is re-issued as a new revision.
        c.execute('ALTER TABLE job_files ADD COLUMN IF NOT EXISTS revision INTEGER NOT NULL DEFAULT 0')
        # Owner, 24 Dec 2026: «ارفق كل المستندات في الفاتورة ودمجها معها وخلي نورة تحتفظ بالفاتورة وكل المستندات»
        c.execute('''CREATE TABLE IF NOT EXISTS job_attachments(id BIGSERIAL PRIMARY KEY, job_id BIGINT NOT NULL,
            name TEXT NOT NULL, data BYTEA NOT NULL, added_by TEXT NOT NULL DEFAULT '', created_at TIMESTAMPTZ NOT NULL)''')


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
    raw = str(hint or '').strip()
    h = _fold(raw).lstrip('#')
    if raw.startswith('#'):
        exact = [r for r in rows if str(r['id']) == h]
        return (exact[0] if len(exact) == 1 else None), (exact or rows)
    if h.isdigit():
        exact = [r for r in rows if str(r['id']) == h or r['ref'] == h]
        if exact:
            return (exact[0] if len(exact) == 1 else None), exact
    hits = [r for r in rows if h and (h in _fold(r['customer']) or h in _fold(r['ref']) or _fold(r['customer']) in h)] if h else rows
    return (hits[0] if len(hits) == 1 else None), (hits or rows)


def find_closed(c, hint):
    """Reuse a closed claim only when a nonempty reference identifies it uniquely."""
    raw = str(hint or '').strip()
    h = _fold(raw).lstrip('#')
    if not h:
        return None, []
    rows = c.execute("SELECT * FROM job_files WHERE status='closed' AND finance_id IS NOT NULL ORDER BY id DESC").fetchall()
    if raw.startswith('#'):
        hits = [r for r in rows if str(r['id']) == h]
    else:
        hits = [r for r in rows if str(r['id']) == h or _fold(r['ref']) == h or _fold(r['customer']) == h]
    return (hits[0] if len(hits) == 1 else None), hits


def _closed_links(job):
    return (f"تحميل المطالبة PDF: /office/invoices/{job['id']}.pdf"
            f"\nالمستند المالي #{job['finance_id']}: /finance/documents/{job['finance_id']}")


def _closed_text(job, items):
    return ('المطالبة سبق تجهيزها لهذه الشحنة؛ لم تُنشأ مطالبة جديدة.\n'
            + _lines(job, items).replace('فاتورة مفتوحة', 'مطالبة مقفلة', 1) + '\n' + _closed_links(job))


def _send_action(job, group=''):
    """Request #11: an explicit group name (e.g. «ميناء جدة مكتب آفاق طويق») replaces the search by customer name."""
    action = {'tool': 'job_claim_send', 'job': job['id']}
    group = str(group or '').strip()[:120]
    if group:
        action['group'] = group
    return action


def _send_text(job, code, group=''):
    where = f'«{group}»' if group else job['customer']
    return (f'\nلإرسال المطالبة PDF في قروب {where} اكتب: نفذ {code}' if code and len(str(code)) <= 8
            else ('\n' + str(code) if code else ''))


def _send_line(job, make_code, group=''):
    code = make_code(_send_action(job, group)) if make_code else None
    return _send_text(job, code, group)


def _closed_or_which(c, hint, open_rows, make_code=None, group=''):
    closed, matches = find_closed(c, hint)
    if closed:
        # Owner 25 Dec 2026: the first «نفذ» found no group; a closed claim must be sendable again with a new code.
        return _closed_text(closed, _items(c, closed['id'])) + _send_line(closed, make_code, group)
    if matches:
        return 'توجد عدة مطالبات مقفلة مطابقة؛ حددي رقم المطالبة: ' + '، '.join(f"#{r['id']} ({r['ref'] or r['customer']})" for r in matches[:8])
    return _which(open_rows)


def closed_pdf(job_id):
    init()
    with db() as c:
        job = c.execute("SELECT j.* FROM job_files j JOIN finance_documents d ON d.id=j.finance_id WHERE j.id=%s AND j.status='closed' AND d.kind='claim' AND d.status IN ('draft','reviewed','posted')", (job_id,)).fetchone()
        if not job:
            return None
        items = _items(c, job['id'])
        docs = attachments(c, job['id'])
    return merged(pdf(dict(job), items), docs)


MAX_ATTACHMENT = 15 * 1024 * 1024


def attachments(c, job_id):
    return [dict(r) for r in c.execute('SELECT id,name,data FROM job_attachments WHERE job_id=%s ORDER BY id', (job_id,)).fetchall()]


def attach(job_id, name, data, actor=''):
    """Keep a supporting PDF (declaration, payment receipts, agent/port invoices) with the shipment invoice; it is
    appended after the invoice pages in the PDF the customer receives."""
    init()
    data = bytes(data or b'')
    if not data.startswith(b'%PDF'):
        raise ValueError('المرفق لازم يكون PDF.')
    if len(data) > MAX_ATTACHMENT:
        raise ValueError('المرفق أكبر من 15 ميجابايت.')
    from pypdf import PdfReader
    try:
        pages = len(PdfReader(BytesIO(data)).pages)
    except Exception:
        raise ValueError('ملف PDF تالف.') from None
    name = re.sub(r'[\x00-\x1f/\\]', '', str(name or 'مستند.pdf'))[:160]
    with db() as c:
        job = c.execute("SELECT id,customer,status FROM job_files WHERE id=%s", (int(job_id),)).fetchone()
        if not job or job['status'] == 'cancelled':
            raise ValueError('فاتورة الشحنة غير موجودة.')
        dup = c.execute('SELECT id FROM job_attachments WHERE job_id=%s AND name=%s AND length(data)=%s', (job['id'], name, len(data))).fetchone()
        if not dup:
            c.execute('INSERT INTO job_attachments(job_id,name,data,added_by,created_at) VALUES(%s,%s,%s,%s,%s)',
                      (job['id'], name, data, actor, utcnow()))
        n = c.execute('SELECT COUNT(*) n FROM job_attachments WHERE job_id=%s', (job['id'],)).fetchone()['n']
    return f"📎 أُرفق «{name}» ({pages} صفحة) بفاتورة #{job['id']} — {job['customer']}. عدد المرفقات: {n}."


def _as_pdf(data, mime=''):
    """A PDF unchanged; a photo (a receipt sent on WhatsApp) as a one-page A4 PDF."""
    data = bytes(data or b'')
    if data.startswith(b'%PDF'):
        return data
    from PIL import Image, ImageOps
    try:
        img = ImageOps.exif_transpose(Image.open(BytesIO(data))).convert('RGB')
    except Exception:
        raise ValueError('الملف ليس PDF ولا صورة.') from None
    out = BytesIO()
    img.save(out, 'PDF', resolution=150)
    return out.getvalue()


def attach_docs(hint, doc_ids, actor=''):
    """Attach team documents (staff_documents, by number) to the open invoice — owner, 25 Dec 2026: «برسل لك علي
    الواتساب ايصالات اعادة الحاويات ال٥ لمدى التطوير … خلي الحسابات يرفق الاعادة ويرفع الفاتورة». Photos become PDF pages."""
    from app import staff_documents
    ids = [int(x) for x in dict.fromkeys(re.findall(r'\d+', ' '.join(str(i) for i in (doc_ids if isinstance(doc_ids, (list, tuple)) else [doc_ids]))))][:20]
    if not ids:
        raise ValueError('حدد أرقام المستندات (doc_ids).')
    init()
    with db() as c:
        job, rows = find(c, hint)
        if not job:
            return _which(rows)
    out = []
    for i in ids:
        row = staff_documents.by_id(i)
        if not row or not row.get('data'):
            out.append(f'⚠️ المستند {i} غير موجود أو انتهت مدة حفظه.')
            continue
        stem = re.sub(r'\.(pdf|jpe?g|png|webp|heic)$', '', str(row.get('filename') or '').strip(), flags=re.I)
        name = (stem or f'مرفق-{i}') + '.pdf'
        try:
            out.append(attach(job['id'], name, _as_pdf(row['data'], row.get('mime') or ''), actor))
        except ValueError as exc:
            out.append(f'⚠️ المستند {i}: {exc}')
    return '\n'.join(out)


def merged(invoice_pdf, docs):
    """Invoice first, then every supporting document in the order it was attached."""
    if not docs:
        return invoice_pdf
    from pypdf import PdfReader, PdfWriter
    w = PdfWriter()
    w.append(PdfReader(BytesIO(invoice_pdf)))
    for d in docs:
        try:
            w.append(PdfReader(BytesIO(bytes(d['data']))))
        except Exception as exc:
            print('JOB_ATTACHMENT_MERGE', d.get('id'), type(exc).__name__, flush=True)
    out = BytesIO()
    w.write(out)
    return out.getvalue()


def due_today_text(day=None):
    """Morning reminder for the owner on an invoice's payment due date (owner, 24 Dec 2026: «تعمل تذكير بالدفع في التاريخ المحدد»)."""
    init()
    day = day or dt.datetime.now(dt.timezone(dt.timedelta(hours=3))).date()
    with db() as c:
        rows = c.execute("""SELECT j.* FROM job_files j LEFT JOIN finance_documents d ON d.id=j.finance_id
            WHERE j.status='closed' AND j.due_date=%s AND (d.id IS NULL OR d.status IN ('draft','reviewed','posted')) ORDER BY j.id""", (day,)).fetchall()
    if not rows:
        return ''
    return ('⏰ نورة: اليوم موعد سداد فواتير الشحن التالية — اكتب لنورة «تابعي تحصيل الفاتورة AFT-<رقم> في قروب العميل» لتجهيز التذكير:\n'
            + '\n'.join(f"• AFT-{int(r['id']):05d} — {r['customer']}: {Decimal(r['total'] or 0):,.2f} ريال (الاستحقاق {due_text(r['due_date'])})" for r in rows))


def _which(rows):
    if not rows:
        return 'لا توجد فاتورة مفتوحة. افتحي واحدة: «افتحي فاتورة لشحنة <العميل>».'
    return 'حددي الفاتورة المفتوحة: ' + '، '.join(f"#{r['id']} {r['customer']}" + (f" ({r['ref']})" if r['ref'] else '') for r in rows[:8])


def totals(items):
    disb = sum((Decimal(i['amount']) for i in items if i['kind'] == 'disbursement'), Decimal('0'))
    serv = sum((Decimal(i['amount']) for i in items if i['kind'] == 'service'), Decimal('0'))
    # VAT summed line by line so the total matches the VAT column of the PDF to the halala
    vat = sum(((Decimal(i['amount']) * VAT).quantize(CENT, ROUND_HALF_UP) for i in items if i['kind'] == 'service'), Decimal('0'))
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
    if job.get('due_date'):
        out.append('تاريخ استحقاق الدفع: ' + due_text(job['due_date']) + ' (تذكير صباح ذلك اليوم)')
    try:
        with db() as c:
            names = [r['name'] for r in c.execute('SELECT name FROM job_attachments WHERE job_id=%s ORDER BY id', (job['id'],)).fetchall()]
    except Exception:
        names = []
    if names:
        out.append(f'المرفقات المدموجة مع الفاتورة ({len(names)}): ' + '، '.join(names))
    return '\n'.join(out)


CONTRACT_HINT = ('عميل عقد — لا تُفتح له «فاتورة شحنة». مطالبته تطلع من قاعدة عقده لكل بيان: انقلي البيان (billing_contract) '
                 'أو سجليه (record_declaration_billing) بقيمة الفاتورة التجارية من البيان في فسح.')


def contract_customer(name):
    """Owner (15 Dec 2026): «متفاجئ إن نورة ما تعرف تحسب فاتورة عابد» — contract customers (Abid, الياسمين, عمران, سلة الرحائب,
    flat-rate parties) are billed by their contract per declaration, never through a running shipment invoice (double billing)."""
    from app import billing_rules as b
    f = b.fold(name)
    if not f:
        return ''
    if b.is_abid(name, '') or 'fast cargo' in f:
        return b.ABID
    for party in b.all_parties():
        p = b.fold(party)
        if p and (p in f or f in p) and len(min(p, f, key=len)) >= 3:
            return party
    return ''


EXCEPTION = 'استثناء المدير'


def open_job(customer, ref='', note='', actor='', exception=False):
    """exception: the MANAGER explicitly bills a contract/flat-rate customer this one shipment by invoice (owner 24 Dec 2026:
    مدى التطوير «التخليص الحاوية 200 ريال الضريبة 15%» for one declaration while its flat rate stays as it is)."""
    init()
    customer = ' '.join(str(customer or '').split())[:120]
    if not customer:
        return 'اذكري اسم العميل لفتح الفاتورة.'
    party = contract_customer(customer)
    if party and not exception:
        return f'⛔ {party} {CONTRACT_HINT}'
    if party:
        note = (EXCEPTION + ': فاتورة شحنة بدل قاعدة العقد لهذه الشحنة فقط. ' + str(note or '')).strip()
    with db() as c:
        if ref:
            existing = c.execute("SELECT * FROM job_files WHERE status='closed' AND finance_id IS NOT NULL AND lower(trim(customer))=lower(trim(%s)) AND ref=%s ORDER BY id DESC LIMIT 1", (customer, str(ref)[:80])).fetchone()
            if existing:
                return _closed_text(existing, _items(c, existing['id']))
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


AR_DAYS = ('الاثنين', 'الثلاثاء', 'الأربعاء', 'الخميس', 'الجمعة', 'السبت', 'الأحد')


def due_text(day):
    return f"{AR_DAYS[day.weekday()]} {day.strftime('%d/%m/%Y')}"


def set_due(hint, days=None, date=''):
    """Payment due date printed on the invoice (owner, 24 Dec 2026: «تاريخ الدفع بعد 20 يوم من اليوم»)."""
    init()
    riyadh = dt.timezone(dt.timedelta(hours=3))
    today = dt.datetime.now(riyadh).date()
    raw = str(date or '').strip().translate(str.maketrans('٠١٢٣٤٥٦٧٨٩', '0123456789'))
    if raw:
        m = re.match(r'(\d{4})-(\d{1,2})-(\d{1,2})$', raw) or re.match(r'(\d{1,2})/(\d{1,2})/(\d{4})$', raw)
        if not m:
            raise ValueError('تاريخ غير صالح: ' + raw)
        a, b, c3 = (int(x) for x in m.groups())
        day = dt.date(a, b, c3) if a > 31 else dt.date(c3, b, a)
    else:
        try:
            n = int(str(days).strip())
        except (TypeError, ValueError):
            raise ValueError('حدد عدد الأيام أو التاريخ') from None
        if not 0 <= n <= 365:
            raise ValueError('عدد أيام غير صالح')
        day = today + dt.timedelta(days=n)
    with db() as c:
        job, rows = find(c, hint)
        if not job:
            return _which(rows)
        c.execute('UPDATE job_files SET due_date=%s WHERE id=%s', (day, job['id']))
    return f"تاريخ استحقاق الدفع لفاتورة #{job['id']}: {due_text(day)}"


def show(hint=''):
    init()
    with db() as c:
        job, rows = find(c, hint)
        if not job:
            if not hint and len(rows) > 1:
                return '\n\n'.join(_lines(r, _items(c, r['id'])) for r in rows[:6])
            return _closed_or_which(c, hint, rows)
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


def _amount_raw(t, detail):
    """The finance ledger keeps at most 200 characters here; an invoice with many long items (Mada, 6 items, 25 Dec 2026)
    was refused («قيمة مطلوبة أو طول غير مسموح») — fall back to the totals, the items stay in the notes and on the PDF."""
    full = format(t['total'], 'f') + ' SAR = ' + detail + f" + VAT {t['vat']}"
    if len(full) <= 200:
        return full
    return (format(t['total'], 'f') + ' SAR = مدفوعات ' + format(t['disbursements'], 'f') + ' + خدمات ' +
            format(t['services'], 'f') + ' + VAT ' + format(t['vat'], 'f'))[:200]


def close(hint, actor_id, make_code, group=''):
    """Close: one finance claim draft + PDF; returns the summary and a «نفذ» code that sends it to the customer group."""
    init()
    from app import billing_rules, finance_service as service
    with db() as c:
        job, rows = find(c, hint)
        if not job:
            return _closed_or_which(c, hint, rows, make_code, group)
        party = contract_customer(job['customer'])
        if party and not str(job.get('note') or '').startswith(EXCEPTION):
            return f'⛔ {party} {CONTRACT_HINT} لم تُقفل الفاتورة ولم يُنشأ قيد.'
        if job['ref']:
            existing = c.execute("SELECT * FROM job_files WHERE status='closed' AND finance_id IS NOT NULL AND lower(trim(customer))=lower(trim(%s)) AND ref=%s ORDER BY id DESC LIMIT 1", (job['customer'], job['ref'])).fetchone()
            if existing:
                return _closed_text(existing, _items(c, existing['id'])) + _send_line(existing, make_code, group)
        items = _items(c, job['id'])
        if not items:
            return 'الفاتورة مفتوحة بلا بنود؛ أضيفي المدفوعات والخدمات المثبتة أولًا، ثم أصدري المطالبة. لم يُنشأ قيد.'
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
            'source_amount_raw': _amount_raw(t, detail),
            'invoice_ref': '', 'customs_ref': job['ref'] if job['ref'].isdigit() else '',
            'notes': ('البنود: ' + detail + '\n')[:1500] + 'فاتورة شحنة مفتوحة أُقفلت: مدفوعات نيابة عن العميل بالتكلفة ' + format(t['disbursements'], 'f') +
                     '، وخدمات آفاق ' + format(t['services'], 'f') + ' + ضريبة 15% ' + format(t['vat'], 'f') + '. مسودة بانتظار المراجعة والترحيل.',
            'idempotency_key': str(uuid.uuid5(uuid.NAMESPACE_URL, 'job-close:' + str(job['id'])
                                              + (f":r{int(job.get('revision') or 0)}" if job.get('revision') else '')))}
    doc_id = service.create_document(form, actor_id)
    with db() as c:
        c.execute("UPDATE job_files SET status='closed',closed_at=%s,finance_id=%s,total=%s WHERE id=%s",
                  (utcnow(), doc_id, str(t['total']), job['id']))
    send = _send_text(job, make_code(_send_action(job, group)), group)
    closed = dict(job, finance_id=doc_id)
    return ('🔒 أُقفلت الفاتورة وسُجّلت مطالبة واحدة مسودة في المالية.\n' + _lines(job, items).replace('فاتورة مفتوحة', 'مطالبة مقفلة', 1) + '\n' + _closed_links(closed) + send)


def _claim_status(c, doc_id):
    row = c.execute('SELECT status FROM finance_documents WHERE id=%s', (doc_id,)).fetchone()
    return row['status'] if row else None


def amend(hint, items, actor, actor_id, make_code):
    """Owner 28 Dec 2026: «الفاتورتين عدولهم التخليص ٣٠٠». Change an item amount (matched by its label) on a shipment
    invoice. A closed one whose finance claim is still a draft (not posted) is reopened: the draft claim is voided with
    a reason, the item is changed and the claim is re-issued as a new revision with a new «نفذ» code. Posted claims are
    never touched here (they need a reversal decided by the owner)."""
    from app import finance_service
    init()
    clean = []
    for it in items or []:
        it = it if isinstance(it, dict) else {}
        label = ' '.join(str(it.get('label') or '').split())[:120]
        if not label:
            return 'حددي البند المراد تعديله (مثل: تخليص) ومبلغه الجديد.'
        try:
            amount = money(it.get('amount'))
        except ValueError as exc:
            return str(exc)
        kind = it.get('kind') if it.get('kind') in KINDS else None
        clean.append((label, amount, kind))
    if not clean:
        return 'حددي البند المراد تعديله (مثل: تخليص) ومبلغه الجديد.'
    with db() as c:
        job, rows = find(c, hint)
        was_closed = False
        if not job:
            job, matches = find_closed(c, hint)
            if not job:
                if matches:
                    return 'توجد عدة مطالبات مطابقة؛ حددي رقم الفاتورة: ' + '، '.join(f"#{r['id']} ({r['ref'] or r['customer']})" for r in matches[:8])
                return _which(rows)
            was_closed = True
            status = _claim_status(c, job['finance_id'])
            if status is None:
                return f"لم أجد مستند المطالبة {job['finance_id']} في المالية للفاتورة #{job['id']}؛ لم يتغير شيء."
            if status not in ('draft', 'reviewed', 'void'):
                return (f"⛔ مطالبة الفاتورة #{job['id']} مرحّلة في المالية (المستند {job['finance_id']})؛ لا تُعدل هنا. "
                        'تعديلها يحتاج عكس القيد بقرار المالك. لم يتغير شيء.')
        items_now = _items(c, job['id'])
        plan = []
        for label, amount, kind in clean:
            hits = [i for i in items_now if _fold(label) in _fold(i['label']) or _fold(i['label']) in _fold(label)]
            if len(hits) > 1:
                return f"البند «{label}» يطابق أكثر من بند في الفاتورة #{job['id']}: " + '، '.join(f"«{i['label']}»" for i in hits) + '. لم يتغير شيء.'
            plan.append((hits[0] if hits else None, label, amount, kind))
    if was_closed and job.get('finance_id'):
        finance_service.void_document(job['finance_id'], actor_id,
                                      {'reason': f"تعديل فاتورة الشحنة #{job['id']} بطلب المالك ({actor}): " + '، '.join(f'{l} {a}' for _, l, a, _ in plan)})
    changes = []
    with db() as c:
        if was_closed:
            c.execute("UPDATE job_files SET status='open',closed_at=NULL,finance_id=NULL,total=NULL,revision=revision+1,note=note || %s WHERE id=%s",
                      (f' | عُدلت بعد الإقفال بواسطة {actor}', job['id']))
        for hit, label, amount, kind in plan:
            if hit:
                c.execute('UPDATE job_items SET amount=%s,kind=%s WHERE id=%s', (str(amount), kind or hit['kind'], hit['id']))
                changes.append(f"«{hit['label']}» من {Decimal(hit['amount']):,.2f} إلى {amount:,.2f}")
            else:
                c.execute('INSERT INTO job_items(job_id,label,amount,kind,ref,added_by,created_at) VALUES(%s,%s,%s,%s,%s,%s,%s)',
                          (job['id'], label, str(amount), kind or 'service', '', actor, utcnow()))
                changes.append(f'أُضيف «{label}» {amount:,.2f}')
        job = c.execute('SELECT * FROM job_files WHERE id=%s', (job['id'],)).fetchone()
        items = _items(c, job['id'])
    head = f"✏️ عُدلت فاتورة الشحنة #{job['id']} ({job['customer']}): " + '؛ '.join(changes) + '.'
    if not was_closed:
        return head + '\n' + _lines(job, items)
    out = close('#' + str(job['id']), actor_id, make_code)
    return (head + '\nأُلغيت مسودة المطالبة السابقة وأُعيد إصدارها بالمبلغ الجديد (النسخة المرسلة سابقًا للعميل — إن أُرسلت — لم تعد صحيحة).\n' + out)


LOGO = __import__('pathlib').Path(__file__).resolve().parent / 'assets' / 'afaq-logo-official.png'
COMPANY = {'ar': 'مؤسسة آفاق طويق للتخليص الجمركي', 'en': 'AFAQ TWIQ — Customs Clearance & Logistics',
           'lines': ('ترخيص التخليص الجمركي 2513  •  ترخيص النقل 11/00098402',
                     'الرياض  •  جدة  •  منفذ البطحاء  —  نعمل 24 ساعة طوال الأسبوع',
                     'واتساب / اتصال: 0507665873  •  info@afaqtawiqs.net')}
# Owner (24 Dec 2026): «زبط الفاتورة بالرقم الضريبي والباركود». VAT number as approved on the legal pages (26 Oct 2026);
# the company profile («بيانات المؤسسة: الرقم الضريبي …») overrides it.
COMPANY_VAT = '300277163600003'


def zatca_qr(seller, vat_no, when, total, vat):
    """ZATCA simplified e-invoice QR payload: base64 of TLV tags 1-5 (seller, VAT no., ISO time, total incl. VAT, VAT)."""
    import base64
    out = b''
    for tag, value in enumerate((seller, vat_no, when.astimezone(dt.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'), f'{total:.2f}', f'{vat:.2f}'), 1):
        raw = str(value).encode('utf-8')
        out += bytes([tag, len(raw)]) + raw
    return base64.b64encode(out).decode('ascii')


def pdf(job, items):
    """Elegant branded payment request (owner, 3 & 7 Dec 2026: «فاتورة أنيقة» with VAT and bank transfer details)."""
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
    title_face = bold
    try:  # owner, 24 Dec 2026: «غير نوع الخط جيب لك خط رايع» — Tajawal text, Cairo headings (brand fonts)
        from reportlab.pdfbase.ttfonts import TTFont
        fonts_dir = __import__('pathlib').Path(__file__).resolve().parent / 'assets' / 'fonts'
        for name, file in (('AfaqTajawal', 'Tajawal-Regular.ttf'), ('AfaqTajawalBold', 'Tajawal-Bold.ttf'), ('AfaqCairoBold', 'Cairo-Bold-PF.ttf')):
            if name not in pdfmetrics.getRegisteredFontNames():
                pdfmetrics.registerFont(TTFont(name, str(fonts_dir / file)))
        font, bold, title_face = 'AfaqTajawal', 'AfaqTajawalBold', 'AfaqCairoBold'
    except Exception:
        pass

    def ar(text):
        return get_display(arabic_reshaper.reshape(str(text if text is not None else '')))

    def fit(text, face, size, width, floor=6.5):
        while size > floor and pdfmetrics.stringWidth(text, face, size) > width:
            size -= 0.25
        return size

    petrol, gold = colors.HexColor('#0f4c64'), colors.HexColor('#c9a24a')
    ink, muted = colors.HexColor('#1b2a31'), colors.HexColor('#7a8a92')
    hair, tint = colors.HexColor('#e3e9ec'), colors.HexColor('#f6f8f9')
    t = totals(items)
    W, H = A4
    m = 42
    out = BytesIO()
    p = canvas.Canvas(out, pagesize=A4)
    p.setTitle(f"Afaq Twiq - Payment Request AFT-{int(job['id']):05d}")
    riyadh = dt.timezone(dt.timedelta(hours=3))
    now = job.get('closed_at') or dt.datetime.now(riyadh)
    today = now.astimezone(riyadh).strftime('%d/%m/%Y')
    profile = {}
    try:
        from app import transport_platforms
        profile = transport_platforms.profile() or {}
    except Exception:
        profile = {}
    vat_no = str(profile.get('vat_number') or '').strip() or COMPANY_VAT
    number = f"AFT-{int(job['id']):05d}"
    qr_text = zatca_qr(COMPANY['ar'], vat_no, now.astimezone(riyadh), t['total'], t['vat'])

    def header():
        p.setFillColor(petrol)
        p.rect(0, H - 6, W, 6, stroke=0, fill=1)
        p.setFillColor(gold)
        p.rect(0, H - 8, W, 2, stroke=0, fill=1)
        if LOGO.is_file():
            p.drawImage(ImageReader(str(LOGO)), m, H - 104, width=78, height=84, preserveAspectRatio=True, mask='auto')
        p.setFillColor(petrol)
        p.setFont(title_face, 17)
        p.drawRightString(W - m, H - 44, ar(COMPANY['ar']))
        p.setFillColor(gold)
        p.setFont(bold, 8.5)
        p.drawRightString(W - m, H - 59, 'AFAQ TWIQ  |  CUSTOMS CLEARANCE & LOGISTICS')
        p.setFillColor(muted)
        p.setFont(font, 8)
        info = list(COMPANY['lines']) + ([f'الرقم الضريبي {vat_no}'] if vat_no else [])
        for k, text in enumerate(info):
            p.drawRightString(W - m, H - 76 - k * 12, ar(text))
        from reportlab.graphics import renderPDF
        from reportlab.graphics.barcode.qr import QrCodeWidget
        from reportlab.graphics.shapes import Drawing
        code = QrCodeWidget(qr_text, barLevel='M')
        x0, y0, x1, y1 = code.getBounds()
        size = 84
        d = Drawing(size, size, transform=[size / (x1 - x0), 0, 0, size / (y1 - y0), 0, 0])
        d.add(code)
        renderPDF.draw(d, p, m + 88, H - 108)
        p.setStrokeColor(hair)
        p.setLineWidth(0.8)
        p.line(m, H - 118, W - m, H - 118)

    def footer(page):
        p.setStrokeColor(hair)
        p.setLineWidth(0.8)
        p.line(m, 54, W - m, 54)
        p.setFillColor(petrol)
        p.setFont(bold, 8.5)
        p.drawCentredString(W / 2, 40, ar('شكرًا لثقتكم بآفاق طويق'))
        p.setFillColor(muted)
        p.setFont(font, 7)
        p.drawRightString(W - m, 26, ar('الضريبة على خدمات آفاق فقط — المدفوعات نيابة عن العميل بالتكلفة حسب إيصالاتها الرسمية'))
        p.drawString(m, 26, f'afaqtawiqs.net   |   {number}   |   {page}')

    header()
    # title and meta
    y = H - 158
    p.setFillColor(ink)
    p.setFont(title_face, 26)
    p.drawRightString(W - m, y, ar('فاتورة ضريبية'))
    p.setFillColor(gold)
    p.setFont(bold, 9)
    p.drawRightString(W - m, y - 16, 'T A X   I N V O I C E')
    due = job.get('due_date')
    meta = [('رقم الفاتورة', number, ''), ('التاريخ', today, '')]
    if due:
        meta.append(('تاريخ استحقاق الدفع', due.strftime('%d/%m/%Y'), AR_DAYS[due.weekday()]))
    mx = m
    for k, v, sub in meta:
        p.setFillColor(muted)
        p.setFont(font, 8)
        p.drawString(mx, y + 6, ar(k))
        p.setFillColor(gold if sub else ink)
        p.setFont(bold, 11)
        p.drawString(mx, y - 10, v)
        if sub:
            p.setFillColor(ink)
            p.setFont(bold, 8.5)
            p.drawString(mx, y - 23, ar(sub))
        mx += 100
    # billed to
    y -= 52
    p.setFillColor(tint)
    p.roundRect(m, y - 50, W - 2 * m, 56, 4, stroke=0, fill=1)
    p.setFillColor(gold)
    p.rect(W - m - 3, y - 50, 3, 56, stroke=0, fill=1)
    p.setFillColor(muted)
    p.setFont(font, 8)
    p.drawRightString(W - m - 14, y - 10, ar('مقدمة إلى'))
    p.drawString(m + 14, y - 10, ar('رقم الشحنة / البوليصة'))
    p.setFillColor(ink)
    cust = ar(job['customer'])
    p.setFont(title_face, fit(cust, title_face, 13.5, (W - 2 * m) / 2 - 20))
    p.drawRightString(W - m - 14, y - 32, cust)
    buyer_vat = re.search(r'(?<!\d)3\d{13}3(?!\d)', str(job.get('note') or ''))
    if buyer_vat:  # B2B tax invoice: the buyer's VAT number (Mada certificate, 24 Dec 2026)
        p.setFillColor(muted)
        p.setFont(font, 8)
        p.drawRightString(W - m - 14, y - 45, ar('الرقم الضريبي للعميل: ' + buyer_vat.group(0)))
        p.setFillColor(ink)
    p.setFont(bold, 12)
    ref = str(job['ref'] or '—')
    p.drawString(m + 14, y - 32, ar(ref) if re.search(r'[\u0600-\u06FF]', ref) else ref)
    y -= 82

    # items grouped: disbursements, then Afaq services
    cols = [(24, '#'), (238, 'البيان'), (78, 'المبلغ'), (70, 'الضريبة 15%'), (85, 'الإجمالي')]
    scale = (W - 2 * m) / sum(w for w, _ in cols)
    cols = [(w * scale, h) for w, h in cols]

    def head():
        nonlocal y
        x = W - m
        p.setFillColor(petrol)
        p.setFont(bold, 8.5)
        for w, h in cols:
            x -= w
            if h == 'البيان':
                p.drawRightString(x + w - 6, y, ar(h))
            elif h == '#':
                p.drawCentredString(x + w / 2, y, h)
            else:
                p.drawString(x + 6, y, ar(h))
        p.setStrokeColor(petrol)
        p.setLineWidth(1.2)
        p.line(m, y - 8, W - m, y - 8)
        y -= 26

    page = 1

    def need(space):
        nonlocal y, page
        if y - space < 90:
            footer(page)
            p.showPage()
            page += 1
            header()
            y = H - 150
            head()

    head()
    n = 0
    for kind, title in (('disbursement', 'مدفوعات نيابة عنكم (بالتكلفة)'), ('service', 'خدمات آفاق طويق')):
        group = [it for it in items if it['kind'] == kind]
        if not group:
            continue
        need(40)
        p.setFillColor(gold)
        p.setFont(bold, 8.5)
        p.drawRightString(W - m - 6, y, ar(title))
        y -= 16
        for it in group:
            need(24)
            n += 1
            amount = Decimal(it['amount'])
            vat = (amount * VAT).quantize(CENT, ROUND_HALF_UP) if kind == 'service' else Decimal('0')
            label = it['label'] + (f" ({it['ref']})" if it['ref'] else '')
            x = W - m
            values = [str(n), label, f'{amount:,.2f}', f'{vat:,.2f}' if vat else '—', f'{amount + vat:,.2f}']
            for (w, h), v in zip(cols, values):
                x -= w
                if h == 'البيان':
                    txt = ar(v)
                    p.setFillColor(ink)
                    p.setFont(font, fit(txt, font, 9.5, w - 12))
                    p.drawRightString(x + w - 6, y, txt)
                elif h == '#':
                    p.setFillColor(muted)
                    p.setFont(font, 8.5)
                    p.drawCentredString(x + w / 2, y, v)
                else:
                    p.setFillColor(ink if h != 'الضريبة 15%' else muted)
                    p.setFont(bold if h == 'الإجمالي' else font, 9.5)
                    p.drawString(x + 6, y, v)
            p.setStrokeColor(hair)
            p.setLineWidth(0.6)
            p.line(m, y - 9, W - m, y - 9)
            y -= 24
        y -= 6

    # summary (left) and bank details (right)
    need(170)
    y -= 10
    sw = 236
    rows = (('مدفوعات نيابة عنكم', t['disbursements']), ('خدمات آفاق طويق', t['services']),
            ('ضريبة القيمة المضافة 15%', t['vat']))
    yy = y
    for k, v in rows:
        p.setFillColor(muted)
        p.setFont(font, 9)
        p.drawRightString(m + sw, yy, ar(k))
        p.setFillColor(ink)
        p.setFont(bold, 10)
        p.drawString(m, yy, f'{v:,.2f}')
        yy -= 20
    p.setStrokeColor(hair)
    p.line(m, yy + 8, m + sw, yy + 8)
    p.setFillColor(petrol)
    p.roundRect(m, yy - 34, sw, 36, 4, stroke=0, fill=1)
    p.setFillColor(colors.white)
    p.setFont(title_face, 10.5)
    p.drawRightString(m + sw - 12, yy - 21, ar('الإجمالي المستحق'))
    p.setFillColor(gold)
    p.setFont(title_face, 15)
    p.drawString(m + 12, yy - 22, f"SAR {t['total']:,.2f}")

    iban = str(profile.get('bank_iban') or '').strip()
    if iban:
        bx = m + sw + 34
        bw = W - m - bx
        lines = [('اسم الحساب', profile.get('bank_account_name') or COMPANY['ar']),
                 ('البنك', ' — '.join(x for x in (profile.get('bank_name'), profile.get('bank_branch')) if x)),
                 ('رقم الحساب', profile.get('bank_account_no') or ''), ('IBAN', iban)]
        lines = [(k, v) for k, v in lines if v]
        p.setFillColor(petrol)
        p.setFont(bold, 9.5)
        p.drawRightString(W - m, y, ar('بيانات التحويل البنكي'))
        p.setStrokeColor(gold)
        p.setLineWidth(1)
        p.line(bx, y - 7, W - m, y - 7)
        ly = y - 24
        for k, v in lines:
            p.setFillColor(muted)
            p.setFont(font, 8)
            p.drawRightString(W - m, ly, ar(k) if k != 'IBAN' else k)
            text = str(v)
            p.setFillColor(ink)
            if re.search(r'[\u0600-\u06FF]', text):
                txt = ar(text)
                p.setFont(bold, fit(txt, bold, 9.5, bw - 70))
                p.drawRightString(W - m - 62, ly, txt)
            else:
                p.setFont(bold, 10 if k == 'IBAN' else 9.5)
                p.drawString(bx, ly, text)
            ly -= 18
    footer(page)
    p.save()
    return out.getvalue()


def cancel(hint, actor=''):
    """Cancel an OPEN shipment invoice (nothing was sent or recorded in finance yet)."""
    init()
    with db() as c:
        job, rows = find(c, hint)
        if not job:
            return _which(rows)
        c.execute("UPDATE job_files SET status='cancelled',closed_at=%s,note=note || %s WHERE id=%s",
                  (utcnow(), f' | ألغاها {actor}', job['id']))
    return f"🗑 ألغيت فاتورة الشحنة #{job['id']} ({job['customer']}) — لم تُرسل ولم تُسجل في المالية."


def execute_send(action):
    from app import customer_groups
    init()
    with db() as c:
        job = c.execute('SELECT * FROM job_files WHERE id=%s', (int(action['job']),)).fetchone()
        if not job:
            return 'المطالبة غير موجودة.'
        items = _items(c, job['id'])
        docs = attachments(c, job['id'])
    content = merged(pdf(job, items), docs)
    caption = f"مطالبة شحنة {job['customer']}" + (f" — {job['ref']}" if job['ref'] else '') + f" — الإجمالي {Decimal(job['total'] or '0'):,.2f} ريال"
    group = str(action.get('group') or '').strip()
    out = customer_groups.deliver_pdf([group or job['customer']], content, f"Afaq-Twiq-Tax-Invoice-AFT-{int(job['id']):05d}.pdf",
                                      caption, str(job['id']), 'المطالبة', named=bool(group))
    return '\n'.join(out).replace('فيصل أرسل', 'نورة أرسلت') or 'لم يُرسل شيء.'
