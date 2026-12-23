"""وكالة الشدريسي للسفر والسياحة — تُدار داخل وكيل آفاق طويق، يتولاها أمجد (مدير مجموعة الشدريسي).

قرار المالك 23 ديسمبر 2026: «حنوقف وكيل شواهد وحنشتغل كل شغلنا بوكيل افاق طويق فقط فكل ما يتعلق بوكالة السفر
والسياحة انقلو الي امجد». السجل هنا: العملاء، الحجوزات بأنواعها، المدفوعات، الموردون، وملخص وتنبيهات الوكالة.
لا جوازات ولا أرقام هويات تُحفظ (تاريخ انتهاء الجواز فقط). لا رسائل للعملاء من هنا؛ أي تواصل خارجي بقرار المالك.
"""
import datetime as dt
import re
from decimal import Decimal, InvalidOperation

from app.storage import db, utcnow

SERVICE_TYPES = {
    'flight': 'تذاكر طيران', 'hotel': 'حجز فنادق', 'package': 'باقات سياحية', 'umrah': 'عمرة وحج',
    'visa': 'تأشيرات', 'family_visit': 'زيارة عائلية', 'transport': 'نقل وتأجير سيارات',
    'insurance': 'تأمين سفر', 'tour': 'جولات ورحلات داخلية', 'events': 'رحلات الشركات والمؤتمرات',
}
STATUSES = {'inquiry': 'استفسار', 'quoted': 'عرض سعر', 'confirmed': 'مؤكد', 'issued': 'صادر',
            'completed': 'منتهٍ', 'cancelled': 'ملغى'}
SOLD = ('confirmed', 'issued', 'completed')
METHODS = {'cash': 'نقدًا', 'transfer': 'تحويل', 'card': 'بطاقة', 'mada': 'مدى', 'stcpay': 'STC Pay'}
_TYPE_WORDS = [('family_visit', ('زيارة عائلية', 'زياره عائليه', 'زيارة')), ('umrah', ('عمرة', 'عمره', 'حج')),
               ('visa', ('تأشيرة', 'تاشيرة', 'تأشيرات', 'فيزا')), ('flight', ('طيران', 'تذكرة', 'تذاكر', 'تذكره')),
               ('hotel', ('فندق', 'فنادق', 'سكن')), ('package', ('باقة', 'باقات', 'برنامج سياحي')),
               ('transport', ('نقل', 'سيارة', 'تأجير')), ('insurance', ('تأمين',)), ('tour', ('جولة', 'رحلة داخلية')),
               ('events', ('مؤتمر', 'شركات'))]
_STATUS_WORDS = [('cancelled', ('ملغى', 'ملغي', 'الغاء', 'إلغاء', 'الغي')), ('completed', ('منتهي', 'منته', 'انتهى', 'مكتمل')),
                 ('issued', ('صادر', 'صدرت', 'اصدار', 'إصدار')), ('confirmed', ('مؤكد', 'تأكيد', 'تاكيد', 'اكد')),
                 ('quoted', ('عرض سعر', 'تسعير')), ('inquiry', ('استفسار',))]
_READY = False


def init():
    global _READY
    if _READY:
        return
    with db() as c:
        c.execute('''CREATE TABLE IF NOT EXISTS travel_customers(
            id BIGSERIAL PRIMARY KEY, name TEXT NOT NULL, phone TEXT NOT NULL DEFAULT '', city TEXT NOT NULL DEFAULT '',
            passport_expiry DATE, notes TEXT NOT NULL DEFAULT '', created_by TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMPTZ NOT NULL)''')
        c.execute('''CREATE TABLE IF NOT EXISTS travel_suppliers(
            id BIGSERIAL PRIMARY KEY, name TEXT NOT NULL UNIQUE, kind TEXT NOT NULL DEFAULT '', created_at TIMESTAMPTZ NOT NULL)''')
        c.execute('''CREATE TABLE IF NOT EXISTS travel_bookings(
            id BIGSERIAL PRIMARY KEY, ref TEXT NOT NULL UNIQUE, customer_id BIGINT REFERENCES travel_customers(id),
            type TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'inquiry', destination TEXT NOT NULL DEFAULT '',
            travellers INT NOT NULL DEFAULT 1, depart_date DATE, return_date DATE, due_date DATE,
            price NUMERIC NOT NULL DEFAULT 0, cost NUMERIC NOT NULL DEFAULT 0, supplier_id BIGINT REFERENCES travel_suppliers(id),
            notes TEXT NOT NULL DEFAULT '', source TEXT NOT NULL DEFAULT '', created_by TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMPTZ NOT NULL, updated_at TIMESTAMPTZ NOT NULL)''')
        c.execute('''CREATE TABLE IF NOT EXISTS travel_payments(
            id BIGSERIAL PRIMARY KEY, booking_id BIGINT NOT NULL REFERENCES travel_bookings(id), amount NUMERIC NOT NULL,
            method TEXT NOT NULL DEFAULT '', paid_on DATE NOT NULL, note TEXT NOT NULL DEFAULT '', created_by TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMPTZ NOT NULL)''')
    _READY = True


