"""Owner (30 Nov 2026): «موظف الملاحة يشيك البوليصة وتاريخ الوصول ويسلّم موظف التخليص معلومات كافية عن الشحنة».

Sultan (shipping line desk) checks each B/L against its tracking and hands Faisal (clearance) one card with everything
needed to clear it: customer and contact, goods and HS code, import/transit, vessel, ports, the arrival — expected
(estimate) kept apart from actual discharge —, containers matched against tracking, last free day, documents held and
missing, and what Faisal does next. A card is made automatically when a B/L is read or its tracking changes, and on demand
(tool clearance_handoff). Gaps that belong to the shipping desk are named for Sultan, not for Faisal or the owner.
Internal only: nothing is sent to anyone.
"""
import datetime as dt
import hashlib
import json
import re
import threading

from app.storage import db, utcnow

RIYADH = dt.timezone(dt.timedelta(hours=3))
_READY = False


def init():
    global _READY
    if _READY:
        return
    from app import shipment_workflow
    shipment_workflow.init()
    with db() as c:
        c.execute('''CREATE TABLE IF NOT EXISTS clearance_handoffs(id BIGSERIAL PRIMARY KEY, bill_no TEXT NOT NULL,
            made_by TEXT NOT NULL DEFAULT '', ready BOOLEAN NOT NULL DEFAULT FALSE, gaps TEXT NOT NULL DEFAULT '[]',
            text TEXT NOT NULL, digest TEXT NOT NULL, created_at TIMESTAMPTZ NOT NULL)''')
        c.execute('CREATE INDEX IF NOT EXISTS clearance_handoffs_bill ON clearance_handoffs(bill_no, id DESC)')
    _READY = True


def _track(c, bill):
    if not c.execute("SELECT to_regclass('shipment_tracks') t").fetchone()['t']:
        return None
    return c.execute('SELECT * FROM shipment_tracks WHERE upper(ref)=%s ORDER BY checked_at DESC NULLS LAST LIMIT 1', (bill,)).fetchone()


def _free_days(c, bill, boxes):
    if not c.execute("SELECT to_regclass('container_returns') t").fetchone()['t']:
        return []
    return c.execute('''SELECT container, free_until, free_until_estimated FROM container_returns
        WHERE status NOT IN ('returned','closed') AND (upper(coalesce(bill,''))=%s OR container = ANY(%s)) ORDER BY container''',
                     (bill, boxes or ['-'])).fetchall()


def _when(v):
    return v.astimezone(RIYADH).strftime('%d/%m/%Y %H:%M') if v else ''


