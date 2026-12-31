"""Every piece of work that reaches the Afaq WhatsApp number goes to the virtual office (owner, 27 Nov 2026: «بما انو رقم
الجوال هذا والقروبات الفيها اصبحت مخصصة لافاق طويق انا عايز اي شغل يرد للواتساب يروح للمكتب الافتراضي ويشتغلو عليه»).

Private customer chats: after the customer agent has queued its own reply, the request (text that asks for something, or
a document / photo) is kept here; when the customer has been quiet for a few minutes the whole burst is handed to the
right department manager (transport → خالد, clearance → فيصل, containers → سلطان, finance → نورة, else خدمة العملاء),
who does the internal work with his tools and prepares the next reply. Nothing is sent to the customer from here: any
outside message still waits for «نفذ». The owner gets a WhatsApp update only when a «نفذ» code is waiting for him;
everything else is in the department's history in the office.
Groups are handled the same way by group_dispatch (now every request, answered or not).
OFFICE_INBOX_ENABLED=0 turns it off; OFFICE_INBOX_DAILY_CAP (default 60) caps the department runs per day.
"""
import asyncio
import datetime as dt
import json
import os
import re
import threading

from app.storage import db, utcnow

RIYADH = dt.timezone(dt.timedelta(hours=3))
QUIET_MINUTES = 3
CODE = re.compile(r'نفذ\s+[A-F0-9]{6}')
_LOCK = threading.Lock()
_READY = False


def enabled():
    return os.getenv('OFFICE_INBOX_ENABLED', '1') != '0'


def daily_cap():
    try:
        return max(0, int(os.getenv('OFFICE_INBOX_DAILY_CAP', '60')))
    except ValueError:
        return 60


def init():
    global _READY
    if _READY:
        return
    with db() as c:
        c.execute('''CREATE TABLE IF NOT EXISTS office_inbox(id BIGSERIAL PRIMARY KEY, channel TEXT NOT NULL DEFAULT 'customer',
            account_id TEXT NOT NULL, conversation_id TEXT NOT NULL, message_id TEXT NOT NULL UNIQUE, sender TEXT NOT NULL DEFAULT '',
            sender_name TEXT NOT NULL DEFAULT '', text TEXT NOT NULL DEFAULT '', media INTEGER NOT NULL DEFAULT 0,
            received_at TIMESTAMPTZ NOT NULL, dispatched_at TIMESTAMPTZ, dept TEXT, result TEXT)''')
        c.execute("ALTER TABLE office_inbox ADD COLUMN IF NOT EXISTS media_ids TEXT NOT NULL DEFAULT ''")
        c.execute('CREATE INDEX IF NOT EXISTS office_inbox_open ON office_inbox(conversation_id, received_at) WHERE dispatched_at IS NULL')
    _READY = True


def keep(account_id, conversation_id, message_id, sender, sender_name, text, media, at=None, media_ids=None):
    """Called from the customer intake (never raises). Only work: a request / question, or files."""
    try:
        if not enabled() or not conversation_id or not message_id:
            return False
        from app.group_watch import important
        if not important(text, media):
            return False
        init()
        with db() as c:
            row = c.execute('''INSERT INTO office_inbox(account_id,conversation_id,message_id,sender,sender_name,text,media,received_at,media_ids)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(message_id) DO NOTHING RETURNING id''',
                            (account_id, conversation_id, str(message_id)[:255], re.sub(r'\D', '', str(sender or ''))[:20],
                             str(sender_name or '')[:120], str(text or '')[:4000], int(media or 0), at or utcnow(),
                             ','.join(str(x or '') for x in (media_ids or []))[:2000])).fetchone()
        return bool(row)
    except Exception as exc:
        print('OFFICE_INBOX_KEEP', type(exc).__name__, str(exc)[:120], flush=True)
        return False


def pending(now=None):
    """Bursts (one conversation) whose last message is older than QUIET_MINUTES, last 2 days, not yet handed over."""
    now = now or utcnow()
    init()
    with db() as c:
        convs = c.execute('''SELECT conversation_id, MAX(received_at) last FROM office_inbox WHERE dispatched_at IS NULL
            AND received_at > %s GROUP BY conversation_id HAVING MAX(received_at) <= %s ORDER BY MIN(received_at) LIMIT 5''',
                          (now - dt.timedelta(days=2), now - dt.timedelta(minutes=QUIET_MINUTES))).fetchall()
        return [c.execute('''SELECT * FROM office_inbox WHERE conversation_id=%s AND dispatched_at IS NULL AND received_at > %s
            ORDER BY received_at''', (r['conversation_id'], now - dt.timedelta(days=2))).fetchall() for r in convs]


def runs_today():
    init()
    start = dt.datetime.combine(utcnow().astimezone(RIYADH).date(), dt.time(0), RIYADH)
    with db() as c:
        n = c.execute("SELECT COUNT(DISTINCT conversation_id || dept) n FROM office_inbox WHERE dispatched_at >= %s AND dept IS DISTINCT FROM 'none'", (start,)).fetchone()['n']
        try:
            n += c.execute('''SELECT COUNT(DISTINCT conversation_id || sender) n FROM whatsapp_group_messages WHERE dispatched_at >= %s
                AND dispatch_dept IS DISTINCT FROM 'none' ''',
                           (start,)).fetchone()['n']
        except Exception:
            pass
    return n


