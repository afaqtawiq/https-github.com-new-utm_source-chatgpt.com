"""Authenticated, immutable PDF and Excel files from only the approved Noura register.
No journal mutation, inferred zero balance, currency conversion, or external links.
"""
from datetime import date
from decimal import Decimal
from io import BytesIO
import hashlib
import os
import re
import uuid
from app import finance_core as core, noura_accounts as na, noura_confirmed as nc
from app.storage import db

BASE='/finance/noura/confirmed-exports'
MIMES={'pdf':'application/pdf','xlsx':'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'}
SIDES={'receivable':'لنا','payable':'علينا'}
KINDS={'checkpoint':'رصيد معتمد','increase':'زيادة / مطالبة أو التزام','decrease':'تخفيض / قبض أو سداد'}
NOTICE='الأرصدة المعتمدة فقط؛ غير المسجل غير معلوم. لا تجمع مع السجل الرسمي أو الكشوف غير المعتمدة. العملات منفصلة.'
MAX_BYTES=20*1024*1024


def report(rows, as_of, party=''):
    if not isinstance(as_of,date):
        raise ValueError('تاريخ الكشف غير صالح')
    rows=[dict(r) for r in rows if r['day']<=as_of]
    hint=' '.join(str(party or '').split()).casefold()
    if hint:
        candidates={r['party_id']:r['party_name'] for r in rows}
        matches=[i for i,n in candidates.items() if ' '.join(n.split()).casefold()==hint]
        if not matches:
            matches=[i for i,n in candidates.items() if hint in ' '.join(n.split()).casefold()]
        if len(matches)!=1:
            raise ValueError('لا يوجد حساب معتمد مطابق بهذا الاسم أو الاسم غير محدد؛ اختر الجهة بدقة من دفتر نورة')
        rows=[r for r in rows if r['party_id']==matches[0]]
        party=candidates[matches[0]]
    else:
        party=''
    accounts=nc.project(rows,as_of)
    totals={}
    for a in accounts:
        t=totals.setdefault((a['owner_id'],a['currency']),dict(owner=a['owner_name'],currency=a['currency'],
            receivable=0,payable=0,credit=0,advance=0))
        t[a['side']]+=max(a['balance_minor'],0)
        t['credit' if a['side']=='receivable' else 'advance']+=max(-a['balance_minor'],0)
    current={nc.key_of(a):a for a in accounts}
    for r in rows:
        a=current.get(nc.key_of(r))
        r['active']=bool(a and (r['id']==a['id'] or (r['kind']!='checkpoint' and
            (r['day']>a['checkpoint_day'] or (r['day']==a['checkpoint_day'] and r.get('after_checkpoint_id')==a['id'] and r['id']>a['id'])))))
    return dict(as_of=as_of,party=party,accounts=accounts,totals=list(totals.values()),
                rows=sorted(rows,key=lambda r:(r['owner_name'],r['party_name'],r['currency'],r['side'],r['day'],r['id'])))


def read(party=''):
    if not na.enabled():
        raise ValueError('حسابات نورة الجديدة غير مفعلة')
    day=na.today()
    with db() as c:
        c.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        rows=nc.read_rows(c)
    return report(rows,day,party)


def money(n,cur):
    return f'{Decimal(core.display_minor(n,cur)):,f} {cur}'


def summary(data):
    lines=[f"كشف الأرصدة المعتمدة — {data['party'] or 'جميع الشركات'} حتى {data['as_of']}"]
    for t in data['totals']:
        f=lambda k:money(t[k],t['currency'])
        lines.append(f"{t['owner']} | لنا {f('receivable')} | علينا {f('payable')} | لصالح العملاء {f('credit')} | مقدم للموردين {f('advance')}")
    if not data['accounts']:
        lines.append('لا توجد أرصدة معتمدة؛ الرصيد غير معلوم وليس صفراً.')
    lines.append(NOTICE)
    return '\n'.join(lines)


