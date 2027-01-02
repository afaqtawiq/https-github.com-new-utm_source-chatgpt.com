"""Explicit, single-document Noura posting in the authenticated finance office.
New dated documents only; official and independent confirmed movement are atomic.
No bank transfer, bulk posting, opening/reconciliation or autonomous approval.
"""
from app import finance_core as core, finance_desk as desk, finance_service as ledger
from app import noura_accounts as na, noura_confirmed as confirmed
from app.storage import db
import re


def request_id(ids, mode):
    if not isinstance(ids, list) or len(ids)!=1 or type(ids[0]) is not int or ids[0]<=0:
        raise ValueError('حددي رقم قيد واحد فقط؛ الترحيل الجماعي غير متاح')
    if mode not in ('existing_balance','new_activity'):
        raise ValueError('حددي هل الحركة سداد رصيد سابق أو نشاط جديد مستقل')
    return ids[0]


def _key(value):
    return re.sub(r'[^\w]','',str(value or '').casefold())


def _read(c, doc_id, mode, after_checkpoint, actor):
    if not na.enabled():
        raise ValueError('حسابات نورة الجديدة غير مفعلة')
    if not c.execute("SELECT id FROM users WHERE id=%s AND role='admin'",(actor,)).fetchone():
        raise ValueError('حساب المدير غير متحقق')
    ledger.lock(c)
    c.execute('SELECT pg_advisory_xact_lock(20261217, 950)')
    confirmed.init(c)
    item=ledger.document(c,doc_id)
    if item['status'] not in ('draft','reviewed'):
        raise ValueError('القيد ليس مسودة أو تمت معالجته من قبل')
    if item['document_date'] is None or not na.START<=item['document_date']<=na.today():
        raise ValueError('لا ترحيل من سجل نورة القديم أو بتاريخ مستقبلي')
    kind=item['kind']
    allowed=('payment','receipt') if mode=='existing_balance' else ('expense','claim','payable')
    if kind not in allowed:
        raise ValueError('نوع القيد لا يطابق العملية المطلوبة؛ سداد الدين ليس مصروفاً جديداً')
    owner,party=ledger.identity(c,item['owner_id'],item['counterparty_id'])
    issues=core.validation_issues(item)
    if issues:
        raise ValueError('؛ '.join(issues))
    if ledger.rounding_required(item):
        raise ValueError('فرق تقريب يحتاج مراجعة خاصة في المالية')
    ledger.guard_opening_period(c,item)
    if c.execute(desk.DUP_SQL,([doc_id],)).fetchone():
        raise ValueError('قيد مطابق موجود؛ راجع التكرار قبل الترحيل')
    side,sign=core.KINDS[kind]
    rows=[r for r in confirmed.read_rows(c) if confirmed.key_of(r)==
          (item['owner_id'],item['counterparty_id'],item['currency'],side)]
    accounts=confirmed.project(rows,na.today())
    if len(accounts)!=1:
        raise ValueError('يلزم أولاً رصيد افتتاحي معتمد لهذه الجهة والعملة والجانب؛ لا أفترض أنه صفر')
    account=accounts[0]
    same_day=item['document_date']==account['checkpoint_day']
    if item['document_date']<account['checkpoint_day'] or (same_day and not after_checkpoint):
        raise ValueError('التاريخ مشمول بآخر كشف؛ أكدي صراحة أن حركة اليوم حدثت بعد رصيد اليوم ولم يشملها')
    if sign<0 and item['amount_minor']>account['balance_minor']:
        raise ValueError('السداد يتجاوز الدين المتبقي المعتمد؛ راجع التسوية أو الدفعة المقدمة')
    # A previous manual movement on this day with identical amount/direction
    # is a possible replay even if it was entered with a different reference.
    direction='increase' if sign>0 else 'decrease'
    refs={_key(item.get(k)) for k in ('economic_ref','source_ref','invoice_ref','customs_ref')}
    refs.discard('')
    if any(r.get('official_document_id')==doc_id or (r['kind']==direction and (
          _key(r['reference']) in refs or (r['day']==item['document_date'] and r['amount_minor']==item['amount_minor'])))
          for r in rows):
        raise ValueError('حركة مطابقة محتملة في دفتر نورة؛ لا تضاعفي الرصيد')
    paired=None
    if kind=='payment' and str(item['economic_ref']).startswith('PAYMENT:'):
        matches=c.execute("""SELECT * FROM finance_documents
            WHERE owner_id=%s AND counterparty_id=%s AND currency=%s AND document_date=%s
            AND amount_minor=%s AND kind='expense' AND economic_ref=%s AND status NOT IN ('void','reversed')
            FOR UPDATE""",(item['owner_id'],item['counterparty_id'],item['currency'],item['document_date'],
            item['amount_minor'],'EXPENSE:'+item['economic_ref'][8:])).fetchall()
        if len(matches)>1:
            raise ValueError('عدة مصروفات مقترنة بالسداد؛ يلزم مراجعتها')
        if matches:
            other=matches[0]
            if other['status'] in ('draft','reviewed'):
                paired=other
            elif not any(r.get('official_document_id')==other['id'] and r['kind']=='increase' for r in rows):
                raise ValueError('المصروف المقترن مرحّل دون حركة معتمدة مقابلة؛ راجع الحساب قبل السداد')
    if kind=='expense' and re.search(r'سداد\s+(?:جزئي|رصيد|دين|حساب|مستحق)',str(item.get('source_ref') or '')):
        raise ValueError('المصدر يشير لسداد دين سابق، لا ترحليه كمصروف جديد')
    row=dict(owner_id=item['owner_id'],party_id=item['counterparty_id'],currency=item['currency'],side=side,
        kind=direction,day=item['document_date'],amount_minor=item['amount_minor'],
        reference=f"FINANCE-DOC-{doc_id}",ref_key=f"{direction}:financedoc{doc_id}",
        declaration=_key(item.get('customs_ref')) if kind=='claim' else '',
        source_note=f"قيد #{doc_id} | {item['source_ref']} | {item.get('economic_ref') or ''}"[:1000],
        after_checkpoint_id=account['id'] if same_day else None,official_document_id=doc_id)
    confirmed.validate_history(row,rows)
    plan=dict(doc_id=doc_id,mode=mode,after_checkpoint=bool(after_checkpoint),
        digest=ledger.fingerprint({'item':dict(item),'pair':dict(paired) if paired else None,'history':[dict(r) for r in rows]}))
    balance=account['balance_minor']+sign*item['amount_minor']
    summary=(f"معاينة اعتماد وترحيل — {owner['name']} / {party['name']}\n"
        f"#{doc_id}: {desk.KIND_AR.get(kind,kind)} {desk.money(item['amount_minor'],item['currency'])} بتاريخ {item['document_date']}\n"
        f"المصدر: {item['source_ref']} / {item.get('source_locator') or '—'}\n"
        f"الحساب: {desk.ACCOUNT_AR[side]} | الرصيد المعتمد قبل الحركة: {desk.money(account['balance_minor'],item['currency'])}\n"
        f"بعد الترحيل: {desk.money(balance,item['currency'])}؛ آخر رصيد معتمد {account['checkpoint_day']} (#{account['id']}).")
    if same_day:
        summary+='\nتُعتمد الحركة كلاحقة لكشف اليوم نفسه وغير مشمولة فيه.'
    if paired:
        summary+=f"\n#{paired['id']} مصروف مطابق {desk.money(paired['amount_minor'],item['currency'])}: سيُلغى كمسودة زائدة عند التأكيد، مع حفظ سجل التدقيق؛ السداد ليس مصروفاً جديداً. مصدره: {paired['source_ref']}"
    summary+='\nهذه عملية محاسبية فقط ولا تنفذ تحويلاً بنكياً. السجل القديم لا يدخل في كشف نورة.'
    return plan,summary,row,paired,balance


