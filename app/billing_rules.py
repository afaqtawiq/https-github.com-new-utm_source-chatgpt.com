"""Owner-approved billing rules: one customs declaration -> draft claims/payables in finance.

Rules (approved by the owner, Nov 2026):
- Import, invoice issued by الياسمين (supplier name contains Yasmen/ياسمين, or invoice number starts AB):
  claim on الياسمين = full FASAH fees (duty + other) + clearance 300 + Saber 1,450 + registry 700
  + VAT 15% + zakat 2.5% of the invoice value as written (no currency conversion; goods value not added).
- Import, any other invoice: claim on عمران = registry 800 + VAT 15% of the invoice value. عمران pays
  customs fees, clearance, Saber and zakat himself.
- Importer سلة الرحائب, import: (registry 600 + VAT 15% of the invoice value) per declaration; the total is
  split 50/50 between وكيل آفاق طويق and سلة الرحائب -> payable to سلة الرحائب = half.
- Exporter سلة الرحائب, export/re-export: payable to سلة الرحائب = net 100 per declaration.
- New عمران contract (owner, 2 Dec 2026), only for the declarations he marks: claim on عمران = registry 500 + VAT 15%;
  Afaq pays سلة الرحائب the full registry 600 + half the VAT (so Afaq loses 100 on the registry and keeps half the VAT).

Every document is created as a finance DRAFT; the owner reviews and posts it in /finance. Each declaration is
recorded once (unique by number and type).
"""
import datetime as dt
import json
import re
import uuid
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app.storage import db, log, utcnow

router = APIRouter()
YASMEN, OMRAN, SALLA = 'الياسمين', 'عمران', 'سلة الرحائب'
# Owner (3 Dec 2026): «المستورد سلة الرحائب لديه ثلاثة عملاء: عمران والياسمين وAbid Fast Cargo».
ABID = 'Abid Fast Cargo Shipping LLC'
OMRAN_500, ABID_MARK = 'omran_500', 'abid'
CENT = Decimal('0.01')
INCOMPLETE_PREFIX = 'لم يكتمل تسجيل مسودات البيان'
REVIEW_STATUSES = ('drafting', 'incomplete', 'recording', 'failed')


def money(value):
    try:
        out = Decimal(str(value if value is not None else '').replace(',', '').replace('٬', '').strip() or '0')
    except InvalidOperation:
        raise ValueError('مبلغ غير صالح: ' + str(value)) from None
    if out < 0:
        raise ValueError('المبلغ لا يكون سالبًا')
    return out.quantize(CENT, ROUND_HALF_UP)


def fold(text):
    text = re.sub(r'[ً-ٰٟـ]', '', str(text or '')).lower()
    return text.translate(str.maketrans('أإآىئ', 'ااايي'))


def is_yasmen(supplier, invoice_no):
    s = fold(supplier)
    if re.search(r'(غير|ليس|مش|not|other)', s):
        return False
    if 'ياسمين' in s or 'yasmen' in s or 'yasmin' in s:
        return True
    return not s.strip() and str(invoice_no or '').strip().upper().startswith('AB')


def is_abid(supplier, invoice_no):
    """Abid Fast Cargo: supplier names Abid / عابد, or the invoice is of its AFCT series (AFCT - 1064, NO/AFCT - 1066)."""
    s = fold(supplier)
    return 'abid' in s or 'عابد' in s or 'AFCT' in str(invoice_no or '').upper().replace(' ', '')


SALLA_WORDS = ('سله الرحايب', 'سله الرحاب', 'سله رحايب', 'سلة الرحائب', 'salla', 'sallah', 'al rahaib', 'alrahaib',
               'al-rahaib', 'rahaeb', 'rahayeb')


def is_salla(name):
    """سلة الرحائب however FASAH spells it (سلة/سله، الرحائب/الرحايب، English)."""
    t = fold(name).replace('ة', 'ه')
    return any(w in t for w in SALLA_WORDS) or bool(re.search(r'(^|\s)سله(\s|$)', t))


# Flat-rate customers (owner, 22 Nov 2026): one fixed amount per declaration, all-inclusive.
FLAT_DEFAULTS = (('مدى التطوير', '1100', 'شامل النقل والتخليص'),)


