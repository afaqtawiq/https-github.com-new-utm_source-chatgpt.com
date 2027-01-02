"""Noura's working-account reset. The official ledger is not changed or posted.

Only new statement uploads are admitted, with the original bytes and computed rows.
Old records are copied once into a read-only archive; historical rows in new files are
retained but excluded from the active profit. Identical declarations count once.
"""
import datetime as dt
import csv
import io
import hashlib
import json
import os
import re
from decimal import Decimal

from app.storage import db

RIYADH = dt.timezone(dt.timedelta(hours=3))
START = dt.date(2026, 12, 17)
CUTOFF = dt.datetime.combine(START, dt.time.min, RIYADH)
ZERO = Decimal('0')
ARCHIVE_TABLES = ('billing_declarations', 'billing_payments', 'approved_statements',
                  'finance_parties', 'finance_documents', 'finance_entries', 'finance_allocations', 'finance_audit',
                  'finance_claim_details', 'finance_reconciliation_evidence')
LINK = '/finance/noura/daily-profit'


def enabled():
    return os.getenv('NOURA_ACCOUNTS_ENABLED', '0') == '1'


def today():
    return dt.datetime.now(RIYADH).date()


def init():
    # Serialize initialization and archive capture; transaction rollback leaves no partial snapshot.
    with db() as c:
        c.execute("SELECT pg_advisory_xact_lock(20261217, 1)")
        c.execute("""CREATE TABLE IF NOT EXISTS noura_archive_state(
            cutoff DATE PRIMARY KEY, captured_at TIMESTAMPTZ NOT NULL DEFAULT NOW())""")
        c.execute("""CREATE TABLE IF NOT EXISTS noura_archive(
            cutoff DATE NOT NULL, source_table TEXT NOT NULL, row_data JSONB NOT NULL)""")
        c.execute("""CREATE TABLE IF NOT EXISTS noura_statement_batches(
            id BIGSERIAL PRIMARY KEY, digest TEXT UNIQUE NOT NULL, received_at TIMESTAMPTZ NOT NULL,
            filename TEXT NOT NULL, mime TEXT NOT NULL, source_ref TEXT NOT NULL,
            original BYTEA NOT NULL, rows_json JSONB NOT NULL, reported_total TEXT, problem TEXT NOT NULL DEFAULT '')""")
        c.execute('''CREATE TABLE IF NOT EXISTS noura_batch_reviews(
            id BIGSERIAL PRIMARY KEY, batch_id BIGINT NOT NULL REFERENCES noura_statement_batches(id),
            decision TEXT NOT NULL CHECK(decision IN ('exclude','restore')), actor BIGINT NOT NULL,
            reason TEXT NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT NOW())''')
        c.execute('CREATE INDEX IF NOT EXISTS noura_batch_reviews_latest ON noura_batch_reviews(batch_id,id DESC)')
        c.execute('''CREATE TABLE IF NOT EXISTS noura_daily_reports(
            day DATE PRIMARY KEY, body TEXT NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT NOW())''')
        if c.execute('INSERT INTO noura_archive_state(cutoff) VALUES(%s) ON CONFLICT DO NOTHING RETURNING cutoff',
                     (START,)).fetchone():
            # Snapshot the legacy working accounts including any already-imported December
            # statements; official historical records and all original ledger data stay intact.
            tables = [table for table in ARCHIVE_TABLES
                      if c.execute('SELECT to_regclass(%s) t', (table,)).fetchone()['t']]
            if tables:
                # One SELECT snapshot across all tables, rather than one snapshot
                # per table; references between historical rows remain consistent.
                queries = [f'SELECT %s::date,%s::text,to_jsonb(t) FROM {table} t' for table in tables]
                values = tuple(v for table in tables for v in (START, table))
                c.execute('INSERT INTO noura_archive(cutoff,source_table,row_data) ' + ' UNION ALL '.join(queries), values)


def decimal(value):
    v = Decimal(str(value).replace(',', '').replace('٬', '').strip())
    if not v.is_finite() or v < ZERO:
        raise ValueError('invalid amount')
    return v