def _today():
    return (utcnow() + dt.timedelta(hours=3)).date()


def _money(v):
    if v in (None, ''):
        return None
    s = str(v).replace(',', '').replace('٬', '').strip()
    s = s.translate(str.maketrans('٠١٢٣٤٥٦٧٨٩', '0123456789'))
    m = re.search(r'-?\d+(?:\.\d+)?', s)
    if not m:
        raise ValueError(f'المبلغ «{v}» غير مفهوم.')
    mult = 1000 if re.search(r'(الف|ألف|آلاف|الاف|k)\b', s, re.I) else 1
    try:
        d = Decimal(m.group(0)) * mult
    except InvalidOperation:
        raise ValueError(f'المبلغ «{v}» غير مفهوم.') from None
    if d < 0 or d >= Decimal('100000000'):
        raise ValueError('المبلغ خارج الحدود المعقولة.')
    return d


def _date(v, field):
    if v in (None, ''):
        return None
    s = str(v).strip().translate(str.maketrans('٠١٢٣٤٥٦٧٨٩', '0123456789'))
    if s in ('اليوم', 'today'):
        return _today()
    if s in ('بكرة', 'بكره', 'غدا', 'غدًا', 'tomorrow'):
        return _today() + dt.timedelta(days=1)
    for fmt in ('%Y-%m-%d', '%d-%m-%Y', '%d/%m/%Y', '%Y/%m/%d'):
        try:
            return dt.datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    raise ValueError(f'{field}: التاريخ «{v}» غير مفهوم؛ اكتبه مثل 2026-12-30.')


def _kind(v):
    s = str(v or '').strip()
    if s in SERVICE_TYPES:
        return s
    for key, words in _TYPE_WORDS:
        if any(w in s for w in words) or s == SERVICE_TYPES[key]:
            return key
    raise ValueError('نوع الخدمة غير معروف؛ الأنواع: ' + '، '.join(SERVICE_TYPES.values()) + '.')


def _status(v):
    s = str(v or '').strip()
    if s in STATUSES:
        return s
    for key, words in _STATUS_WORDS:
        if any(w in s for w in words) or s == STATUSES[key]:
            return key
    raise ValueError('حالة الحجز غير معروفة؛ الحالات: ' + '، '.join(STATUSES.values()) + '.')


def _phone(v):
    return re.sub(r'[^\d+]', '', str(v or ''))[:20]


def _fmt(d):
    d = Decimal(d or 0)
    return f'{d:,.0f}' if d == d.to_integral() else f'{d:,.2f}'


def _customer(c, name, phone='', actor=''):
    name = str(name or '').strip()[:120]
    if not name:
        raise ValueError('اسم العميل مطلوب.')
    phone = _phone(phone)
    row = None
    if phone:
        row = c.execute('SELECT * FROM travel_customers WHERE phone=%s ORDER BY id LIMIT 1', (phone,)).fetchone()
    if not row:
        row = c.execute('SELECT * FROM travel_customers WHERE lower(btrim(name))=lower(btrim(%s)) ORDER BY id LIMIT 1', (name,)).fetchone()
    if row:
        if phone and not row['phone']:
            c.execute('UPDATE travel_customers SET phone=%s WHERE id=%s', (phone, row['id']))
        return row['id']
    return c.execute('INSERT INTO travel_customers(name,phone,created_by,created_at) VALUES(%s,%s,%s,%s) RETURNING id',
                     (name, phone, actor, utcnow())).fetchone()['id']


def _supplier(c, name):
    name = str(name or '').strip()[:120]
    if not name:
        return None
    row = c.execute('SELECT id FROM travel_suppliers WHERE lower(name)=lower(%s)', (name,)).fetchone()
    if row:
        return row['id']
    return c.execute('INSERT INTO travel_suppliers(name,created_at) VALUES(%s,%s) RETURNING id', (name, utcnow())).fetchone()['id']