def flat_rates():
    """[(name, Decimal amount, note)]: the defaults plus any added in importer_rates."""
    rates = {n: (Decimal(a), note) for n, a, note in FLAT_DEFAULTS}
    try:
        with db() as c:
            c.execute('''CREATE TABLE IF NOT EXISTS importer_rates(name TEXT PRIMARY KEY, amount TEXT NOT NULL,
                note TEXT NOT NULL DEFAULT '', created_at TIMESTAMPTZ NOT NULL DEFAULT NOW())''')
            for r in c.execute('SELECT name, amount, note FROM importer_rates').fetchall():
                rates[r['name']] = (Decimal(r['amount']), r['note'])
    except Exception:
        pass
    return [(n, a, note) for n, (a, note) in rates.items()]


def flat_rate(party):
    p = fold(party).replace('ة', 'ه')
    for name, amount, note in flat_rates():
        if fold(name).replace('ة', 'ه') in p:
            return name, amount, note
    return None


def all_parties():
    return (YASMEN, OMRAN, ABID, SALLA) + tuple(n for n, _, _ in flat_rates())


def compute(d):
    """Pure calculation. d: number, kind('import'|'export'), party (importer/exporter), invoice_no,
    invoice_value, supplier, duty, other. Returns list of {'party','kind','amount','components','label'}."""
    kind = d.get('kind') or 'import'
    out = []
    flat = flat_rate(d.get('party'))
    if flat:
        name, amount, note = flat
        return [{'party': name, 'kind': 'claim', 'amount': amount.quantize(CENT), 'components': {'clearance_transport': amount.quantize(CENT)},
                 'label': f'مطالبة {name} — {format(amount, ",.0f")} ريال للبيان' + (f' ({note})' if note else '')}]
    if kind == 'export':
        if is_salla(d.get('party')):
            out.append({'party': SALLA, 'kind': 'payable', 'amount': Decimal('100.00'), 'components': {},
                        'label': 'نصيب سلة الرحائب عن بيان تصدير'})
        return out
    value = money(d.get('invoice_value'))
    if value <= 0:
        raise ValueError('قيمة الفاتورة مطلوبة')
    tax = (value * Decimal('0.15')).quantize(CENT, ROUND_HALF_UP)
    if d.get('contract') == ABID_MARK or (d.get('contract') != OMRAN_500 and is_abid(d.get('supplier'), d.get('invoice_no'))):
        # Same items as the Abid payment requests of 456403 / 456405: FASAH fees + registry 800 + Saber 1,400
        # + clearance 300 + VAT 15% + zakat 2.5% of the invoice value.
        comp = {'customs_duty': money(d.get('duty')), 'customs_other': money(d.get('other')), 'clearance': Decimal('300.00'),
                'saber': Decimal('1400.00'), 'registry': Decimal('800.00'), 'tax': tax,
                'zakat': (value * Decimal('0.025')).quantize(CENT, ROUND_HALF_UP)}
        out.append({'party': ABID, 'kind': 'claim', 'amount': sum(comp.values()), 'components': comp,
                    'label': 'مطالبة Abid Fast Cargo'})
    elif is_yasmen(d.get('supplier'), d.get('invoice_no')):
        comp = {'customs_duty': money(d.get('duty')), 'customs_other': money(d.get('other')), 'clearance': Decimal('300.00'),
                'saber': Decimal('1450.00'), 'registry': Decimal('700.00'), 'tax': tax,
                'zakat': (value * Decimal('0.025')).quantize(CENT, ROUND_HALF_UP)}
        out.append({'party': YASMEN, 'kind': 'claim', 'amount': sum(comp.values()), 'components': comp,
                    'label': 'مطالبة الياسمين'})
    else:
        new_contract = d.get('contract') == OMRAN_500
        comp = {'customs_duty': Decimal('0'), 'customs_other': Decimal('0'), 'clearance': Decimal('0'), 'saber': Decimal('0'),
                'registry': Decimal('500.00') if new_contract else Decimal('800.00'), 'tax': tax, 'zakat': Decimal('0')}
        out.append({'party': OMRAN, 'kind': 'claim', 'amount': sum(comp.values()), 'components': comp,
                    'label': 'مطالبة عمران' + (' (العقد الجديد: سجل 500)' if new_contract else '')})
        if new_contract and is_salla(d.get('party')):
            pay = (Decimal('600.00') + (tax / 2)).quantize(CENT, ROUND_HALF_UP)
            out.append({'party': SALLA, 'kind': 'payable', 'amount': pay, 'components': {},
                        'label': 'نصيب سلة الرحائب: سجل 600 كامل + نصف الضريبة (عقد عمران الجديد)'})
            return out
    if is_salla(d.get('party')):
        half = ((Decimal('600.00') + tax) / 2).quantize(CENT, ROUND_HALF_UP)
        out.append({'party': SALLA, 'kind': 'payable', 'amount': half, 'components': {},
                    'label': 'نصيب سلة الرحائب 50% من (سجل 600 + ضريبة 15%)'})
    return out