def _customer_line(burst):
    """Who the customer is for us: name / number / open shipment file, when known."""
    head = burst[-1]
    who = head['sender_name'] or ('+' + head['sender'] if head['sender'] else 'عميل')
    extra = ''
    try:
        from app import shipment_files
        files = shipment_files.find(head['sender'][-9:]) if head['sender'] else []
        if files:
            extra = f" — ملف شحنة مفتوح: {files[0].get('bill_no') or ''} ({files[0].get('customer') or ''})"
    except Exception:
        pass
    return who + (f" (+{head['sender']})" if head['sender'] and head['sender_name'] else '') + extra


TEAM_ASK = {  # owner, 16 Dec 2026: shipment documents the team sends → each department does its part
    # Owner, 29 Dec 2026: «سلطان يشوف التتبع وفاتورة الوكيل، فيصل يخزن البيان — المكتب كلو المفروض يكون شغال».
    'containers': ('مستندات شحنة وصلت على واتساب الوكيل، وملف الشحنة فُتح/حُدّث تلقائيًا من البوليصة. شغلك كله الآن بدون انتظار: '
                   '1) تتبّع الشحنة (track_shipment بالبوليصة أو الحاوية) واذكر موعد الوصول؛ إن كان الخط بلا تتبع إلكتروني اسأل الوكيل. '
                   '2) جهّز طلب فاتورة الوكيل الملاحي وأمر التسليم (D/O) بالبوليصة واسم المستورد، مع سؤال موعد الوصول في نفس الرسالة — '
                   'أرسلها لإيميل الوكيل المكتوب في المستند نفسه (إشعار الوصول/البوليصة) إن وُجد، وإلا للمسجل في دليل الوكلاء — تُرسل فورًا بموافقة المالك الدائمة. '
                   '3) سلّم فيصل بـ clearance_handoff.'),
    'saber': ('راجعي مستندات سابر الفعلية، وقارني الشهادة مع الفاتورة والبنود والكميات. إن احتاجت إصدارًا جهزي الملف الداخلي وخطة الإصدار وحددي النواقص، ثم سلّمي فيصل النتيجة. لا تقديم أو سداد خارجي.'),
    'clearance': ('مستندات شحنة وصلت على واتساب الوكيل. شغلك: اعرض الملفات بـ team_documents واقرأها، طابق الفاتورة وسابر والبوليصة، '
                  'وجهّز ورقة الإدخال. المنفذ من البوليصة (ميناء التفريغ جدة = ميناء جده الاسلامي) — لا تسأل عنه. '
                  'إذا اكتملت البيانات خزّن البيان مسودة في فسح بنفسك (fasah_declaration) — مسودة فقط، لا تقديم ولا سداد. '
                  'إذا نقص شيء (مثل مبلغ الشحن لفاتورة FOB/EXW) قل الناقص بالاسم في سطر واحد، وأكمل الباقي.'),
}
SHIPPING = re.compile(r'bill of lading|b/l|بوليص|container|حاوي|vessel|سفينة|msc|maersk|cosco|hapag|cma|one line|evergreen', re.I)


def shipping_docs(docs):
    return any(d.get('bill_no') or d.get('container_numbers') for d in docs or [])


def dispatch_departments(key, team, text, docs):
    """Which desks work on one burst. Owner, 29 Dec 2026: «أي شي يرد لواتساب الوكيل المكتب يتعامل معاه كعمل ويتوزع
    المستندات لأصحاب الاختصاص مباشرة» — a shipment document (B/L, containers) from anyone (team, customer, group)
    goes to سلطان and فيصل (+ سابر when a certificate is there), besides the desk the message itself asked for."""
    from app import group_dispatch
    keys = [key]
    if shipping_docs(docs) and key != 'none':
        cert = group_dispatch.saber_evidence(text, docs)
        desks = ['containers', 'saber', 'clearance'] if cert else ['containers', 'clearance']
        return ([key] if key not in desks else []) + desks
    if team and key in ('clearance', 'containers', 'saber'):
        other_docs = [d for d in docs if d.get('document_kind') != 'saber_certificate']
        cert = group_dispatch.saber_evidence(text, docs)
        shipping = SHIPPING.search(json.dumps(other_docs, ensure_ascii=False) + ' ' + str(text or ''))
        if shipping or any(d.get('bill_no') or d.get('container_numbers') for d in docs):
            keys = ['containers', 'saber', 'clearance'] if cert else ['containers', 'clearance']
        elif key in ('clearance', 'containers'):
            # a shipment document from the team always reaches both desks (owner, 29 Dec 2026)
            keys = (['saber'] if cert else []) + ['containers', 'clearance']
    return keys


