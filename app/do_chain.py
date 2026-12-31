"""سلطان — سلسلة إذن التسليم حتى تقفيل الملف (owner, 26 Dec 2026: «اليوم ما مربوط إذن التسليم…
المفروض البوليصة يتابع إصدار الفاتورة وسدادو وربط إذن التسليم وتمديد الحاوية والإعادة وتقفيل الملف»).

Before this module the workflow stopped at «طُلب ✅ — ننتظر رد الوكيل»: nobody chased the invoice, its payment, the proof of
payment or the link in FASAH. Every open bill now has one chain, one open link at a time:
    requested → invoice → paid → linked → extension/free day → returned → closed
Twice a day the owner gets ONE list of bills with the open link, how long it has been open and the next action. When the
line owes us the link, a reminder email is prepared behind «نفذ». Facts are only recorded when someone states them or the
system proves them (container returns, a stage after port exit); nothing is guessed and no payment is made here.
"""
import asyncio
import datetime as dt
import json
import os

from app.storage import db

RIYADH = dt.timezone(dt.timedelta(hours=3))
STEPS = [
    ('requested', 'طلب إذن التسليم', 'أرسل طلب الإذن وفاتورته لوكيل الخط'),
    ('invoice', 'صدور فاتورة الوكيل', 'اطلب من الوكيل الفاتورة ورقم سداد'),
    ('paid', 'سداد الفاتورة', 'السداد من المالك/العميل، ثم أرسل الإيصال للوكيل في نفس اليوم'),
    ('linked', 'ربط إذن التسليم في فسح', 'طالب الوكيل باعتماد الربط، وتأكد من ظهوره في فسح'),
    ('returned', 'إعادة الحاوية فارغة', 'تابع آخر يوم مجاني والتمديد حتى الإرجاع بإثبات'),
    ('closed', 'تقفيل الملف', 'تأكد من مطالبة نورة ثم أقفل الملف'),
]
KEYS = [k for k, _, _ in STEPS]
LABEL = {k: a for k, a, _ in STEPS}
TODO = {k: a for k, _, a in STEPS}
ALIASES = {'requested': ('طلب الإذن',), 'invoice': ('فاتورة', 'الفاتورة'), 'paid': ('سداد', 'السداد', 'مسددة', 'سددت'),
           'linked': ('ربط', 'الربط', 'مربوط', 'انربط'), 'returned': ('إعادة', 'اعادة', 'إرجاع', 'ارجاع'),
           'closed': ('تقفيل', 'إقفال', 'اقفال')}
OUT_OF_PORT = ('trucking', 'delivered', 'returned')  # the box left the port, so its D/O was linked
SLOTS = (9, 12, 15, 18)  # four rounds a day (owner, 31 Dec 2026: «٤ تذكيرات في اليوم»)
LOOKBACK_DAYS = 45


def step_key(text):
    t = str(text or '').strip()
    return t if t in KEYS else next((k for k in KEYS if t == LABEL[k] or t in ALIASES[k]), '')


def _boxes(row):
    try:
        return json.loads(row.get('containers') or '[]')
    except ValueError:
        return []


def _returns(c, row):
    """container_returns rows of this bill's own containers."""
    boxes = _boxes(row)
    if not boxes or not c.execute("SELECT to_regclass('container_returns') t").fetchone()['t']:
        return []
    return c.execute('SELECT * FROM container_returns WHERE container = ANY(%s)', (boxes,)).fetchall()


def state(row, returns=()):
    """{step: {'at','note'} } of the links that are done. A recorded link implies the ones before it."""
    from app import shipment_workflow as sw
    steps = sw._steps(row)
    done = {k: v for k, v in (steps.get('do_chain') or {}).items() if k in KEYS}
    request = steps.get('delivery_order') or {}
    if request.get('status') == 'sent':
        done.setdefault('requested', {'at': request.get('at') or '', 'note': ''})
    boxes = _boxes(row)
    if boxes and len(returns) == len(boxes) and all(r['status'] == 'returned' for r in returns):
        done.setdefault('returned', {'at': '', 'note': 'من سجل الحاويات'})
    if row.get('stage') in OUT_OF_PORT:
        done.setdefault('linked', {'at': '', 'note': 'الحاوية خرجت من الميناء'})
    if row.get('stage') in ('returned', 'closed'):
        done.setdefault('returned', {'at': '', 'note': 'مرحلة الملف'})
    if row.get('stage') == 'closed':
        done.setdefault('closed', {'at': '', 'note': ''})
    last = max((KEYS.index(k) for k in done), default=-1)
    for k in KEYS[:max(last, 0)]:
        done.setdefault(k, {'at': '', 'note': ''})
    return done