def normalize(item, statement_party, received_day, rules, contract):
    """No date/default party fabrication; keep original row and any issue."""
    number = re.sub(r'\D', '', str(item.get('number') or ''))
    kind = str(item.get('kind') or '')
    row = {'number': number, 'kind': kind, 'date': str(item.get('date') or ''),
           'raw': item, 'items': [], 'problem': ''}
    try:
        day = dt.date.fromisoformat(row['date'])
        if day < START:
            row['problem'] = 'historical'
            return row
        if day > received_day:
            raise ValueError('تاريخ البيان بعد تاريخ الاستلام')
        if not number or kind not in ('import', 'export'):
            raise ValueError('رقم أو نوع البيان غير واضح')
        if not item.get('party'):
            raise ValueError('المستورد أو المصدر غير محدد')
        if kind == 'import' and not (item.get('supplier') or item.get('invoice_no') or rules.flat_rate(item['party']) or contract):
            raise ValueError('المورد أو رقم الفاتورة غير محدد')
        for k in ('invoice_value', 'duty', 'other', 'claim_amount'):
            if item.get(k) not in (None, ''):
                decimal(item[k])
        items = rules.compute({**item, 'number': number, 'contract': contract})
        if not items:
            raise ValueError('لا توجد قاعدة حساب معتمدة لهذا البيان')
        names = {x['party'] for x in items}
        if statement_party and statement_party not in names:
            raise ValueError('جهة الكشف لا توافق قاعدة الحساب')
        if item.get('claim_amount') is not None:
            expected = [x['amount'] for x in items if x['party'] == statement_party] if statement_party else [x['amount'] for x in items]
            if len(expected) != 1 or decimal(item['claim_amount']) != expected[0]:
                raise ValueError('مبلغ الكشف غير مطابق للحساب أو الجهة غير واضحة')
        row['items'] = json.loads(json.dumps(items, default=str, ensure_ascii=False))
    except (ValueError, ArithmeticError, TypeError) as exc:
        row['problem'] = str(exc)[:200]
    return row


def normalize_payment(item, party, received_day):
    # Existing payment extraction is explicitly incoming payments from a client.
    # Do not treat balances, unreferenced payments or settlement allocations as income.
    ref = str(item.get('ref') or '').strip()
    row = {'number': ref.casefold(), 'kind': 'payment', 'date': str(item.get('date') or ''),
           'raw': item, 'items': [], 'problem': ''}
    try:
        day = dt.date.fromisoformat(row['date'])
        if day < START:
            row['problem'] = 'historical'
            return row
        if day > received_day or not party or not ref:
            raise ValueError('تاريخ أو جهة أو مرجع السداد غير واضح')
        amount = decimal(item['amount'])
        if not amount:
            raise ValueError('مبلغ السداد غير صالح')
        row['number'] = party + ':' + row['number']
        row['items'] = [{'party': party, 'kind': 'receipt', 'amount': str(amount.normalize())}]
    except (ValueError, ArithmeticError, TypeError, KeyError) as exc:
        row['problem'] = str(exc)[:200]
    return row


def total_problem(items, total):
    if total is None or not items:
        return ''
    try:
        if any(i.get('claim_amount') is None for i in items):
            return 'إجمالي الكشف غير قابل للمطابقة مع كل الصفوف'
        if sum((decimal(i['claim_amount']) for i in items), ZERO) != decimal(total):
            return 'إجمالي الكشف لا يساوي مجموع الصفوف'
    except (ValueError, ArithmeticError, TypeError):
        return 'إجمالي الكشف غير واضح'
    return ''


