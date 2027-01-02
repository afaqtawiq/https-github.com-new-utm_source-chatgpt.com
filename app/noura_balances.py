"""Noura's read-only balance control. Keep statement intake and journal evidence separate.

No imports, posting, FX conversion, allocation, or opening balance inference.
"""
from decimal import Decimal
from app import finance_core as core, finance_monthly_core as monthly
from app import noura_accounts as na, noura_confirmed as nc
from app.storage import db

LINK = '/finance/noura/balances'


def project(documents, entries, as_of):
    accounts = {}
    excluded = []
    eligible = {}
    for d in documents:
        day = d['document_date']
        if d['status'] == 'void' or (day and day > as_of):
            continue
        if (not day or day < na.START or not d['confirmed'] or
                d['currency'] not in core.CURRENCIES or not d['amount_minor'] or
                d['kind'] not in core.KINDS):
            excluded.append(d['id'])
            continue
        side, sign = core.KINDS[d['kind']]
        key = (d['owner_id'], d['counterparty_id'], d['currency'], side)
        account = accounts.setdefault(key, dict(owner_id=d['owner_id'], owner=d['owner_name'], party=d['party_name'],
            currency=d['currency'], side=side, posted=0, posted_count=0, increases=0,
            reductions=0, draft_increases=0, draft_reductions=0, draft_ids=[]))
        eligible[d['id']] = (d, account, side)
        if d['status'] in ('draft', 'reviewed'):
            amount = monthly.integer(d['amount_minor'])
            # Summary/opening drafts need approval before any projection.
            if d['source_role'] != 'detail' or d['kind'] in core.OPENING_KINDS:
                excluded.append(d['id'])
                continue
            account['draft_increases' if sign > 0 else 'draft_reductions'] += amount
            account['draft_ids'].append(d['id'])
    seen = set()
    for e in entries:
        if e['id'] in seen:
            raise ValueError('قيد مكرر في تقرير الذمم')
        seen.add(e['id'])
        if e['document_id'] not in eligible:
            continue
        d, account, side = eligible[e['document_id']]
        if d['status'] not in ('posted', 'reversed') or e['side'] != side:
            raise ValueError('قيد محاسبي غير مطابق للمستند')
        if monthly.effective_date(dict(e, document_date=d['document_date'])) > as_of:
            continue
        signed = monthly.integer(e['signed_minor'])
        account['posted'] += signed
        account['posted_count'] += 1
        account['increases'] += max(signed, 0)
        account['reductions'] += max(-signed, 0)
    rows = sorted(accounts.values(), key=lambda r: (r['owner'], r['currency'], r['party'], r['side']))
    totals = {}
    for a in rows:
        t = totals.setdefault((a['owner_id'], a['currency']), dict(owner=a['owner'], owner_id=a['owner_id'], currency=a['currency'],
            receivable=0, payable=0, customer_advance=0, supplier_advance=0, posted_count=0,
            draft_receivable=0, draft_receipt=0, draft_payable=0, draft_payment=0))
        t['posted_count'] += a['posted_count']
        t[a['side']] += max(a['posted'], 0)
        t['customer_advance' if a['side'] == 'receivable' else 'supplier_advance'] += max(-a['posted'], 0)
        if a['side'] == 'receivable':
            t['draft_receivable'] += a['draft_increases']
            t['draft_receipt'] += a['draft_reductions']
        else:
            t['draft_payable'] += a['draft_increases']
            t['draft_payment'] += a['draft_reductions']
    for t in totals.values():
        t['net'] = t['receivable'] - t['payable'] - t['customer_advance'] + t['supplier_advance']
    return dict(accounts=rows, totals=list(totals.values()), excluded=sorted(set(excluded)))


def read():
    if not na.enabled():
        raise ValueError('حسابات نورة الجديدة غير مفعّلة.')
    as_of = na.today()
    with db() as c:
        c.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        batches = c.execute("""SELECT b.rows_json,b.problem FROM noura_statement_batches b
            WHERE b.received_at >= %s AND b.received_at <= %s
            AND COALESCE((SELECT decision FROM noura_batch_reviews WHERE batch_id=b.id
                 ORDER BY id DESC LIMIT 1),'restore') <> 'exclude' ORDER BY b.id""",
            (na.CUTOFF, na.dt.datetime.now(na.RIYADH))).fetchall()
        docs = c.execute("""SELECT d.id,d.owner_id,d.counterparty_id,d.currency,d.kind,d.status,
            d.amount_minor,d.document_date,d.source_role,o.name owner_name,p.name party_name,
            (o.confirmed AND p.confirmed AND o.kind='owner' AND p.kind='counterparty') confirmed
            FROM finance_documents d JOIN finance_party_display o ON o.id=d.owner_id
            JOIN finance_party_display p ON p.id=d.counterparty_id
            WHERE d.created_at >= %s AND d.created_at <= %s AND d.status<>'void'
            AND (d.document_date >= %s OR d.document_date IS NULL)
            AND NOT EXISTS (SELECT 1 FROM noura_archive a WHERE a.cutoff=%s AND a.source_table='finance_documents'
                AND a.row_data->>'id'=d.id::text) ORDER BY d.id""",
            (na.CUTOFF, na.dt.datetime.now(na.RIYADH), na.START, na.START)).fetchall()
        entries = c.execute("""SELECT e.id,e.document_id,e.phase,e.side,e.signed_minor,e.created_at
            FROM finance_entries e WHERE e.document_id=ANY(%s::bigint[])
            AND e.created_at <= %s ORDER BY e.id""",
            ([d['id'] for d in docs], na.dt.datetime.now(na.RIYADH))).fetchall()
        confirmed = nc.read_rows(c)
    data = project(docs, entries, as_of)
    data['confirmed'] = nc.project(confirmed, as_of)
    data['confirmed_rows'] = confirmed
    data['statements'] = na.project(batches, na.START, as_of + na.dt.timedelta(days=1))
    data['as_of'] = as_of
    return data


