"""Faisal creates a whole FASAH import declaration on the work computer (owner, 16 Dec 2026: «برمج فيصل واعطه مهارات
إدخال البيانات، مافي شي يرجع فيه لأحد»).

From Faisal's entry sheet the work computer opens a NEW import declaration and fills page 1 (customs office, import
declaration, bank collection, Saudi Arabia, the importer's newest broker authorization), saves the transport step as it
is, adds the invoice (type, number, currency, total, the exporter as registered in FASAH), enters the items from the SABER
shipment certificate and archives the documents where they belong: the commercial invoice on its invoice row («فاتورة»)
and the bill of lading — or, for a land shipment, the export declaration in its place — on page 1 («بوليصة شحن»). The
SABER certificate is not uploaded (owner's rule). Everything stays a draft: «تقديم» is never clicked and nothing is paid.
"""
import base64
import re

from app import fasah_items
from app import saber_certificate as sc

PORTS = {  # FASAH customs codes the team uses (owner-checked 16 Dec 2026)
    'البطحاء': '31', 'الملك عبد الله': '75', 'الملك عبدالله': '75', 'رابغ': '96',
}
INVOICE_TYPES = ('X-FACTORY', 'FOB', 'C&I', 'C&F', 'CIF')
UNSAFE = r'[_\'`$;<>\[\]{}|^~]'


def _fold(text):
    return re.sub(r'\s+', '', str(text or '')).casefold()


def _pdf_text(data):
    try:
        return '\n'.join(sc.pdf_pages(data, max_pages=4, max_mb=40))
    except Exception:
        return ''


def recent_pdfs(hours=72):
    from app import staff_documents
    from app.storage import db
    staff_documents.init()
    with db() as c:
        rows = c.execute(f"""SELECT id, filename, data FROM staff_documents WHERE created_at > NOW() - INTERVAL '{int(hours)} hours'
            ORDER BY id DESC LIMIT 60""").fetchall()
    return [(r['id'], r['filename'], bytes(r['data'])) for r in rows if bytes(r['data']).startswith(b'%PDF')]


def find_document(docs, must, exclude_saber=True):
    """The newest PDF whose text contains every string in `must` (spaces ignored)."""
    keys = [_fold(m) for m in must if str(m or '').strip()]
    for _id, name, data in docs:
        text = _fold(_pdf_text(data))
        if not text or (exclude_saber and sc.is_saber(_pdf_text(data))):
            continue
        if all(k in text for k in keys):
            return name, data
    return '', b''


def short_name(prefix, ref):
    ref = re.sub(r'[^A-Za-z0-9-]', '', str(ref or ''))
    return (prefix + '_' + ref)[:21] + '.pdf'


def _doc(doc_id):
    """A team document by its #number (from team_documents): (name, PDF bytes) or ('', b'')."""
    from app import staff_documents
    digits = re.sub(r'\D', '', str(doc_id or ''))
    row = staff_documents.by_id(digits) if digits else None
    data = bytes(row['data']) if row else b''
    return ((row['filename'] or ('#' + digits)), data) if data.startswith(b'%PDF') else ('', b'')


def plan(a):
    """Validate Faisal's entry sheet. Returns (params, None) or (None, the missing things in Arabic)."""
    missing = []
    port = str(a.get('customs') or '').strip()
    code = re.sub(r'\D', '', port) or next((v for k, v in PORTS.items() if k in port), '')
    if not code:
        missing.append('رمز الجمرك (مثل 75 لميناء الملك عبد الله)')
    importer = re.sub(r'\s+', ' ', str(a.get('importer') or '')).strip()
    if not importer:
        missing.append('اسم المستورد بالعربي كما في التفويض')
    inv_type = str(a.get('invoice_type') or 'CIF').upper().replace(' ', '')
    if inv_type not in INVOICE_TYPES:
        missing.append('نوع الفاتورة (' + ' / '.join(INVOICE_TYPES) + ')')
    number = str(a.get('invoice_number') or '').strip()
    total = re.sub(r'[^\d.]', '', str(a.get('invoice_total') or ''))
    currency = re.sub(r'[^A-Za-z]', '', str(a.get('currency') or '')).upper()[:3]
    exporter = str(a.get('exporter') or '').strip()
    for label, value in (('رقم الفاتورة', number), ('إجمالي الفاتورة', total), ('العملة (رمز من 3 حروف)', currency),
                         ('الشركة المصدّرة كما هي مسجلة في فسح', exporter)):
        if not value:
            missing.append(label)
    if missing:
        return None, 'ناقص في ورقة الإدخال: ' + '، '.join(missing)
    auth = re.sub(r'\D', '', str(a.get('authorization') or ''))
    return {'customs': code, 'importer': importer, 'auth': auth,
            'invoice': {'type': inv_type, 'number': number[:40], 'total': total, 'currency': currency,
                        'exporter': exporter[:120]}}, None