async def ingest(data, mime, name, caption='', *, received_at=None, source_ref=''):
    """Authenticated intake callers only. Retain valid, unrecognized and disputed source files."""
    from starlette.concurrency import run_in_threadpool
    from app import billing_rules as rules, statement_import as si
    received_at = received_at or dt.datetime.now(RIYADH)
    if received_at.tzinfo is None or received_at < CUTOFF:
        raise ValueError('هذا الملف من الفترة المؤرشفة؛ لا يدخل في الحسابات الجديدة.')
    if not data or len(data) > 15 * 1024 * 1024:
        raise ValueError('الملف فارغ أو أكبر من 15 ميجابايت.')
    digest = hashlib.sha256(data).hexdigest()

    def existing():
        init()
        with db() as c:
            return c.execute('SELECT id FROM noura_statement_batches WHERE digest=%s', (digest,)).fetchone()

    old = await run_in_threadpool(existing)
    if old:
        return f'الكشف محفوظ مسبقًا #{old["id"]}؛ لم يحتسب مرة ثانية.'
    name = str(name or 'كشف')
    source = name + ' ' + caption
    party = si.party_from(source)
    # The existing tabular reader caps its input. Do not silently approve truncated sheets.
    problem = ''
    if data[:2] == b'PK':
        import openpyxl
        book = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        try:
            if len(book.worksheets) > 3 or any((sheet.max_row or 0) > 400 or
                sum(1 for _ in sheet.iter_rows(values_only=True)) > 400 for sheet in book.worksheets):
                problem = 'الكشف كبير؛ قسّمه إلى ملفات لا تتجاوز 400 صف وثلاث أوراق'
        finally:
            book.close()
    elif not data.startswith(b'%PDF') and len(list(csv.reader(io.StringIO(data.decode('utf-8-sig', errors='replace'))))) > 400:
        problem = 'الكشف كبير؛ قسّمه إلى ملفات لا تتجاوز 400 صف'
    if not problem and not data.startswith(b'%PDF') and len(si.table_text(data, mime)) > 150000:
        problem = 'نص الكشف أطول من حد القراءة؛ قسّمه إلى ملفات أصغر'
    raw, total = ([], None) if problem else await si.extract_result(si.content_for(data, mime))
    payments = []
    if not problem and not raw and party and re.search('سداد|تحويل|دفعات|payments?|receipts?', source, re.I):
        payments = await si.extract_payments(si.content_for(data, mime))
    problem = problem or total_problem(raw, total)
    # A truncated extraction cannot be considered a complete statement.
    if not raw and not payments and not problem:
        problem = 'لم تستخرج بيانات جمركية؛ يلزم مراجعة الملف (لا يحتسب سداد أو رصيد افتتاحي كإيراد)'

    def save():
        rules.init()
        with db() as c:
            marks = {r['number']: r['contract'] for r in c.execute('SELECT number,contract FROM billing_contract_marks').fetchall()}
        rows = [normalize(i, party, received_at.astimezone(RIYADH).date(), rules,
                          marks.get(re.sub(r'\D', '', str(i.get('number') or '')), '')) for i in raw]
        rows.extend(normalize_payment(p, party, received_at.astimezone(RIYADH).date()) for p in payments)
        with db() as c:
            saved = c.execute("""INSERT INTO noura_statement_batches
                (digest,received_at,filename,mime,source_ref,original,rows_json,reported_total,problem)
                VALUES(%s,%s,%s,%s,%s,%s,%s::jsonb,%s,%s) ON CONFLICT DO NOTHING RETURNING id""",
                (digest, received_at, name[:200], mime, str(source_ref)[:200], data,
                 json.dumps(rows, ensure_ascii=False), None if total is None else str(total), problem)).fetchone()
        if not saved:
            return 'هذا الكشف محفوظ مسبقًا؛ لم يحتسب مرة ثانية.'
        valid = sum(not r['problem'] for r in rows) if not problem else 0
        historical = sum(r['problem'] == 'historical' for r in rows)
        return (f'حُفظ أصل الكشف #{saved["id"]} في حسابات نورة الجديدة. صفوف صالحة محليًا: {valid}؛ '
                f'سابقة للفترة: {historical}؛ للمراجعة: {len(rows)-valid-historical}. '
                + (f'ملاحظة: {problem}. ' if problem else '')
                + 'التقرير يستبعد التكرار والتعارض بين الملفات. لم تُرحّل قيود رسمية. ' + LINK)
    return await run_in_threadpool(save)