def _next_ref(c):
    year = _today().year
    n = c.execute("SELECT COUNT(*) AS n FROM travel_bookings WHERE ref LIKE %s", (f'SHD-{year}-%',)).fetchone()['n']
    return f'SHD-{year}-{n + 1:04d}'


def _booking(c, ref):
    ref = str(ref or '').strip().upper()
    if not ref:
        raise ValueError('رقم الحجز مطلوب (مثل SHD-2026-0001).')
    if re.fullmatch(r'\d{1,4}', ref):
        ref = f'SHD-{_today().year}-{int(ref):04d}'
    row = c.execute('''SELECT b.*, cu.name AS customer FROM travel_bookings b LEFT JOIN travel_customers cu ON cu.id=b.customer_id
                       WHERE b.ref=%s''', (ref,)).fetchone()
    if not row:
        raise ValueError(f'لا يوجد حجز برقم {ref}.')
    return row


def _paid(c, booking_id):
    return Decimal(c.execute('SELECT COALESCE(SUM(amount),0) AS s FROM travel_payments WHERE booking_id=%s',
                             (booking_id,)).fetchone()['s'])


def add_booking(a, actor=''):
    init()
    try:
        kind = _kind(a.get('service') or a.get('type'))
        status = _status(a.get('status')) if a.get('status') else 'confirmed' if a.get('price') else 'inquiry'
        price, cost = _money(a.get('price')) or Decimal(0), _money(a.get('cost')) or Decimal(0)
        depart, ret, due = _date(a.get('depart_date'), 'تاريخ السفر'), _date(a.get('return_date'), 'تاريخ العودة'), _date(a.get('due_date'), 'موعد السداد')
        paid = _money(a.get('paid'))
    except ValueError as e:
        return str(e)
    travellers = max(1, min(99, int(_money(a.get('travellers')) or 1)))
    with db() as c:
        try:
            cid = _customer(c, a.get('customer'), a.get('phone'), actor)
        except ValueError as e:
            return str(e)
        sid = _supplier(c, a.get('supplier'))
        ref = _next_ref(c)
        bid = c.execute('''INSERT INTO travel_bookings(ref,customer_id,type,status,destination,travellers,depart_date,return_date,due_date,
                           price,cost,supplier_id,notes,source,created_by,created_at,updated_at)
                           VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id''',
                        (ref, cid, kind, status, str(a.get('destination') or '')[:120], travellers, depart, ret, due, price, cost,
                         sid, str(a.get('notes') or '')[:500], 'agent', actor, utcnow(), utcnow())).fetchone()['id']
        if paid:
            c.execute('''INSERT INTO travel_payments(booking_id,amount,method,paid_on,note,created_by,created_at)
                         VALUES(%s,%s,%s,%s,%s,%s,%s)''', (bid, paid, _method(a.get('method')), _today(), 'دفعة عند الحجز', actor, utcnow()))
    rest = max(Decimal(0), price - (paid or 0))
    return (f'✅ سُجّل الحجز {ref}: {SERVICE_TYPES[kind]} — {a.get("customer")} — الحالة {STATUSES[status]}'
            + (f' — سفر {depart}' if depart else '') + f' — السعر {_fmt(price)} ر.س، التكلفة {_fmt(cost)}، الربح {_fmt(price - cost)}'
            + (f'، المدفوع {_fmt(paid)}' if paid else '') + f'، المتبقي {_fmt(rest)} ر.س.')


def _method(v):
    s = str(v or '').strip().lower()
    for key, label in METHODS.items():
        if s == key or label in s or s in label.lower():
            return key
    return 'cash' if not s else s[:20]


