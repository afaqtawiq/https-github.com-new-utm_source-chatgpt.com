"""Owner-scoped internal management register for Marwan. No external actions."""
import datetime as dt
import re

UNITS = {
    'الزراعة': 'agriculture',
    'مصنع شدرة للأعلاف': 'feed',
    'دواجن شدرة': 'poultry',
    'ثلاجة تجميد شدرة': 'freezer',
    'مركز توزيع شدرة': 'distribution',
}
UNIT_ALIASES = {
    'مصنع شدرة للاعلاف': 'مصنع شدرة للأعلاف',
    'مصنع الأعلاف': 'مصنع شدرة للأعلاف',
    'الاعلاف': 'مصنع شدرة للأعلاف',
    'تلاجة تجميد شدرة': 'ثلاجة تجميد شدرة',
    'التجميد': 'ثلاجة تجميد شدرة',
    'الدواجن': 'دواجن شدرة',
    'التوزيع': 'مركز توزيع شدرة',
    'الإنتاج الزراعي': 'الزراعة',
}
STATES = ('جديدة', 'قيد التنفيذ', 'متعطلة', 'بانتظار المالك', 'مكتملة', 'ملغاة')
CLOSED = STATES[-2:]
GUIDE = (
    'سجل المتابعة الداخلي لمجموعة شدرة — لا يرسل أو يشتري أو يغير المخزون أو الحسابات.\n'
    'اكتب الأمر مباشرة من محادثة مروان دون مرفق أو اجتماع:\n'
    'سجل مهمة شدرة: النشاط | وصف المهمة | الموعد YYYY-MM-DD\n'
    'حدث مهمة شدرة: رقم المهمة | الحالة | الملاحظة أو دليل التحديث\n'
    'اعرض مهام شدرة\nتقرير مجموعة شدرة\n'
    'الأنشطة: ' + '، '.join(UNITS) + '\nالحالات: ' + '، '.join(STATES) +
    '\nلا تعتبر المهمة المكتملة إثباتًا مستقلًا لعملية ميدانية؛ الحالة حسب تحديث المدير.'
)
_DIGITS = str.maketrans('٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹', '01234567890123456789')


def parse(text):
    """Only exact commands received directly from the authenticated office request."""
    t = str(text or '').strip().translate(_DIGITS)
    if t == 'طريقة إدارة مهام شدرة':
        return ('help',)
    if t == 'اعرض مهام شدرة':
        return ('list',)
    if t == 'تقرير مجموعة شدرة':
        return ('report',)
    verb, sep, rest = t.partition(':')
    if verb.strip() not in {'سجل مهمة شدرة', 'حدث مهمة شدرة'}:
        return None
    fields = [x.strip() for x in rest.split('|')] if sep else []
    if len(fields) != 3 or any('\n' in x or '\r' in x for x in fields):
        return ('error', 'اكتب الحقول الثلاثة في سطر واحد كما في الدليل.')
    if verb.strip() == 'سجل مهمة شدرة':
        unit = UNIT_ALIASES.get(fields[0], fields[0])
        if unit not in UNITS or not 1 <= len(fields[1]) <= 400:
            return ('error', 'حدد نشاطًا معتمدًا ووصفًا للمهمة (حتى 400 حرف).')
        try:
            if not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', fields[2]):
                raise ValueError()
            due = dt.date.fromisoformat(fields[2])
        except ValueError:
            return ('error', 'اكتب موعدًا صحيحًا بصيغة YYYY-MM-DD.')
        return 'add', unit, fields[1], due
    ref, state, note = fields
    if not re.fullmatch(r'[1-9][0-9]{0,17}', ref) or state not in STATES or not 1 <= len(note) <= 400:
        return ('error', 'اكتب رقم المهمة وحالة معتمدة وملاحظة واضحة (حتى 400 حرف).')
    return 'update', int(ref), state, note