def check(row, track=None, free=None, now=None):
    """Lines (ok, text) of the hand-over and the gaps: (owner_desk, text). owner_desk: سلطان / فيصل / العميل."""
    from app import shipment_files as sf, shipment_workflow as wf
    from app.shipment_tracking import same_port
    now = now or utcnow()
    lines, gaps = [], []
    boxes = json.loads(row.get('containers') or '[]')

    def put(ok, text, desk=None, gap=None):
        lines.append(('✅ ' if ok else '❌ ' if desk else '⚠️ ') + text)
        if not ok and desk:
            gaps.append((desk, gap or text))

    put(True, f"البوليصة {row['bill_no']}" + (f" — الخط {row['shipping_line']}" if row.get('shipping_line') else ''))
    contact = '، '.join(x for x in (row.get('contact_name'), ('+' + row['phone']) if row.get('phone') else '', row.get('email')) if x)
    put(bool(row.get('customer')), 'المستورد/المرسل إليه: ' + (row.get('customer') or 'غير مسجل'), 'سلطان', 'اسم المرسل إليه من البوليصة')
    put(bool(contact), 'التواصل مع العميل: ' + (contact or 'لا يوجد رقم ولا إيميل'), 'سلطان', 'رقم أو إيميل العميل (من البوليصة/إشعار الوصول)')
    if row.get('shipper'):
        put(True, 'الشاحن: ' + row['shipper'])
    put(bool(row.get('goods')), 'البضاعة: ' + (row.get('goods') or 'غير مقروءة من البوليصة'), 'سلطان', 'وصف البضاعة من البوليصة')
    put(bool(row.get('hs_code')), 'البند: ' + (row.get('hs_code') or 'غير مذكور في البوليصة — يحدده فيصل من الفاتورة'),
        'فيصل' if row.get('goods') else None, 'تحديد البند من الفاتورة')
    mv = row.get('movement') or ''
    put(mv in ('import', 'transit'), sf.movement_line(row), 'فيصل' if mv in ('', 'review') else None, 'حسم نوع البيان (استيراد أم ترانزيت)')
    vessel = ' '.join(x for x in (row.get('vessel'), row.get('voyage')) if x)
    put(bool(vessel), 'السفينة/الرحلة: ' + (vessel or 'غير معروفة'), 'سلطان', 'السفينة والرحلة')
    put(bool(row.get('pod')), f"الشحن ← التفريغ: {row.get('pol') or '؟'} ← {row.get('pod') or 'ميناء التفريغ غير مسجل'}", 'سلطان', 'ميناء التفريغ')

    # Arrival: expected (estimate) apart from the actual discharge.
    t = track or {}
    arrived = bool(t.get('arrived')) or row.get('stage') in sf.ORDER[sf.ORDER.index('arrived'):]
    checked = t.get('checked_at')
    if t.get('pod') and row.get('pod') and not same_port(row['pod'], t['pod']):
        put(False, f"ميناء التفريغ في البوليصة {row['pod']} والتتبع يقول {t['pod']} — لا يُعتمد الوصول قبل تأكيد الخط", 'سلطان',
            'تأكيد ميناء التفريغ مع الخط (البوليصة والتتبع مختلفان)')
    if t.get('arrived') and t.get('eta'):
        put(True, 'الوصول الفعلي (تفريغ الحاوية): ' + _when(t['eta']))
    elif arrived:
        put(True, 'وصلت الميناء (حسب مرحلة الملف' + (')' if not row.get('eta') else '، التاريخ المسجل ' + _when(row['eta']) + ')'))
    elif row.get('eta') or t.get('eta'):
        eta = t.get('eta') or row['eta']
        old = not checked or (now - checked) > dt.timedelta(hours=24)
        put(not old, 'الوصول المتوقع (تقديري، ليس تفريغًا فعليًا): ' + _when(eta) +
            (f" — آخر تتبع {_when(checked)}" + (f" من {t['source']}" if t.get('source') else '') if checked else ' — لم يُتتبع بعد'),
            'سلطان', 'تحديث تتبع الوصول (آخر فحص أقدم من 24 ساعة)')
    else:
        put(False, 'الوصول: غير معروف', 'سلطان', 'تتبع البوليصة وتحديد موعد الوصول')

    tracked = [x.get('number') if isinstance(x, dict) else x for x in json.loads(t.get('containers') or '[]')] if t else []
    # Owner 21 Dec 2026 («سلطان غلبني»): the line writes «HAMU 2158242», the B/L «HAMU2158242» — the same box.
    norm = lambda x: re.sub(r'[^A-Z0-9]', '', str(x).upper())
    tracked = [norm(x) for x in tracked if x]
    boxes = [norm(b) for b in boxes if b]
    put(bool(boxes), f"الحاويات ({len(boxes)}): " + ('، '.join(boxes) if boxes else 'غير مسجلة'), 'سلطان', 'أرقام الحاويات من البوليصة')
    if boxes and tracked:
        missing, extra = [b for b in boxes if b not in tracked], [b for b in tracked if b not in boxes]
        if missing or extra:
            put(False, 'الحاويات لا تطابق التتبع: ' + ('ناقصة في التتبع ' + '، '.join(missing) if missing else '') +
                (' — زائدة في التتبع ' + '، '.join(extra) if extra else ''), 'سلطان', 'مطابقة أرقام الحاويات مع الخط')
        else:
            put(True, 'أرقام الحاويات مطابقة للتتبع')
    free = free or []
    if free:
        put(True, 'آخر يوم مجاني: ' + '، '.join(f"{r['container']} {r['free_until'].strftime('%d/%m') if r.get('free_until') else '؟'}"
                                               + (' (تقديري)' if r.get('free_until_estimated') else '') for r in free))
    elif arrived:
        put(False, 'آخر يوم مجاني: غير مسجل', 'سلطان', 'أيام السماح وآخر يوم مجاني من الخط')

    docs = wf.missing_docs(row)
    have = [wf.DOC_AR[k] for k, _ in wf.DOCS if k not in docs]
    put(not docs, 'المستندات: ' + ('، '.join(have) or 'لا شيء') + (' — ينقص: ' + '، '.join(wf.DOC_AR[k] for k in docs) if docs else ''),
        'العميل' if docs else None, 'المستندات الناقصة: ' + '، '.join(wf.DOC_AR[k] for k in docs))
    if row.get('declaration_no'):
        put(True, 'البيان: ' + row['declaration_no'])
    return lines, gaps, arrived


