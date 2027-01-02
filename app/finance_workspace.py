"""Authenticated finance workspace; deliberate manual controls, no external actions."""
import secrets
from urllib.parse import parse_qs
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from app.storage import get_session, one
from app.fine_permissions import has_permission
from app import finance_core as core, finance_service as service, finance_view as view
from app import finance_claim_view as claim_view

router = APIRouter()


def auth(request, *, permission='view_finance'):
    session = get_session(request.cookies.get('gla_session'))
    if not session:
        raise HTTPException(401, 'Login required')
    allowed = ('admin',) if permission == 'approve_finance' else ('admin','finance')
    if session.get('role') not in allowed or not has_permission(session, permission):
        raise HTTPException(403, 'صلاحية المالية غير متاحة لهذا الإجراء')
    active = one('SELECT is_active,must_change_password FROM users WHERE id=%s', (session['user_id'],))
    if not active or not active['is_active'] or active['must_change_password']:
        raise HTTPException(403, 'يلزم حساب نشط مكتمل الإعداد')
    session = dict(session)
    session['can_view_profit'] = has_permission(session, 'view_profit')
    session['can_edit_finance'] = has_permission(session, 'edit_finance')
    session['can_approve_finance'] = session['role']=='admin' and has_permission(session, 'approve_finance')
    return session


async def mutation(request, permission='edit_finance'):
    session = auth(request, permission=permission)
    if not request.headers.get('content-type', '').lower().startswith('application/x-www-form-urlencoded'):
        raise HTTPException(415, 'استخدم نموذج المالية دون مرفقات')
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > 24000:
            raise HTTPException(413, 'الطلب أكبر من الحد المسموح')
        chunks.append(chunk)
    try:
        fields = parse_qs(b''.join(chunks).decode('utf-8'), keep_blank_values=True, max_num_fields=40)
        if any(len(values) != 1 for values in fields.values()):
            raise ValueError('Duplicate fields')
        form = {key:values[0] for key,values in fields.items()}
    except (ValueError, UnicodeError):
        raise HTTPException(400, 'حقول النموذج غير صالحة أو مكررة')
    if not form.get('csrf') or not secrets.compare_digest(form['csrf'].encode('utf-8'), str(session.get('csrf') or '').encode('utf-8')):
        raise HTTPException(403, 'Invalid CSRF token')
    return session, form


def invoke(function, *args):
    try:
        return function(*args)
    except (ValueError, ArithmeticError) as error:
        raise HTTPException(400, str(error)) from error


@router.get('/finance', response_class=HTMLResponse)
def dashboard(request: Request):
    session = auth(request)
    data=list(service.dashboard_data())
    if not session['can_view_profit']:data[3]=[a for a in data[3] if not a['action'].startswith('closing_')]
    return HTMLResponse(view.render_dashboard(session, *data), headers={'Cache-Control':'no-store'})


@router.get('/finance/documents/{doc_id}', response_class=HTMLResponse)
def detail(doc_id: int, request: Request):
    session = auth(request)
    data=list(service.detail_data(doc_id))
    if not session['can_view_profit']:data[2]=[a for a in data[2] if not a['action'].startswith('closing_')]
    page = view.render_document(session, *data)
    from app import finance_files
    from app.storage import db
    with db() as c:
        files = finance_files.section(c, doc_id)
    if files:
        page = page.replace('</main>', files + '</main>', 1)
    return HTMLResponse(page, headers={'Cache-Control':'no-store'})


@router.get('/finance/documents/{doc_id}/claim', response_class=HTMLResponse)
def customer_claim(doc_id: int, request: Request):
    auth(request)
    return HTMLResponse(claim_view.render_customer_claim(*service.customer_claim_data(doc_id)),
                        headers={'Cache-Control':'no-store','X-Robots-Tag':'noindex, nofollow','Referrer-Policy':'no-referrer'})


