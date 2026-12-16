"""Faisal enters the items of a FASAH declaration draft (owner, 16 Dec 2026: «أهّل فيصل لإدخال البيانات في فسح»).

The draft is open on the work computer at «الفواتير و الأصناف» with its invoice saved (the broker signs in himself).
From the SABER shipment certificate the items are built one per product certificate («الأصناف حسب شهادات سابر»): HS
code, model, quantity and value from the certificate's own invoice pages, origin from the product page. The work computer
uploads them 10 at a time with FASAH's «إضافة أصناف متعددة» Excel, links each to its SABER product, sets the storage
location and the item attestations, and saves each batch into the draft (a FASAH session ends after ~30 minutes: what is
saved stays). It never clicks «تقديم» and never pays.
"""
import re
from decimal import Decimal, ROUND_HALF_UP

from app import saber_certificate as sc

STORAGE = {  # warehouse location URLs FASAH accepts (a Google Maps place)
    'جدة': 'https://www.google.com/maps/place/21.5291073,39.1610619',
    'الرياض': 'https://www.google.com/maps/place/24.7135517,46.6752957',
    'الدمام': 'https://www.google.com/maps/place/26.4206828,50.0887943',
}


def _num(v):
    try:
        return Decimal(str(v).replace(',', '').strip())
    except Exception:
        return None


def _key(model):
    return re.sub(r'[\s_]+', '', str(model or '')).upper()


def origins(pages):
    """model key → country of origin (English, as on the product page)."""
    out = {}
    for page in pages:
        m = re.search(r'Moda?l Name\s+(.+?)(?:\s{2,}|\n)', page)
        o = re.search(r'Country of origin\s+([A-Za-z][A-Za-z ]+?)(?:\s{2,}|\n|$)', page)
        if m and o:
            out.setdefault(_key(sc.clean(m.group(1))), o.group(1).strip().upper())
    return out


def build(data, desc='', total_gross=None, total_cartons=None):
    """(items, notes) from a SABER shipment certificate PDF. Each item: o origin, h HS, d description, g gross kg,
    c packages, v value, q quantity, i index of its SABER product among the certificate's products of the same HS."""
    pages = sc.pdf_pages(data, max_pages=400, max_mb=40)
    if not pages or not sc.is_saber('\n'.join(pages[:3])):
        return [], ['الملف ليس شهادة إرسالية سابر مقروءة.']
    cert = sc.parse(pages)
    org = origins(pages)
    products = [p for p in cert['products'] if p.get('hs')]
    order = {}
    for p in products:  # cert order within each HS = the order FASAH lists the SABER products of that HS
        order.setdefault(p['hs'], []).append(_key(p['model']))
    items, notes = [], []
    for q in cert['quantities']:
        k = _key(q['model'])
        prod = next((p for p in products if _key(p['model']) == k), None) or \
            next((p for p in products if k and (_key(p['model']).startswith(k) or k.startswith(_key(p['model'])))), None)
        hs = q.get('hs') or (prod or {}).get('hs') or ''
        if prod and prod['hs'] != hs and prod['hs']:
            hs = prod['hs']
        keys = order.get(hs, [])
        pk = _key(prod['model']) if prod else k
        if pk not in keys:
            notes.append(f"الموديل {q['model']}: ما لقيته في صفحات شهادات المنتج.")
            continue
        qty, val = _num(q.get('quantity')), _num(q.get('amount'))
        if not qty or not val:
            notes.append(f"الموديل {q['model']}: الكمية أو القيمة ناقصة في الشهادة.")
            continue
        desc_i = desc or ((prod or {}).get('name') or 'بضائع')
        items.append({'o': org.get(pk) or org.get(k) or '', 'h': hs, 'd': desc_i, 'q': int(qty), 'v': float(val),
                      'i': keys.index(pk), 'model': q['model']})
    total_v = sum(Decimal(str(x['v'])) for x in items) or Decimal(1)
    gross, cartons = _num(total_gross), _num(total_cartons)
    for x in items:
        share = Decimal(str(x['v'])) / total_v
        x['g'] = float(max(Decimal(1), (gross * share).quantize(Decimal('0.001'), ROUND_HALF_UP))) if gross else 1.0
        x['c'] = int(max(Decimal(1), (cartons * share).quantize(Decimal('1'), ROUND_HALF_UP))) if cartons else 1
    if items and gross:  # rounding: the largest item takes the difference so the total is exact
        big = max(items, key=lambda x: x['v'])
        big['g'] = float(Decimal(str(big['g'])) + gross - sum(Decimal(str(x['g'])) for x in items))
    if items and cartons:
        big = max(items, key=lambda x: x['c'])
        big['c'] = int(max(1, big['c'] + int(cartons) - sum(x['c'] for x in items)))
    if not gross:
        notes.append('ما وصلني الوزن القائم الإجمالي؛ حطيت 1 كجم لكل صنف — أعطني الوزن لأوزعه على الأصناف.')
    elif items:
        notes.append(f'الوزن القائم {gross} كجم موزع على الأصناف حسب القيمة (التعبئة لا تعطي وزن كل موديل).')
    if items and not all(x['o'] for x in items):
        notes.append('بعض الأصناف بلا بلد منشأ في الشهادة؛ تحتاج تحديد.')
    return items, notes


