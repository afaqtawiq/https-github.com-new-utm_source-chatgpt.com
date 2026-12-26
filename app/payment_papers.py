"""نورة — فواتير الشحنة وإيصالات سدادها أولًا بأول (owner, 26 Dec 2026: «نورة تطلب أي فاتورة وسدادها ابتداء من فاتورة الوكيل
وسداده، وفاتورة المشغل سواء كان موانئ دبي أو البحر الأحمر وإيصال سداده، وفاتورة الموانئ وسدادها، والأرضيات وسدادها، أولًا بأول»).

Every open bill has four kinds of cost, asked for in this order: line → operator → mawani → storage. Each invoice needs its own
document AND the receipt that paid it. An invoice or receipt is recorded only with the number of a file the team really sent
(staff_documents); the file is copied to the shipment file for good. A kind can hold several invoices (a second inspection, a
second storage invoice). «لا يوجد» is recorded only when someone states it. Internal only: nothing is paid or sent to a customer.
"""
import asyncio
import datetime as dt
import hashlib
import os
import re

from app.storage import db, utcnow

RIYADH = dt.timezone(dt.timedelta(hours=3))
KINDS = [
    ('line', 'فاتورة الوكيل الملاحي', 'سلطان / إيميل الخط الملاحي'),
    ('operator', 'فاتورة المشغل (موانئ دبي أو بوابة البحر الأحمر)', 'بوابة المحطة أو إيميلها'),
    ('mawani', 'فاتورة الموانئ (أجور الهيئة العامة للموانئ)', 'رسالة سداد أو إيميل موانئ'),
    ('storage', 'فاتورة الأرضيات (من الهيئة العامة للموانئ)', 'رسالة موانئ، أو أكد «لا توجد أرضيات»'),
]
KEYS = [k for k, _, _ in KINDS]
LABEL = {k: a for k, a, _ in KINDS}
SOURCE = {k: a for k, _, a in KINDS}
SLOTS = (10, 16)  # after Sultan's 9:00 / 14:00 delivery-order digests
FREE_DAYS = 3  # port storage is free for three days, so its invoice is asked for after them (or once the box left)
_READY = False


def init():
    global _READY
    if _READY:
        return
    from app import shipment_files
    shipment_files.init()
    with db() as c:
        c.execute('''CREATE TABLE IF NOT EXISTS payment_papers(id BIGSERIAL PRIMARY KEY, bill_no TEXT NOT NULL, kind TEXT NOT NULL,
            ref TEXT NOT NULL DEFAULT '', amount NUMERIC(14,2), invoice_doc BIGINT, invoice_at TIMESTAMPTZ,
            paid NUMERIC(14,2), receipt_doc BIGINT, receipt_ref TEXT NOT NULL DEFAULT '', receipt_at TIMESTAMPTZ,
            not_due BOOLEAN NOT NULL DEFAULT FALSE, note TEXT NOT NULL DEFAULT '', actor TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMPTZ NOT NULL)''')
        c.execute('CREATE INDEX IF NOT EXISTS payment_papers_bill ON payment_papers(bill_no, kind)')
    _READY = True


def rows_of(c, bill):
    return c.execute('SELECT * FROM payment_papers WHERE bill_no=%s ORDER BY id', (bill,)).fetchall()


def settled(p):
    """The invoice and its receipt are both here and the receipt covers the invoice."""
    if p['not_due']:
        return True
    if not p['invoice_doc'] or not p['receipt_doc']:
        return False
    return p['amount'] is None or p['paid'] is None or p['paid'] >= p['amount']


def due_kinds(row, linked=False, now=None):
    """What can be asked for today: the line first; terminal and ports after arrival; storage after the free days or exit."""
    now = now or dt.datetime.now(RIYADH)
    left = linked or row.get('stage') in ('trucking', 'delivered', 'returned', 'closed')
    eta = row.get('eta')
    out = ['line']
    if left or (eta and eta <= now):
        out += ['operator', 'mawani']
    if left or (eta and eta + dt.timedelta(days=FREE_DAYS) <= now):
        out.append('storage')
    return out