@router.get('/finance/documents/{doc_id}/claim.pdf')
def customer_claim_pdf(doc_id: int, request: Request):
    auth(request)
    from app.finance_claim_pdf import render_pdf
    content = invoke(render_pdf, *service.customer_claim_data(doc_id))
    return Response(content, media_type='application/pdf', headers={
        'Content-Disposition':'attachment; filename="claim-'+str(doc_id)+'.pdf"',
        'Cache-Control':'no-store','X-Robots-Tag':'noindex, nofollow','Referrer-Policy':'no-referrer'})


@router.post('/finance/documents/{doc_id}/claim-details')
async def claim_details(doc_id: int, request: Request):
    session, form = await mutation(request, 'approve_finance')
    invoke(service.attach_claim_details, doc_id, session['user_id'], form)
    return RedirectResponse('/finance/documents/'+str(doc_id)+'#claim-details',303)


@router.get('/finance/statement', response_class=HTMLResponse)
def statement(request: Request, owner_id: int, counterparty_id: int, currency: str, side: str='receivable'):
    session = auth(request)
    owner, party, entries, balance = invoke(service.statement_data, owner_id, counterparty_id, currency, side)
    return HTMLResponse(view.render_statement(session, owner, party, currency.upper(), entries, balance, side=side), headers={'Cache-Control':'no-store'})


@router.get('/finance/statement.csv')
def statement_csv(request: Request, owner_id: int, counterparty_id: int, currency: str, side: str='receivable'):
    auth(request)
    owner, party, entries, balance = invoke(service.statement_data, owner_id, counterparty_id, currency, side)
    headers = ['owner','counterparty','currency','side','document_id','document_date','recorded_at','kind','phase','source_ref','source_locator','economic_ref','invoice_ref','customs_ref','source_amount_raw','amount_basis','debit','credit','balance','opening_cutoff','opening_confirmation_ref']
    data = [[owner['name'],party['name'],currency.upper(),side,e['id'],e['document_date'],e['created_at'],e['kind'],e['phase'],e['source_ref'],e['source_locator'],e['economic_ref'],e['invoice_ref'],e['customs_ref'],e['source_amount_raw'],e['amount_basis'],e['debit_display'],e['credit_display'],e['running_display'],e['opening_cutoff'],e['opening_confirmation_ref']] for e in entries]
    return Response(core.csv_bytes(headers,data), media_type='text/csv; charset=utf-8',headers={'Content-Disposition':'attachment; filename="finance-statement.csv"','Cache-Control':'no-store'})


@router.get('/api/v7/finance')
def api(request: Request, response: Response):
    response.headers['Cache-Control'] = 'no-store'
    auth(request)
    parties, documents, summary, audit, rules, totals = service.dashboard_data()
    # All monetary values returned as decimal strings / integer units, never binary floats.
    return {'parties':parties,'documents':documents,'balances':[dict(x,receivable_minor=str(x['receivable_minor']),payable_minor=str(x['payable_minor'])) for x in summary],
            'totals':[dict(x, **{name+'_minor':str(x[name+'_minor']) for name in ('receivable','payable','net')}) for x in totals],
            'rules':[dict(x,rate=str(x['rate'])) for x in rules], 'scope':'operational_subledger', 'external_actions':False}


@router.post('/finance/parties')
async def create_party(request: Request):
    session, form = await mutation(request, 'approve_finance')
    invoke(service.create_party, form, session['user_id'])
    return RedirectResponse('/finance',303)


@router.post('/finance/documents')
async def create_document(request: Request):
    session, form = await mutation(request)
    doc_id = invoke(service.create_document, form, session['user_id'])
    return RedirectResponse('/finance/documents/'+str(doc_id),303)


@router.post('/finance/reconciliations')
async def create_reconciliation(request: Request):
    session, form = await mutation(request, 'approve_finance')
    doc_id = invoke(service.create_receivable_reconciliation, form, session['user_id'])
    return RedirectResponse('/finance/documents/'+str(doc_id),303)