def pdf(data):
    from app.finance_monthly_pdf import Report
    from app.finance_pdf_table import table
    rep=Report('كشف الأرصدة المعتمدة — نورة',f"آفاق طويق | {data['party'] or 'جميع الشركات'} | حتى {data['as_of']}")
    rep.line(NOTICE,size=10)
    rep.line('الإجماليات حسب صاحب الحساب والعملة',bold=True,size=13)
    for t in data['totals']:
        f=lambda k:money(t[k],t['currency'])
        rep.line(t['owner']+' | '+t['currency'],bold=True)
        rep.line(f"لنا: {f('receivable')} | علينا: {f('payable')}",bold=True,size=11)
        rep.line(f"رصيد لصالح العملاء: {f('credit')} | مقدم للموردين: {f('advance')}",size=9)
    if not data['accounts']:
        rep.line('لا توجد أرصدة معتمدة؛ الرصيد غير معلوم وليس صفراً.',bold=True)
    groups={}
    for a in data['accounts']:
        groups.setdefault((a['owner_name'],a['currency'],a['side']),[]).append(a)
    for (owner,cur,side),accounts in groups.items():
        rep.rule();rep.line(f"{owner} | {SIDES[side]} | {cur}",bold=True,size=12)
        for start in range(0,len(accounts),10):
            subset=accounts[start:start+10]
            table(rep,['الشركة','تاريخ الكشف','رصيد الكشف','زيادات','تخفيضات','الرصيد الحالي'],
                [[a['party_name'],str(a['checkpoint_day']),*[core.display_minor(a[k],cur) for k in
                   ('checkpoint_minor','increases','decreases','balance_minor')]] for a in subset],
                   [.26,.15,.15,.14,.14,.16],size=8.5)
    rep.rule();rep.line('سجل الحركات والمراجع المعتمدة',bold=True,size=13)
    rep.line('السجل يحتفظ بالكشوف السابقة؛ الرصيد الحالي يحتسب آخر كشف معتمد والحركات اللاحقة غير المشمولة فقط.',size=9)
    for r in data['rows']:
        rep.ensure(98)
        rep.line(f"#{r['id']} | {r['day']} | {r['owner_name']} / {r['party_name']} | {SIDES[r['side']]}",bold=True,size=10)
        rep.line(f"{KINDS[r['kind']]}: {money(r['amount_minor'],r['currency'])} | "+('ضمن الرصيد الحالي' if r['active'] else 'سجل سابق للمراجعة'),size=10)
        rep.line(f"المرجع: {r['reference']}"+(f" | البيان: {r['declaration']}" if r.get('declaration') else ''),size=9)
        if r.get('official_document_id'):
            rep.line(f"القيد الرسمي المرتبط: #{r['official_document_id']}",size=9)
        if r.get('source_note'):
            rep.line('الدليل: '+r['source_note'],size=9)
        rep.rule()
    return rep.finish()