def summary(d, items):
    lines = ['بيان ' + str(d['number']) + (' (تصدير)' if d.get('kind') == 'export' else '')]
    for it in items:
        lines.append('• ' + it['label'] + ': ' + format(it['amount'], ',.2f') + ' ريال')
    return '\n'.join(lines)


# ---------- persistence ----------

def init():
    with db() as c:
        c.execute('''CREATE TABLE IF NOT EXISTS billing_declarations(
            id BIGSERIAL PRIMARY KEY, number TEXT NOT NULL, kind TEXT NOT NULL, party TEXT NOT NULL DEFAULT '',
            invoice_no TEXT NOT NULL DEFAULT '', invoice_value TEXT NOT NULL DEFAULT '', supplier TEXT NOT NULL DEFAULT '',
            duty TEXT NOT NULL DEFAULT '0', other TEXT NOT NULL DEFAULT '0', decl_date DATE,
            items_json TEXT NOT NULL, finance_ids TEXT NOT NULL DEFAULT '[]', status TEXT NOT NULL,
            error TEXT, created_by BIGINT, created_at TIMESTAMPTZ NOT NULL, UNIQUE(number, kind))''')
        c.execute('''CREATE TABLE IF NOT EXISTS billing_contract_marks(number TEXT PRIMARY KEY, contract TEXT NOT NULL,
            set_by TEXT NOT NULL DEFAULT '', set_at TIMESTAMPTZ NOT NULL)''')


def party_id(c, name, actor):
    from app import finance_service as service
    # Prefer the existing party whose name contains the rule name (e.g. «عمران (إقبال)»), oldest first,
    # so claims join the customer's real statement instead of a new duplicate party.
    row = c.execute("""SELECT id FROM finance_party_display WHERE kind='counterparty' AND confirmed
        AND (name=%s OR name LIKE %s) ORDER BY id LIMIT 1""", (name, name + '%')).fetchone()
    if row:
        return row['id']
    return service.create_party({'name': name, 'identity_ref': 'billing:' + name, 'kind': 'counterparty', 'confirmed': '1'}, actor)


def owner_id(c):
    row = c.execute("SELECT id FROM finance_party_display WHERE kind='owner' AND confirmed ORDER BY id LIMIT 1").fetchone()
    if not row:
        raise ValueError('لا يوجد صاحب حساب مؤكد في المالية')
    return row['id']


