"""Owner-requested (20 Nov 2026): Noura follows up the collection of an issued invoice on WhatsApp with the person
responsible for paying it. Each reminder is prepared with a «نفذ» code (nothing is sent without the owner), sent in the
exact text of the approved UTILITY template (reaches the payer outside the 24h window), and logged. Open invoices whose
last reminder is ≥ REMIND_DAYS old are listed to the owner each morning so the next reminder is one approval away.
"""
import asyncio
import datetime as dt
import os
import re

from app.storage import db, utcnow

TEMPLATE = 'afaaq_transport_payment_reminder_v1_ar'
REMIND_DAYS = int(os.getenv('COLLECTION_REMIND_DAYS', '3'))
RIYADH = dt.timezone(dt.timedelta(hours=3))
_READY = False


def body(name, number, date, amount):
    return (f'السلام عليكم {name}،\n'
            f'نذكّركم بفاتورة آفاق طويق للتخليص الجمركي رقم {number} بتاريخ {date} بمبلغ {amount} ريال.\n'
            'نأمل التكرم بالسداد، ويسعدنا تزويدكم بنسخة الفاتورة وبيانات الحساب البنكي أو كشف الحساب عند الطلب.\n'
            'للاستفسار ردّوا على هذه الرسالة أو اتصلوا على 0507665873.')


def template_spec():
    return {'name': TEMPLATE, 'language': 'ar', 'category': 'UTILITY', 'components': [
        {'type': 'body', 'text': body('{{1}}', '{{2}}', '{{3}}', '{{4}}'),
         'example': {'body_text': [['مؤسسة المثال', '3613', '2026-10-27', '7,131.55']]}}]}


async def ensure_template():
    from app import zernio_whatsapp as wa
    async with wa.client() as c:
        await wa.validate_account(c)
        for item in await wa.templates(c):
            if item.get('name') == TEMPLATE and item.get('language') == 'ar':
                return str(item.get('status') or 'UNKNOWN')
        result = await c.post(wa.BASE + '/whatsapp/templates', json={'accountId': wa.account_id(), **template_spec()})
        return 'SUBMITTED' if result.is_success else 'CREATE_FAILED_' + str(result.status_code)


def init():
    global _READY
    if _READY:
        return
    with db() as c:
        c.execute('''CREATE TABLE IF NOT EXISTS invoice_collections(id BIGSERIAL PRIMARY KEY, invoice_no TEXT NOT NULL UNIQUE,
            customer TEXT NOT NULL, contact_name TEXT, phone TEXT NOT NULL, amount NUMERIC(14,2) NOT NULL, invoice_date DATE,
            status TEXT NOT NULL DEFAULT 'open', reminders INTEGER NOT NULL DEFAULT 0, last_sent_at TIMESTAMPTZ,
            paid_at TIMESTAMPTZ, notes TEXT, created_at TIMESTAMPTZ NOT NULL)''')
        # Owner (21 Dec 2026): «تابعي لي تحصيل المطالبة دي في قروب abid» — a claim can be followed in the client's group.
        for col in ("channel TEXT NOT NULL DEFAULT 'phone'", 'group_conv TEXT', 'group_name TEXT', 'doc BYTEA', 'doc_name TEXT'):
            c.execute('ALTER TABLE invoice_collections ADD COLUMN IF NOT EXISTS ' + col)
    _READY = True


def phone_digits(value):
    from app.customer_care import digits
    return digits(value)


def _money(value):
    text = str(value or '').translate(str.maketrans('٠١٢٣٤٥٦٧٨٩٫٬', '0123456789.,')).replace(',', '')
    m = re.search(r'\d+(?:\.\d+)?', text)
    return float(m.group(0)) if m else 0.0


def message(row):
    name = row.get('contact_name') or row['customer']
    date = row['invoice_date'].isoformat() if row.get('invoice_date') else '-'
    return body(name, row['invoice_no'], date, f"{float(row['amount']):,.2f}")


def add(invoice_no, customer, amount, phone, contact_name='', invoice_date=None, notes=''):
    """Register (or update) the invoice to follow. Returns the row."""
    init()
    number = re.sub(r'[^\w-]', '', str(invoice_no or ''))[:40]
    phone = phone_digits(phone)
    value = _money(amount)
    if not number or not phone or value <= 0 or len(str(customer or '').strip()) < 2:
        raise ValueError('ناقص: رقم الفاتورة، اسم العميل، المبلغ، ورقم جوال المسؤول عن السداد.')
    try:
        date = dt.date.fromisoformat(str(invoice_date)[:10]) if invoice_date else None
    except ValueError:
        date = None
    with db() as c:
        return c.execute('''INSERT INTO invoice_collections(invoice_no,customer,contact_name,phone,amount,invoice_date,notes,created_at)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(invoice_no) DO UPDATE SET customer=EXCLUDED.customer,
            contact_name=COALESCE(NULLIF(EXCLUDED.contact_name,''),invoice_collections.contact_name), phone=EXCLUDED.phone,
            amount=EXCLUDED.amount, invoice_date=COALESCE(EXCLUDED.invoice_date,invoice_collections.invoice_date),
            notes=COALESCE(NULLIF(EXCLUDED.notes,''),invoice_collections.notes) RETURNING *''',
                         (number, ' '.join(str(customer).split())[:200], ' '.join(str(contact_name or '').split())[:80], phone,
                          value, date, str(notes or '')[:300], utcnow())).fetchone()