def next_steps(row, gaps, arrived, now=None):
    now = now or utcnow()
    steps = []
    eta = row.get('eta')
    soon = arrived or (eta and eta - now <= dt.timedelta(hours=48))
    if not row.get('declaration_no'):
        if soon:
            steps.append('فيصل: قدّم البيان الآن' + (' — الشحنة وصلت والأرضيات تبدأ من التفريغ' if arrived else ' — الوصول خلال 48 ساعة'))
        elif eta:
            steps.append('فيصل: جهّز البيان قبل الوصول بـ48 ساعة (' + (eta - dt.timedelta(hours=48)).astimezone(RIYADH).strftime('%d/%m') + ')')
    else:
        steps.append('فيصل: تابع البيان ' + row['declaration_no'] + ' (معاينة، رسوم، فسح)')
    if any(d == 'العميل' for d, _ in gaps):
        steps.append('فيصل: اطلب المستندات الناقصة من العميل')
    if arrived:
        steps.append('سلطان: أمر التسليم (D/O) من وكيل الخط ومتابعة آخر يوم مجاني')
    for desk in ('سلطان', 'فيصل'):
        mine = [g for d, g in gaps if d == desk]
        if mine:
            steps.append(f'{desk} يكمّل: ' + '، '.join(dict.fromkeys(mine)))
    return steps


def build(row, made_by='سلطان', now=None):
    """The hand-over card for one shipment file → (text, ready, gaps)."""
    init()
    bill = row['bill_no']
    with db() as c:
        track = _track(c, bill)
        free = _free_days(c, bill, json.loads(row.get('containers') or '[]'))
    lines, gaps, arrived = check(row, track, free, now)
    critical = [g for d, g in gaps if d == 'سلطان']
    ready = not critical
    head = (f"📦 تسليم من {made_by} (الملاحة) إلى فيصل (التخليص) — البوليصة {bill}\n" +
            ('✅ جاهزة للتخليص من جهة الملاحة' if ready else '⚠️ ناقص من الملاحة: ' + '، '.join(dict.fromkeys(critical))))
    steps = next_steps(row, gaps, arrived, now)
    text = head + '\n\n' + '\n'.join(lines) + ('\n\n➡️ المطلوب:\n' + '\n'.join('• ' + s for s in steps) if steps else '')
    return text, ready, gaps


def save(row, text, ready, gaps, made_by='سلطان'):
    """Keep the card; returns True when it is new or changed (same content is not repeated)."""
    init()
    # the tracking time («آخر تتبع …») changes on every check; the same card must not be re-posted for it
    stable = re.sub(r'— آخر تتبع [^\n]*', '', text)
    digest = hashlib.sha256(stable.encode()).hexdigest()
    with db() as c:
        last = c.execute('SELECT digest FROM clearance_handoffs WHERE bill_no=%s ORDER BY id DESC LIMIT 1', (row['bill_no'],)).fetchone()
        if last and last['digest'] == digest:
            return False
        c.execute('''INSERT INTO clearance_handoffs(bill_no,made_by,ready,gaps,text,digest,created_at) VALUES(%s,%s,%s,%s,%s,%s,%s)''',
                  (row['bill_no'], made_by, ready, json.dumps(gaps, ensure_ascii=False), text, digest, utcnow()))
    try:
        from app import virtual_office
        virtual_office.log('clearance', 'تسليم من الملاحة', 'سلطان', f"تسليم شحنة البوليصة {row['bill_no']} لفيصل", text)
        virtual_office.log('containers', 'تسليم للتخليص', 'سلطان', f"سلّمت فيصل شحنة البوليصة {row['bill_no']}", text)
    except Exception as exc:
        print('CLEARANCE_HANDOFF_LOG', type(exc).__name__, str(exc)[:160], flush=True)
    return True


def latest(bill):
    init()
    with db() as c:
        return c.execute('SELECT * FROM clearance_handoffs WHERE bill_no=%s ORDER BY id DESC LIMIT 1', (bill,)).fetchone()


def latest_line(bill):
    try:
        h = latest(bill)
    except Exception:
        return ''
    if not h:
        return '📦 تسليم الملاحة: لم يسلّم سلطان هذه الشحنة بعد'
    gaps = [g for d, g in json.loads(h['gaps'] or '[]') if d == 'سلطان']
    return (f"📦 تسليم الملاحة ({h['created_at'].astimezone(RIYADH).strftime('%d/%m %H:%M')}): " +
            ('جاهزة للتخليص' if h['ready'] else 'ناقص من سلطان: ' + '، '.join(dict.fromkeys(gaps))))


def refresh(bill, made_by='سلطان'):
    """Rebuild and keep the card for a bill (no live tracking). Returns (text, changed) or (None, False)."""
    from app import shipment_files
    shipment_files.init()
    with db() as c:
        row = c.execute('SELECT * FROM shipment_files WHERE bill_no=%s', (bill,)).fetchone()
    if not row or row.get('stage') in ('released', 'trucking', 'delivered', 'returned', 'closed'):
        return None, False
    text, ready, gaps = build(row, made_by)
    return text, save(row, text, ready, gaps, made_by)