@router.post('/finance/owners/{owner_id}/display-name')
async def rename_owner(owner_id: int, request: Request):
    session, form = await mutation(request, 'approve_finance')
    invoke(service.rename_owner, owner_id, session['user_id'], form)
    return RedirectResponse('/finance#parties',303)


@router.post('/finance/documents/{doc_id}/review')
async def review(doc_id: int, request: Request):
    session, form = await mutation(request)
    invoke(service.review_document, doc_id, session['user_id'], form)
    return RedirectResponse('/finance/documents/'+str(doc_id),303)


@router.post('/finance/documents/{doc_id}/post')
async def post(doc_id: int, request: Request):
    session, form = await mutation(request, 'approve_finance')
    invoke(service.post_document, doc_id, session['user_id'], form)
    return RedirectResponse('/finance/documents/'+str(doc_id),303)


@router.post('/finance/documents/{doc_id}/reverse')
async def reverse(doc_id: int, request: Request):
    session, form = await mutation(request, 'approve_finance')
    invoke(service.reverse_document, doc_id, session['user_id'], form)
    return RedirectResponse('/finance/documents/'+str(doc_id),303)


@router.post('/finance/documents/{doc_id}/void')
async def void(doc_id: int, request: Request):
    session, form = await mutation(request, 'approve_finance')
    invoke(service.void_document, doc_id, session['user_id'], form)
    return RedirectResponse('/finance/documents/'+str(doc_id),303)


@router.post('/finance/allocations')
async def allocation(request: Request):
    session, form = await mutation(request, 'approve_finance')
    invoke(service.create_allocation, form, session['user_id'])
    return RedirectResponse('/finance/documents/'+str(int(form['credit_id'])),303)


@router.post('/finance/rules')
async def rule(request: Request):
    session, form = await mutation(request, 'approve_finance')
    invoke(service.create_rule, form, session['user_id'])
    return RedirectResponse('/finance',303)


@router.get('/finance/monthly-statement', response_class=HTMLResponse)
def monthly_statement(request: Request, owner_id: int, counterparty_id: int, currency: str, start: str, end: str):
    session=auth(request)
    from app import finance_monthly_service, finance_monthly_view
    report=invoke(finance_monthly_service.statement_data,owner_id,counterparty_id,currency,start,end)
    return HTMLResponse(finance_monthly_view.render_statement(session,report),headers={'Cache-Control':'no-store','X-Robots-Tag':'noindex, nofollow','Referrer-Policy':'no-referrer'})


@router.get('/finance/monthly-statement.pdf')
def monthly_statement_pdf(request: Request, owner_id: int, counterparty_id: int, currency: str, start: str, end: str):
    auth(request)
    from app import finance_monthly_service, finance_monthly_pdf
    report=invoke(finance_monthly_service.statement_data,owner_id,counterparty_id,currency,start,end)
    return Response(invoke(finance_monthly_pdf.render_statement,report),media_type='application/pdf',headers={
        'Content-Disposition':'attachment; filename="monthly-statement-'+report['start']+'-'+report['end']+'.pdf"',
        'Cache-Control':'no-store','X-Robots-Tag':'noindex, nofollow','Referrer-Policy':'no-referrer'})


@router.get('/finance/customer-statement.pdf')
def customer_statement_pdf(request: Request, owner_id: int, counterparty_id: int, currency: str, start: str, end: str):
    auth(request)
    from app import finance_customer_statement as fcs
    report=invoke(fcs.build,owner_id,counterparty_id,currency,start,end)
    return Response(fcs.pdf(report),media_type='application/pdf',headers={
        'Content-Disposition':'attachment; filename="customer-statement-allocation-'+report['official']['end']+'.pdf"',
        'Cache-Control':'no-store','X-Robots-Tag':'noindex, nofollow','Referrer-Policy':'no-referrer'})