def group_text(row):
    """First post carries the claim file; later ones are short reminders in the same group."""
    amount = f"{float(row['amount']):,.2f}"
    if not row.get('reminders'):
        return (f"السلام عليكم،\nمرفق مطالبة آفاق طويق رقم {row['invoice_no']} بمبلغ {amount} ريال.\n"
                'نأمل التكرم بالسداد وإرسال إيصال التحويل هنا في القروب.\nشاكرين تعاونكم — آفاق طويق')
    return (f"السلام عليكم، تذكير ودي بمطالبة آفاق طويق رقم {row['invoice_no']} بمبلغ {amount} ريال، ما زالت بانتظار السداد.\n"
            'نأمل التكرم بالسداد وإرسال الإيصال هنا. شكرًا لكم — آفاق طويق')


def add_group(invoice_no, customer, amount, conversation, group_name, doc=None, doc_name='', invoice_date=None, notes=''):
    """Register (or update) a claim followed in the client's WhatsApp group. Returns the row."""
    init()
    number = re.sub(r'[^\w-]', '', str(invoice_no or ''))[:40]
    value = _money(amount)
    if not number or value <= 0 or len(str(customer or '').strip()) < 2 or not conversation:
        raise ValueError('ناقص: رقم المطالبة، اسم العميل، المبلغ، وقروب العميل.')
    try:
        date = dt.date.fromisoformat(str(invoice_date)[:10]) if invoice_date else None
    except ValueError:
        date = None
    with db() as c:
        return c.execute('''INSERT INTO invoice_collections(invoice_no,customer,phone,amount,invoice_date,notes,created_at,
            channel,group_conv,group_name,doc,doc_name) VALUES(%s,%s,'',%s,%s,%s,%s,'group',%s,%s,%s,%s)
            ON CONFLICT(invoice_no) DO UPDATE SET customer=EXCLUDED.customer, amount=EXCLUDED.amount, channel='group',
            group_conv=EXCLUDED.group_conv, group_name=EXCLUDED.group_name,
            doc=COALESCE(EXCLUDED.doc,invoice_collections.doc), doc_name=COALESCE(NULLIF(EXCLUDED.doc_name,''),invoice_collections.doc_name),
            invoice_date=COALESCE(EXCLUDED.invoice_date,invoice_collections.invoice_date),
            notes=COALESCE(NULLIF(EXCLUDED.notes,''),invoice_collections.notes) RETURNING *''',
                         (number, ' '.join(str(customer).split())[:200], value, date, str(notes or '')[:300], utcnow(),
                          conversation, str(group_name or '')[:120], doc, str(doc_name or '')[:120])).fetchone()


WEB = 'web:'  # group_conv prefix: a client group reached only through WhatsApp Web on the work computer


def web_groups(days=3):
    """Group names the work computer's WhatsApp Web actually opened and read in the last days (runner steps)."""
    with db() as c:
        rows = c.execute("""SELECT DISTINCT text FROM runner_steps WHERE ok AND created_at > now() - (%s || ' days')::interval
                            AND text LIKE %s""", (str(days), '%قرأت%قروب «%')).fetchall()
    names = []
    for r in rows:
        m = re.search(r'قروب «([^»]{2,60})»', r['text'] or '')
        if m and m.group(1) not in names:
            names.append(m.group(1))
    return names


def match_web_group(hint, names):
    """One WhatsApp Web group whose name contains every word of the hint (owner: «قروب abid» = «Abid fast / Afaq twiq»)."""
    words = [w for w in re.findall(r'[\w\u0600-\u06FF]+', str(hint or '').lower()) if len(w) >= 3]
    if not words:
        return None
    hits = [n for n in names if all(w in n.lower() for w in words)]
    return hits[0] if len(hits) == 1 else None