def money(value, currency):
    return f'{Decimal(core.display_minor(value, currency)):,f} {currency}'


def text(data, limit=None):
    lines = [f'نورة — كشف الذمم لجميع الشركات من {na.START} حتى {data["as_of"]}',
        'مصدران مستقلان، لا تُجمع أرقامهما (قد يمثلان نفس العملية).',
        nc.text(data.get('confirmed', [])),
        '1. القيود الجديدة في السجل الرسمي (للمراجعة فقط؛ ليست رصيد الكشوف الجديدة):']
    for t in data['totals']:
        f = lambda key: money(t[key], t['currency'])
        lines.append(f'{t["owner"]} (#{t["owner_id"]}) | {t["currency"]}')
        if t['posted_count']:
            lines.append(f'لنا ضمن القيود الجديدة {f("receivable")} | علينا {f("payable")} | صافي القيود {f("net")} (ليس الرصيد الكلي ما لم تُطابق الافتتاحيات)')
            lines.append(f'أرصدة دائنة للعملاء {f("customer_advance")} | دفعات زائدة للموردين {f("supplier_advance")}')
        else:
            lines.append('الذمم المرحّلة غير متاحة: لا حركات مرحّلة ضمن النطاق.')
        lines.append(f'مسودات لنا {f("draft_receivable")}، قبض {f("draft_receipt")}؛ علينا {f("draft_payable")}، سداد {f("draft_payment")}')
    if not data['totals']:
        lines.append('لا توجد حسابات جديدة مؤهلة؛ الرصيد غير معلوم وليس صفرًا.')
    rows = data['accounts']
    for r in (rows if limit is None else rows[:limit]):
        f = lambda key: money(r[key], r['currency'])
        posted = f('posted') if r['posted_count'] else 'لا قيد مرحّل'
        side = 'لنا' if r['side'] == 'receivable' else 'علينا'
        ids = ', '.join(map(str,r['draft_ids'])) or '—'
        lines.append(f'{r["owner"]} / {r["party"]} ({side}): {posted}؛ مسودات زيادة {f("draft_increases")}، تخفيض {f("draft_reductions")}؛ أرقام {ids}')
    if limit is not None and len(rows) > limit:
        lines.append(f'باقي {len(rows)-limit} حسابًا في الكشف الكامل: {LINK}')
    if data['excluded']:
        lines.append(f'مستندات تحتاج مراجعة (لا تدخل في الأرصدة): {len(data["excluded"])}، الأرقام: ' + ', '.join(map(str,data['excluded'])))
    d = data['statements']
    lines.append('2. الكشوف الجديدة (محسوبة من الملفات المقبولة فقط؛ ليست ذممًا مرحّلة):')
    amounts = {k: sum((v[k] for v in d['parties'].values()), Decimal(0)) for k in ('claim','payable','receipt')}
    fmt = lambda v: f'{v:,.2f} ريال'
    if d['parties']:
        lines.append(f'إجمالي المطالبات {fmt(amounts["claim"])}؛ المقبوض الموثق {fmt(amounts["receipt"])}؛ التزامات الموردين المسجلة {fmt(amounts["payable"])}.')
        lines.append('صافي الكشوف غير مؤكد: لا يوجد سجل كامل لتخصيص السداد أو سداد الموردين أو الأرصدة الافتتاحية.')
    else:
        lines.append('لا توجد مطالبات أو مستحقات محسوبة من الكشوف المقبولة؛ الأرصدة غير معلومة.')
    parties = sorted(d['parties'].items())
    for name, v in (parties if limit is None else parties[:limit]):
        lines.append(f'{name}: مطالبات {fmt(v["claim"])}، قبض {fmt(v["receipt"])}، التزامات {fmt(v["payable"])}')
    if limit is not None and len(parties) > limit:
        lines.append(f'باقي {len(parties)-limit} جهة في الكشف الكامل: {LINK}')
    lines += [f'مصادر {d["sources"]}؛ معلقة للمراجعة {d["review"]}؛ قديمة {d["historical"]}؛ مكررة {d["duplicates"]}.',
        'لا يشمل التقرير الأرصدة القديمة المعزولة أو غير المسجلة؛ لا تعتبر المصروف دينًا إذا ثبت سداده. لا ترحيل أو تعديل للقيود.',
        'الكشف الكامل للمدير الموثق: ' + LINK]
    return '\n'.join(lines)