def update_booking(a, actor=''):
    init()
    sets, vals, notes = [], [], []
    try:
        if a.get('status'):
            st = _status(a.get('status')); sets.append('status=%s'); vals.append(st); notes.append('الحالة ' + STATUSES[st])
        for k, field, label in (('price', 'price', 'السعر'), ('cost', 'cost', 'التكلفة')):
            if a.get(k) not in (None, ''):
                v = _money(a.get(k)); sets.append(f'{field}=%s'); vals.append(v); notes.append(f'{label} {_fmt(v)}')
        for k, field, label in (('depart_date', 'depart_date', 'تاريخ السفر'), ('return_date', 'return_date', 'تاريخ العودة'),
                                ('due_date', 'due_date', 'موعد السداد')):
            if a.get(k):
                v = _date(a.get(k), label); sets.append(f'{field}=%s'); vals.append(v); notes.append(f'{label} {v}')
    except ValueError as e:
        return str(e)
    if a.get('destination'):
        sets.append('destination=%s'); vals.append(str(a['destination'])[:120]); notes.append('الوجهة ' + str(a['destination'])[:40])
    with db() as c:
        try:
            b = _booking(c, a.get('ref'))
        except ValueError as e:
            return str(e)
        if a.get('supplier'):
            sets.append('supplier_id=%s'); vals.append(_supplier(c, a['supplier'])); notes.append('المورد ' + str(a['supplier'])[:40])
        if not sets:
            return 'لم يُذكر شيء لتعديله (الحالة، السعر، التكلفة، التواريخ، المورد، الوجهة).'
        c.execute(f"UPDATE travel_bookings SET {', '.join(sets)}, updated_at=%s WHERE id=%s", (*vals, utcnow(), b['id']))
    return f'✅ عُدّل الحجز {b["ref"]} ({b["customer"]}): ' + '، '.join(notes) + '.'


def add_payment(a, actor=''):
    init()
    try:
        amount = _money(a.get('amount'))
        on = _date(a.get('date'), 'تاريخ الدفعة') or _today()
    except ValueError as e:
        return str(e)
    if not amount:
        return 'مبلغ الدفعة مطلوب.'
    with db() as c:
        try:
            b = _booking(c, a.get('ref'))
        except ValueError as e:
            return str(e)
        if b['status'] == 'cancelled':
            return f'الحجز {b["ref"]} ملغى؛ لم تُسجّل الدفعة.'
        paid = _paid(c, b['id'])
        if paid + amount > Decimal(b['price']) + Decimal('0.01') and Decimal(b['price']) > 0:
            return (f'الدفعة {_fmt(amount)} أكبر من المتبقي على الحجز {b["ref"]} ({_fmt(Decimal(b["price"]) - paid)} ر.س)؛ '
                    'لم تُسجّل. صحّح المبلغ أو سعر الحجز أولًا.')
        c.execute('''INSERT INTO travel_payments(booking_id,amount,method,paid_on,note,created_by,created_at)
                     VALUES(%s,%s,%s,%s,%s,%s,%s)''', (b['id'], amount, _method(a.get('method')), on,
                                                     str(a.get('notes') or '')[:200], actor, utcnow()))
    rest = max(Decimal(0), Decimal(b['price']) - paid - amount)
    return f'✅ سُجّلت دفعة {_fmt(amount)} ر.س على الحجز {b["ref"]} ({b["customer"]}) بتاريخ {on}. المتبقي {_fmt(rest)} ر.س.'


def set_customer(a, actor=''):
    init()
    try:
        expiry = _date(a.get('passport_expiry'), 'انتهاء الجواز')
    except ValueError as e:
        return str(e)
    with db() as c:
        try:
            cid = _customer(c, a.get('customer'), a.get('phone'), actor)
        except ValueError as e:
            return str(e)
        if expiry:
            c.execute('UPDATE travel_customers SET passport_expiry=%s WHERE id=%s', (expiry, cid))
        if a.get('city'):
            c.execute('UPDATE travel_customers SET city=%s WHERE id=%s', (str(a['city'])[:60], cid))
    return f'✅ حُفظ العميل {a.get("customer")}' + (f' (انتهاء الجواز {expiry})' if expiry else '') + '.'