def _number(value):
    text = str(value or '').translate(str.maketrans('٠١٢٣٤٥٦٧٨٩٫٬', '0123456789.,')).replace(',', '')
    m = re.search(r'\d+(?:\.\d+)?', text)
    return float(m.group(0)) if m else 0.0


def exempt_item(a, desc):
    """None when the goods need SABER. Else (items, error): the single invoice item of office-exempt goods
    (owner, 21 Dec 2026: charcoal is cleared without SABER — the items come from the invoice)."""
    from app import saber_exemptions
    hs = re.sub(r'\D', '', str(a.get('hs') or ''))
    if not saber_exemptions.match(' '.join([desc, str(a.get('goods') or ''), hs])):
        return None
    qty, value, gross = _number(a.get('quantity') or a.get('packages')), _number(a.get('goods_value')), _number(a.get('gross'))
    origin = str(a.get('origin') or '').strip()
    missing = [label for label, v in (('البند hs (12 رقم)', len(hs) >= 6), ('الكمية quantity', qty), ('قيمة البضاعة goods_value', value),
                                      ('الوزن القائم gross', gross), ('بلد المنشأ origin', origin), ('الوصف description', desc)) if not v]
    if missing:
        return [], 'البضاعة مستثناة من سابر — الأصناف من الفاتورة، لكن ناقص: ' + '، '.join(missing)
    hs = hs.ljust(12, '0')[:12]
    return [{'o': origin[:40], 'h': hs, 'd': desc, 'q': int(qty), 'v': value, 'g': gross,
             'c': int(_number(a.get('packages')) or qty), 'i': 0, 'model': ''}], ''