@router.get('/finance/customer-statement/{owner_id}/{counterparty_id}/{currency}/{start}/{end}.pdf')
def customer_statement_download(request: Request, owner_id: int, counterparty_id: int, currency: str, start: str, end: str):
    return customer_statement_pdf(request,owner_id,counterparty_id,currency,start,end)


@router.get('/finance/supplier-statement/{owner_id}/{counterparty_id}/{currency}/{start}/{end}.pdf')
def supplier_statement_pdf(request: Request, owner_id: int, counterparty_id: int, currency: str, start: str, end: str):
    auth(request)
    from app import finance_supplier_statement as fss
    report=invoke(fss.build,owner_id,counterparty_id,currency,start,end)
    return Response(invoke(fss.pdf,report),media_type='application/pdf',headers={
        'Content-Disposition':'attachment; filename="supplier-statement-'+str(report['end'])+'.pdf"',
        'Cache-Control':'no-store','X-Robots-Tag':'noindex, nofollow','Referrer-Policy':'no-referrer','X-Content-Type-Options':'nosniff'})


@router.get('/finance/supplier-statement-by-name.pdf')
def supplier_statement_by_name(request: Request, supplier: str, currency: str = None, owner: str = None):
    auth(request)
    from app import finance_supplier_statement as fss
    found,msg=invoke(fss.find,supplier,currency,owner)
    if not found:
        raise HTTPException(400,msg)
    report=invoke(fss.build,found['owner_id'],found['id'],found['currency'])
    return Response(invoke(fss.pdf,report),media_type='application/pdf',headers={
        'Content-Disposition':'attachment; filename="supplier-statement-'+str(report['end'])+'.pdf"',
        'Cache-Control':'no-store','X-Robots-Tag':'noindex, nofollow','Referrer-Policy':'no-referrer','X-Content-Type-Options':'nosniff'})


@router.get('/finance/monthly-closing', response_class=HTMLResponse)
def monthly_closing(request: Request, owner_id: int, month: str):
    session=auth(request)
    if not session['can_view_profit']:raise HTTPException(403,'صلاحية مشاهدة التكلفة والربحية مطلوبة')
    from app import finance_closing_service, finance_monthly_view
    report=invoke(finance_closing_service.report_data,owner_id,month)
    return HTMLResponse(finance_monthly_view.render_closing(session,report),headers={'Cache-Control':'no-store','X-Robots-Tag':'noindex, nofollow','Referrer-Policy':'no-referrer'})


@router.get('/finance/monthly-closing.pdf')
def monthly_closing_pdf(request: Request, owner_id: int, month: str):
    session=auth(request)
    if not session['can_view_profit']:raise HTTPException(403,'صلاحية مشاهدة التكلفة والربحية مطلوبة')
    from app import finance_closing_service, finance_monthly_pdf
    report=invoke(finance_closing_service.report_data,owner_id,month)
    return Response(invoke(finance_monthly_pdf.render_closing,report),media_type='application/pdf',headers={
        'Content-Disposition':'attachment; filename="monthly-closing-'+report['month']+'.pdf"',
        'Cache-Control':'no-store','X-Robots-Tag':'noindex, nofollow','Referrer-Policy':'no-referrer'})


@router.post('/finance/documents/{doc_id}/closing-input')
async def closing_input(doc_id: int, request: Request):
    session,form=await mutation(request,'approve_finance')
    if not session['can_view_profit']:raise HTTPException(403,'صلاحية مشاهدة التكلفة والربحية مطلوبة')
    if not has_permission(session,'view_finance'):raise HTTPException(403,'صلاحية عرض المالية مطلوبة')
    from app import finance_closing_service
    invoke(finance_closing_service.save_input,doc_id,session['user_id'],form)
    d=service.detail_data(doc_id)[0]
    return RedirectResponse('/finance/monthly-closing?owner_id='+str(d['owner_id'])+'&month='+str(d['document_date'])[:7],303)