def create_documents(d, items, actor, *, on_created=None):
    from app import finance_service as service
    ids = []
    with db() as c:
        owner = owner_id(c)
        parties = {it['party']: party_id(c, it['party'], actor) for it in items}
    date = (d.get('date') or dt.date.today()).isoformat()
    for it in items:
        ref = 'بيان ' + str(d['number']) + (' / فاتورة ' + d['invoice_no'] if d.get('invoice_no') else '')
        detail = ' + '.join(k + ' ' + format(v, 'f') for k, v in it['components'].items() if v) or it['label']
        form = {'kind': it['kind'], 'currency': 'SAR', 'amount': format(it['amount'], 'f'), 'document_date': date,
                'amount_basis': 'gross', 'source_role': 'detail', 'source_verification': 'recorded',
                'owner_id': str(owner), 'counterparty_id': str(parties[it['party']]),
                'source_ref': it['label'] + ': ' + ref, 'source_locator': 'منصة فسح — بيان ' + str(d['number']),
                'economic_ref': ('EXPORT' if d.get('kind') == 'export' else 'IMPORT') + ':' + str(d['number']) + ':' + it['kind'].upper() + ':SAR',
                'source_amount_raw': format(it['amount'], 'f') + ' SAR = ' + detail,
                'invoice_ref': d.get('invoice_no') or '', 'customs_ref': str(d['number']),
                'notes': 'قيد تلقائي وفق قواعد الفوترة المعتمدة من صاحب الحساب. ' + it['label'] + '. قيمة الفاتورة ' +
                         str(d.get('invoice_value') or '-') + ' كما هي دون تحويل عملة. مسودة بانتظار المراجعة والترحيل.',
                'idempotency_key': str(uuid.uuid5(uuid.NAMESPACE_URL, 'billing:' + str(d.get('row_id')) + ':' + str(d['number']) + ':' +
                                                  str(d.get('kind')) + ':' + it['party'] + ':' + str(parties[it['party']])))}
        doc_id = service.create_document(form, actor)
        ids.append(doc_id)
        if on_created is not None:
            on_created(doc_id)
        if it['kind'] == 'claim':
            details = {k: format(v, 'f') if v else '0' for k, v in it['components'].items()}
            details.update({'goods_amount': format(money(d['invoice_value']), 'f'), 'goods_currency': 'AED', 'exchange_rate': '1',
                            'source_ref': ref, 'reason': 'تفصيل تلقائي وفق القواعد المعتمدة', 'confirmation': '1',
                            'expected_revision': '0',
                            'idempotency_key': str(uuid.uuid5(uuid.NAMESPACE_URL, 'billing-detail:' + str(doc_id)))})
            try:
                service.attach_claim_details(doc_id, actor, details)
            except Exception as exc:  # detail is presentation only; the draft stays valid
                print('BILLING_DETAIL_SKIPPED', doc_id, str(exc)[:160], flush=True)
    return ids


def existing_claim_text(number, kind='import', newly_recorded=False):
    """Read the actual financial documents for an existing declaration; never create or post."""
    number = re.sub(r'\D', '', str(number or ''))
    if not number:
        return None
    init()
    from app import finance_service as service, finance_core as core
    with db() as c:
        row = c.execute('SELECT status, finance_ids FROM billing_declarations WHERE number=%s AND kind=%s',
                        (number, kind)).fetchone()
        if not row:
            return None
        ids = json.loads(row['finance_ids'] or '[]')
        docs = c.execute(service.DOCUMENT_SELECT + ' WHERE d.id = ANY(%s) ORDER BY d.id', (ids,)).fetchall() if ids else []
    out = [f'المطالبات المرتبطة بالبيان {number}:' if newly_recorded else f'البيان {number} مسجل سابقًا؛ لم يُنشأ قيد مكرر.']
    if row['status'] != 'drafted':
        out.append(f'حالة تسجيل البيان: {row["status"]}؛ يحتاج مراجعة قبل أي إصدار أو إعادة تسجيل. /billing')
    claims = [d for d in docs if d['kind'] == 'claim' and d['status'] not in ('void','reversed')]
    if not claims:
        out.append('لا توجد مطالبة عميل نشطة مرتبطة بهذا البيان؛ راجعي سجل الفوترة /billing')
    states = {'draft': 'مسودة بانتظار المراجعة والترحيل', 'reviewed': 'مراجعة بانتظار الترحيل',
              'posted': 'مرحّلة'}
    for d in claims:
        doc_id = d['id']
        out.append(f"مطالبة #{doc_id} — {d['counterparty_name']}: {core.display_minor(d['amount_minor'],d['currency'])} {d['currency']} — {states.get(d['status'],d['status'])}")
        out.append(f'المستند المالي: /finance/documents/{doc_id}')
        if d['status'] == 'posted':
            try:
                service.customer_claim_data(doc_id)
            except Exception:
                out.append('معاينة PDF غير جاهزة؛ تحقق من تفاصيل المطالبة في المستند المالي.')
            else:
                out.append(f'تحميل المطالبة PDF: /finance/documents/{doc_id}/claim.pdf')
    return '\n'.join(out)


