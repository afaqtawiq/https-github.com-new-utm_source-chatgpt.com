"""Owner-commanded, versioned quotes for the agriculture desk only."""
import datetime as dt
import re
from decimal import Decimal

FORMS = {'الذرة الشامية': {'حبوب جافة'}, 'الفول السوداني': {'قرون جافة بقشرها', 'حبوب جافة مقشورة'}}
GUIDE = (
    'الأسعار بالجنيه السوداني للطن المتري. اكتب الأمر مباشرة من محادثة مروان، بدون مرفق:\n'
    'سجل سعر: المحصول | شكل المنتج | السعر | تاريخ العرض YYYY-MM-DD | المصدر\n'
    'عدل سعر: الرقم | السعر الجديد | تاريخ العرض YYYY-MM-DD | المصدر\n'
    'احذف سعر: الرقم\nاسترجع سعر: الرقم\n'
    'اعرض أسعار الزراعة\nسجل تغييرات الأسعار\n'
    'الأشكال المعتمدة: الذرة الشامية (حبوب جافة)، الفول السوداني (قرون جافة بقشرها أو حبوب جافة مقشورة).')
_DIGITS = str.maketrans('٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹٫٬', '01234567890123456789.,')
_ACTION = {'سجل سعر': 'add', 'عدل سعر': 'update', 'احذف سعر': 'archive', 'استرجع سعر': 'restore'}


def parse(text):
    """An explicit, direct user command; never call this on model or tool output."""
    t = str(text or '').strip().translate(_DIGITS)
    if t == 'طريقة تحديث أسعار الزراعة':
        return ('help',)
    if t == 'اعرض أسعار الزراعة':
        return ('list',)
    if t == 'سجل تغييرات الأسعار':
        return ('history',)
    verb, sep, tail = t.partition(':')
    if verb.strip() not in _ACTION:
        return None
    action = _ACTION[verb.strip()]
    f = [x.strip() for x in tail.split('|')] if sep else []
    try:
        if action in ('archive', 'restore', 'update'):
            if not f or not re.fullmatch(r'[1-9][0-9]{0,17}', f[0]):
                raise ValueError('استخدم رقم النسخة الحالي كما يظهر في القائمة.')
            ref = int(f.pop(0))
            if action != 'update':
                if f:
                    raise ValueError('اكتب رقم النسخة فقط.')
                return action, ref
        if action == 'add':
            if len(f) != 5 or f[1] not in FORMS.get(f[0], set()):
                raise ValueError('اكتب المحصول وشكل المنتج المعتمدين في الدليل.')
            crop, form = f[:2]
            f = f[2:]
        if len(f) != 3 or not re.fullmatch(r'(?:[0-9]{1,12}|[0-9]{1,3}(?:,[0-9]{3}){1,3})(?:\.[0-9]{1,2})?', f[0]):
            raise ValueError('اكتب سعرًا بالجنيه للطن، وتاريخ العرض، ومصدره.')
        price = Decimal(f[0].replace(',', ''))
        if price <= 0 or not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', f[1]) or not 1 <= len(f[2]) <= 160:
            raise ValueError('تحقق من السعر الموجب والتاريخ والمصدر.')
        on = dt.date.fromisoformat(f[1])
        if on > (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=2)).date():
            raise ValueError('تاريخ العرض لا يكون في المستقبل.')
        return (action, crop, form, price, on, f[2]) if action == 'add' else (action, ref, price, on, f[2])
    except ValueError as exc:
        return 'error', str(exc)


def init(c):
    c.execute("""CREATE TABLE IF NOT EXISTS agriculture_price_versions (
        id BIGSERIAL PRIMARY KEY, owner TEXT NOT NULL, crop TEXT NOT NULL, product_form TEXT NOT NULL,
        price_sdg_ton NUMERIC(14,2) NOT NULL CHECK (price_sdg_ton > 0),
        quoted_on DATE NOT NULL, source TEXT NOT NULL, active BOOLEAN NOT NULL DEFAULT TRUE,
        previous_id BIGINT UNIQUE REFERENCES agriculture_price_versions(id),
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW())""")
    c.execute("CREATE INDEX IF NOT EXISTS agriculture_price_owner_id ON agriculture_price_versions(owner, id DESC)")


def _line(row):
    state = '' if row['active'] else ' | مستبعد'
    return (f"#{row['id']} | {row['crop']} | {row['product_form']} | {row['price_sdg_ton']:,.2f} جنيه/طن"
            f" | {row['quoted_on']} | {row['source']}{state}")


def execute(c, owner, command):
    if not owner.startswith('office:') or not owner[7:]:
        return 'سجل الأسعار متاح للمدير من المكتب فقط.'
    action, *a = command
    if action == 'help':
        return GUIDE
    if action == 'error':
        return a[0] + '\n\n' + GUIDE
    init(c)
    if action in ('list', 'history'):
        latest = """AND NOT EXISTS (SELECT 1 FROM agriculture_price_versions n WHERE n.previous_id=p.id)""" if action == 'list' else ''
        active = 'AND p.active' if action == 'list' else ''
        rows = c.execute(f"""SELECT p.* FROM agriculture_price_versions p
                              WHERE p.owner=%s {latest} {active} ORDER BY p.id DESC LIMIT 25""", (owner,)).fetchall()
        return '\n'.join(_line(row) for row in rows) if rows else 'ما فيه أسعار مسجلة في هذه القائمة.'
    if action == 'add':
        crop, form, price, on, src = a
        prev, active = None, True
    elif action in ('update', 'archive', 'restore'):
        ref = a[0]
        old = c.execute("""SELECT p.* FROM agriculture_price_versions p WHERE p.owner=%s AND p.id=%s
                           AND NOT EXISTS (SELECT 1 FROM agriculture_price_versions n WHERE n.previous_id=p.id)""",
                        (owner, ref)).fetchone()
        if not old:
            return 'الرقم غير موجود عندك أو استُبدل. اعرض القائمة واستخدم رقم النسخة الأحدث.'
        if (action == 'restore' and old['active']) or (action != 'restore' and not old['active']):
            return 'لا تغيير. الحالة الحالية لا تطابق الأمر.'
        crop, form, prev = old['crop'], old['product_form'], old['id']
        price, on, src = a[1:] if action == 'update' else (old['price_sdg_ton'], old['quoted_on'], old['source'])
        active = action != 'archive'
    else:
        return 'أمر أسعار غير معروف.'
    row = c.execute("""INSERT INTO agriculture_price_versions
        (owner,crop,product_form,price_sdg_ton,quoted_on,source,active,previous_id)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (previous_id) DO NOTHING RETURNING *""",
        (owner,crop,form,price,on,src,active,prev)).fetchone()
    if not row:
        return 'تغيّر السعر أثناء العملية. اعرض القائمة قبل إعادة المحاولة.'
    return ('أُزيل السعر من القائمة وبقي في سجل المراجعة:\n' if not active else 'حُفظ السعر في سجل الزراعة:\n') + _line(row)