@router.post('/finance/monthly-closing/{owner_id}/{month}/review')
async def closing_review(owner_id: int, month: str, request: Request):
    session,form=await mutation(request,'approve_finance')
    if not session['can_view_profit']:raise HTTPException(403,'صلاحية مشاهدة التكلفة والربحية مطلوبة')
    if not has_permission(session,'view_finance'):raise HTTPException(403,'صلاحية عرض المالية مطلوبة')
    from app import finance_closing_service
    invoke(finance_closing_service.save_review,owner_id,month,session['user_id'],form)
    return RedirectResponse('/finance/monthly-closing?owner_id='+str(owner_id)+'&month='+month,303)


@router.get('/finance/noura/balances', response_class=HTMLResponse)
def noura_all_balances(request: Request):
    import html
    from app import noura_accounts as na, noura_balances as nb
    auth(request)
    if not na.enabled():
        raise HTTPException(404, 'حسابات نورة الجديدة غير مفعّلة')
    data = invoke(nb.read)
    body = html.escape(nb.text(data))
    return HTMLResponse(f'''<!doctype html><html lang="ar" dir="rtl"><meta charset="utf-8">
        <meta name="viewport" content="width=device-width,initial-scale=1">
        <title>نورة — كشف الذمم الشامل</title>
        <body style="font:17px system-ui;max-width:1100px;margin:32px auto;padding:18px;color:#152d31;background:#f4f7f7">
        <nav><a href="/finance/noura/confirmed-balances">الأرصدة المعتمدة وإضافة حركة</a> · <a href="/finance/noura/daily-profit">كشف الأرباح</a> · <a href="/finance">السجل الرسمي المستقل</a></nav>
        <h1>كشف الذمم لجميع الشركات</h1>
        <pre style="background:white;padding:20px;border:1px solid #d7e1e1;border-radius:12px;white-space:pre-wrap;overflow-wrap:anywhere;font:inherit;line-height:2">{body}</pre>
        </body></html>''', headers={'Cache-Control':'no-store','X-Robots-Tag':'noindex, nofollow'})