def record(d, actor):
    """Record one declaration once and create its finance drafts. Returns (items, finance_ids, message); returned IDs mean the set completed."""
    init()
    d = dict(d)
    d['number'] = re.sub(r'\D', '', str(d.get('number') or ''))
    if not d['number']:
        raise ValueError('رقم البيان مطلوب')
    if not str(d.get('party') or '').strip():
        d['party'] = SALLA  # the approved rules are for سلة الرحائب shipments unless another importer is named
    d['kind'] = 'export' if str(d.get('kind') or '').strip().lower() in ('export', 'تصدير', 'صادر', 'إعادة تصدير', 'اعادة تصدير') else 'import'
    if not d.get('contract'):
        with db() as c:
            mark = c.execute('SELECT contract FROM billing_contract_marks WHERE number=%s', (d['number'],)).fetchone()
        d['contract'] = mark['contract'] if mark else ''
    items = compute(d)
    if not items:
        return [], [], 'لا توجد قاعدة فوترة تنطبق على هذا البيان.'
    with db() as c:
        claimed = c.execute('''INSERT INTO billing_declarations(number,kind,party,invoice_no,invoice_value,supplier,duty,other,decl_date,
            items_json,status,created_by,created_at) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'drafting',%s,%s)
            ON CONFLICT(number,kind) DO NOTHING RETURNING id''',
            (d['number'], d['kind'], str(d.get('party') or ''), str(d.get('invoice_no') or ''), str(d.get('invoice_value') or ''),
             str(d.get('supplier') or ''), str(d.get('duty') or '0'), str(d.get('other') or '0'), d.get('date'),
             json.dumps([{**i, 'amount': str(i['amount']), 'components': {k: str(v) for k, v in i['components'].items()}} for i in items], ensure_ascii=False),
             actor, utcnow())).fetchone()
    if not claimed:
        with db() as c:
            prior = c.execute('SELECT status, finance_ids FROM billing_declarations WHERE number=%s AND kind=%s',
                              (d['number'], d['kind'])).fetchone()
        if prior and prior['status'] == 'incomplete':
            return items, [], incomplete_message(json.loads(prior['finance_ids']))
        if prior and prior['status'] in REVIEW_STATUSES:
            return items, [], INCOMPLETE_PREFIX + '؛ يحتاج تحققًا في صفحة الفوترة. لم تُعد المحاولة.'
        return items, [], 'هذا البيان مسجل مسبقًا في الحسابات؛ لم يتكرر القيد.'

    created = []

    def save_progress(doc_id):
        # Finance creates each draft in its own transaction. Checkpoint its link before the next attempt.
        created.append(doc_id)
        with db() as c:
            c.execute('UPDATE billing_declarations SET finance_ids=%s WHERE id=%s',
                      (json.dumps(created), claimed['id']))

    try:
        ids = create_documents({**d, 'row_id': claimed['id']}, items, actor, on_created=save_progress)
        status, error = 'drafted', None
    except Exception as exc:
        ids, status, error = created, 'incomplete', incomplete_message(created)
        print('BILLING_DRAFTS_INCOMPLETE', claimed['id'], type(exc).__name__, flush=True)
    with db() as c:
        c.execute('UPDATE billing_declarations SET finance_ids=%s,status=%s,error=%s WHERE id=%s',
                  (json.dumps(ids), status, error, claimed['id']))
    log(actor, 'billing_declaration_recorded', 'billing_declaration', claimed['id'], d['number'] + ' ' + status)
    if error:
        return items, [], error
    return items, ids, summary(d, items) + '\nسُجّلت مسودات في المالية بانتظار مراجعتك وترحيلها.'


ABID_GROUP = re.compile(r'a\s*bid|عابد|fast\s*cargo|afcs', re.I)  # the group is named «A bid groun»
DECLARATION = re.compile(r'(?<!\d)4\d{5}(?!\d)')


def contract_mark(number):
    """The billing mark of one declaration ('' when none)."""
    try:
        init()
        with db() as c:
            row = c.execute('SELECT contract FROM billing_contract_marks WHERE number=%s', (re.sub(r'\D', '', str(number or '')),)).fetchone()
        return row['contract'] if row else ''
    except Exception:
        return ''


def mark_from_group(group_name, text):
    """Owner (3 Dec 2026): «اسهل طريقة لمعرفة شحنات abid fast متابعة قروب abid، هو بيرسل كل الشحنات في القروب».
    Every declaration number written in the Abid WhatsApp group is marked as an Abid Fast Cargo shipment. Returns the new marks."""
    if not ABID_GROUP.search(group_name or ''):
        return []
    new = [n for n in dict.fromkeys(DECLARATION.findall(str(text or ''))) if contract_mark(n) != ABID_MARK]
    if not new:
        return []
    from app.prospect_autopilot import system_user
    result = set_contract(new, ABID_MARK, 'قروب ' + str(group_name)[:60], system_user())
    print('ABID_GROUP_MARK', ','.join(new), '|', result.replace('\n', ' | ')[:300], flush=True)
    return new


