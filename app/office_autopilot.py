"""The office answers the customer's group the moment shipment documents arrive (owner, 31 Dec 2026: «المفروض المكتب
يستلم اي شي يرد عبر الواتساب وينفذو» — and Mawaqid's new documents sat in their group with nobody telling them the
office had them). One receipt per group and bill; no prices, no promises of dates; covered by the owner's standing
approval (app/standing_approval.py)."""
import os
import re

from app.storage import db

INTERNAL = re.compile(r'سكرتارية|الإدارة|الادارة|المحاسبة|شدرة|الشدريسي|فريق|موظفين|team', re.I)


def init(c):
    c.execute('''CREATE TABLE IF NOT EXISTS office_group_acks(key TEXT PRIMARY KEY, grp TEXT, bill TEXT, task_id BIGINT,
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW())''')


def ack_text(docs):
    bills = list(dict.fromkeys(str(d.get('bill_no') or '').strip() for d in docs if d.get('bill_no')))
    boxes = list(dict.fromkeys(str(x).strip() for d in docs for x in (d.get('container_numbers') or []) if str(x).strip()))
    lines = ['✅ آفاق طويق — استلمنا مستندات الشحنة']
    if bills:
        lines.append('• البوليصة: ' + '، '.join(bills[:3]))
    if boxes:
        lines.append('• الحاويات: ' + '، '.join(boxes[:6]))
    lines.append('فتحنا ملف الشحنة، والجاري الآن: طلب إذن التسليم من الخط الملاحي ومتابعة موعد الوصول، ثم تجهيز البيان الجمركي. '
                 'نبلغكم هنا بكل خطوة.')
    return '\n'.join(lines)


def ack(group, docs):
    """Queue the receipt in the customer's group once per (group, bill). Returns the runner task id or None."""
    if os.getenv('OFFICE_GROUP_ACK', '1') != '1' or not group or INTERNAL.search(group):
        return None
    bills = sorted({str(d.get('bill_no') or '').upper() for d in docs or [] if d.get('bill_no')})
    boxes = sorted({str(x).upper() for d in docs or [] for x in (d.get('container_numbers') or [])})
    ref = ','.join(bills) or ','.join(boxes)
    if not ref:
        return None
    key = f'{group}|{ref}'[:400]
    with db() as c:
        init(c)
        if not c.execute('INSERT INTO office_group_acks(key,grp,bill) VALUES(%s,%s,%s) ON CONFLICT DO NOTHING RETURNING key',
                         (key, group[:200], ref[:200])).fetchone():
            return None
    from app import agent_runner
    tid, err = agent_runner.create_task('wa_group_post', {'group': group, 'text': ack_text(docs), 'purpose': 'customer_ack'},
                                        'هند — تأكيد استلام')
    with db() as c:
        c.execute('UPDATE office_group_acks SET task_id=%s WHERE key=%s', (tid, key))
    print('OFFICE_GROUP_ACK', group[:40], ref[:60], tid, err or '', flush=True)
    return tid