@router.get('/finance/noura/confirmed-balances', response_class=HTMLResponse)
def noura_confirmed_balances(request: Request):
    import html
    from app import noura_accounts as na, noura_confirmed as nc
    session = auth(request)
    if not na.enabled():
        raise HTTPException(404, 'حسابات نورة الجديدة غير مفعلة')
    parties, rows = nc.workspace()
    esc=lambda v: html.escape(str(v), quote=True)
    options=lambda kind: ''.join(f'<option value="{p["id"]}">{esc(p["name"])}</option>' for p in parties if p['kind']==kind)
    accounts=esc(nc.text(nc.project(rows,na.today())))
    downloads=('<p><a href="/finance/noura/confirmed-balances.pdf" download>تحميل كشف PDF</a> · '
               '<a href="/finance/noura/confirmed-balances.xlsx" download>تحميل كشف Excel</a></p>' if session.get('role')=='admin' else '')
    history=''.join(f'<tr><td>{r["id"]}</td><td>{esc(r["owner_name"])} / {esc(r["party_name"])} · {esc("لنا" if r["side"]=="receivable" else "علينا")}</td><td>{esc(r["day"])}</td><td>{esc({"checkpoint":"رصيد معتمد","increase":"زيادة","decrease":"تخفيض"}[r["kind"]])}</td><td>{esc(nc.money(r["amount_minor"],r["currency"]))}</td><td>{esc(r["reference"])}</td><td>{esc(r["source_note"])}</td><td>{esc(r["actor"])} · {esc(r["created_at"])}</td></tr>' for r in reversed(rows))
    form=''
    if session['can_approve_finance']:
        form=f'''<form method="post" action="/finance/noura/confirmed-balances">
        <input type="hidden" name="csrf" value="{esc(session.get('csrf') or '')}">
        <h2>تسجيل حركة معتمدة</h2>
        <label>صاحب الحساب<select name="owner_id" required>{options('owner')}</select></label>
        <label>الجهة المقابلة<select name="party_id" required>{options('counterparty')}</select></label>
        <label>نوع الذمة<select name="side"><option value="receivable">لنا</option><option value="payable">علينا</option></select></label>
        <label>نوع الحركة<select name="kind"><option value="checkpoint">رصيد صافي حتى تاريخ الكشف</option><option value="increase">مطالبة أو التزام جديد</option><option value="decrease">قبض أو سداد</option></select></label>
        <label>تاريخ الحركة<input name="day" type="date" required min="{na.START}" max="{na.today()}"></label>
        <label>العملة<select name="currency">{''.join(f'<option>{c}</option>' for c in core.CURRENCIES)}</select></label>
        <label>المبلغ (بدقة العملة، بدون فواصل)<input name="amount" inputmode="decimal" required></label>
        <label>مرجع الكشف أو المطالبة أو السداد<input name="reference" maxlength="160" required></label>
        <label>رقم البيان (إن وجد)<input name="declaration" maxlength="80"></label>
        <label>مرجع الدليل وملاحظات المطابقة<textarea name="source_note" maxlength="1000" required></textarea></label>
        <label><input type="checkbox" name="confirmed" value="yes" required> أقر باعتماد صاحب الحساب والمطابقة وعدم إدراج الحركة مسبقاً ضمن الكشف.</label>
        <button>حفظ الحركة في دفتر نورة المستقل</button></form>'''
    return HTMLResponse(f'''<!doctype html><html lang="ar" dir="rtl"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
    <title>نورة — دفتر الأرصدة المعتمدة</title><style>
    body{{font:16px system-ui;max-width:1100px;margin:24px auto;padding:16px;background:#f4f7f7;color:#152d31}}
    form,pre,section{{background:white;padding:20px;border:1px solid #d3e1e1;border-radius:12px;margin:16px 0}}
    pre{{white-space:pre-wrap;overflow-wrap:anywhere;font:inherit;line-height:1.8}}
    label{{display:block;margin:12px 0}}input:not([type=checkbox]),select,textarea{{display:block;width:min(100%,460px);box-sizing:border-box;padding:9px;font:inherit;border:1px solid #9ab1b7;border-radius:5px}}
    button{{background:#006977;color:white;border:0;padding:12px;font:inherit;border-radius:7px}}
    td,th{{padding:9px;border-bottom:1px solid #d3e1e1;text-align:right}}table{{border-collapse:collapse;width:100%}}section{{overflow-x:auto}}</style>
    <a href="/finance/noura/balances">← كشف الذمم لجميع الشركات</a><h1>دفتر الأرصدة المعتمدة</h1>
    <p>سجل مستقل عن القيود الرسمية وعن حساب الأرباح. يعتمد صافي كشف موثق ثم الحركات التالية فقط. لا يرسل رسائل ولا ينفذ تحويلات.</p>
    {downloads}<pre>{accounts}</pre>{form}<section><h2>سجل المراجعة والحركات</h2><table><thead><tr><th>رقم</th><th>الجهة</th><th>التاريخ</th><th>النوع</th><th>المبلغ</th><th>المرجع</th><th>الدليل</th><th>المعتمد ووقت التسجيل</th></tr></thead><tbody>{history}</tbody></table></section></html>''',
    headers={'Cache-Control':'no-store','X-Robots-Tag':'noindex, nofollow'})



def _noura_export_auth(request):
    from app import noura_accounts as na
    session=auth(request)
    if session.get('role')!='admin':
        raise HTTPException(403,'تنزيل كشف نورة للمدير الموثق فقط')
    if not na.enabled():
        raise HTTPException(404,'حسابات نورة الجديدة غير مفعّلة')
    return session


