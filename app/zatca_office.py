"""نورة ↔ ZATCA (owner, 29 Dec 2026: «لازم نربط فاتورتنا بالضريبة»).

The office's shipment invoices (AFT-xxxxx, job_files) are cleared by ZATCA before they reach the customer:

* zatca_customers keeps each customer's VAT number, CR and national address (a B2B tax invoice needs them);
* clear_job(job) sends the closed invoice to ZATCA once (standard invoice → clearance) and keeps ZATCA's stamped XML and
  QR; job_files.pdf prints that QR and «فاتورة ضريبية معتمدة من هيئة الزكاة والضريبة والجمارك»;
* execute_send refuses to send an invoice ZATCA has not cleared while the office unit is in production;
* status / onboard(otp) for the manager: the owner generates the OTP on fatoora.zatca.gov.sa (one hour).

Nothing is sent to ZATCA while no production unit exists (ZATCA_ENV=production with its PCSID): the office keeps working
as before, with the phase-1 QR.
"""
import re

from app import zatca_einvoice as z
from app.storage import db

FIELDS = ('name', 'vat', 'crn', 'street', 'building', 'district', 'city', 'postal', 'additional')
LABELS = {'name': 'الاسم المسجل', 'vat': 'الرقم الضريبي', 'crn': 'السجل التجاري', 'street': 'الشارع', 'building': 'رقم المبنى',
          'district': 'الحي', 'city': 'المدينة', 'postal': 'الرمز البريدي', 'additional': 'الرقم الإضافي'}


def init():
    z.init()
    with db() as c:
        c.execute('''CREATE TABLE IF NOT EXISTS zatca_customers(customer_key TEXT PRIMARY KEY, customer TEXT NOT NULL,
            name TEXT NOT NULL DEFAULT '', vat TEXT NOT NULL DEFAULT '', crn TEXT NOT NULL DEFAULT '', street TEXT NOT NULL DEFAULT '',
            building TEXT NOT NULL DEFAULT '', district TEXT NOT NULL DEFAULT '', city TEXT NOT NULL DEFAULT '',
            postal TEXT NOT NULL DEFAULT '', additional TEXT NOT NULL DEFAULT '', updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW())''')
        c.execute('ALTER TABLE zatca_invoices ADD COLUMN IF NOT EXISTS job_id BIGINT')
        c.execute('ALTER TABLE zatca_invoices ADD COLUMN IF NOT EXISTS qr TEXT')


def key(name):
    s = re.sub(r'[ً-ٰٟـ]', '', str(name or '')).translate(str.maketrans('أإآىة', 'ااايه'))
    s = re.sub(r'^(شركه|شركة|مؤسسه|مؤسسة)\s+', '', s.strip())
    return ' '.join(s.lower().split())


def customer(name):
    init()
    with db() as c:
        row = c.execute('SELECT * FROM zatca_customers WHERE customer_key=%s', (key(name),)).fetchone()
        if not row:  # «مواقيد» finds «مواقيد دافئة»
            k = key(name)
            for r in c.execute('SELECT * FROM zatca_customers').fetchall():
                if k and (k in r['customer_key'] or r['customer_key'] in k):
                    return dict(r)
    return dict(row) if row else None


def save_customer(name, data):
    init()
    data = {k: ' '.join(str(data.get(k) or '').split())[:200] for k in FIELDS if data.get(k)}
    if data.get('vat') and not re.fullmatch(r'3\d{13}3', data['vat']):
        return 'الرقم الضريبي لازم 15 خانة يبدأ وينتهي بـ 3 — لم أحفظ.'
    if data.get('building') and not re.fullmatch(r'\d{4}', data['building']):
        return 'رقم المبنى 4 أرقام — لم أحفظ.'
    if data.get('postal') and not re.fullmatch(r'\d{5}', data['postal']):
        return 'الرمز البريدي 5 أرقام — لم أحفظ.'
    old = customer(name) or {}
    row = {k: data.get(k) or old.get(k) or '' for k in FIELDS}
    with db() as c:
        c.execute('''INSERT INTO zatca_customers(customer_key,customer,name,vat,crn,street,building,district,city,postal,additional,updated_at)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,NOW()) ON CONFLICT(customer_key) DO UPDATE SET name=EXCLUDED.name,
            vat=EXCLUDED.vat, crn=EXCLUDED.crn, street=EXCLUDED.street, building=EXCLUDED.building, district=EXCLUDED.district,
            city=EXCLUDED.city, postal=EXCLUDED.postal, additional=EXCLUDED.additional, updated_at=NOW()''',
                  (old.get('customer_key') or key(name), old.get('customer') or str(name)[:200], *[row[k] for k in FIELDS]))
    missing = missing_buyer(row)
    return (f"✅ حُفظت بيانات {name} للفاتورة الضريبية." + (' ناقص: ' + '، '.join(missing) if missing else ' مكتملة.'))


def missing_buyer(row):
    row = row or {}
    return [LABELS[k] for k in ('name', 'vat', 'street', 'building', 'district', 'city', 'postal') if not str(row.get(k) or '').strip()]