def project(batches, start, end, expense_minor=0, expense_count=0, foreign_count=0):
    """Compute from immutable normalized statement rows, never the legacy ledger's claims."""
    from app.monthly_profit import PASS
    groups = {}
    review, historical, duplicates = 0, 0, 0
    for b in batches:
        for r in b['rows_json']:
            if r['problem'] == 'historical':
                historical += 1
            key = (r['number'], r['kind'])
            issue = b['problem'] or r['problem']
            if not r['number'] or r['kind'] not in ('import', 'export', 'payment'):
                review += 1
                continue
            groups.setdefault(key, []).append((r, issue))
        if b['problem'] and not b['rows_json']:
            review += 1
    income = passthrough = share = receipts = ZERO
    parties, included = {}, 0
    for key, group in groups.items():
        # Comparing only calculation-relevant fields permits overlapping party statements
        # to share one declaration. An inconsistent copy holds the entire declaration.
        fingerprints = {json.dumps([r['date'], r['items']], sort_keys=True, ensure_ascii=False) for r, _ in group}
        if all(r['problem'] == 'historical' for r, _ in group):
            continue
        if any(issue for _, issue in group) or len(fingerprints) != 1:
            review += 1
            continue
        r = group[0][0]
        duplicates += len(group) - 1
        day = dt.date.fromisoformat(r['date'])
        if not max(start, START) <= day < end:
            continue
        included += r['kind'] != 'payment'
        for it in r['items']:
            p = parties.setdefault(it['party'], {'claim': ZERO, 'payable': ZERO, 'receipt': ZERO})
            amount = decimal(it['amount'])
            p[it['kind']] += amount
            if it['kind'] == 'receipt':
                receipts += amount
            elif it['kind'] == 'payable':
                share += amount
            elif it['kind'] == 'claim':
                for k, v in it['components'].items():
                    if k in PASS:
                        passthrough += decimal(v)
                    else:
                        income += decimal(v)
    expenses = Decimal(expense_minor) / 100
    return dict(included=included, income=income, passthrough=passthrough, share=share, expenses=expenses,
                profit=income-share-expenses, receipts=receipts, parties=parties, review=review, historical=historical,
                duplicates=duplicates, expense_count=expense_count, foreign_count=foreign_count, sources=len(batches))


def compute(start, end):
    if not enabled():
        raise ValueError('حسابات نورة الجديدة غير مفعّلة.')
    init()
    with db() as c:
        batches = c.execute('''SELECT b.rows_json,b.problem FROM noura_statement_batches b
            WHERE b.received_at >= %s AND COALESCE((SELECT decision FROM noura_batch_reviews
                WHERE batch_id=b.id ORDER BY id DESC LIMIT 1),'restore') <> 'exclude' ORDER BY b.id''',
                            (CUTOFF,)).fetchall()
        exp = {'s': 0, 'n': 0, 'foreign_n': 0}
        if c.execute("SELECT to_regclass('finance_documents') t").fetchone()['t']:
            exp = c.execute("""SELECT COALESCE(SUM(amount_minor) FILTER (WHERE currency='SAR'),0) s,
                COUNT(*) FILTER (WHERE currency='SAR') n, COUNT(*) FILTER (WHERE currency<>'SAR') foreign_n
                FROM finance_documents WHERE kind='expense' AND created_at >= %s AND document_date >= %s
                AND document_date < %s AND status NOT IN ('void','reversed')""",
                (CUTOFF, max(start, START), end)).fetchone()
    return project(batches, start, end, exp['s'], exp['n'], exp['foreign_n'])


def period(day=None, month=None):
    if month:
        start = dt.date.fromisoformat(str(month) + '-01')
        return start, (start + dt.timedelta(days=32)).replace(day=1)
    start = dt.date.fromisoformat(str(day)) if day else today()
    return start, start + dt.timedelta(days=1)


def report(day=None, month=None):
    start, end = period(day, month)
    if end <= START:
        return 'هذه الفترة مؤرشفة؛ الحسابات الجديدة تبدأ 2026-12-17. السجل الرسمي: /finance'
    d = compute(start, end)
    f = lambda value: f'{value:,.2f} ريال'
    return '\n'.join([
        f'نورة — كشف الربح التقديري | {max(start, START)} إلى {end-dt.timedelta(days=1)}',
        f'الكشوف الجديدة: {d["sources"]} | بيانات الفترة المحتسبة: {d["included"]}',
        ('لا توجد بيانات كافية لإثبات إيراد الفترة.' if not d['included'] else f'الإيراد دون رسوم الدولة: {f(d["income"])}'),
        f'رسوم الدولة المستبعدة من الربح: {f(d["passthrough"])}',
        f'سدادات موثقة في الكشوف (لا تدخل في الربح): {f(d["receipts"])}',
        f'ناقص نصيب سلة الرحائب: {f(d["share"])}',
        f'ناقص مصروفات الفترة المسجلة بالريال: {f(d["expenses"])} ({d["expense_count"]})',
        (f'الربح التقديري من البيانات المتاحة: {f(d["profit"])}' if d['included'] or d['expense_count']
         else 'الربح: غير متاح؛ لا بيانات للفترة.'),
        f'في كامل الفترة النشطة — مكررة: {d["duplicates"]}، قديمة: {d["historical"]}، معلقة للمراجعة: {d["review"]}',
        f'مصروفات بعملة أخرى غير محتسبة: {d["foreign_count"]}',
        'تقديري وفق طريقة الحساب المعتمدة؛ لا يشمل تكلفة غير مسجلة أو سدادات أو أرصدة افتتاحية. ليس إقفالاً رسمياً.',
    ])