def init(c):
    c.execute("""CREATE TABLE IF NOT EXISTS shadra_management_tasks (
        id BIGSERIAL PRIMARY KEY, owner TEXT NOT NULL, unit TEXT NOT NULL,
        title TEXT NOT NULL, due_on DATE NOT NULL, state TEXT NOT NULL,
        note TEXT NOT NULL DEFAULT '', created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW())""")
    c.execute("""CREATE INDEX IF NOT EXISTS shadra_tasks_owner_id
        ON shadra_management_tasks(owner, id DESC)""")
    c.execute("""CREATE TABLE IF NOT EXISTS shadra_management_updates (
        id BIGSERIAL PRIMARY KEY, task_id BIGINT NOT NULL REFERENCES shadra_management_tasks(id),
        owner TEXT NOT NULL, state TEXT NOT NULL, note TEXT NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW())""")


def _line(row):
    return (f"#{row['id']} | {row['unit']} | {row['title']} | {row['due_on']} | {row['state']}"
            + (f" | {row['note']}" if row['note'] else ''))


def _report(c, owner):
    today = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=2)).date()
    rows = c.execute("""SELECT unit, state, COUNT(*) AS total,
        SUM(CASE WHEN due_on < %s AND state NOT IN (%s, %s) THEN 1 ELSE 0 END) AS overdue
        FROM shadra_management_tasks WHERE owner=%s GROUP BY unit, state""",
        (today, *CLOSED, owner)).fetchall()
    by_unit = {unit: {state: 0 for state in STATES} for unit in UNITS}
    late = dict.fromkeys(UNITS, 0)
    for row in rows:
        if row['unit'] in by_unit and row['state'] in STATES:
            by_unit[row['unit']][row['state']] = row['total']
            late[row['unit']] += row['overdue'] or 0
    lines = ['تقرير متابعة مجموعة شدرة — حالة المهام المسجلة فقط:']
    for unit, states in by_unit.items():
        if not sum(states.values()):
            lines.append(f'• {unit}: لا توجد مهام مسجلة.')
            continue
        pending = sum(states[s] for s in STATES if s not in CLOSED)
        lines.append(f"• {unit}: مفتوحة {pending} | مكتملة {states['مكتملة']} | متأخرة {late[unit]}"
                     f" | متعطلة {states['متعطلة']} | بانتظار المالك {states['بانتظار المالك']}"
                     f" | ملغاة {states['ملغاة']}")
    lines.append('هذه مؤشرات متابعة داخلية وليست أرقام إنتاج أو مبيعات فعلية.')
    return '\n'.join(lines)


def execute(c, owner, command):
    if not isinstance(owner, str) or not owner.startswith('office:') or not owner[7:]:
        return 'سجل مجموعة شدرة متاح للمدير من صفحة المكتب فقط.'
    action, *args = command
    if action == 'help':
        return GUIDE
    if action == 'error':
        return args[0] + '\n\n' + GUIDE
    if action not in {'add', 'update', 'list', 'report'}:
        return 'أمر مهام غير معروف.'
    init(c)
    if action == 'list':
        rows = c.execute("""SELECT * FROM shadra_management_tasks WHERE owner=%s
            ORDER BY id DESC LIMIT 25""", (owner,)).fetchall()
        return ('آخر 25 مهمة مسجلة:\n' + '\n'.join(_line(row) for row in rows)
                if rows else 'لا توجد مهام مسجلة لمجموعة شدرة.')
    if action == 'report':
        return _report(c, owner)
    if action == 'add':
        unit, title, due = args
        row = c.execute("""INSERT INTO shadra_management_tasks(owner,unit,title,due_on,state)
            VALUES (%s,%s,%s,%s,%s) RETURNING *""", (owner, unit, title, due, STATES[0])).fetchone()
        return 'حُفظت المهمة في سجل المتابعة الداخلي:\n' + _line(row)
    ref, state, note = args
    row = c.execute("""UPDATE shadra_management_tasks SET state=%s, note=%s, updated_at=NOW()
        WHERE owner=%s AND id=%s RETURNING *""", (state, note, owner, ref)).fetchone()
    if not row:
        return 'رقم المهمة غير موجود في سجلك.'
    c.execute("""INSERT INTO shadra_management_updates(task_id,owner,state,note)
        VALUES (%s,%s,%s,%s)""", (ref, owner, state, note))
    return 'حُدثت حالة المتابعة حسب إفادة المدير، دون إجراء ميداني:\n' + _line(row)