def _send_web(row, text, first):
    """Queue the post on the work computer's WhatsApp Web: the claim PDF first (first time), then the text."""
    import base64
    from app import agent_runner
    group = row['group_conv'][len(WEB):]
    purpose = ('collect:' + row['invoice_no'])[:20]
    ids = []
    if first:
        tid, err = agent_runner.create_task('wa_group_post', {'group': group, 'text': '', 'purpose': purpose,
                                                             'file_b64': base64.b64encode(bytes(row['doc'])).decode(),
                                                             'file_name': row.get('doc_name') or f"claim-{row['invoice_no']}.pdf"},
                                            'نورة — تحصيل')
        if not tid:
            return f"⚠️ لم يُجهز إرسال ملف المطالبة في قروب «{group}»: {err}"
        ids.append(tid)
    tid, err = agent_runner.create_task('wa_group_post', {'group': group, 'text': text, 'purpose': purpose}, 'نورة — تحصيل')
    if not tid:
        return f"⚠️ لم يُجهز إرسال طلب السداد في قروب «{group}»: {err}"
    ids.append(tid)
    with db() as c:
        c.execute('UPDATE invoice_collections SET reminders=reminders+1,last_sent_at=%s WHERE id=%s', (utcnow(), row['id']))
    print('COLLECTION_GROUP_QUEUED_WEB', row['invoice_no'], ids, flush=True)
    return (f"📤 أُرسل {'ملف المطالبة وطلب السداد' if first else 'تذكير السداد'} لـ{row['invoice_no']} "
            f"({float(row['amount']):,.2f} ريال) لقروب «{group}» عبر واتساب ويب على جهاز العمل (مهام {', '.join(map(str, ids))}). "
            f"إن تعذر النشر يصلك تنبيه. أتابعها وأذكّرك بعد {REMIND_DAYS} أيام إن لم تُسدد.")


def web_post_failed(invoice_no):
    """WhatsApp Web could not post: undo the counted reminder and tell the owner — never resend privately."""
    with db() as c:
        c.execute('UPDATE invoice_collections SET reminders=GREATEST(reminders-1,0) WHERE invoice_no=%s', (invoice_no,))
    try:
        from app.owner_briefing import deliver
        from app.transport_desk import run_async
        run_async(lambda: deliver(f'⚠️ نورة: لم يُنشر طلب سداد المطالبة {invoice_no} في قروب العميل من واتساب ويب '
                                  '(جهاز العمل/واتساب ويب). لم يُرسل شيء للعميل؛ أعد الطلب بعد التأكد من واتساب ويب.'), timeout=60)
    except Exception as exc:
        print('COLLECTION_WEB_FAILED', invoice_no, type(exc).__name__, str(exc)[:120], flush=True)


def _send_group(row):
    from app import customer_groups, statement_groups
    from app.transport_desk import run_async
    text = group_text(row)
    first = not row.get('reminders') and row.get('doc')
    if str(row.get('group_conv') or '').startswith(WEB):
        return _send_web(row, text, first)
    try:
        if first:
            run_async(lambda: statement_groups.send_pdf(row['group_conv'], bytes(row['doc']), row.get('doc_name') or
                                                        f"claim-{row['invoice_no']}.pdf", text), timeout=90)
        else:
            customer_groups.send(row['group_conv'], text)
    except Exception as exc:
        print('COLLECTION_GROUP_SEND', row['invoice_no'], type(exc).__name__, str(exc)[:160], flush=True)
        return f"⚠️ لم يُرسل في قروب «{row.get('group_name') or ''}»: {str(exc)[:200] or type(exc).__name__}"
    with db() as c:
        c.execute('UPDATE invoice_collections SET reminders=reminders+1,last_sent_at=%s WHERE id=%s', (utcnow(), row['id']))
    print('COLLECTION_GROUP_SENT', row['invoice_no'], row['reminders'] + 1, flush=True)
    return (f"✅ أُرسلت {'المطالبة (PDF) مع طلب السداد' if first else 'رسالة تذكير بالسداد'} لـ{row['invoice_no']} "
            f"({float(row['amount']):,.2f} ريال) في قروب «{row.get('group_name') or ''}». أتابعها وأذكّرك بعد {REMIND_DAYS} أيام إن لم تُسدد.")


def get(invoice_no):
    init()
    with db() as c:
        return c.execute('SELECT * FROM invoice_collections WHERE invoice_no=%s', (re.sub(r'[^\w-]', '', str(invoice_no or '')),)).fetchone()


