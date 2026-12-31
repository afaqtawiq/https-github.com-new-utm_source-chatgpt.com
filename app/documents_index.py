"""One clear index of the work documents (owner, 31 Dec 2026: «المستندات غير مرتبة وغير واضحة»).

Documents live in three places: the company archive, the shipment files and the team inbox. This page shows them together,
each under its company or bill of lading, with a readable Arabic name (type — owner — number) instead of the file name it
arrived with, and lists apart the inbox files that are filed nowhere. Read-only: nothing is renamed, moved or deleted.
"""
import html
import json
import re
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, Response

from app.storage import db, utcnow

router = APIRouter()
KINDS = {'shipping_document': 'مستند شحن', 'commercial_invoice': 'فاتورة', 'customs_declaration': 'بيان جمركي',
         'statement': 'كشف حساب', 'container_return': 'إرجاع حاوية', 'rate_table': 'جدول أسعار'}
BILL_NAME = re.compile(r'(?:^|[\s_-])B/?L(?:[\s_-]|$)', re.I)


def kind_label(kind, filename=''):
    from app import client_documents, payment_papers
    paid = re.fullmatch(r'payment_(\w+)_(\w+)', str(kind or ''))
    if paid:
        side = 'إيصال سداد' if paid[2] == 'receipt' else 'فاتورة'
        return f'{side} {payment_papers.LABEL.get(paid[1], "")}'.strip()
    name = re.sub(r'\.[A-Za-z0-9]{2,5}$', '', str(filename or ''))
    if BILL_NAME.search(name):
        return 'بوليصة شحن'
    guess = client_documents.type_of(name.replace('-', ' ').replace('_', ' '))
    if guess != 'other':
        return client_documents.LABEL[guess]
    return KINDS.get(str(kind or ''), 'مستند غير مصنف')


def _fields(raw):
    try:
        value = json.loads(raw or '{}')
        return value if isinstance(value, dict) else {}
    except ValueError:
        return {}


def _join(*parts):
    return ' — '.join(str(p).strip() for p in parts if str(p or '').strip())


def collect():
    """Metadata only; the file bytes are read when one document is opened."""
    from app import client_documents, shipment_files, staff_documents
    client_documents.init()
    shipment_files.init()
    staff_documents.init()
    with db() as c:
        archive = c.execute('''SELECT DISTINCT ON (d.company_key,d.doc_type) d.id,d.company,d.company_key,d.title,d.filename,d.expires_on,
            d.note,d.created_at,COUNT(*) OVER (PARTITION BY d.company_key,d.doc_type) copies,
            EXISTS(SELECT 1 FROM client_document_intake i WHERE i.archive_id=d.id AND i.status='archived') verified
            FROM client_documents d ORDER BY d.company_key,d.doc_type,verified DESC,d.id DESC''').fetchall()
        shipments = c.execute('''SELECT d.id,d.bill_no,d.filename,d.kind,d.created_at,f.customer,f.declaration_no
            FROM shipment_file_docs d LEFT JOIN shipment_files f ON f.bill_no=d.bill_no ORDER BY d.id DESC''').fetchall()
        # Hashes recorded at upload; a file from before that is hashed once here.
        inbox = c.execute("""WITH s AS (SELECT d.id,d.filename,d.fields,d.sender,d.created_at,
                COALESCE(h.sha,encode(sha256(d.data),'hex')) sha
                FROM staff_documents d LEFT JOIN staff_document_sha h ON h.document_id=d.id
                WHERE LEFT(d.sender,19) <> 'office:agriculture:'),
            u AS (SELECT DISTINCT ON (sha) *,COUNT(*) OVER (PARTITION BY sha) copies FROM s ORDER BY sha,(filename='') ,id DESC)
            SELECT * FROM u WHERE NOT EXISTS(SELECT 1 FROM client_documents k WHERE k.sha256=u.sha)
                AND NOT EXISTS(SELECT 1 FROM shipment_file_docs k WHERE k.sha=u.sha) ORDER BY id DESC""").fetchall()
    return archive, shipments, inbox


def _row(url, title, detail, badge=''):
    e = html.escape
    return (f'<li data-t="{e((title + " " + detail).casefold())}"><a href="{url}" target="_blank">{e(title)}</a>{badge}'
            f'<div class="muted">{e(detail)}</div></li>')


def _day(value):
    from app.shipment_files import RIYADH
    return value.astimezone(RIYADH).strftime('%d/%m/%Y')


def _groups(groups):
    return ''.join(f'<details class="card" open><summary>{html.escape(name)} <span class="muted">({len(rows)})</span></summary>'
                   f'<ul>{"".join(rows)}</ul></details>' for name, rows in groups.items())