def missing(papers, kinds):
    """[(kind, what is missing)] in the owner's order."""
    out = []
    for k in kinds:
        mine = [p for p in papers if p['kind'] == k]
        if not mine:
            out.append((k, f'{LABEL[k]} + إيصال سدادها — من: {SOURCE[k]}'))
        for p in mine:
            if settled(p):
                continue
            name = LABEL[k] + (f" رقم {p['ref']}" if p['ref'] else '')
            if not p['invoice_doc']:
                out.append((k, f'{name}: الإيصال موجود، والناقص الفاتورة نفسها'))
            elif not p['receipt_doc']:
                out.append((k, f"إيصال سداد {name}" + (f" ({p['amount']:,.2f} ريال)" if p['amount'] is not None else '')))
            else:
                out.append((k, f"{name}: السداد {p['paid']:,.2f} أقل من الفاتورة {p['amount']:,.2f} — الناقص {p['amount'] - p['paid']:,.2f} ريال"))
    return out


def paper_lines(papers, kinds=KEYS):
    out = []
    for k in kinds:
        mine = [p for p in papers if p['kind'] == k]
        if not mine:
            out.append(f'▫️ {LABEL[k]}: لم تصل')
        for p in mine:
            if p['not_due']:
                out.append(f"✅ {LABEL[k]}: لا توجد" + (f" — {p['note']}" if p['note'] else ''))
                continue
            head = ('✅ ' if settled(p) else '⏳ ') + LABEL[k] + (f" {p['ref']}" if p['ref'] else '')
            money = f" {p['amount']:,.2f} ريال" if p['amount'] is not None else ''
            invoice = f"الفاتورة مستند {p['invoice_doc']}" if p['invoice_doc'] else 'الفاتورة ناقصة'
            receipt = f"الإيصال مستند {p['receipt_doc']}" if p['receipt_doc'] else 'الإيصال ناقص'
            out.append(f'{head}:{money} — {invoice}، {receipt}')
    return out


def _linked(c, row):
    from app import do_chain
    return 'linked' in do_chain.state(row, do_chain._returns(c, row))


def _find(query):
    from app import shipment_files as sf
    rows = sf.find(query)
    if not rows:
        return None, f'ما لقيت ملف شحنة لـ«{query}». أرسل البوليصة أولًا حتى أفتح ملفها.'
    if len(rows) > 1:
        return None, 'لقيت أكثر من ملف؛ حدد رقم البوليصة: ' + '، '.join(f"{r['bill_no']} ({r['customer'][:30]})" for r in rows[:8])
    return rows[0], ''


def _amount(value):
    from app.job_files import money
    return money(value) if value not in (None, '') else None


def _keep(c, bill, doc, kind, side):
    """The permanent copy on the shipment file (the team inbox drops files after a month)."""
    data = bytes(doc['data'])
    c.execute('''INSERT INTO shipment_file_docs(bill_no,filename,mime,kind,data,sha,created_at) VALUES(%s,%s,%s,%s,%s,%s,%s)
        ON CONFLICT(bill_no, sha) DO NOTHING''', (bill, (doc.get('filename') or f'{LABEL[kind]} {doc["id"]}')[:160], doc.get('mime') or '',
                                                f'payment_{kind}_{side}', data, hashlib.sha256(data).hexdigest(), utcnow()))


def _sync_chain(bill, papers, actor):
    """Sultan's chain hears of the line invoice and its payment, so nobody states them twice."""
    from app import do_chain
    row, _ = _find(bill)
    mine = [p for p in papers if p['kind'] == 'line' and not p['not_due']]
    if not row or not mine:
        return
    with db() as c:
        done = do_chain.state(row, do_chain._returns(c, row))
    note = '، '.join(x for x in (mine[0]['ref'], f"{mine[0]['amount']} ريال" if mine[0]['amount'] is not None else '', mine[0]['receipt_ref']) if x)
    if all(settled(p) for p in mine):
        step = 'paid'
    elif any(p['invoice_doc'] for p in mine):
        step = 'invoice'
    else:
        return
    if step not in done:
        do_chain.record(bill, step, note, actor or 'نورة')