def backfill_abid_group():
    """Mark the declarations already written in the stored Abid group messages (once per process start)."""
    try:
        with db() as c:
            rows = c.execute('''SELECT group_name, text FROM whatsapp_group_messages WHERE group_name ~* 'a ?bid|عابد|fast ?cargo|afcs'
                ORDER BY received_at''').fetchall()
    except Exception:
        return []
    out = []
    for r in rows:
        out += mark_from_group(r['group_name'], r['text'])
    return out


LABELS = {OMRAN_500: 'عقد عمران الجديد', ABID_MARK: 'Abid Fast Cargo'}


def set_contract(numbers, contract, actor_name, actor_id):
    """Mark declarations as on the new عمران contract (or back to standard) and re-draft those already recorded while
    every finance document is still a draft. Posted ones are reported (they need a reversal in /finance)."""
    from app import finance_service as service
    init()
    contract = contract if contract in (OMRAN_500, ABID_MARK) else ''
    out = []
    for raw in numbers:
        number = re.sub(r'\D', '', str(raw))
        if not number:
            continue
        with db() as c:
            if contract:
                c.execute('''INSERT INTO billing_contract_marks(number,contract,set_by,set_at) VALUES(%s,%s,%s,%s)
                    ON CONFLICT(number) DO UPDATE SET contract=EXCLUDED.contract,set_by=EXCLUDED.set_by,set_at=EXCLUDED.set_at''',
                          (number, contract, actor_name, utcnow()))
            else:
                c.execute('DELETE FROM billing_contract_marks WHERE number=%s', (number,))
            row = c.execute("SELECT * FROM billing_declarations WHERE number=%s AND kind='import'", (number,)).fetchone()
            docs = c.execute('SELECT id,status FROM finance_documents WHERE id = ANY(%s)',
                             (json.loads(row['finance_ids'] or '[]') if row else [],)).fetchall() if row else []
        if not row:
            out.append(f'{number}: سُجّل على {LABELS.get(contract, "القاعدة العادية")} — يُطبق عند تسجيله.')
            continue
        if any(dd['status'] not in ('draft', 'reviewed', 'void') for dd in docs):
            out.append(f'{number}: قيوده مرحّلة — يلزم عكسها من صفحة المالية؛ لم أغيّر شيئًا.')
            continue
        if row['status'] != 'drafted':
            out.append(f'{number}: حالة تسجيله {row["status"]} — راجعه في صفحة الفوترة.')
            continue
        d = {'number': number, 'kind': 'import', 'party': row['party'], 'invoice_no': row['invoice_no'],
             'invoice_value': row['invoice_value'], 'supplier': row['supplier'], 'duty': row['duty'], 'other': row['other'],
             'date': row['decl_date'], 'contract': contract}
        void(row['id'], actor_id)
        items, ids, msg = record(d, actor_id)
        out.append(f'{number}: أعيد قيده — ' + ' | '.join(f"{i['label']} {format(i['amount'], ',.2f')}" for i in items))
    return '\n'.join(out) or 'اذكر رقم البيان.'


def incomplete_message(ids):
    return (f'{INCOMPLETE_PREFIX}؛ المسودات التي أُنشئت: {len(ids)}. '
            'راجع البيان وروابط المسودات في صفحة الفوترة. لا تُعد التسجيل قبل المراجعة.')


# ---------- page ----------

def admin_session(request):
    from app.social_publishing import admin
    return admin(request)


