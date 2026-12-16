import datetime as dt
from app import finance_supplier_statement as fss

OWNER={'id':1,'name':'آفاق طويق'}
PARTY={'id':2,'name':'مورد تجريبي'}
NOW=dt.date(2026,12,16)
def entry(i,day,signed,kind='payable',phase='posting',created=None):
    return dict(id=i,document_id=i,phase=phase,side='payable',signed_minor=signed,created_at=created,
                owner_id=1,counterparty_id=2,currency='SAR',document_date=day,kind=kind,invoice_ref='',customs_ref='',source_ref='اختبار')
def draft(i,day,minor,kind='expense',role='detail'):
    return dict(id=i,owner_id=1,counterparty_id=2,currency='SAR',kind=kind,status='draft',amount_minor=minor,document_date=day,
                invoice_ref='',customs_ref='',source_ref='اختبار',source_role=role)

def test_payables_drafts_and_payments_are_separate():
    old=dt.date(2026,10,1)
    period=dt.date(2026,11,10)
    later=dt.date(2026,12,2)
    s=fss.project(OWNER,PARTY,'SAR',[entry(1,old,100000),entry(2,period,50000,'expense'),
                                   entry(3,later,-40000,'payment')],
                  [draft(4,period,19274968),draft(5,later,10000,'payment'),draft(6,period,9999,role='summary')],
                  '2026-11-01','2026-11-30',NOW)
    assert s['opening']==100000 and s['closing']==150000
    assert s['posted_today']==110000
    assert s['provisional_close']==19424968
    assert s['provisional_today']==19374968
    assert len(s['excluded'])==1
    assert s['later'][0]['signed']==-40000
    assert fss.path(s)=='/finance/supplier-statement/1/2/SAR/2026-11-01/2026-11-30.pdf'

def test_draft_only_and_reversal():
    d=dt.date(2026,12,1)
    s=fss.project(OWNER,PARTY,'SAR',[],[draft(235,d,19274968)],today=NOW)
    assert s['closing']==0 and s['provisional_today']==19274968
    assert s['start']==d and s['end']==NOW
    assert '192749.68' in fss.summary(s) and 'مبدئي' in fss.summary(s)
    rev=entry(2,d,-500,'expense','reversal',dt.datetime(2026,12,10,10,tzinfo=dt.timezone.utc))
    s=fss.project(OWNER,PARTY,'SAR',[entry(1,d,500,'expense'),rev],[],'2026-12-01','2026-12-05',NOW)
    assert s['closing']==500 and s['posted_today']==0

def test_pdf_report_has_valid_bytes():
    s=fss.project(OWNER,PARTY,'SAR',[],[draft(235,dt.date(2026,12,1),19274968)],today=NOW)
    assert fss.pdf(s).startswith(b'%PDF-')