def record(query, kind='', side='', doc_id=None, amount=None, ref='', receipt_ref='', note='', actor=''):
    """Show the papers of one bill, or record an invoice / a receipt / «none»."""
    init()
    row, error = _find(query)
    if not row:
        return error
    bill = row['bill_no']
    head = f"💰 نورة — {row['customer'] or '؟'} — بوليصة {bill}"
    done = ''
    if side:
        if kind not in KEYS or side not in ('invoice', 'receipt', 'none'):
            return 'حدد النوع (line، operator، mawani، storage) وما وصل (invoice، receipt، none).'
        ref, receipt_ref, note = (' '.join(str(x or '').split())[:n] for x, n in ((ref, 60), (receipt_ref, 60), (note, 200)))
        try:
            value = _amount(amount)
        except ValueError as exc:
            return f'{exc} لم أسجل شيئًا.'
        doc = None
        if side != 'none':
            from app import staff_documents
            digits = re.sub(r'\D', '', str(doc_id or ''))
            doc = staff_documents.by_id(int(digits)) if digits else None
            if not doc or not doc.get('data'):
                return 'أحتاج رقم الملف نفسه (doc_id) كما وصل من الفريق؛ لا أسجل فاتورة أو سدادًا بالكلام فقط. لم أسجل شيئًا.'
        with db() as c:
            c.execute('SELECT id FROM shipment_files WHERE bill_no=%s FOR UPDATE', (bill,))
            mine = [p for p in rows_of(c, bill) if p['kind'] == kind]
            if side == 'none':
                if any(not p['not_due'] for p in mine):
                    return f'{LABEL[kind]} مسجلة فعلًا على هذه البوليصة؛ لا أسجل «لا توجد».'
                if not mine:
                    c.execute('INSERT INTO payment_papers(bill_no,kind,not_due,note,actor,created_at) VALUES(%s,%s,TRUE,%s,%s,%s)',
                              (bill, kind, note, actor, utcnow()))
                done = f'✅ سجلت: لا توجد {LABEL[kind]}.'
            else:
                c.execute('DELETE FROM payment_papers WHERE bill_no=%s AND kind=%s AND not_due', (bill, kind))
                mine = [p for p in mine if not p['not_due']]
                if any(p[side + '_doc'] == doc['id'] for p in mine) and (not ref or any(p['ref'] == ref and p[side + '_doc'] == doc['id'] for p in mine)):
                    done = f"المستند {doc['id']} مسجل من قبل؛ لم أكرره."
                else:
                    open_ = [p for p in mine if not p[side + '_doc']]
                    hit = [p for p in mine if ref and p['ref'] == ref] or [p for p in open_ if not ref or not p['ref']]
                    if len(hit) > 1:
                        return f'عندي أكثر من {LABEL[kind]} تنتظر؛ حدد رقم الفاتورة: ' + '، '.join(p['ref'] or f"مستند {p['invoice_doc']}" for p in hit) + '. لم أسجل شيئًا.'
                    if hit and hit[0][side + '_doc']:
                        return f"{LABEL[kind]} رقم {ref} لها {'فاتورة' if side == 'invoice' else 'إيصال'} مسجل (مستند {hit[0][side + '_doc']}). لم أغيّر شيئًا."
                    if hit:
                        pid = hit[0]['id']
                    else:
                        if side == 'receipt' and not ref and mine:
                            return f'كل فواتير {LABEL[kind]} لها إيصالات. إذا هذا سداد فاتورة جديدة، اكتب رقمها. لم أسجل شيئًا.'
                        pid = c.execute('INSERT INTO payment_papers(bill_no,kind,ref,actor,created_at) VALUES(%s,%s,%s,%s,%s) RETURNING id',
                                        (bill, kind, ref, actor, utcnow())).fetchone()['id']
                    if side == 'invoice':
                        c.execute('''UPDATE payment_papers SET invoice_doc=%s, amount=COALESCE(%s,amount), ref=COALESCE(NULLIF(%s,''),ref),
                            invoice_at=%s WHERE id=%s''', (doc['id'], value, ref, utcnow(), pid))
                    else:
                        c.execute('''UPDATE payment_papers SET receipt_doc=%s, paid=%s, receipt_ref=%s, ref=COALESCE(NULLIF(%s,''),ref),
                            receipt_at=%s WHERE id=%s''', (doc['id'], value, receipt_ref, ref, utcnow(), pid))
                    _keep(c, bill, doc, kind, side)
                    done = f"✅ سجلت {'الفاتورة' if side == 'invoice' else 'إيصال السداد'}: {LABEL[kind]}" + (f' — {value:,.2f} ريال' if value else '') + f" (مستند {doc['id']})."
            papers = rows_of(c, bill)
        try:
            _sync_chain(bill, papers, actor)
        except Exception as exc:
            print('PAYMENT_PAPERS_CHAIN', type(exc).__name__, str(exc)[:120], flush=True)
    with db() as c:
        papers = rows_of(c, bill)
        linked = _linked(c, row)
    gaps = missing(papers, due_kinds(row, linked))
    out = [done, head] + paper_lines(papers)
    out.append('➡️ المطلوب الآن: ' + gaps[0][1] if gaps else '✅ كل المستندات المستحقة الآن مكتملة.')
    if len(gaps) > 1:
        out.append('ثم: ' + ' | '.join(g for _, g in gaps[1:]))
    return '\n'.join(x for x in out if x)