def _noura_file(content,name,kind):
    from app import noura_confirmed_export as ex
    return Response(content,media_type=ex.MIMES[kind],
        headers={'Content-Disposition':f'attachment; filename="{name}"','Cache-Control':'no-store, private',
                 'X-Content-Type-Options':'nosniff','X-Robots-Tag':'noindex, nofollow'})


@router.get('/finance/noura/confirmed-balances.pdf')
def noura_confirmed_pdf(request: Request, party: str=''):
    from app import noura_confirmed_export as ex
    _noura_export_auth(request)
    data=invoke(ex.read,party)
    return _noura_file(ex.pdf(data),ex.filename(data['as_of'],'pdf'),'pdf')


@router.get('/finance/noura/confirmed-balances.xlsx')
def noura_confirmed_xlsx(request: Request, party: str=''):
    from app import noura_confirmed_export as ex
    _noura_export_auth(request)
    data=invoke(ex.read,party)
    return _noura_file(ex.xlsx(data),ex.filename(data['as_of'],'xlsx'),'xlsx')


@router.get('/finance/noura/confirmed-exports/{export_id}.{kind}')
def noura_confirmed_snapshot(export_id: str,kind: str,request: Request):
    from app import noura_confirmed_export as ex
    _noura_export_auth(request)
    item=ex.get(export_id,kind)
    if not item:
        raise HTTPException(404,'نسخة الكشف غير موجودة')
    name,content=item
    return _noura_file(content,name,kind)


@router.post('/finance/noura/confirmed-balances')
async def noura_confirmed_record(request: Request):
    from app import noura_confirmed as nc
    session, form = await mutation(request,'approve_finance')
    invoke(nc.insert,form,session['user_id'])
    return RedirectResponse(nc.LINK,303)


@router.get('/finance/noura/daily-profit', response_class=HTMLResponse)
def noura_daily_profit(request: Request, day: str = ''):
    import html
    from app import noura_accounts as na
    session = auth(request, permission='view_profit')
    if not na.enabled():
        raise HTTPException(404, 'كشف نورة الجديد غير مفعّل')
    start, _ = invoke(na.period, day or None)
    body = invoke(na.report, start.isoformat())
    batches = na.archive_counts()
    archive = '، '.join(f'{html.escape(r["source_table"])}: {r["n"]}' for r in batches) or 'لا توجد سجلات سابقة'
    with na.db() as c:
        sources = c.execute('''SELECT b.id,b.filename,b.received_at,b.problem,b.rows_json,
            COALESCE((SELECT decision FROM noura_batch_reviews WHERE batch_id=b.id ORDER BY id DESC LIMIT 1),'restore') decision
            FROM noura_statement_batches b ORDER BY b.id DESC LIMIT 100''').fetchall()
    links = ''
    for r in sources:
        title = f'#{r["id"]} {html.escape(r["filename"])}'
        issues = ''.join(f'<li>{html.escape(str(x.get("number") or "غير محدد"))} — {html.escape(str(x.get("problem") or ""))}</li>'
                         for x in r['rows_json'] if x.get('problem') and x['problem'] != 'historical')
        status = 'مستبعد بقرار مراجعة' if r['decision'] == 'exclude' else 'نشط (مع تطبيق فحوص التقرير)'
        links += f'<li><b>{title}</b> — {html.escape(r["received_at"].astimezone(na.RIYADH).isoformat())} — {status} {html.escape(r["problem"])}<ul>{issues}</ul>'
        if session['can_approve_finance']:
            decision = 'restore' if r['decision'] == 'exclude' else 'exclude'
            label = 'إعادة الكشف للمراجعة والحساب' if decision == 'restore' else 'استبعاد الكشف مع حفظ الأصل'
            links += (f'<a href="/finance/noura/source/{r["id"]}">الأصل</a> · '
                      f'<form method="post" action="/finance/noura/review/{r["id"]}">'
                      f'<input type="hidden" name="csrf" value="{html.escape(str(session["csrf"]),quote=True)}">'
                      f'<input type="hidden" name="decision" value="{decision}">'
                      '<label>سبب القرار <input name="reason" required minlength="5" maxlength="1000"></label> '
                      f'<button>{label}</button></form>')
        links += '</li>'
    return HTMLResponse(f'''<!doctype html><html lang="ar" dir="rtl"><meta charset="utf-8">
        <title>نورة — كشف الأرباح اليومي</title><body style="font:17px system-ui;max-width:900px;margin:40px auto;padding:20px">
        <h1>كشف الأرباح اليومي — نورة</h1><p><a href="/finance/noura/balances">كشف الذمم لجميع الشركات — لنا وعلينا</a></p><form><label>التاريخ <input name="day" type="date" value="{start}"></label>
        <button>عرض</button></form><p><a href="/finance/noura/daily-profit.pdf?day={start}">تنزيل PDF</a></p>
        <pre style="white-space:pre-wrap;font:inherit;line-height:2">{html.escape(body)}</pre>
        <h2>الأرشيف (نسخة من السجل السابق، للقراءة فقط)</h2><p>{archive}</p>
        <p>{'<a href="/finance/noura/archive.json">تنزيل الأرشيف</a> · ' if session['can_approve_finance'] else ''}<a href="/finance">السجل الرسمي</a></p>
        <h2>آخر الكشوف المرفوعة</h2><ul>{links}</ul></body></html>''', headers={'Cache-Control':'no-store'})