def current(done):
    return next((k for k in KEYS if k not in done), '')


def _since(row, done, key):
    """When the open link started waiting: the time of the link before it, when recorded."""
    i = KEYS.index(key)
    raw = (done.get(KEYS[i - 1]) or {}).get('at') if i else ''
    try:
        at = dt.datetime.fromisoformat(raw)
        return at if at.tzinfo else at.replace(tzinfo=RIYADH)
    except (TypeError, ValueError):
        return None


def _age(since, now):
    if not since:
        return ''
    hours = int((now - since).total_seconds() // 3600)
    return f' منذ {hours // 24} يوم' if hours >= 48 else f' منذ {max(hours, 0)} ساعة'


def free_lines(row, returns, today):
    """Free day / extension of the containers still out: the date, or that nobody recorded it."""
    by = {r['container']: r for r in returns}
    out, missing = [], []
    for box in _boxes(row):
        r = by.get(box) or {}
        if r.get('status') == 'returned':
            continue
        if not r.get('free_until'):
            missing.append(box)
            continue
        left = (r['free_until'] - today).days
        if left <= 3:
            tail = f'باقي {left} يوم' if left > 0 else 'اليوم آخر يوم' if left == 0 else f'متأخرة {-left} يوم 🔴'
            out.append(f"⏳ {box}: آخر يوم مجاني {r['free_until'].strftime('%d/%m')} ({tail}) — التمديد: «اطلب تمديد {box}»")
    if missing:
        out.append('⚠️ آخر يوم مجاني غير مسجل: ' + '، '.join(missing) + ' — خذه من الخط وسجّله حتى يعمل تنبيه التمديد')
    return out


def lines(row, returns=(), now=None):
    now = now or dt.datetime.now(RIYADH)
    done = state(row, returns)
    key = current(done)
    out = ['🔗 سلسلة الإذن: ' + ' ← '.join(('✅ ' if k in done else '⏳ ' if k == key else '▫️ ') + LABEL[k] for k in KEYS)]
    if key:
        out.append(f'➡️ المفتوح الآن: {LABEL[key]}{_age(_since(row, done, key), now)} — {TODO[key]}')
    if 'returned' not in done:
        out += free_lines(row, returns, now.astimezone(RIYADH).date())
    return out


def card_line(row):
    """For the shipment card. Never raises."""
    try:
        with db() as c:
            fresh = c.execute('SELECT * FROM shipment_files WHERE id=%s', (row['id'],)).fetchone()
            returns = _returns(c, fresh)
        return '\n'.join(lines(fresh, returns))
    except Exception as exc:
        print('DO_CHAIN_CARD', type(exc).__name__, str(exc)[:120], flush=True)
        return ''


def record(query, step='', note='', actor='', announce=True):
    """Show the chain of one bill, or record that one link is done."""
    from app import shipment_files as sf, shipment_workflow as sw
    sw.init()
    rows = sf.find(query)
    if not rows:
        return f'ما لقيت ملف شحنة لـ«{query}». أرسل البوليصة أولًا.'
    if len(rows) > 1:
        return 'لقيت أكثر من ملف؛ حدد رقم البوليصة: ' + '، '.join(f"{r['bill_no']} ({r['customer'][:30]})" for r in rows[:8])
    row = rows[0]
    with db() as c:
        returns = _returns(c, row)
    head = f"🚢 سلطان — {row['customer'] or '؟'} — بوليصة {row['bill_no']}"
    if not step:
        return '\n'.join([head] + lines(row, returns))
    key = step_key(step)
    if not key:
        return 'الخطوة غير واضحة. الخطوات: ' + '، '.join(LABEL.values())
    done = state(row, returns)
    fresh = key not in done
    if key == 'returned' and 'returned' not in done:
        return 'الإعادة تُسجل بإثبات من سجل الحاويات: «رجعت الحاوية <الرقم>» مع إيصال الإرجاع. لم أسجل شيئًا.'
    if key == 'closed' and 'returned' not in done:
        return f'لا أقفل الملف: المفتوح الآن «{LABEL[current(done)]}». الإقفال بعد إعادة كل الحاويات.'
    if key == 'returned':
        return '\n'.join([head] + lines(row, returns))
    # Only what was stated (or proven) is stored; earlier links stay implied by state().
    chain = dict(sw._steps(row).get('do_chain') or {})
    chain[key] = {'at': dt.datetime.now(RIYADH).isoformat(timespec='minutes'), 'note': ' '.join(str(note or '').split())[:200]}
    with db() as c:
        cur = c.execute('SELECT steps FROM shipment_files WHERE id=%s FOR UPDATE', (row['id'],)).fetchone()
        steps = dict(sw._steps(cur), do_chain=chain)
        c.execute('UPDATE shipment_files SET steps=%s WHERE id=%s', (json.dumps(steps, ensure_ascii=False), row['id']))
    sw._save(row['id'], stage='closed' if key == 'closed' else None,
             log=(f'{actor}: ' if actor else '') + f'{LABEL[key]} ✅' + (f" — {chain[key]['note']}" if chain[key]['note'] else ''))
    with db() as c:
        row = c.execute('SELECT * FROM shipment_files WHERE id=%s', (row['id'],)).fetchone()
    if announce and fresh and key in SHARED:
        share(row, key, chain[key]['note'], actor)
    tail = ['📤 أرسل إيصال السداد للوكيل اليوم واطلب اعتماد الربط.'] if key == 'paid' else \
        ['تأكد أن نورة أصدرت مطالبة العميل.'] if key == 'closed' else []
    return '\n'.join([f'✅ سجّلت «{LABEL[key]}».', head] + lines(row, returns) + tail)


SHARED = {'paid': 'نورة: احفظي الإيصال. سلطان: أرسله للخط واطلب الربط.',
          'linked': 'فيصل/خالد: احجزوا موعد الشاحنة. سلطان: تابع آخر يوم مجاني. دانة: أوقفي مطالبة الخط.',
          'closed': 'انتهت الشحنة. لا متابعة بعد الآن.'}


def share(row, key, note='', actor=''):
    """One line to the whole office when a shipment moves (owner, 30 Dec 2026: «المفروض موظفي المكتب يكون عندهم علم
    بما يحدث في العمل»). Internal only: it goes where every office notice goes, never to a customer."""
    try:
        from app.owner_briefing import _outbox
        text = (f"📢 تحديث شحنة: {LABEL[key]} ✅\n• {(row.get('customer') or '؟')[:45]} — {row['bill_no']}"
                + (f"\n• الحاويات: {'، '.join(_boxes(row))}" if _boxes(row) else '')
                + (f'\n• المصدر: {note}' if note else '') + (f' ({actor})' if actor else '') + f'\n➡️ {SHARED[key]}')
        with db() as c:
            _outbox(c)
            c.execute('INSERT INTO owner_outbox(body) VALUES(%s)', (text,))
    except Exception as exc:
        print('DO_CHAIN_SHARE', type(exc).__name__, str(exc)[:120], flush=True)


def check_failed(error=''):
    """The automatic FASAH check could not run: say so once a day instead of failing silently (27–29 Dec 2026)."""
    login = 'تسجيل الدخول' in str(error)
    with db() as c:
        c.execute('CREATE TABLE IF NOT EXISTS do_chain_runs(slot TEXT PRIMARY KEY, created_at TIMESTAMPTZ NOT NULL DEFAULT NOW())')
        if not c.execute('INSERT INTO do_chain_runs(slot) VALUES(%s) ON CONFLICT DO NOTHING RETURNING slot',
                         (f'{dt.datetime.now(RIYADH).date()}-check-failed',)).fetchone():
            return ''
    text = ('⚠️ سلطان: لم أستطع فحص إذن التسليم في فسح اليوم.\n' +
            ('السبب: فسح يحتاج تسجيل دخول على جهاز العمل. سجّلوا الدخول ثم اكتبوا «سلطان: افحص الإذن في فسح».' if login
             else 'السبب: ' + (str(error)[:160] or 'غير معروف')))
    from app.agent_runner import notify
    notify(text)
    return text


def reminder(row, done):
    """The email to the line when it owes us the invoice or the link: text only, says nothing we did not record."""
    paid = done.get('paid') or {}
    boxes = ', '.join(_boxes(row)) or '-'
    if current(done) == 'invoice':
        ask = 'Kindly send us the Delivery Order invoice with its SADAD number so it can be settled today.'
        ask_ar = 'نرجو إرسال فاتورة إذن التسليم ورقم سداد لسدادها اليوم.'
    else:
        ask = 'The invoice has been paid. Kindly approve/link the Delivery Order in FASAH and confirm by reply. ' \
              'If any other amount is outstanding, please send its invoice and SADAD number.'
        ask_ar = 'الفاتورة مسددة. نرجو اعتماد ربط إذن التسليم في فسح وتأكيده بالرد، وإن وُجد مبلغ آخر نرجو إرسال فاتورته ورقم سداد.'
    subject = f"Delivery Order follow-up — B/L {row['bill_no']}"
    body = (f"Dear {row.get('shipping_line') or 'Line'} Import Team,\n\n{ask}\n\n• B/L: {row['bill_no']}\n• Consignee: {row['customer']}\n"
            f"• Containers: {boxes}\n" + (f"• Customs declaration: {row['declaration_no']}\n" if row.get('declaration_no') else '')
            + (f"• Payment: {paid['note']}\n" if paid.get('note') else '')
            + f"\n{ask_ar}\n\nBest regards,\nAfaq Tuwaiq Customs Clearance (licence 2513)\n0530130435 · info@afaqtawiqs.net")
    return subject, body


REMIND_GAP_HOURS = 2.5  # one reminder per round (4 a day), never two in the same round


def _sent_within(step, hours):
    try:
        at = dt.datetime.fromisoformat(step.get('at'))
        if at.tzinfo is None:
            at = at.replace(tzinfo=RIYADH)
    except (TypeError, ValueError):
        return False
    return (dt.datetime.now(RIYADH) - at).total_seconds() < hours * 3600


def _reminder_line(row, done):
    """«نفذ» code for the reminder; the line's own last request comes first when it asked for something."""
    from app import line_replies, shipment_workflow as sw
    out = []
    try:
        last = line_replies.replies(row['bill_no'], _boxes(row), limit=1)
        if last:
            out.append(f"   📨 آخر رد من الوكيل ({last[0]['when']}): «{last[0]['text'][:180]}»")
            if last[0]['asks']:
                out.append('   المطلوب منا أولًا: ' + '، '.join(last[0]['asks']))
    except Exception as exc:
        print('DO_CHAIN_REPLIES', type(exc).__name__, str(exc)[:120], flush=True)
    old = sw._steps(row).get('do_reminder') or {}
    if old.get('status') == 'prepared' and sw._fresh(old):
        out.append(f"   تذكير الوكيل مجهّز: نفذ {old.get('code')}")
        return out
    if old.get('status') == 'sent' and _sent_within(old, REMIND_GAP_HOURS):
        out.append('   أُرسل تذكير للوكيل في الجولة السابقة — ننتظر الرد')
        return out
    contact = sw.line_contact(row)
    if not contact:
        out.append('   إيميل الوكيل غير مسجل — أضفه من صفحة وكلاء الملاحة')
        return out
    subject, body = reminder(row, done)
    code = sw._prepare(row, 'do_reminder', body, 'تذكير الوكيل بإذن التسليم', subject, contact['email'])
    if code:
        out.append('   ' + code)
    return out


def open_files(c, now):
    return c.execute('''SELECT * FROM shipment_files WHERE stage<>'closed' AND (eta BETWEEN %s AND %s
        OR (eta IS NULL AND stage<>'booked')) ORDER BY eta NULLS LAST LIMIT 100''',
                     (now - dt.timedelta(days=LOOKBACK_DAYS), now + dt.timedelta(days=3))).fetchall()


def digest(now=None):
    """One message: every bill whose chain is open, the late ones first. '' when there is nothing."""
    from app import shipment_workflow as sw
    sw.init()
    now = now or dt.datetime.now(RIYADH)
    items = []
    with db() as c:
        rows = [(r, _returns(c, r)) for r in open_files(c, now)]
    for row, returns in rows:
        done = state(row, returns)
        key = current(done)
        if not key:
            continue
        since = _since(row, done, key)
        free = free_lines(row, returns, now.astimezone(RIYADH).date()) if 'returned' not in done else []
        text = [f"• {(row['customer'] or '؟')[:45]} — {row['bill_no']}",
                f'   {LABEL[key]}: لم يتم{_age(since, now)} — {TODO[key]}'] + ['   ' + x for x in free] + \
            (['   ' + check_line(row)] if check_line(row) and key in CHECKED else [])
        items.append((since or now, row, done, key, text))
    if not items:
        return ''
    items.sort(key=lambda x: x[0])
    out = [f'🚢 سلطان — متابعة إذن التسليم حتى تقفيل الملف ({len(items)} بوليصة مفتوحة):']
    for _, row, done, key, text in items[:12]:
        if key in ('invoice', 'linked') and 'requested' in done:
            text += _reminder_line(row, done)
        out.append('\n'.join(text))
    if len(items) > 12:
        out.append(f'… و{len(items) - 12} بوليصة أخرى في لوحة الشحنات.')
    out.append('للتسجيل: «سلطان: سجّل سداد فاتورة <البوليصة>» أو «انربط إذن <البوليصة>».')
    return '\n\n'.join(out)


def tick(now=None):
    """The digest of the current slot, once per slot even after a restart."""
    now = (now or dt.datetime.now(RIYADH)).astimezone(RIYADH)
    slot = next((h for h in reversed(SLOTS) if h <= now.hour < h + 3), None)
    if slot is None:
        return ''
    with db() as c:
        c.execute('CREATE TABLE IF NOT EXISTS do_chain_runs(slot TEXT PRIMARY KEY, created_at TIMESTAMPTZ NOT NULL DEFAULT NOW())')
        if not c.execute('INSERT INTO do_chain_runs(slot) VALUES(%s) ON CONFLICT DO NOTHING RETURNING slot',
                         (f'{now.date()}-{slot}',)).fetchone():
            return ''
    text = digest(now)
    print('DO_CHAIN_DIGEST', slot, len(text), flush=True)
    return text


CHECKED = ('requested', 'invoice', 'paid', 'linked')  # links the FASAH proof can settle
CHECK_SLOTS = (8, 11, 14, 17)  # 30–60 min before each round, so the digest shows a fresh proof
CHECK_ACTOR = 'متابعة تلقائية سلطان'


def check_line(row):
    from app import shipment_workflow as sw
    chk = sw._steps(row).get('do_check') or {}
    if not chk.get('result'):
        return ''
    when = str(chk.get('at') or '')[11:16]
    return {'no_do': f'❌ فسح ({when}): «لا يوجد إذن تسليم» — الوكيل لم يربط الإذن بعد. أرسل التذكير الآن.',
            'linked': f'✅ فسح ({when}): الإذن مربوط — تظهر مواعيد الشاحنات.'}.get(chk['result'], f"⚠️ فسح ({when}): {str(chk.get('text') or '')[:80]}")


def pending_checks(now=None):
    """Declaration numbers of open bills whose D/O link is not proven yet (the work computer checks them in FASAH)."""
    from app import shipment_workflow as sw
    sw.init()
    now = now or dt.datetime.now(RIYADH)
    out = []
    with db() as c:
        rows = [(r, _returns(c, r)) for r in open_files(c, now)]
    for row, returns in rows:
        number = ''.join(ch for ch in str(row.get('declaration_no') or '') if ch.isdigit())
        if 6 <= len(number) <= 8 and current(state(row, returns)) in CHECKED:
            out.append(number)
    return list(dict.fromkeys(out))[:15]


def queue_check(numbers=None, actor=CHECK_ACTOR):
    """Queue ONE read-only FASAH check (truck-appointment search) for these declarations."""
    from app import agent_runner
    numbers = numbers if numbers is not None else pending_checks()
    if not numbers:
        return None, 'لا توجد بوليصة مفتوحة برقم بيان تنتظر ربط الإذن.'
    return agent_runner.create_task('fasah_do_check', {'numbers': numbers}, actor)


def check_tick(now=None):
    now = (now or dt.datetime.now(RIYADH)).astimezone(RIYADH)
    if now.hour not in CHECK_SLOTS or now.minute < 30:
        return None
    with db() as c:
        c.execute('CREATE TABLE IF NOT EXISTS do_chain_runs(slot TEXT PRIMARY KEY, created_at TIMESTAMPTZ NOT NULL DEFAULT NOW())')
        if not c.execute('INSERT INTO do_chain_runs(slot) VALUES(%s) ON CONFLICT DO NOTHING RETURNING slot',
                         (f'{now.date()}-check-{now.hour}',)).fetchone():
            return None
    tid, msg = queue_check()
    print('DO_CHAIN_CHECK_QUEUED', tid, flush=True)
    try:  # owner 31 Dec 2026: the office fetches the line invoices from ODeX itself in the same rounds
        from app import portal_accounts
        portal_accounts.queue_odex()
    except Exception as exc:
        print('ODEX_QUEUE_FAILED', type(exc).__name__, str(exc)[:120], flush=True)
    return tid


def after_check(tid):
    """Record the FASAH proof: «linked» closes the link in the chain; «no_do» is kept on the file for the digest."""
    from app import shipment_workflow as sw
    try:
        with db() as c:
            f = c.execute('SELECT data FROM runner_files WHERE task_id=%s AND verified ORDER BY id DESC LIMIT 1', (tid,)).fetchone()
            task = c.execute('SELECT created_by FROM runner_tasks WHERE id=%s', (tid,)).fetchone()
        data = bytes(f['data']).decode('utf-8') if f else '[]'
        results = json.loads(data)
    except Exception as exc:
        print('DO_CHECK_READ', tid, type(exc).__name__, str(exc)[:120], flush=True)
        return []
    at = dt.datetime.now(RIYADH).isoformat(timespec='minutes')
    lines_out, missing = [], []
    for r in results if isinstance(results, list) else []:
        number, result = str(r.get('number') or ''), str(r.get('result') or '')
        with db() as c:
            rows = c.execute("SELECT * FROM shipment_files WHERE regexp_replace(COALESCE(declaration_no,''),'\\D','','g')=%s", (number,)).fetchall()
        for row in rows:
            with db() as c:
                cur = c.execute('SELECT steps FROM shipment_files WHERE id=%s FOR UPDATE', (row['id'],)).fetchone()
                steps = dict(sw._steps(cur), do_check={'at': at, 'result': result, 'terminal': r.get('terminal') or '',
                                                        'text': str(r.get('text') or '')[:200], 'task': tid})
                c.execute('UPDATE shipment_files SET steps=%s WHERE id=%s', (json.dumps(steps, ensure_ascii=False), row['id']))
            if result == 'linked':
                with db() as c:
                    returns = _returns(c, row)
                if 'linked' not in state(row, returns):
                    record(row['bill_no'], 'linked', 'تحقق آلي من فسح: ظهرت مواعيد الشاحنات' +
                           (f" ({r.get('terminal')})" if r.get('terminal') else ''), 'سلطان')
            elif result == 'no_do':
                missing.append(f"• {(row.get('customer') or '؟')[:40]} — {row['bill_no']} (بيان {number})")
        lines_out.append(f'{number}: {result}')
    print('DO_CHECK_DONE', tid, ' | '.join(lines_out)[:300], flush=True)
    if missing and not str((task or {}).get('created_by') or '').startswith('متابعة تلقائية'):
        try:
            from app.agent_runner import notify
            notify('🚢 سلطان — فحص فسح: إذن التسليم غير مربوط في:\n' + '\n'.join(missing) +
                   '\nسأجهز تذكير الوكيل بفاتورته وإيصال السداد (يُرسل بعد «نفذ»).')
        except Exception:
            pass
    return results


def register_worker(app):
    async def loop():
        from starlette.concurrency import run_in_threadpool
        from app.owner_briefing import deliver
        await asyncio.sleep(300)
        while True:
            try:
                await run_in_threadpool(check_tick)
                text = await run_in_threadpool(tick)
                if text:
                    await deliver(text)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                print('DO_CHAIN_WORKER', type(exc).__name__, str(exc)[:160], flush=True)
            await asyncio.sleep(900)

    @app.on_event('startup')
    async def start():
        if os.getenv('DO_CHAIN_ENABLED', '1') != '0':
            app.state.do_chain_worker = asyncio.create_task(loop())