def render(archive, shipments, inbox):
    today = utcnow().date()
    companies, bills, loose, expired = {}, {}, [], 0
    for r in archive:
        number = re.search(r'الرقم:\s*([^|]+)', r['note'] or '')
        number = number[1].strip() if number and number[1].strip() != '-' else ''
        badge = ''
        if r['expires_on'] and r['expires_on'] < today:
            badge, expired = ' <b class="bad">منتهي</b>', expired + 1
        elif not r['verified']:
            badge = ' <b class="warn">لم يُراجع</b>'
        detail = _join(f'ينتهي {r["expires_on"]}' if r['expires_on'] else '', f'حُفظ {_day(r["created_at"])}',
                       f'{r["copies"]} نسخ' if r['copies'] > 1 else '', r['filename'])
        companies.setdefault(r['company_key'], (r['company'], []))[1].append(
            _row(f'/office/docs/{r["id"]}', _join(r['title'], r['company'], number), detail, badge))
    for r in shipments:
        bills.setdefault(_join(r['customer'] or 'عميل غير مسجل', r['bill_no'], f'بيان {r["declaration_no"]}' if r['declaration_no'] else ''), []).append(
            _row(f'/office/documents/shipment/{r["id"]}', _join(kind_label(r['kind'], r['filename']), r['customer'], r['bill_no']),
                 _join(f'حُفظ {_day(r["created_at"])}', r['filename'])))
    for r in inbox:
        f = _fields(r['fields'])
        loose.append(_row(f'/office/documents/inbox/{r["id"]}',
                          _join(kind_label(f.get('document_kind'), r['filename']), f.get('consignee'), f.get('bill_no')),
                          _join(f'رقم الاستلام {r["id"]}', 'رُفع من المكتب' if r['sender'].startswith('office:') else 'وصل على واتساب',
                                _day(r['created_at']), f'مكرر {r["copies"]} مرات' if r['copies'] > 1 else '', r['filename'] or 'بدون اسم')))
    kpis = ''.join(f'<div class="card kpi"><span>{label}</span><b>{n}</b></div>' for label, n in (
        ('شركات', len(companies)), ('ملفات شحنات', len(bills)), ('بانتظار الترتيب', len(loose)), ('مستندات منتهية', expired)))
    empty = '<p class="muted">لا يوجد.</p>'
    return ('<style>summary{cursor:pointer;font-weight:bold}ul{list-style:none;padding:0;margin:8px 0}li{padding:8px 0;border-bottom:1px solid #1d3a4f}'
            'li a{overflow-wrap:anywhere}.muted{overflow-wrap:anywhere}.card{margin-bottom:10px}.card.kpi{padding:12px 16px}.bad{color:#ff8a8a}.warn{color:#ffd166}'
            '#q{width:100%;box-sizing:border-box;padding:12px;margin:14px 0;border-radius:10px;border:1px solid #28475d;background:#0b1c29;color:#eef6fb;font-size:16px}</style>'
            '<p><a href="/office/archive">← سلمى، أمينة المستندات</a></p><h1>📁 فهرس المستندات</h1>'
            f'<div class="grid">{kpis}</div>'
            '<input id="q" type="search" aria-label="بحث في المستندات" placeholder="ابحث باسم الشركة أو نوع المستند أو رقم البوليصة">'
            f'<h2>بانتظار الترتيب</h2><p class="muted">ملفات وصلت ولم تُحفظ تحت شركة أو شحنة.</p>'
            + (_groups({'ملفات غير مرتبة': loose}) if loose else empty)
            + '<h2>الشركات</h2>' + (''.join(_groups({name: rows}) for name, rows in companies.values()) or empty)
            + '<h2>الشحنات</h2>' + (_groups(bills) or empty)
            + '''<script>q.oninput=()=>{const w=q.value.toLowerCase().trim().split(/\\s+/);document.querySelectorAll('li[data-t]').forEach(l=>{
l.hidden=!w.every(x=>l.dataset.t.includes(x))});document.querySelectorAll('details').forEach(d=>{d.hidden=!d.querySelector('li:not([hidden])')})}</script>''')


@router.get('/office/documents', response_class=HTMLResponse)
def documents_page(request: Request):
    from app.virtual_office import _admin, _page
    _admin(request)
    page = _page('فهرس المستندات', render(*collect()))
    page.headers['Cache-Control'] = 'no-store, private'
    return page


@router.get('/office/documents/{place}/{doc_id}')
def open_document(place: str, doc_id: int, request: Request):
    from app.virtual_office import _admin
    _admin(request)
    with db() as c:
        if place == 'shipment':
            row = c.execute('SELECT filename,mime,kind,bill_no,data FROM shipment_file_docs WHERE id=%s', (doc_id,)).fetchone()
        elif place == 'inbox':
            row = c.execute("""SELECT filename,mime,fields,data FROM staff_documents WHERE id=%s
                AND LEFT(sender,19) <> 'office:agriculture:'""", (doc_id,)).fetchone()
        else:
            row = None
    if not row:
        raise HTTPException(404, 'المستند غير موجود')
    data = bytes(row['data'])
    from app.staff_documents import kind_of
    kind, mime = kind_of(row['filename'], data)
    mime = mime if kind else 'application/octet-stream'
    f = _fields(row.get('fields'))
    name = _join(kind_label(row.get('kind') or f.get('document_kind'), row['filename']), row.get('bill_no') or f.get('bill_no') or doc_id)
    suffix = {'application/pdf': '.pdf', 'image/jpeg': '.jpg', 'image/png': '.png', 'image/webp': '.webp'}.get(mime)
    if not suffix:
        found = re.search(r'\.[A-Za-z0-9]{2,5}$', row['filename'] or '')
        suffix = found[0] if found else ''
    where = 'inline' if mime == 'application/pdf' or mime.startswith('image/') else 'attachment'
    return Response(data, media_type=mime, headers={
        'Content-Disposition': f"{where}; filename*=UTF-8''" + quote(re.sub(r'[/\\\r\n]', '-', name) + suffix, safe=''),
        'Cache-Control': 'no-store, private', 'X-Content-Type-Options': 'nosniff'})