def xlsx(data):
    from openpyxl import Workbook
    from openpyxl.styles import Font,PatternFill,Alignment,Border,Side
    from openpyxl.utils import get_column_letter
    wb=Workbook()
    wb.remove(wb.active)
    def number(n,cur):
        return Decimal(core.display_minor(n,cur))
    def sheet(name,title,headers,widths,items,moneycols=(),currencycol=None):
        ws=wb.create_sheet(name)
        ws.sheet_view.rightToLeft=True
        ws.merge_cells(start_row=1,start_column=1,end_row=1,end_column=len(headers))
        ws['A1']=title
        ws['A1'].font=Font(bold=True,color='FFFFFF',size=16)
        ws['A1'].fill=PatternFill('solid',fgColor='005968')
        ws['A1'].alignment=Alignment(horizontal='right',vertical='center')
        ws.row_dimensions[1].height=33
        ws.merge_cells(start_row=2,start_column=1,end_row=2,end_column=len(headers))
        ws['A2']=NOTICE
        ws['A2'].font=Font(color='314C52',size=10)
        ws['A2'].alignment=Alignment(wrap_text=True,horizontal='right',vertical='center')
        ws.row_dimensions[2].height=31
        ws.append(headers)
        ws.row_dimensions[3].height=27
        for cell in ws[3]:
            cell.fill=PatternFill('solid',fgColor='147D83')
            cell.font=Font(bold=True,color='FFFFFF')
            cell.alignment=Alignment(wrap_text=True,vertical='center',horizontal='right')
        for off,values in enumerate(items,4):
            for col,value in enumerate(values,1):
                cell=ws.cell(off,col,value)
                if isinstance(value,str):
                    cell.data_type='s'  # source names/refs may not execute Excel formulas
                cell.alignment=Alignment(vertical='center',wrap_text=col not in moneycols and not isinstance(value,(int,Decimal,date)),horizontal='right')
                if off%2==0:
                    cell.fill=PatternFill('solid',fgColor='EAF4F4')
                if col in moneycols:
                    cur=values[currencycol-1]
                    decimals=core.CURRENCIES[cur]
                    cell.number_format='#,##0'+('.'+'0'*decimals if decimals else '')+';[Red](#,##0'+('.'+'0'*decimals if decimals else '')+')'
                if isinstance(value,date):
                    cell.number_format='yyyy-mm-dd'
            ws.row_dimensions[off].height=30 if name!='الحركات' else 45
        for i,width in enumerate(widths,1): ws.column_dimensions[get_column_letter(i)].width=width
        ws.freeze_panes='A4'
        ws.auto_filter.ref=f"A3:{get_column_letter(len(headers))}{max(ws.max_row,3)}"
        ws.sheet_properties.pageSetUpPr.fitToPage=True
        ws.print_title_rows='1:3'
        ws.sheet_view.showGridLines=False
        return ws
    title=f"كشف نورة المعتمد | {data['party'] or 'جميع الشركات'} | {data['as_of']}"
    sheet('الإجماليات',title,['صاحب الحساب','العملة','لنا','علينا','رصيد لصالح العملاء','مقدم للموردين'],
          [32,13,20,20,25,25],
          [[t['owner'],t['currency'],*[number(t[k],t['currency']) for k in ('receivable','payable','credit','advance')]]
            for t in data['totals']],(3,4,5,6),2)
    sheet('الأرصدة',title,['صاحب الحساب','الشركة','الذمة','العملة','تاريخ الكشف','رصيد الكشف المعتمد','زيادات','تخفيضات','الرصيد الحالي'],
          [28,36,13,12,18,22,20,20,22],
          [[a['owner_name'],a['party_name'],SIDES[a['side']],a['currency'],a['checkpoint_day'],
            *[number(a[k],a['currency']) for k in ('checkpoint_minor','increases','decreases','balance_minor')]] for a in data['accounts']],
          (6,7,8,9),4)
    sheet('الحركات',title,['رقم الحركة','صاحب الحساب','الشركة','الذمة','العملة','التاريخ','النوع','المبلغ','الحالة','المرجع','البيان','القيد المرتبط','الدليل'],
          [13,25,35,13,12,16,25,20,23,36,18,16,66],
          [[r['id'],r['owner_name'],r['party_name'],SIDES[r['side']],r['currency'],r['day'],KINDS[r['kind']],
             number(r['amount_minor'],r['currency']),'ضمن الرصيد الحالي' if r['active'] else 'سجل سابق',
             r['reference'],r.get('declaration') or '',r.get('official_document_id') or '',r.get('source_note') or ''] for r in data['rows']],
          (8,),5)
    if not data['accounts']:
        wb['الإجماليات']['A4']='لا توجد أرصدة معتمدة؛ الرصيد غير معلوم وليس صفراً.'
    out=BytesIO();wb.save(out);return out.getvalue()


def filename(as_of,kind):
    return f"Noura-Confirmed-Balances-{as_of}.{kind}"


def build(data):
    assets={'pdf':pdf(data),'xlsx':xlsx(data)}
    if any(not content or len(content)>MAX_BYTES for content in assets.values()):
        raise ValueError('حجم أحد الكشفين يتجاوز الحد المسموح')
    return assets


def init(c):
    c.execute("""CREATE TABLE IF NOT EXISTS noura_confirmed_exports(
        id TEXT PRIMARY KEY, as_of DATE NOT NULL, party TEXT NOT NULL,
        pdf BYTEA NOT NULL, xlsx BYTEA NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT NOW())""")
    c.execute("""CREATE TABLE IF NOT EXISTS noura_confirmed_export_deliveries(
        export_id TEXT NOT NULL REFERENCES noura_confirmed_exports(id),
        format TEXT NOT NULL CHECK(format IN ('pdf','xlsx')), status TEXT NOT NULL,
        updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), PRIMARY KEY(export_id,format))""")


def save(data,assets):
    token=uuid.uuid4().hex
    with db() as c:
        c.execute('SELECT pg_advisory_xact_lock(20261217,951)')
        init(c)
        c.execute('INSERT INTO noura_confirmed_exports(id,as_of,party,pdf,xlsx) VALUES(%s,%s,%s,%s,%s)',
                   (token,data['as_of'],data['party'],assets['pdf'],assets['xlsx']))
    return token


def get(token,kind):
    if not re.fullmatch(r'[a-f0-9]{32}',str(token)) or kind not in MIMES:
        return None
    with db() as c:
        if not c.execute("SELECT to_regclass('noura_confirmed_exports') t").fetchone()['t']:
            return None
        row=c.execute('SELECT as_of,'+kind+' AS content FROM noura_confirmed_exports WHERE id=%s',(token,)).fetchone()
    return (filename(row['as_of'],kind),bytes(row['content'])) if row else None