def start(a, actor=''):
    """Faisal's tool: entry sheet → items from SABER → documents → one work-computer task. Returns the message."""
    from app import agent_runner
    params, err = plan(a)
    if err:
        return err
    inv = params['invoice']
    lines = [f'🧾 ورقة الإدخال: جمرك {params["customs"]} | {params["importer"]}'
             + (f' | تفويض {params["auth"]}' if params['auth'] else ' | التفويض: الأحدث')
             + f' | فاتورة {inv["number"]} {inv["type"]} {inv["total"]} {inv["currency"]} | المصدّر: {inv["exporter"]}']
    desc = re.sub(UNSAFE, '', str(a.get('description') or ''))[:300]
    exempt = exempt_item(a, desc)
    if exempt:  # office-approved SABER exception (e.g. charcoal): one item from the invoice, no SABER at all
        items, err = exempt
        if err:
            return lines[0] + '\n' + err
        cert_no = ''
        lines.append(f"📦 «{items[0]['d']}» مستثنى من سابر (قرار المكتب) — صنف من الفاتورة: البند {items[0]['h']}، الكمية "
                     f"{items[0]['q']:,}، القيمة {items[0]['v']:,.2f}، الوزن القائم {items[0]['g']:,} كجم، المنشأ {items[0]['o']}")
    else:
        fname, data = _doc(a.get('saber_doc'))
        if not data:
            fname, data = fasah_items.find_certificate(a.get('saber_name') or '')
        if not data:
            return lines[0] + '\nما لقيت شهادة إرسالية سابر (PDF) في آخر 3 أيام — أرسلها على واتساب الوكيل أو ارفعها ثم أعد الطلب.'
        items, notes = fasah_items.build(data, desc, a.get('gross'), a.get('packages'))
        if not items:
            return lines[0] + '\nما قدرت أطلع أصناف من شهادة سابر: ' + ' '.join(notes)
        cert_no = sc.parse(sc.pdf_pages(data, max_pages=3, max_mb=40)).get('number') or ''
        lines.append(fasah_items.summary(items, cert_no))
        lines += ['⚠️ ' + n for n in notes]
    storage = str(a.get('storage') or 'جدة').strip()
    params.update({'items': items, 'saber': cert_no, 'desc': desc,
                   'storage': fasah_items.STORAGE.get(storage, storage if storage.startswith('https://www.google.com/maps/') else fasah_items.STORAGE['جدة'])})
    # documents to archive
    docs = recent_pdfs()
    attachments = []
    name, pdf = _doc(a.get('invoice_doc'))
    if not pdf:
        name, pdf = find_document(docs, [inv['number']])
    if pdf:
        attachments.append({'where': 'invoice', 'type': 'فاتورة', 'number': re.sub(r'[^A-Za-z0-9]', '', inv['number'])[:20],
                            'notes': 'الفاتورة التجارية', 'name': short_name('inv', inv['number']),
                            'b64': base64.b64encode(pdf).decode()})
    else:
        lines.append('⚠️ ما لقيت الفاتورة التجارية (PDF فيه رقم الفاتورة) — البيان يكمل بدون أرشفتها.')
    bol = str(a.get('bill_of_lading') or '').strip()
    bill_name, bill_pdf = _doc(a.get('bill_doc'))
    if bol or bill_pdf:
        name, pdf = (bill_name, bill_pdf) if bill_pdf else find_document(docs, [bol])
        bol = bol or str(a.get('bill_doc'))
        if pdf:
            attachments.append({'where': 'page1', 'type': 'بوليصة شحن', 'number': re.sub(r'[^A-Za-z0-9]', '', bol)[-11:],
                                'notes': ('البوليصة / بيان التصدير ' + bol)[:120], 'name': short_name('bl', bol),
                                'b64': base64.b64encode(pdf).decode()})
        else:
            lines.append(f'⚠️ ما لقيت مستند البوليصة/بيان التصدير ({bol}) — البيان يكمل بدون أرشفتها.')
    params['attachments'] = attachments
    tid, err = agent_runner.create_task('fasah_declaration', params, actor or 'فيصل')
    if not tid:
        return '\n'.join(lines) + '\n' + (err or 'تعذر إنشاء مهمة جهاز العمل.')
    return ('\n'.join(lines) + f'\n🖥 مهمة جهاز العمل #{tid}: يفتح فسح (سجّل دخولك بنفسك إذا طلب)، ينشئ بيان استيراد جديد، يعبّي الصفحة '
            'الأولى والفاتورة، يدخل الأصناف من سابر، ويؤرشف الفاتورة على سطرها والبوليصة في الصفحة الأولى. يبقى مسودة — لا يضغط «تقديم».')


def classify(data):
    """What a shipment PDF is, from its own text (WhatsApp files arrive without a name)."""
    if not data.startswith(b'%PDF'):
        return 'صورة/ملف غير PDF'
    text = _pdf_text(data)
    low = text.casefold()
    if not text.strip():
        return 'PDF ممسوح (اقرأه بالسؤال)'
    if sc.is_saber(text):
        return 'شهادة سابر'
    if 'bill of lading' in low or 'بوليصة' in text:
        return 'بوليصة شحن'
    if 'customs declaration' in low or 'بيان جمركي' in text:
        return 'بيان جمركي/تصدير'
    if 'invoice' in low or 'فاتورة' in text:
        return 'فاتورة'
    if 'packing' in low:
        return 'قائمة تعبئة'
    if 'certificate of origin' in low or 'شهادة منشأ' in text:
        return 'شهادة منشأ'
    return 'أخرى'


def team_documents_text(hours=72):
    from app import staff_documents
    rows = staff_documents.recent_all(hours)
    if not rows:
        return 'ما وصل أي ملف للفريق في آخر 3 أيام.'
    out = ['📂 ملفات الفريق (آخر 3 أيام) — اقرأ أي ملف بـ ask_document ورقمه doc_id:']
    for r in rows:
        data = bytes(r['data'])
        when = r['created_at'].strftime('%d/%m %H:%M') if r.get('created_at') else ''
        out.append(f"#{r['id']} | {classify(data)} | {r['filename'] or 'بدون اسم'} | {len(data) // 1024}KB | {when}")
    return '\n'.join(out)