def party_report(name='', month=None, start_date=None, end_date=None):
    start, end = period(month=month) if month else (START, today() + dt.timedelta(days=1))
    if start_date:
        start = dt.date.fromisoformat(str(start_date))
    if end_date:
        end = dt.date.fromisoformat(str(end_date)) + dt.timedelta(days=1)
    if end <= start:
        raise ValueError('تاريخ نهاية الفترة قبل البداية')
    if end <= START:
        return 'الفترة مؤرشفة في السجل الرسمي /finance.'
    from app.statement_import import party_from
    name = party_from(name) or str(name or '')
    d = compute(start, end)
    lines = [f'مطالبات ومستحقات الكشوف الجديدة | {max(start, START)} إلى {end-dt.timedelta(days=1)}']
    for party, amounts in d['parties'].items():
        if not name or name.casefold() in party.casefold():
            lines.append(f'{party}: مطالبات {amounts["claim"]:,.2f}، مستحقات {amounts["payable"]:,.2f}، سدادات {amounts["receipt"]:,.2f} ريال')
    if len(lines) == 1:
        lines.append('لا توجد مطالبات أو مستحقات محتسبة لهذه الجهة.')
    lines.append('لا يعد هذا رصيدًا مستحقًا بعد السداد؛ السدادات غير مخصصة قيْدياً على المطالبات، والأرصدة القديمة معزولة عن التقرير. السجل الرسمي: /finance.')
    from app import noura_confirmed as nc
    with db() as c:
        approved = nc.project(nc.read_rows(c), min(today(),end-dt.timedelta(days=1)))
    matching = [a for a in approved if not name or name.casefold() in a['party_name'].casefold()]
    if matching:
        lines.insert(0, nc.text(matching))
    return '\n'.join(lines)


def review_batch(batch_id, decision, actor, reason):
    if not enabled():
        raise ValueError('حسابات نورة الجديدة غير مفعّلة.')
    reason = str(reason or '').strip()
    if decision not in ('exclude', 'restore') or len(reason) < 5 or len(reason) > 1000:
        raise ValueError('حدد الإجراء وسبب المراجعة (5 إلى 1000 حرف).')
    init()
    with db() as c:
        if not c.execute('SELECT id FROM noura_statement_batches WHERE id=%s FOR UPDATE', (batch_id,)).fetchone():
            raise ValueError('الكشف غير موجود.')
        # Append the decision; no file, old calculation, or previous decision is removed.
        c.execute('INSERT INTO noura_batch_reviews(batch_id,decision,actor,reason) VALUES(%s,%s,%s,%s)',
                  (batch_id, decision, actor, reason))


def archive_counts():
    init()
    with db() as c:
        return c.execute('SELECT source_table, COUNT(*) n FROM noura_archive WHERE cutoff=%s GROUP BY source_table ORDER BY source_table',
                         (START,)).fetchall()


def queue_daily(day=None):
    # Existing briefing outbox has private/public fallback routes. Queue a link only,
    # not financial figures; permission-checked PDF is available in the finance workspace.
    from app.owner_briefing import _outbox
    day = day or today()
    if day < START:
        return False
    body = report(day=day.isoformat())
    with db() as c:
        saved = c.execute('INSERT INTO noura_daily_reports(day,body) VALUES(%s,%s) ON CONFLICT DO NOTHING RETURNING day',
                          (day, body)).fetchone()
        if not saved:
            return False
        _outbox(c)
        c.execute('INSERT INTO owner_outbox(body) VALUES(%s)',
                  (f'نورة — كشف الأرباح التقديرية ليوم {day} جاهز للمدير الموثق: {LINK}.pdf?day={day}',))
    return True