@router.get('/billing', response_class=HTMLResponse)
def page(request: Request):
    from app.social_content import e, page as layout
    admin_session(request)
    init()
    with db() as c:
        rows = c.execute('SELECT * FROM billing_declarations ORDER BY id DESC LIMIT 200').fetchall()
    body = '<div class="nav"><a href="/finance">المحاسبة والمالية</a><a href="/declarations">متابعة البيانات</a></div>'
    body += ('<div class="hero"><h1>فوترة البيانات الجمركية</h1><p class="muted">أدخل رقم البيان وقيمة الفاتورة والجهة المصدّرة، '
             'فيحسب الوكيل المطالبات وفق القواعد المعتمدة (الياسمين، عمران، سلة الرحائب) ويسجلها مسودات في المالية.</p></div>')
    body += ('<div class="card"><form method="post" action="/billing"><div class="formgrid">'
             '<input name="number" placeholder="رقم البيان" required><select name="kind"><option value="import">استيراد</option><option value="export">تصدير / إعادة تصدير</option></select>'
             '<input name="party" placeholder="المستورد/المصدّر (مثال: سلة الرحائب)"><input name="invoice_no" placeholder="رقم الفاتورة">'
             '<input name="invoice_value" placeholder="قيمة الفاتورة"><select name="supplier"><option value="">الجهة المصدِّرة للفاتورة…</option><option value="الياسمين">الياسمين</option><option value="جهة أخرى (عمران)">جهة أخرى (عمران)</option></select>'
             '<input name="duty" placeholder="رسوم جمركية من فسح (لفواتير الياسمين)"><input name="other" placeholder="رسوم أخرى من فسح">'
             '<input name="date" type="date"></div><button class="btn">احسب وسجّل مسودات</button></form></div>')
    body += '<div class="card scroll"><table><tr><th>البيان</th><th>النوع</th><th>الجهة</th><th>الفاتورة</th><th>القيود</th><th>الحالة</th></tr>'
    for r in rows:
        items = json.loads(r['items_json'] or '[]')
        cells = '<br>'.join(e(i['label']) + ': ' + e(i['amount']) for i in items)
        status = r['status']
        draft_ids = json.loads(r['finance_ids'] or '[]')
        links = ' '.join('<a href="/finance/documents/' + str(x) + '">#' + str(x) + '</a>' for x in draft_ids)
        detail = (incomplete_message(draft_ids) if status == 'incomplete' else
                  'لم يتأكد اكتمال المسودات؛ راجعها قبل أي إجراء.' if status in ('drafting', 'recording') else r['error'] or '')
        action = ('<form method="post" action="/billing/' + str(r['id']) +
                  '/void"><button class="btn danger">إلغاء المسودات لإعادة التسجيل</button></form>'
                  if status not in ('incomplete', 'drafting', 'recording') else '')
        if status == 'incomplete':
            cells = '<b>مبالغ محسوبة لم يكتمل تسجيلها</b><br>' + cells
        body += ('<tr><td>' + e(r['number']) + '</td><td>' + ('تصدير' if r['kind'] == 'export' else 'استيراد') + '</td><td>' + e(r['party']) +
                 '</td><td>' + e(r['invoice_no']) + ' · ' + e(r['invoice_value']) + '</td><td>' + cells + '<br>' + links +
                 '</td><td><span class="pill">' + e('غير مكتمل' if status == 'incomplete' else status) +
                 '</span> ' + e(detail) + action + '</td></tr>')
    body += '</table></div>'
    return HTMLResponse(layout(body), headers={'Cache-Control': 'no-store'})


@router.post('/billing')
async def submit(request: Request):
    from app.social_content import e, page as layout, parse
    session = admin_session(request)
    data = parse(await request.body())
    try:
        date = dt.date.fromisoformat(data['date']) if data.get('date') else None
        _, _, message = record({**data, 'date': date}, session['user_id'])
    except ValueError as exc:
        message = str(exc)
    return HTMLResponse(layout('<div class="card"><pre style="white-space:pre-wrap">' + e(message) +
                               '</pre><a class="btn" href="/billing">رجوع</a> <a class="btn" href="/finance">المالية</a></div>'))


def void(row_id, actor):
    """Void this declaration's finance drafts (posted ones need a reversal in /finance) and free it for re-entry."""
    from app import finance_service as service
    with db() as c:
        row = c.execute('SELECT * FROM billing_declarations WHERE id=%s', (row_id,)).fetchone()
    if not row:
        raise ValueError('السجل غير موجود')
    if row['status'] in ('incomplete', 'drafting', 'recording'):
        raise ValueError('تحقق من جميع مسودات البيان في المالية أولًا؛ لا يُتاح مسح التسجيل غير المكتمل.')
    for doc_id in json.loads(row['finance_ids'] or '[]'):
        service.void_document(doc_id, actor, {'reason': 'إلغاء مسودة فوترة البيان ' + row['number'] + ' لإعادة التسجيل بالبيانات الصحيحة'})
    with db() as c:
        c.execute('DELETE FROM billing_declarations WHERE id=%s', (row_id,))
    log(actor, 'billing_declaration_voided', 'billing_declaration', row_id, row['number'])