def owner_number(value):
    raw=str(value or '')
    if not re.fullmatch(r'[+0-9 ()-]+',raw):
        return ''
    n=re.sub(r'\D','',raw)
    if len(n)==10 and n.startswith('05'):
        n='966'+n[1:]
    if n.startswith('00'): n=n[2:]
    return n if re.fullmatch(r'[1-9][0-9]{8,14}',n) else ''


def verified_chat(chat):
    owner=owner_number(os.getenv('WHATSAPP_COMMAND_OWNER'))
    if not owner or not chat or len(chat)!=2 or owner_number(chat[0])!=owner or not chat[1]:
        return None
    return owner,str(chat[1])


def _reserve(token,kind):
    with db() as c:
        return bool(c.execute("""INSERT INTO noura_confirmed_export_deliveries(export_id,format,status)
                    VALUES(%s,%s,'sending') ON CONFLICT DO NOTHING RETURNING export_id""",(token,kind)).fetchone())


def _outcome(token,kind,status):
    with db() as c:
        c.execute('UPDATE noura_confirmed_export_deliveries SET status=%s,updated_at=NOW() WHERE export_id=%s AND format=%s',
                  (status,token,kind))


async def deliver(chat,token,data,assets):
    from app import zernio_whatsapp as z
    target=verified_chat(chat)
    if not target:
        return {k:'no_chat' for k in MIMES}
    recipient,cid=target
    result={}
    for kind in MIMES:
        if not _reserve(token,kind):
            result[kind]='already';continue
        status='uncertain'
        try:
            def guard():
                if verified_chat(chat)!=target:
                    raise z.WhatsAppBlocked('المستلم الموثق تغير')
            key='wa-document-'+hashlib.sha256((token+':'+kind+':'+cid).encode()).hexdigest()
            sender=z.send_document if kind=='pdf' else z.send_spreadsheet
            with z.dispatch_guard(guard):
                receipt=await sender(recipient,assets[kind],filename(data['as_of'],kind),
                   'كشف نورة المعتمد — '+(data['party'] or 'جميع الشركات')+' — '+str(data['as_of']),
                   expected_account=z.account_id(),expected_conversation=cid,idempotency_key=key)
            code=receipt.get('status') if isinstance(receipt,dict) else None
            if code in ('accepted','sent','public_link_warning','partial'):
                status=code
        except z.WhatsAppBlocked:
            status='blocked'
        except Exception as exc:
            # No automatic resend following an uncertain receipt.
            print('NOURA_EXPORT_SEND',kind,type(exc).__name__,flush=True)
        _outcome(token,kind,status)
        result[kind]=status
    return result


STATUS={'accepted':'قبله مزود واتساب (لا يعني تأكيد التسليم)','sent':'أرسله مزود واتساب',
        'public_link_warning':'قبله المزود؛ أبلغ عن رابط مرفق لدى المزود (التسليم غير مؤكد)',
        'partial':'قبول جزئي؛ لا إعادة تلقائية','blocked':'تعذر الإرسال (الحساب أو نافذة المحادثة أو الملف)',
        'uncertain':'لم يصل تأكيد الإرسال؛ لا إعادة تلقائية', 'already':'سبقت محاولة الإرسال لهذا الملف',
        'no_chat':'محادثة المالك الخاصة غير متاحة؛ أرسل رسالة للوكيل ثم اطلب الكشف'}


def package(data,chat=None,send=True):
    from app.transport_desk import run_async
    assets=build(data)
    token=save(data,assets)
    lines=[f"📎 تحميل PDF: {BASE}/{token}.pdf",f"📎 تحميل Excel: {BASE}/{token}.xlsx"]
    if send:
        result={k:'no_chat' for k in MIMES}
        if verified_chat(chat):
            try:
                result=run_async(lambda:deliver(chat,token,data,assets),timeout=95) or {k:'uncertain' for k in MIMES}
            except Exception as exc:
                print('NOURA_EXPORT_DELIVERY',type(exc).__name__,flush=True)
                result={k:'uncertain' for k in MIMES}
        for kind,label in (('pdf','PDF'),('xlsx','Excel')):
            lines.append(f"واتساب {label}: {STATUS.get(result.get(kind),'لم يصل تأكيد الإرسال')}")
    return '\n'.join(lines)+'\n'+summary(data)