def auto(bill):
    """After a B/L is read or its tracking changes: refresh the hand-over in the background."""
    def go():
        import time
        time.sleep(3)  # let the writing transaction commit
        try:
            refresh(str(bill or '').upper())
        except Exception as exc:
            print('CLEARANCE_HANDOFF_AUTO', type(exc).__name__, str(exc)[:160], flush=True)
    if bill:
        threading.Thread(target=go, daemon=True).start()


def sweep(now=None):
    """Files still before release whose arrival is within 5 days (or arrived) and with no card in the last 24 hours."""
    from app import shipment_files
    shipment_files.init()
    init()
    now = now or utcnow()
    with db() as c:
        rows = c.execute('''SELECT f.bill_no FROM shipment_files f WHERE f.stage IN ('booked','arriving','arrived','declared','inspection','duties')
            AND (f.eta IS NULL OR f.eta <= %s OR f.stage<>'booked')
            AND NOT EXISTS (SELECT 1 FROM clearance_handoffs h WHERE h.bill_no=f.bill_no AND h.created_at > %s)''',
                         (now + dt.timedelta(days=5), now - dt.timedelta(hours=24))).fetchall()
    made = 0
    for r in rows:
        _, changed = refresh(r['bill_no'])
        made += bool(changed)
    return made


def push(now=None):
    """Owner (1 Dec 2026): «شحنة وصولها بكرة وما في أي حركة من المكتب». Every shipment arriving within 48 hours (or arrived and
    not yet released) gets, once a day: Sultan's hand-over card + the existing clearance flow run (authorization, documents,
    arrival report, declaration, D/O — each message prepared behind its «نفذ» code), sent to the owner and logged in both
    offices. Nothing is sent to a customer or a line without «نفذ»."""
    from app import shipment_files, shipment_workflow
    from app.agent_runner import notify
    shipment_workflow.init()
    now = now or utcnow()
    today = now.astimezone(RIYADH).date().isoformat()
    with db() as c:
        rows = c.execute('''SELECT * FROM shipment_files WHERE stage IN ('booked','arriving','arrived','declared','inspection','duties')
            AND eta IS NOT NULL AND eta <= %s AND eta >= %s ORDER BY eta''', (now + dt.timedelta(hours=48), now - dt.timedelta(days=10))).fetchall()
    done = 0
    for row in rows:
        try:
            steps = json.loads(row.get('steps') or '{}')
        except ValueError:
            steps = {}
        if (steps.get('office_push') or {}).get('day') == today:
            continue
        card, ready, gaps = build(row)
        save(row, card, ready, gaps)
        try:
            flow = shipment_workflow.run(row['bill_no'], 'سلطان وفيصل')
        except Exception as exc:
            flow = 'تعذر تشغيل سير الشحنة: ' + type(exc).__name__
        when = row['eta'].astimezone(RIYADH).strftime('%d/%m %H:%M')
        head = (f"🚨 شحنة {'وصلت' if row['eta'] <= now else 'تصل ' + when} — {row['customer'] or row['bill_no']}\n"
                'المكتب بدأ عليها الآن (سلطان ← فيصل). أي رسالة للعميل أو الوكيل تحتاج «نفذ» منك:\n\n')
        notify(head + card + '\n\n' + flow)
        try:
            from app import virtual_office
            virtual_office.log('clearance', 'متابعة وصول', 'فيصل', f"سير الشحنة {row['bill_no']} قبل الوصول", flow)
        except Exception:
            pass
        with db() as c:
            cur = c.execute('SELECT steps FROM shipment_files WHERE id=%s', (row['id'],)).fetchone()
            st = json.loads((cur or {}).get('steps') or '{}')
            st['office_push'] = {'day': today}
            c.execute('UPDATE shipment_files SET steps=%s WHERE id=%s', (json.dumps(st, ensure_ascii=False), row['id']))
        print('SHIPMENT_PUSH', row['bill_no'], 'ready' if ready else 'gaps', flush=True)
        done += 1
    return done


def register_worker(app):
    import asyncio
    from starlette.concurrency import run_in_threadpool

    async def loop():
        await asyncio.sleep(120)
        while True:  # every 3 hours: hand-over cards, then the daily push for shipments arriving within 48 hours
            try:
                await run_in_threadpool(sweep)
                await run_in_threadpool(push)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                print('CLEARANCE_HANDOFF_SWEEP', type(exc).__name__, str(exc)[:160], flush=True)
            await asyncio.sleep(3 * 3600)

    @app.on_event('startup')
    async def start():
        app.state.clearance_handoff = asyncio.create_task(loop())