def send(invoice_no):
    """After «نفذ»: send the reminder (template text) and log it."""
    row = get(invoice_no)
    if not row:
        return 'الفاتورة غير مسجلة للمتابعة؛ لم يُرسل شيء.'
    if row['status'] != 'open':
        return f"الفاتورة {row['invoice_no']} مسددة/مغلقة؛ لم يُرسل شيء."
    if row.get('channel') == 'group':
        return _send_group(row)
    import threading
    from contextvars import copy_context
    from app import zernio_whatsapp as z
    box = {}

    def run():
        try:
            # Owner 23 Dec 2026: «نفذ 72D422» was refused («الرد الآلي موقوف لهذه المحادثة»). A reminder sent after the
            # verified manager's «نفذ» is a reviewed send, not an automatic reply: a takeover pause does not block it.
            with z.manual_dispatch():
                box['result'] = asyncio.run(z.send(row['phone'], message(row)))
        except Exception as error:
            box['error'] = error
    worker = threading.Thread(target=copy_context().run, args=(run,))
    worker.start()
    worker.join(60)
    if 'error' in box:
        return f"تعذر إرسال التذكير: {str(box['error'])[:200]}"
    if 'result' not in box:
        return 'لم يتأكد إرسال التذكير خلال دقيقة؛ راجع المحادثة قبل إعادة المحاولة.'
    with db() as c:
        c.execute('UPDATE invoice_collections SET reminders=reminders+1,last_sent_at=%s WHERE id=%s', (utcnow(), row['id']))
    return (f"✅ أُرسل تذكير الفاتورة {row['invoice_no']} ({float(row['amount']):,.2f} ريال) إلى "
            f"{row.get('contact_name') or row['customer']} (+{row['phone']}). أتابعها وأذكّرك بعد {REMIND_DAYS} أيام إن لم تُسدد.")


def mark_paid(invoice_no):
    init()
    with db() as c:
        row = c.execute("UPDATE invoice_collections SET status='paid',paid_at=%s WHERE invoice_no=%s RETURNING *",
                        (utcnow(), re.sub(r'[^\w-]', '', str(invoice_no or '')))).fetchone()
    return (f"✅ أغلقت متابعة الفاتورة {row['invoice_no']} كمسددة. لا تنسَ تسجيل القبض (record_payment) ليُخصم من الرصيد."
            if row else 'لم أجد الفاتورة في المتابعة.')


def open_text():
    init()
    with db() as c:
        rows = c.execute("SELECT * FROM invoice_collections WHERE status='open' ORDER BY invoice_date NULLS LAST, id").fetchall()
    if not rows:
        return 'لا توجد فواتير تحت المتابعة.'
    today = dt.datetime.now(RIYADH).date()
    lines = []
    for r in rows:
        age = (today - r['invoice_date']).days if r.get('invoice_date') else None
        last = r['last_sent_at'].astimezone(RIYADH).strftime('%Y-%m-%d') if r.get('last_sent_at') else 'لم يُرسل'
        lines.append(f"• {r['invoice_no']} — {r['customer']}: {float(r['amount']):,.2f} ريال"
                     + (f' (عمرها {age} يوم)' if age is not None else '') + f" — تذكيرات {r['reminders']} (آخرها {last})"
                     + (f" — قروب «{r['group_name']}»" if r.get('channel') == 'group' else ''))
    return 'فواتير تحت متابعة التحصيل:\n' + '\n'.join(lines)


def due_text():
    """Morning list for the owner: open invoices whose last reminder is ≥ REMIND_DAYS old."""
    init()
    with db() as c:
        rows = c.execute("""SELECT * FROM invoice_collections WHERE status='open' AND last_sent_at IS NOT NULL
            AND last_sent_at <= now() - (%s || ' days')::interval ORDER BY last_sent_at""", (str(REMIND_DAYS),)).fetchall()
    if not rows:
        return ''
    return ('💰 نورة: فواتير ما زالت بلا سداد بعد آخر تذكير — اكتب لنورة «ذكّر بالفاتورة <رقم>» لتجهيز التذكير التالي:\n'
            + '\n'.join(f"• {r['invoice_no']} — {r['customer']}: {float(r['amount']):,.2f} ريال (تذكيرات {r['reminders']})" for r in rows))


def register_worker(app):
    async def loop():
        from starlette.concurrency import run_in_threadpool
        from app.owner_briefing import deliver
        await asyncio.sleep(330)
        try:
            print('PAYMENT_REMINDER_TEMPLATE', await ensure_template(), flush=True)
        except Exception as exc:
            print('PAYMENT_REMINDER_TEMPLATE', 'ERROR_' + type(exc).__name__, flush=True)
        sent_day = None
        while True:
            try:
                now = dt.datetime.now(RIYADH)
                if now.hour == 9 and sent_day != now.date():
                    sent_day = now.date()
                    text = await run_in_threadpool(due_text)
                    if text:
                        await deliver(text)
                    from app import job_files
                    due = await run_in_threadpool(job_files.due_today_text)
                    if due:
                        await deliver(due)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                print('COLLECTION_WORKER', type(exc).__name__, str(exc)[:160], flush=True)
            await asyncio.sleep(600)

    @app.on_event('startup')
    async def start():
        app.state.collection_worker = asyncio.create_task(loop())