def buyer_text(name):
    row = customer(name)
    if not row:
        return f'ما عندي بيانات {name} للفاتورة الضريبية بعد (الرقم الضريبي والعنوان الوطني).'
    lines = [f"🏢 {row['customer']} — بيانات الفاتورة الضريبية:"] + [f"- {LABELS[k]}: {row.get(k) or '—'}" for k in FIELDS]
    miss = missing_buyer(row)
    return '\n'.join(lines + (['ناقص: ' + '، '.join(miss)] if miss else ['مكتملة ✅']))


def live():
    """True when the office unit can clear invoices for real (production CSID in the selected environment)."""
    try:
        u = z.unit()
        return bool(u and u['production_token']) and z.env() == 'production'
    except Exception:
        return False


def items_of(job_items):
    return [{'name': i['label'], 'amount': i['amount'], 'vat': i['kind'] == 'service'} for i in job_items]


def cleared(job_id):
    init()
    with db() as c:
        return c.execute("""SELECT * FROM zatca_invoices WHERE job_id=%s AND status IN ('CLEARED','REPORTED')
            ORDER BY id DESC LIMIT 1""", (int(job_id),)).fetchone()


def _qr_of(xml):
    m = re.search(r'<cbc:ID>QR</cbc:ID>\s*<cac:Attachment>\s*<cbc:EmbeddedDocumentBinaryObject[^>]*>([^<]+)<', xml or '')
    return m.group(1).strip() if m else ''


def clear_job(job, job_items):
    """Clear one closed shipment invoice with ZATCA (once). Returns (ok, message)."""
    init()
    done = cleared(job['id'])
    if done:
        return True, f"الفاتورة AFT-{int(job['id']):05d} معتمدة من الهيئة من قبل ({done['status']})."
    if not live():
        return False, 'الربط مع الهيئة غير مفعّل بعد (لا توجد شهادة إنتاج) — الفاتورة بالباركود المرحلي.'
    buyer = customer(job['customer'])
    miss = missing_buyer(buyer)
    if miss:
        return False, (f"ما أقدر أعتمد الفاتورة من الهيئة: بيانات {job['customer']} ناقصة ({'، '.join(miss)}). "
                       'أرسلي الرقم الضريبي والعنوان الوطني للعميل (zatca action=customer).')
    number = f"AFT-{int(job['id']):05d}"
    ok, msg, extra = z.submit(number, buyer, items_of(job_items), kind='standard')
    if extra:
        qr = _qr_of(extra.get('cleared_xml')) or extra.get('qr') or ''
        with db() as c:
            c.execute('UPDATE zatca_invoices SET job_id=%s, qr=%s WHERE environment=%s AND number=%s',
                      (int(job['id']), qr, z.env(), number))
    return ok, msg


def qr_for_pdf(job_id):
    try:
        row = cleared(job_id)
        return (row['qr'] or '') if row else ''
    except Exception:
        return ''


def status_text():
    init()
    env = z.env()
    u = z.unit(env)
    lines = [f'🧾 الربط مع هيئة الزكاة (فاتورة) — البيئة: {env}']
    miss = z.missing_seller_fields()
    lines.append('بيانات المنشأة: ' + ('مكتملة ✅' if not miss else 'ناقص ' + '، '.join(miss)))
    if not u:
        lines.append('الوحدة: غير مسجلة. المالك يطلّع رمز OTP من fatoora.zatca.gov.sa («تهيئة وحدة/جهاز حل جديد») ثم: zatca action=onboard otp=…')
    else:
        lines.append(f"الوحدة {u['serial']}: {u['status']} — آخر عداد فواتير {u['icv']}")
    with db() as c:
        rows = c.execute('SELECT number, status, created_at FROM zatca_invoices WHERE environment=%s ORDER BY id DESC LIMIT 5',
                         (env,)).fetchall()
    for r in rows:
        lines.append(f"- {r['number']}: {r['status']}")
    return '\n'.join(lines)


def onboard(otp):
    msg = z.onboard(otp)
    if msg.startswith('✅'):
        msg += '\n' + z.compliance_checks()
    return msg


def tool(a):
    """The «zatca» tool: status | customer (save/show buyer data) | clear (one closed invoice) | onboard (manager, OTP)."""
    action = str(a.get('action') or 'status')
    if action == 'customer':
        name = a.get('customer') or a.get('name') or ''
        data = {k: a.get(k) for k in FIELDS if a.get(k)}
        return save_customer(name, data) if data else buyer_text(name)
    if action == 'onboard':
        return onboard(a.get('otp'))
    if action == 'clear':
        from app import job_files
        job_files.init()
        with db() as c:
            job, _ = job_files.find_closed(c, a.get('job') or '')
            if not job:
                return 'ما لقيت فاتورة مقفلة بهذا الرقم.'
            items = job_files._items(c, job['id'])
        return clear_job(job, items)[1]
    return status_text()