@router.post('/billing/{row_id}/void')
async def void_route(row_id: int, request: Request):
    session = admin_session(request)
    try:
        void(row_id, session['user_id'])
    except Exception as exc:
        raise HTTPException(409, str(getattr(exc, 'detail', exc))[:200]) from None
    return RedirectResponse('/billing', 303)


@router.get('/billing/statement', response_class=HTMLResponse)
def statement_page(request: Request, party: str = '', month: str = ''):
    import html as _h
    admin_session(request)
    from app import statement_import
    if not re.fullmatch(r'\d{4}-\d{2}', month or ''):
        return HTMLResponse('اذكر الشهر بصيغة 2026-10', status_code=400)
    s = statement_import.statement(party, month)
    e = lambda v: _h.escape(str(v if v is not None else ''))
    def shown(v):
        try:
            return float(str(v).replace(',', '')) != 0
        except (TypeError, ValueError):
            return bool(v)
    # Every component of the claim is a column (owner sheet: fees, clearance, Saber, zakat, registry, VAT); empty ones are hidden.
    cols = [(k, t) for k, t in (('type', 'نوع البيان'), ('invoice_no', 'رقم الفاتورة'), ('invoice', 'قيمة الفاتورة'), ('fees', 'رسوم جمركية'), ('clearance', 'تخليص'),
                                ('saber', 'سابر'), ('zakat', 'زكاة'), ('registry', 'سجل تجاري'), ('tax', 'ضريبة القيمة المضافة 15%'))
            if any(shown(l.get(k)) for l in s['lines'])]

    def cell(v):
        try:
            return f"{float(str(v).replace(',', '')):,.2f}"
        except (TypeError, ValueError):
            return e(v)
    rows = ''.join(f"<tr><td>{i + 1}</td><td>{e(l['number'])}</td><td>{e(l['date'])}</td>"
                   + ''.join(f"<td>{e(l.get(k)) if k in ('invoice_no', 'type') else (cell(l.get(k)) if shown(l.get(k)) else '')}</td>" for k, _ in cols)
                   + f"<td>{l['amount']:,.2f}</td></tr>" for i, l in enumerate(s['lines']))
    pays = ''.join(f"<tr><td>{e(p['pay_date'])}</td><td>{float(p['amount']):,.2f}</td><td>{e(p['ref'])}</td></tr>" for p in s['payments'])
    notice = statement_import.incomplete_statement_notice(s)
    body = (f"<h1>كشف حساب {e(s['party'])} — {e(month)}</h1><p>مؤسسة آفاق طويق للتخليص الجمركي — ترخيص 2513</p>"
            + (f'<p>{e(notice)}</p>' if notice else '') +
            '<table border=1 cellpadding=6 style="border-collapse:collapse;width:100%"><tr><th>#</th><th>رقم البيان</th><th>التاريخ</th>'
            + ''.join(f'<th>{t}</th>' for _, t in cols) + '<th>' + ('النصيب' if s.get('payable') else 'الإجمالي') + '</th></tr>' + rows +
            f"<tr><th colspan={3 + len(cols)}>الإجمالي</th><th>{s['total']:,.2f}</th></tr></table>"
            '<h2>السداد خلال الشهر</h2><table border=1 cellpadding=6 style="border-collapse:collapse;width:100%"><tr><th>التاريخ</th><th>المبلغ</th><th>المرجع</th></tr>'
            + pays + f"<tr><th>الإجمالي</th><th>{s['paid']:,.2f}</th><th></th></tr></table>"
            f"<h2>الصافي المستحق عن الشهر: {s['total'] - s['paid']:,.2f} ريال</h2>"
            '<p style="color:#777">من القيود المسجلة قبل الترحيل.</p>')
    return HTMLResponse('<!doctype html><html lang=ar dir=rtl><meta charset=utf-8><title>كشف حساب</title>'
                        '<body style="font-family:Arial;padding:24px">' + body + '</body></html>')