def preview(ids,mode,after_checkpoint,actor):
    doc_id=request_id(ids,mode)
    with db() as c:
        plan,summary,_,_,_=_read(c,doc_id,mode,after_checkpoint,actor)
    return plan,summary


def execute(plan,actor):
    doc_id=request_id([plan['doc_id']],plan['mode'])
    with db() as c:
        now,_,row,paired,balance=_read(c,doc_id,plan['mode'],plan['after_checkpoint'],actor)
        if now!=plan:
            raise ValueError('القيد أو الرصيد أو المصروف المقترن تغيّر بعد المعاينة؛ أعيدي المعاينة')
        reason='اعتماد المدير من محادثة نورة الخاصة بعد معاينة القيد والرصيد ورمز نفذ'
        ledger.review_document(doc_id,actor,{'confirmation':'1','reason':reason},connection=c)
        ledger.post_document(doc_id,actor,{'confirmation':'1','reason':reason},connection=c)
        if paired:
            ledger.void_document(paired['id'],actor,{'reason':f'مسودة مصروف زائدة لسداد رصيد سابق — قيد السداد #{doc_id}؛ {reason}'},connection=c)
        fields=tuple(row)
        movement=c.execute('INSERT INTO noura_confirmed_movements ('+','.join(fields)+',actor) VALUES ('+
            ','.join(['%s']*(len(fields)+1))+') RETURNING id',tuple(row.values())+(actor,)).fetchone()['id']
        ledger.audit(c,actor,'noura_confirmed_post','document',doc_id,{'movement_id':movement,
            'balance_minor':balance,'voided_draft':paired['id'] if paired else None,'reason':reason})
    return (f"✅ اعتُمد ورُحّل القيد #{doc_id}، وسُجلت الحركة #{movement} في دفتر نورة المعتمد. "
            f"الرصيد بعد الترحيل: {desk.money(balance,row['currency'])}."
            +(f" أُلغيت المسودة الزائدة #{paired['id']} مع حفظ سجلها." if paired else '')
            +" لا حاجة إلى ترحيل آخر، ولا يجري أي تحويل مالي. "+confirmed.LINK)