def open_files(docs, text=''):
    """Open/refresh the shipment file from every B/L read in the team's documents, before the desks start."""
    out = []
    for d in docs or []:
        if d.get('bill_no') or d.get('container_numbers'):
            try:
                from app import shipping_docs
                shipping_docs.register(d, text)
                out.append(str(d.get('bill_no') or ''))
            except Exception as exc:
                print('OFFICE_INBOX_FILE', type(exc).__name__, str(exc)[:120], flush=True)
    return out


def dispatch(burst):
    from app import group_dispatch, virtual_office
    team = str(burst[-1]['conversation_id']).startswith('staffdoc:')
    text = ' '.join(' '.join(str(m['text']).split()) for m in burst if m['text'])[:1500]
    files = sum(int(m['media'] or 0) for m in burst)
    docs = group_dispatch._read_pdfs(burst, limit=6 if team else 3) if files else []
    key = group_dispatch.classify(text, docs)
    keys = dispatch_departments(key, team, text, docs)
    if 'containers' in keys and shipping_docs(docs):
        open_files(docs, text)
    if key == 'none':  # owner 16 Dec 2026: not office work → no department run, no owner update
        with db() as c:
            c.execute("UPDATE office_inbox SET dispatched_at=%s, dept='none' WHERE id = ANY(%s)", (utcnow(), [m['id'] for m in burst]))
        print('OFFICE_IGNORED customer', text[:80], flush=True)
        return '', False
    who = 'فريق آفاق طويق' if team else _customer_line(burst)
    notes, needs = [], False
    for k in keys:
        person = virtual_office.DEPARTMENTS[k].get('person') or k
        if team:
            request = (f'{who} أرسل {files} مستند على واتساب الوكيل'
                       + (('\nما قرأته من المستندات:\n' + json.dumps(docs, ensure_ascii=False)[:3500]) if docs else '')
                       + '\n\n' + TEAM_ASK.get(k, group_dispatch.ASK[k])
                       + '\nطلبات الخط الملاحي والناقل تُرسل فورًا (موافقة دائمة)؛ غيرها برمز «نفذ» للمالك.')
        else:
            request = (f'رسالة عميل على واتساب آفاق من {who}:\n«{text or "(مرفقات بدون نص)"}»'
                       + (f'\nالمرفقات: {files}' if files else '')
                       + (('\nما قرأته من المستندات:\n' + json.dumps(docs, ensure_ascii=False)[:2500]) if docs else '')
                       + '\n\nوكيل آفاق رد على العميل تلقائيًا. المطلوب منك الشغل الداخلي الحين: '
                       + (TEAM_ASK.get(k) if shipping_docs(docs) and k in TEAM_ASK else group_dispatch.ASK[k])
                       + '\nجهّز الرد التالي للعميل؛ أي رسالة له تُجهّز برمز «نفذ» للمالك ولا تُرسل بدون موافقته.')
        try:
            reply = virtual_office.ask(k, request, 'هند مديرة المكتب (واتساب العملاء)', manager=True,
                                       channel='واتساب الفريق' if team else 'واتساب عميل', chat=virtual_office.owner_chat())
        except Exception as exc:
            reply = 'تعذر الحصول على رد الموظف الآن (' + type(exc).__name__ + ').'
        notes.append(f'➡️ اشتغل عليه {person}:\n{reply[:1500]}')
        needs = needs or bool(CODE.search(reply)) or team
    with db() as c:
        c.execute('UPDATE office_inbox SET dispatched_at=%s, dept=%s, result=%s WHERE id = ANY(%s)',
                  (utcnow(), ','.join(keys), '\n\n'.join(notes)[:4000], [m['id'] for m in burst]))
    head = (f'📥 {files} مستند من فريق آفاق' if team
            else f'📥 عميل {who}: «{text[:300] or "مرفقات"}»' + (f' (+{files} مرفق)' if files else ''))
    from app import office_manager
    report = office_manager.supervise(head + '\n' + '\n\n'.join(notes))
    return '👩‍💼 ' + office_manager.NAME + '\n' + report, True  # owner 23 Dec 2026: هند always comes back with the result


def run_round():
    """One pass (never two at once). Returns how many conversations were handed to departments."""
    if not enabled() or not _LOCK.acquire(blocking=False):
        return 0
    try:
        n = 0
        for burst in pending():
            if runs_today() >= daily_cap():
                print('OFFICE_INBOX_CAP', daily_cap(), flush=True)
                break
            note, needs_owner = dispatch(burst)
            print('OFFICE_INBOX_DISPATCHED', burst[-1]['conversation_id'][:12], len(burst), needs_owner, flush=True)
            if needs_owner:
                try:
                    from app.owner_briefing import deliver
                    asyncio.run(deliver(note))
                except Exception as exc:
                    print('OFFICE_INBOX_DELIVER', type(exc).__name__, str(exc)[:120], flush=True)
            n += 1
        return n
    except Exception as exc:
        print('OFFICE_INBOX', type(exc).__name__, str(exc)[:160], flush=True)
        return 0
    finally:
        _LOCK.release()


def kick():
    threading.Thread(target=run_round, daemon=True).start()