@router.get('/finance/noura/daily-profit.pdf')
def noura_profit_pdf(request: Request, day: str = ''):
    from app import noura_accounts as na, finance_monthly_pdf
    auth(request, permission='view_profit')
    if not na.enabled():
        raise HTTPException(404)
    start, _ = invoke(na.period, day or None)
    body = invoke(na.report, start.isoformat())
    report = finance_monthly_pdf.Report('كشف الأرباح اليومي — نورة', str(start))
    for line in body.splitlines():
        report.line(line, bold=line.startswith('الربح'))
    return Response(report.finish(), media_type='application/pdf', headers={'Cache-Control':'no-store',
        'Content-Disposition': f'attachment; filename="noura-profit-{start}.pdf"'})


@router.get('/finance/noura/archive.json')
def noura_archive(request: Request):
    import json
    from app import noura_accounts as na
    auth(request, permission='approve_finance')
    if not na.enabled():
        raise HTTPException(404)
    na.init()
    with na.db() as c:
        rows = c.execute('SELECT source_table,row_data FROM noura_archive WHERE cutoff=%s', (na.START,)).fetchall()
    return Response(json.dumps(rows, ensure_ascii=False, default=str), media_type='application/json',
                    headers={'Cache-Control':'no-store','Content-Disposition':'attachment; filename="noura-archive.json"'})


@router.get('/finance/noura/source/{batch_id}')
def noura_source(request: Request, batch_id: int):
    from app import noura_accounts as na
    auth(request, permission='approve_finance')
    if not na.enabled():
        raise HTTPException(404)
    na.init()
    with na.db() as c:
        row = c.execute('SELECT original FROM noura_statement_batches WHERE id=%s', (batch_id,)).fetchone()
    if not row:
        raise HTTPException(404)
    return Response(bytes(row['original']), media_type='application/octet-stream',
                    headers={'Cache-Control':'no-store', 'X-Content-Type-Options':'nosniff',
                             'Content-Disposition':f'attachment; filename="noura-source-{batch_id}"'})


@router.post('/finance/noura/review/{batch_id}')
async def noura_review(request: Request, batch_id: int):
    from starlette.concurrency import run_in_threadpool
    from app import noura_accounts as na
    session, form = await mutation(request, permission='approve_finance')
    await run_in_threadpool(invoke, na.review_batch, batch_id, form.get('decision'), session['user_id'], form.get('reason'))
    return RedirectResponse('/finance/noura/daily-profit', status_code=303)