def summary(items, cert_no):
    qty = sum(x['q'] for x in items)
    val = sum(Decimal(str(x['v'])) for x in items)
    hs = {}
    for x in items:
        hs[x['h']] = hs.get(x['h'], 0) + 1
    return (f'📦 {len(items)} صنف من شهادة سابر {cert_no} — الكمية {qty:,} — القيمة {val:,.2f} — البنود: '
            + '، '.join(f'{h} ({n})' for h, n in hs.items()))


def find_certificate(name='', hours=72):
    """The newest SABER shipment certificate any team member sent or uploaded (or the one whose file name matches)."""
    from app import staff_documents
    from app.storage import db
    staff_documents.init()
    with db() as c:
        # WhatsApp files arrive with no name and no type (16 Dec 2026): the PDF is recognised by its content.
        rows = c.execute(f"""SELECT id, filename, data FROM staff_documents WHERE created_at > NOW() - INTERVAL '{int(hours)} hours'
            ORDER BY id DESC LIMIT 40""").fetchall()
    key = re.sub(r'\s+', '', str(name or '')).casefold()
    for r in rows:
        data = bytes(r['data'])
        if not data.startswith(b'%PDF'):
            continue
        if key and key not in re.sub(r'\s+', '', r['filename']).casefold():
            continue
        first = sc.pdf_pages(data, max_pages=2, max_mb=40)
        if first and sc.is_saber('\n'.join(first)):
            return r['filename'], data
    return '', b''


def start(name='', desc='', total_gross=None, total_cartons=None, storage='جدة', begin=0, actor=''):
    """Faisal's tool: build the items and queue the work computer task. Returns the message for the manager."""
    from app import agent_runner
    fname, data = find_certificate(name)
    if not data:
        return ('ما لقيت شهادة إرسالية سابر (PDF) مرسلة في آخر 3 أيام. أرسل الشهادة على واتساب الوكيل أو ارفعها في المكتب '
                'ثم اطلب مرة ثانية.')
    items, notes = build(data, desc, total_gross, total_cartons)
    if not items:
        return 'ما قدرت أطلع أصناف من الشهادة: ' + ' '.join(notes)
    cert_no = sc.parse(sc.pdf_pages(data, max_pages=3, max_mb=40)).get('number') or ''
    url = STORAGE.get(str(storage or 'جدة').strip(), str(storage or '') if str(storage or '').startswith('https://www.google.com/maps/') else STORAGE['جدة'])
    begin = max(0, min(int(begin or 0), len(items)))
    tid, err = agent_runner.create_task('fasah_items', {'items': items, 'saber': cert_no, 'storage': url, 'desc': desc,
                                                        'start': begin}, actor or 'فيصل')
    head = summary(items, cert_no) + (('\n⚠️ ' + '\n⚠️ '.join(notes)) if notes else '')
    if not tid:
        return head + '\n' + (err or 'تعذر إنشاء مهمة جهاز العمل.')
    return (head + f'\n🖥 مهمة جهاز العمل #{tid}: يدخل الأصناف من {begin + 1} إلى {len(items)} في البيان المفتوح على شاشة '
            '«الفواتير و الأصناف» (لازم الفاتورة محفوظة قبلها)، 10 أصناف كل دفعة، وكل دفعة تنحفظ في البيان. '
            'لو انتهت جلسة فسح: سجّل دخول وافتح البيان، وقل «كمّل الأصناف من رقم N». لا يضغط «تقديم».')