def overview():
    init()
    today = _today()
    month = today.replace(day=1)
    with db() as c:
        books = c.execute('''SELECT b.*, cu.name AS customer, s.name AS supplier,
                               COALESCE((SELECT SUM(amount) FROM travel_payments p WHERE p.booking_id=b.id),0) AS paid
                             FROM travel_bookings b LEFT JOIN travel_customers cu ON cu.id=b.customer_id
                             LEFT JOIN travel_suppliers s ON s.id=b.supplier_id ORDER BY b.id DESC''').fetchall()
        customers = c.execute('SELECT * FROM travel_customers ORDER BY id DESC').fetchall()
    live = [b for b in books if b['status'] != 'cancelled']
    sold = [b for b in live if b['status'] in SOLD]
    sold_m = [b for b in sold if (b['created_at'] + dt.timedelta(hours=3)).date() >= month]
    rest = lambda b: max(Decimal(0), Decimal(b['price']) - Decimal(b['paid']))
    in14 = today + dt.timedelta(days=14)
    departing = [b for b in live if b['depart_date'] and today <= b['depart_date'] <= in14 and b['status'] != 'completed']
    alerts = []
    for b in departing:
        if b['status'] in ('inquiry', 'quoted'):
            alerts.append(f'{b["ref"]} ({b["customer"]}) يسافر {b["depart_date"]} ولم يُؤكَّد بعد.')
        elif rest(b) > 0:
            alerts.append(f'{b["ref"]} ({b["customer"]}) يسافر {b["depart_date"]} وعليه متبقٍ {_fmt(rest(b))} ر.س.')
    for b in live:
        if b['due_date'] and b['due_date'] < today and rest(b) > 0:
            alerts.append(f'{b["ref"]} ({b["customer"]}): تجاوز موعد السداد {b["due_date"]} والمتبقي {_fmt(rest(b))} ر.س.')
    for cu in customers:
        if cu['passport_expiry'] and cu['passport_expiry'] < today + dt.timedelta(days=180):
            alerts.append(f'جواز {cu["name"]} ينتهي {cu["passport_expiry"]} (أغلب الدول تشترط 6 أشهر).')
    return {'today': today, 'books': books, 'live': live, 'customers': customers, 'alerts': alerts,
            'open': [b for b in live if b['status'] in ('inquiry', 'quoted')],
            'confirmed': [b for b in live if b['status'] in ('confirmed', 'issued')],
            'revenue_m': sum((Decimal(b['price']) for b in sold_m), Decimal(0)),
            'profit_m': sum((Decimal(b['price']) - Decimal(b['cost']) for b in sold_m), Decimal(0)),
            'receivables': sum((rest(b) for b in live), Decimal(0)),
            'supplier_due': sum((Decimal(b['cost']) for b in sold if b['status'] != 'completed'), Decimal(0)),
            'departing': departing, 'rest': rest}


def report():
    o = overview()
    lines = [f'✈️ وكالة الشدريسي للسفر والسياحة — {o["today"]}',
             f'• حجوزات مفتوحة (استفسار/عرض سعر): {len(o["open"])} · مؤكدة/صادرة: {len(o["confirmed"])} · مسافرون خلال 14 يومًا: {len(o["departing"])}',
             f'• إيراد الشهر: {_fmt(o["revenue_m"])} ر.س · ربح الشهر: {_fmt(o["profit_m"])} ر.س',
             f'• مستحقات على العملاء: {_fmt(o["receivables"])} ر.س · مستحق للموردين: {_fmt(o["supplier_due"])} ر.س',
             f'• في السجل: {len(o["books"])} حجز · {len(o["customers"])} عميل']
    lines.append('تنبيهات: ' + ('؛ '.join(o['alerts'][:10]) if o['alerts'] else 'لا توجد'))
    for b in o['books'][:12]:
        lines.append(f'- {b["ref"]} · {SERVICE_TYPES.get(b["type"], b["type"])} · {STATUSES.get(b["status"], b["status"])} · {b["customer"]}'
                     + (f' · {b["destination"]}' if b['destination'] else '') + (f' · سفر {b["depart_date"]}' if b['depart_date'] else '')
                     + f' · السعر {_fmt(b["price"])} · المدفوع {_fmt(b["paid"])} · المتبقي {_fmt(o["rest"](b))}')
    if not o['books']:
        lines.append('لا توجد حجوزات مسجلة بعد. سجّل الحجز بكتابة: «سجل حجز تذكرة طيران للعميل فلان إلى الخرطوم بتاريخ … بسعر … وتكلفة …».')
    return '\n'.join(lines)


def customers_text():
    o = overview()
    if not o['customers']:
        return 'لا يوجد عملاء مسجلون في الوكالة بعد.'
    by = {}
    for b in o['live']:
        by.setdefault(b['customer_id'], []).append(b)
    out = ['عملاء وكالة الشدريسي:']
    for cu in o['customers'][:40]:
        bs = by.get(cu['id'], [])
        out.append(f'- {cu["name"]}' + (f' ({cu["phone"]})' if cu['phone'] else '') + f': {len(bs)} حجز، المتبقي '
                   + _fmt(sum((o['rest'](b) for b in bs), Decimal(0))) + ' ر.س'
                   + (f'، انتهاء الجواز {cu["passport_expiry"]}' if cu['passport_expiry'] else ''))
    return '\n'.join(out)