def close_warning(text):
    """After a shipment invoice is issued: which cost papers of its bill never arrived. '' when complete or unknown bill."""
    try:
        init()
        words = list(dict.fromkeys(re.findall(r'\b(?=[A-Z0-9]*\d)[A-Z0-9]{8,20}\b', str(text or '').upper())))[:20]
        with db() as c:
            row = c.execute('SELECT * FROM shipment_files WHERE bill_no = ANY(%s) LIMIT 1', (words,)).fetchone() if words else None
            gaps = missing(rows_of(c, row['bill_no']), KEYS) if row else []
        return ('\n⚠️ قبل الإرسال للعميل، مستندات ناقصة على هذه البوليصة:\n' + '\n'.join('• ' + g for _, g in gaps)) if gaps else ''
    except Exception as exc:
        print('PAYMENT_PAPERS_CLOSE', type(exc).__name__, str(exc)[:120], flush=True)
        return ''


def card_line(row):
    """For the shipment card. Never raises."""
    try:
        init()
        with db() as c:
            gaps = missing(rows_of(c, row['bill_no']), due_kinds(row, _linked(c, row)))
        return '💰 مستندات السداد: ' + ('ناقص: ' + ' | '.join(g for _, g in gaps) if gaps else 'مكتملة ✅')
    except Exception as exc:
        print('PAYMENT_PAPERS_CARD', type(exc).__name__, str(exc)[:120], flush=True)
        return ''


def digest(now=None):
    """One message to the owner: each open bill with the next paper to collect first. '' when nothing is missing."""
    from app import do_chain, shipment_workflow
    shipment_workflow.init()
    init()
    now = now or dt.datetime.now(RIYADH)
    items = []
    with db() as c:
        for row in do_chain.open_files(c, now):
            gaps = missing(rows_of(c, row['bill_no']), due_kinds(row, _linked(c, row), now))
            if gaps:
                items.append((row, gaps))
    if not items:
        return ''
    out = [f'💰 نورة — فواتير وإيصالات سداد ناقصة ({len(items)} بوليصة):']
    for row, gaps in items[:10]:
        out.append(f"• {(row['customer'] or '؟')[:45]} — {row['bill_no']}\n   المطلوب الآن: {gaps[0][1]}" +
                   (f"\n   وبعدها: {len(gaps) - 1} مستندات" if len(gaps) > 1 else ''))
    if len(items) > 10:
        out.append(f'… و{len(items) - 10} بوليصة أخرى.')
    out.append('أرسل الملف هنا واكتب: «نورة: هذه فاتورة الوكيل للبوليصة …» أو «هذا إيصال سداد المشغل …». وإذا ما فيه أرضيات: «لا توجد أرضيات للبوليصة …».')
    return '\n\n'.join(out)


def tick(now=None):
    """The digest of the current slot, once per slot even after a restart."""
    now = (now or dt.datetime.now(RIYADH)).astimezone(RIYADH)
    slot = next((h for h in reversed(SLOTS) if h <= now.hour < h + 3), None)
    if slot is None:
        return ''
    with db() as c:
        c.execute('CREATE TABLE IF NOT EXISTS payment_papers_runs(slot TEXT PRIMARY KEY, created_at TIMESTAMPTZ NOT NULL DEFAULT NOW())')
        if not c.execute('INSERT INTO payment_papers_runs(slot) VALUES(%s) ON CONFLICT DO NOTHING RETURNING slot',
                         (f'{now.date()}-{slot}',)).fetchone():
            return ''
    text = digest(now)
    print('PAYMENT_PAPERS_DIGEST', slot, len(text), flush=True)
    return text


def register_worker(app):
    async def loop():
        from starlette.concurrency import run_in_threadpool
        from app.owner_briefing import deliver
        await asyncio.sleep(360)
        while True:
            try:
                text = await run_in_threadpool(tick)
                if text:
                    await deliver(text)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                print('PAYMENT_PAPERS_WORKER', type(exc).__name__, str(exc)[:160], flush=True)
            await asyncio.sleep(900)

    @app.on_event('startup')
    async def start():
        if os.getenv('PAYMENT_PAPERS_ENABLED', '1') != '0':
            app.state.payment_papers_worker = asyncio.create_task(loop())
