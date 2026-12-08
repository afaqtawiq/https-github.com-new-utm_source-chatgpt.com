"""Owner-authorized one-time finance entries delivered as encrypted bundles.

The repository is public, so customer names, amounts and original PDFs travel only inside
data/finance_seed/*.enc (AES-256-GCM). The key lives in the FINANCE_SEED_KEY service variable.
Each bundle runs once (system_migrations key), creates DRAFT claims only (posting stays with the
owner's «نفذ»), keeps the original PDF with each claim, never edits or voids existing records, and
logs a read-back of what is now kept under the customer card.
"""
import base64
import hashlib
import json
import os
import pathlib
import re
import threading
import time
import uuid

from app.storage import db, utcnow

ROOT = pathlib.Path(__file__).resolve().parents[1] / 'data' / 'finance_seed'


def decrypt(blob, key):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    return json.loads(AESGCM(key).decrypt(blob[:12], blob[12:], b'afaq-finance-seed'))


def encrypt(bundle, key):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    nonce = os.urandom(12)
    return nonce + AESGCM(key).encrypt(nonce, json.dumps(bundle, ensure_ascii=False).encode(), b'afaq-finance-seed')


def _key():
    raw = os.getenv('FINANCE_SEED_KEY', '').strip()
    if not raw:
        return None
    key = base64.urlsafe_b64decode(raw + '=' * (-len(raw) % 4))
    return key if len(key) == 32 else None


def find_party(c, spec):
    """Existing counterparty whose name matches; never one whose name carries a forbidden link (e.g. عمران)."""
    rows = c.execute("SELECT id,name FROM finance_party_display WHERE kind='counterparty' ORDER BY id").fetchall()
    forbid = [f.lower() for f in spec.get('forbid', [])]
    for r in rows:
        low = r['name'].lower()
        if any(m.lower() in low for m in spec['match']) and not any(f in low for f in forbid):
            return r['id'], False
    return None, True


def apply(bundle, actor):
    from app import finance_files, finance_service as service
    from app.billing_rules import owner_id
    finance_files.init_storage()
    with db() as c:
        c.execute("CREATE TABLE IF NOT EXISTS system_migrations(key TEXT PRIMARY KEY,applied_at TIMESTAMPTZ NOT NULL)")
        c.execute("CREATE TABLE IF NOT EXISTS finance_seed_runs(key TEXT PRIMARY KEY,status TEXT NOT NULL,updated_at TIMESTAMPTZ NOT NULL)")
        if c.execute('SELECT 1 FROM system_migrations WHERE key=%s', (bundle['key'],)).fetchone():
            return {'already_applied': True}
        # One process only; a failed run may be retried on the next start.
        if not c.execute('''INSERT INTO finance_seed_runs(key,status,updated_at) VALUES(%s,'running',%s)
                ON CONFLICT(key) DO UPDATE SET status='running',updated_at=EXCLUDED.updated_at
                WHERE finance_seed_runs.status='failed' RETURNING key''', (bundle['key'], utcnow())).fetchone():
            return {'already_running_or_done': True}
        owner = owner_id(c)
        party, new = find_party(c, bundle['party'])
        refs = [d['customs_ref'] for d in bundle['documents']]
        elsewhere = [dict(r) for r in c.execute('''SELECT d.id,d.customs_ref,d.kind,d.status,p.name party FROM finance_documents d
            JOIN finance_party_display p ON p.id=d.counterparty_id WHERE d.customs_ref = ANY(%s)
            AND d.status NOT IN ('void','reversed') ORDER BY d.id''', (refs,)).fetchall()]
    if new:
        party = service.create_party({'name': bundle['party']['name'], 'identity_ref': bundle['party']['identity_ref'],
                                      'kind': 'counterparty', 'confirmed': '1'}, actor)
    out = []
    for d in bundle['documents']:
        pdf = base64.b64decode(d['pdf_b64'])
        if hashlib.sha256(pdf).hexdigest() != d['sha256']:
            raise ValueError('ملف ' + d['filename'] + ' لا يطابق بصمته')
        form = {'kind': 'claim', 'currency': 'SAR', 'amount': d['amount'], 'document_date': d['date'],
                'amount_basis': 'gross', 'source_role': 'detail', 'source_verification': 'recorded',
                'owner_id': str(owner), 'counterparty_id': str(party), 'source_ref': d['source_ref'],
                'source_locator': d['source_locator'], 'economic_ref': 'PAYMENT-REQUEST:' + d['customs_ref'] + ':SAR',
                'source_amount_raw': d['amount_raw'], 'customs_ref': d['customs_ref'], 'notes': d['notes'],
                'idempotency_key': str(uuid.uuid5(uuid.NAMESPACE_URL, bundle['key'] + ':' + d['customs_ref']))}
        doc_id = service.create_document(form, actor)
        with db() as c:
            fid = finance_files.attach(c, doc_id, d['filename'], pdf, actor, d.get('label', ''))
        out.append((doc_id, fid))
    with db() as c:
        kept = [dict(r) for r in finance_files.for_party(c, party)]
        name = c.execute('SELECT name FROM finance_party_display WHERE id=%s', (party,)).fetchone()['name']
        c.execute('INSERT INTO system_migrations(key,applied_at) VALUES(%s,%s) ON CONFLICT DO NOTHING', (bundle['key'], utcnow()))
        c.execute("UPDATE finance_seed_runs SET status='done',updated_at=%s WHERE key=%s", (utcnow(), bundle['key']))
    return {'party_id': party, 'party_name': name, 'party_created': new, 'created': out, 'other_parties_same_declaration': elsewhere,
            'kept_under_party': [{'doc': k['document_id'], 'declaration': k['customs_ref'], 'date': str(k['document_date']),
                                  'amount_minor': k['amount_minor'], 'status': k['status'], 'file': k['filename'],
                                  'sha256': k['sha256'][:12]} for k in kept]}


def apply_voids(bundle, actor):
    """Void owner-named drafts only after every expected detail matches; posted records are never touched."""
    from app import finance_service as service
    with db() as c:
        c.execute("CREATE TABLE IF NOT EXISTS system_migrations(key TEXT PRIMARY KEY,applied_at TIMESTAMPTZ NOT NULL)")
        if c.execute('SELECT 1 FROM system_migrations WHERE key=%s', (bundle['key'],)).fetchone():
            return {'already_applied': True}
    out = []
    for v in bundle['voids']:
        with db() as c:
            row = c.execute('''SELECT d.id,d.kind,d.status,d.customs_ref,d.amount_minor,p.name party FROM finance_documents d
                JOIN finance_party_display p ON p.id=d.counterparty_id WHERE d.id=%s''', (v['id'],)).fetchone()
        e = v['expect']
        ok = bool(row) and row['kind'] == e['kind'] and row['customs_ref'] == e['customs_ref'] and e['party_contains'] in row['party'] \
            and row['status'] in ('draft', 'reviewed', 'void')
        if not ok:
            out.append({'id': v['id'], 'result': 'skipped_mismatch', 'found': dict(row) if row else None})
            continue
        service.void_document(v['id'], actor, {'reason': v['reason']})
        with db() as c:
            after = c.execute('SELECT status,reversal_reason FROM finance_documents WHERE id=%s', (v['id'],)).fetchone()
        out.append({'id': v['id'], 'party': row['party'], 'declaration': row['customs_ref'], 'before': row['status'], 'after': after['status']})
    if all(o.get('after') == 'void' for o in out):
        with db() as c:
            c.execute('INSERT INTO system_migrations(key,applied_at) VALUES(%s,%s) ON CONFLICT DO NOTHING', (bundle['key'], utcnow()))
    return {'voids': out}


def apply_market(bundle):
    """Supplier offers (business-sensitive) recorded as market prices, once."""
    from app import market_watch
    with db() as c:
        c.execute("CREATE TABLE IF NOT EXISTS system_migrations(key TEXT PRIMARY KEY,applied_at TIMESTAMPTZ NOT NULL)")
        if c.execute('SELECT 1 FROM system_migrations WHERE key=%s', (bundle['key'],)).fetchone():
            return {'already_applied': True}
    out = [market_watch.record(p['origin'], p['destination'], p['price'], p.get('source', ''), p.get('kind', 'supplier'),
                               p.get('observed_on'), p.get('note', ''), p.get('vehicle', ''), 'المالك') for p in bundle['market_prices']]
    with db() as c:
        c.execute('INSERT INTO system_migrations(key,applied_at) VALUES(%s,%s) ON CONFLICT DO NOTHING', (bundle['key'], utcnow()))
    return {'market_prices': out}


def diagnose(bundle):
    """Read-only: what the agent holds for the owner's manual list of declarations (once per bundle key)."""
    from app import billing_gap
    with db() as c:
        c.execute("CREATE TABLE IF NOT EXISTS system_migrations(key TEXT PRIMARY KEY,applied_at TIMESTAMPTZ NOT NULL)")
        if c.execute('SELECT 1 FROM system_migrations WHERE key=%s', (bundle['key'],)).fetchone():
            return {'already_applied': True}
    nums = bundle['diagnose_declarations']
    for i in range(0, len(nums), 10):
        print('FINANCE_DIAG', bundle['key'], i // 10, billing_gap.declaration_info(' '.join(nums[i:i + 10])).replace('\n', ' | '), flush=True)
    if bundle.get('month'):
        print('FINANCE_DIAG_REPORT', billing_gap.report(bundle['month']).replace('\n', ' | ')[:20000], flush=True)
    with db() as c:
        c.execute('INSERT INTO system_migrations(key,applied_at) VALUES(%s,%s) ON CONFLICT DO NOTHING', (bundle['key'], utcnow()))
    return {'diagnosed': len(nums)}


def apply_billing(bundle, actor):
    """Owner-asked recording of declarations through the approved billing rules (finance DRAFTS only; posting stays with
    the owner). Each declaration is recorded once (billing_rules keeps it unique)."""
    import datetime as dt
    from app import billing_rules
    with db() as c:
        c.execute("CREATE TABLE IF NOT EXISTS system_migrations(key TEXT PRIMARY KEY,applied_at TIMESTAMPTZ NOT NULL)")
        if c.execute('SELECT 1 FROM system_migrations WHERE key=%s', (bundle['key'],)).fetchone():
            return {'already_applied': True}
    out = []
    for d in bundle['billing_records']:
        try:
            _, ids, msg = billing_rules.record(dict(d, date=dt.date.fromisoformat(d['date'])), actor)
            out.append({'number': d['number'], 'ids': ids, 'msg': msg.split('\n')[-1][:160]})
        except Exception as exc:
            out.append({'number': d['number'], 'error': str(exc)[:160]})
    with db() as c:
        c.execute('INSERT INTO system_migrations(key,applied_at) VALUES(%s,%s) ON CONFLICT DO NOTHING', (bundle['key'], utcnow()))
    return {'billing': out}


def apply_prospects(bundle):
    """Owner (1 Dec 2026): keep importers seen in FASAH as potential customers. Internal list only: no phone or email,
    nobody is contacted. Skips companies already in the customer list or already cleared by us in FASAH."""
    import re as _re
    with db() as c:
        c.execute("CREATE TABLE IF NOT EXISTS system_migrations(key TEXT PRIMARY KEY,applied_at TIMESTAMPTZ NOT NULL)")
        if c.execute('SELECT 1 FROM system_migrations WHERE key=%s', (bundle['key'],)).fetchone():
            return {'already_applied': True}
        ours = ' '.join(r['details'] for r in c.execute('SELECT details FROM fasah_status').fetchall()) \
            if c.execute("SELECT to_regclass('fasah_status') t").fetchone()['t'] else ''
        added, known, client = 0, 0, 0
        for day, agent, name in bundle['prospects']:
            core = _re.sub(r'\s*(شركة شخص واحد|مساهمة مقفلة|مساهمه مقفله|المحدود[ةه]|شركة مساهمة.*)$', '', name).strip()
            if c.execute('SELECT 1 FROM accounts WHERE name ILIKE %s LIMIT 1', ('%' + core + '%',)).fetchone():
                known += 1
                continue
            if core and core in ours:
                client += 1
                continue
            c.execute('''INSERT INTO accounts(name,country,status,notes,created_at,updated_at) VALUES(%s,'السعودية','lead',%s,%s,%s)''',
                      (name, f'عميل محتمل — مستورد ظهر في أذونات التسليم بفسح (جمرك ميناء جدة الإسلامي) بتاريخ {day}'
                             + (f'، وكيل الشحن {agent}' if agent else '') + '. لم يُتواصل معه.', utcnow(), utcnow()))
            added += 1
        c.execute('INSERT INTO system_migrations(key,applied_at) VALUES(%s,%s) ON CONFLICT DO NOTHING', (bundle['key'], utcnow()))
    return {'prospects_added': added, 'already_in_list': known, 'already_our_clients': client}


def apply_send_files(bundle):
    """Owner (2 Dec 2026): «ارسلهم لي واتساب على الرقم ٤٣٥». One-time send of the given PDFs to one number the owner
    named, through the agent's WhatsApp (needs an open 24-hour window with that number). Never retried: a failure is
    reported to the owner and the bundle is marked done."""
    import base64
    import hashlib as _h
    import secrets as _s
    from app import zernio_whatsapp as z
    from app.transport_desk import run_async
    with db() as c:
        c.execute("CREATE TABLE IF NOT EXISTS system_migrations(key TEXT PRIMARY KEY,applied_at TIMESTAMPTZ NOT NULL)")
        if c.execute('SELECT 1 FROM system_migrations WHERE key=%s', (bundle['key'],)).fetchone():
            return {'already_applied': True}
        # Mark first: a crash mid-send must never send the same files again.
        c.execute('INSERT INTO system_migrations(key,applied_at) VALUES(%s,%s) ON CONFLICT DO NOTHING', (bundle['key'], utcnow()))
    target = z.phone(bundle['send_files']['to'])

    async def go():
        async with z.client() as cl:
            cid = await z.open_conversation(cl, target)
        if not cid:
            return {'sent': [], 'error': 'no_open_window'}
        sent = []
        for f in bundle['send_files']['files']:
            content = base64.b64decode(f['b64'])
            key = 'wa-document-' + _h.sha256(content + str(cid).encode() + _s.token_bytes(8)).hexdigest()
            with z.dispatch_guard(lambda: None):
                r = await z.send_document(target, content, f['name'], f.get('caption', ''), expected_account=z.account_id(),
                                          expected_conversation=str(cid), idempotency_key=key)
            if isinstance(r, dict) and r.get('status') in ('sent', 'accepted', 'public_link_warning'):
                sent.append(f['name'])
        return {'sent': sent}
    try:
        result = run_async(go, timeout=180) or {'sent': [], 'error': 'timeout'}
    except Exception as exc:
        result = {'sent': [], 'error': type(exc).__name__ + ': ' + str(exc)[:160]}
    total = len(bundle['send_files']['files'])
    if len(result.get('sent', [])) < total:
        from app.agent_runner import notify
        notify(f"⚠️ لم تُرسل ملفات {bundle['send_files'].get('label', '')} إلى الرقم المنتهي بـ{target[-3:]}: "
               f"أُرسل {len(result.get('sent', []))} من {total}. "
               + ('لا توجد محادثة مفتوحة خلال 24 ساعة مع هذا الرقم؛ أرسل منه أي رسالة لرقم الوكيل ثم اطلب الإرسال مرة أخرى.'
                  if result.get('error') == 'no_open_window' else 'السبب: ' + str(result.get('error', ''))[:120]))
    return {**result, 'total': total, 'to_last3': target[-3:] if target else ''}


def apply_print_declaration(bundle):
    """Owner (2 Dec 2026): «خلي فيصل يطبع البيان ويرسلو في قروب مواقيد وقروب ميناء جدة». Links the submitted declaration
    to its shipment file and asks the work computer to print it (read-only); the PDF then goes to the groups."""
    from app import shipment_workflow as sw
    from app.shipment_files import find as find_file
    with db() as c:
        c.execute("CREATE TABLE IF NOT EXISTS system_migrations(key TEXT PRIMARY KEY,applied_at TIMESTAMPTZ NOT NULL)")
        if c.execute('SELECT 1 FROM system_migrations WHERE key=%s', (bundle['key'],)).fetchone():
            return {'already_applied': True}
        c.execute('INSERT INTO system_migrations(key,applied_at) VALUES(%s,%s) ON CONFLICT DO NOTHING', (bundle['key'], utcnow()))
    p = bundle['print_declaration']
    sw.init()
    rows = find_file(p['bill'])
    if not rows:
        return {'error': 'no_shipment_file'}
    with db() as c:
        c.execute('UPDATE shipment_files SET declaration_no=%s WHERE id=%s', (p['number'], rows[0]['id']))
    row = find_file(p['bill'])[0]
    msg = sw.request_declaration_print(row, 'فيصل')
    from app.agent_runner import notify
    notify(f"🛃 فيصل: البيان {p['number']} (مواقيد) مقدّم. طلبت من جهاز العمل طباعته من فسح، ويُرسل في قروب العميل وقروب الميناء.\n" + str(msg)[:300])
    return {'requested': True, 'msg': str(msg)[:200]}


def apply_send_email(bundle):
    """Owner (2 Dec 2026): «خلي موظف الوكلاء الآن يطلب فاتورة إذن التسليم … ارسل من الإيميل الرسمي». One-time email from
    the official mailbox (info@afaqtawiqs.net) with the given attachments. Marked applied before sending: never repeats."""
    import base64
    from app import spacemail
    from app.agent_runner import notify
    with db() as c:
        c.execute("CREATE TABLE IF NOT EXISTS system_migrations(key TEXT PRIMARY KEY,applied_at TIMESTAMPTZ NOT NULL)")
        if c.execute('SELECT 1 FROM system_migrations WHERE key=%s', (bundle['key'],)).fetchone():
            return {'already_applied': True}
        c.execute('INSERT INTO system_migrations(key,applied_at) VALUES(%s,%s) ON CONFLICT DO NOTHING', (bundle['key'], utcnow()))
        user = c.execute('''SELECT s.user_id FROM spacemail_connections s JOIN users u ON u.id=s.user_id
            WHERE s.enabled AND s.address=%s AND u.role='admin' ORDER BY s.user_id LIMIT 1''', (spacemail.ADDRESS,)).fetchone()
    e = bundle['send_email']
    if not user:
        notify(f"⚠️ لم يُرسل إيميل «{e['subject']}»: البريد الرسمي غير متصل بالمنصة.")
        return {'sent': False, 'error': 'mailbox_not_connected'}
    files = [(f['name'], f['type'], base64.b64decode(f['b64'])) for f in e['files']]
    try:
        mid = spacemail.send(user['user_id'], e['to'], e['subject'], e['body'], files)
    except Exception as exc:
        notify(f"⚠️ لم يُرسل إيميل «{e['subject']}» إلى {e['to']}: {str(exc)[:160]}")
        return {'sent': False, 'error': type(exc).__name__ + ': ' + str(exc)[:160]}
    try:
        from app import virtual_office
        virtual_office.log('containers', 'email', 'سلطان', f"إلى {e['to']}: {e['subject']}", e['body'])
    except Exception:
        pass
    if e.get('prospect_id'):
        # Campaign email to a prospect (owner, 7 Dec 2026: Batha round 2): mark it contacted so autopilot never repeats it
        # and the 3-day follow-up starts.
        with db() as c:
            c.execute('''UPDATE daily_prospects SET status='contacted', outcome_note=%s, decided_at=%s, updated_at=%s
                WHERE id=%s AND status IN ('pending','contacted')''',
                      (e.get('prospect_note') or 'campaign: email', utcnow(), utcnow(), int(e['prospect_id'])))
        return {'sent': True, 'message_id': str(mid)[:80], 'prospect': int(e['prospect_id'])}
    notify(f"📧 سلطان أرسل من {spacemail.ADDRESS} إلى {e['to']}: «{e['subject']}» مع {len(files)} مرفقات.")
    return {'sent': True, 'message_id': str(mid)[:80], 'files': len(files)}


def apply_active_shipments(bundle):
    """Owner (3 Dec 2026): «عندنا 4 معاملات فقط» — Sultan counted 11 open files. `list` logs every open shipment file;
    `keep` (file ids) archives every other open file (stage closed + a history note; reversible by updating the stage)."""
    import json as _json
    from app import shipment_files
    shipment_files.init()
    if bundle['active_shipments'].get('update'):
        # ALTERs run on their own connection: never inside the transaction below (it deadlocked on itself, 6 Dec 2026)
        from app import shipment_workflow
        shipment_workflow.init()
    with db() as c:
        c.execute("CREATE TABLE IF NOT EXISTS system_migrations(key TEXT PRIMARY KEY,applied_at TIMESTAMPTZ NOT NULL)")
        if c.execute('SELECT 1 FROM system_migrations WHERE key=%s', (bundle['key'],)).fetchone():
            return {'already_applied': True}
        c.execute('INSERT INTO system_migrations(key,applied_at) VALUES(%s,%s) ON CONFLICT DO NOTHING', (bundle['key'], utcnow()))
        for f in bundle['active_shipments'].get('create') or []:
            if not c.execute('SELECT 1 FROM shipment_files WHERE bill_no=%s', (f['bill_no'],)).fetchone():
                c.execute('''INSERT INTO shipment_files(bill_no,customer,shipper,goods,shipping_line,pol,pod,stage,movement,notes,
                    containers,history,created_at,updated_at) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)''',
                          (f['bill_no'], f.get('customer', ''), f.get('shipper', ''), f.get('goods', ''), f.get('line', ''),
                           f.get('pol', ''), f.get('pod', ''), f.get('stage', 'booked'), f.get('movement', 'import'),
                           f.get('notes', ''), _json.dumps(f.get('containers') or []), _json.dumps(['فُتح بأمر المالك (4/12): ' + f.get('why', 'شحنة نشطة')], ensure_ascii=False),
                           utcnow(), utcnow()))
                print('ACTIVE_SHIPMENTS_CREATED', f['bill_no'], flush=True)
        for bill in bundle['active_shipments'].get('reopen') or []:
            r = c.execute('SELECT * FROM shipment_files WHERE bill_no=%s', (bill,)).fetchone()
            if r:
                c.execute("UPDATE shipment_files SET stage=%s, history=%s, updated_at=%s WHERE id=%s",
                          (bundle['active_shipments'].get('stage') or 'booked',
                           shipment_files._log(r, bundle['active_shipments'].get('note') or 'أُعيد فتحه: شحنة نشطة'), utcnow(), r['id']))
                if bundle['active_shipments'].get('movement'):
                    c.execute('UPDATE shipment_files SET movement=%s WHERE id=%s', (bundle['active_shipments']['movement'], r['id']))
                print('ACTIVE_SHIPMENTS_REOPENED', bill, flush=True)
        for bill, fix in (bundle['active_shipments'].get('update') or {}).items():  # per-file corrections (6 Dec 2026)
            r = c.execute('SELECT * FROM shipment_files WHERE bill_no=%s', (bill,)).fetchone()
            if not r:
                continue
            for col in ('docs', 'steps'):
                if col in fix:
                    c.execute(f'UPDATE shipment_files SET {col}=%s WHERE id=%s', (_json.dumps(fix[col], ensure_ascii=False), r['id']))
            for col in ('stage', 'declaration_no'):
                if fix.get(col):
                    c.execute(f'UPDATE shipment_files SET {col}=%s WHERE id=%s', (fix[col], r['id']))
            c.execute('UPDATE shipment_files SET history=%s, updated_at=%s WHERE id=%s',
                      (shipment_files._log(r, fix.get('note') or 'تصحيح بأمر المالك'), utcnow(), r['id']))
            print('ACTIVE_SHIPMENTS_UPDATED', bill, flush=True)
        rows = c.execute("SELECT * FROM shipment_files WHERE stage<>'closed' ORDER BY id").fetchall()
        out = []
        for r in rows:
            line = {'id': r['id'], 'bill': r['bill_no'], 'customer': (r['customer'] or '')[:40], 'line': (r['shipping_line'] or '')[:15],
                    'pod': (r['pod'] or '')[:20], 'eta': str(r['eta'])[:10], 'movement': r.get('movement') or '', 'stage': r['stage'],
                    'boxes': len(_json.loads(r['containers'] or '[]')), 'created': str(r['created_at'])[:10],
                    'decl': r.get('declaration_no') or ''}
            out.append(line)
            print('ACTIVE_SHIPMENTS_FILE', _json.dumps(line, ensure_ascii=False), flush=True)
        keep = {int(x) for x in bundle['active_shipments'].get('keep') or []}
        archived = []
        if keep:
            for r in rows:
                if r['id'] in keep:
                    continue
                c.execute("UPDATE shipment_files SET stage='closed', history=%s, updated_at=%s WHERE id=%s",
                          (shipment_files._log(r, 'أُرشف بأمر المالك (3/12): ليس ضمن الشحنات النشطة — يعاد فتحه بتحديث المرحلة'),
                           utcnow(), r['id']))
                archived.append(r['bill_no'])
    return {'open': len(out), 'kept': sorted(keep), 'archived': archived}


def apply_group_diag(bundle):
    """Read-only: how many work-group messages (and with media) were stored per group in the last days."""
    with db() as c:
        c.execute("CREATE TABLE IF NOT EXISTS system_migrations(key TEXT PRIMARY KEY,applied_at TIMESTAMPTZ NOT NULL)")
        if c.execute('SELECT 1 FROM system_migrations WHERE key=%s', (bundle['key'],)).fetchone():
            return {'already_applied': True}
        c.execute('INSERT INTO system_migrations(key,applied_at) VALUES(%s,%s)', (bundle['key'], utcnow()))
        rows = c.execute('''SELECT group_name, count(*) n, sum(CASE WHEN media>0 THEN 1 ELSE 0 END) media,
            sum(CASE WHEN media_ids<>'' THEN 1 ELSE 0 END) with_ids, max(received_at) last FROM whatsapp_group_messages
            WHERE received_at > now() - interval '3 days' GROUP BY group_name ORDER BY n DESC LIMIT 40''').fetchall()
        total = c.execute('SELECT count(*) n, max(received_at) last FROM whatsapp_group_messages').fetchone()
    for r in rows:
        print('GROUP_DIAG', json.dumps({k: str(v) for k, v in dict(r).items()}, ensure_ascii=False), flush=True)
    return {'groups_3d': len(rows), 'total': total['n'], 'last': str(total['last'])}


def apply_mail_diag(bundle):
    """Read-only: recent official-inbox mail from given sender fragments (owner, 5 Dec 2026: Hapag mails unanswered)."""
    spec = bundle['mail_diag']
    with db() as c:
        c.execute("CREATE TABLE IF NOT EXISTS system_migrations(key TEXT PRIMARY KEY,applied_at TIMESTAMPTZ NOT NULL)")
        if c.execute('SELECT 1 FROM system_migrations WHERE key=%s', (bundle['key'],)).fetchone():
            return {'already_applied': True}
        c.execute('INSERT INTO system_migrations(key,applied_at) VALUES(%s,%s)', (bundle['key'], utcnow()))
        likes = ['%' + x.lower() + '%' for x in spec.get('senders') or ['hlag']]
        rows = c.execute('''SELECT id, sender, subject, received, imported_at, body FROM spacemail_inbox
            WHERE lower(sender) LIKE ANY(%s) AND imported_at > now() - (%s || ' days')::interval ORDER BY id DESC LIMIT 40''',
                         (likes, str(int(spec.get('days') or 7)))).fetchall()
        sent = c.execute('''SELECT to_regclass('mail_outbox') t''').fetchone()
        conn = c.execute('SELECT synced_at, sync_error FROM spacemail_connections ORDER BY synced_at DESC NULLS LAST LIMIT 3').fetchall()
    for r in conn:
        print('MAIL_DIAG_SYNC', str(r['synced_at']), str(r['sync_error'] or '')[:200], flush=True)
    for r in reversed(rows):
        body = re.sub(r'\s+', ' ', str(r['body'] or ''))[:int(spec.get('chars') or 1500)]
        print('MAIL_DIAG', json.dumps({'id': r['id'], 'from': str(r['sender'])[:120], 'subject': str(r['subject'])[:300],
                                       'received': str(r['received'])[:60], 'body': body}, ensure_ascii=False), flush=True)
    return {'mails': len(rows), 'outbox_table': str(sent['t'])}


def apply_driver_invite(bundle):
    """Queue the one-time market-app invitation to all WhatsApp drivers (owner approved «ارسلها», 5 Dec 2026)."""
    with db() as c:
        c.execute("CREATE TABLE IF NOT EXISTS system_migrations(key TEXT PRIMARY KEY,applied_at TIMESTAMPTZ NOT NULL)")
        if c.execute('SELECT 1 FROM system_migrations WHERE key=%s', (bundle['key'],)).fetchone():
            return {'already_applied': True}
        c.execute('INSERT INTO system_migrations(key,applied_at) VALUES(%s,%s)', (bundle['key'], utcnow()))
    from app import driver_app_invite
    spec = bundle.get('driver_invite')
    return {'queued': driver_app_invite.start(spec.get('phones') if isinstance(spec, dict) else None)}


def apply_company_profile(bundle):
    """Company details kept out of the public code (owner, 7 Dec 2026: bank account on the payment request), and a
    read-only list of the running shipment invoices so the right one is closed."""
    from app import transport_platforms, job_files
    transport_platforms.init()
    job_files.init()
    with db() as c:
        c.execute("CREATE TABLE IF NOT EXISTS system_migrations(key TEXT PRIMARY KEY,applied_at TIMESTAMPTZ NOT NULL)")
        if c.execute('SELECT 1 FROM system_migrations WHERE key=%s', (bundle['key'],)).fetchone():
            return {'already_applied': True}
        c.execute('INSERT INTO system_migrations(key,applied_at) VALUES(%s,%s)', (bundle['key'], utcnow()))
        for key, value in (bundle['company_profile'] or {}).items():
            c.execute('''INSERT INTO company_profile(key,value,updated_by,updated_at) VALUES(%s,%s,'owner',%s)
                ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value, updated_by=EXCLUDED.updated_by, updated_at=EXCLUDED.updated_at''',
                      (key, str(value)[:200], utcnow()))
        jobs = c.execute('SELECT * FROM job_files ORDER BY id').fetchall()
        for j in jobs:
            items = c.execute('SELECT label, amount, kind, ref FROM job_items WHERE job_id=%s ORDER BY id', (j['id'],)).fetchall()
            print('JOB_FILE', json.dumps({'id': j['id'], 'customer': j['customer'][:40], 'ref': j['ref'], 'status': j['status'],
                                          'total': j['total'], 'items': [[i['label'][:40], i['amount'], i['kind'], i['ref']] for i in items]},
                                         ensure_ascii=False), flush=True)
    return {'profile_keys': sorted(bundle['company_profile']), 'jobs': len(jobs)}


def apply_job_items(bundle):
    """Owner corrections to a running shipment invoice line (7 Dec 2026: transport 7,000 incl. VAT)."""
    from app import job_files
    job_files.init()
    spec = bundle['job_items']
    with db() as c:
        c.execute("CREATE TABLE IF NOT EXISTS system_migrations(key TEXT PRIMARY KEY,applied_at TIMESTAMPTZ NOT NULL)")
        if c.execute('SELECT 1 FROM system_migrations WHERE key=%s', (bundle['key'],)).fetchone():
            return {'already_applied': True}
        c.execute('INSERT INTO system_migrations(key,applied_at) VALUES(%s,%s)', (bundle['key'], utcnow()))
        done = []
        for fix in spec['set']:
            row = c.execute('SELECT id FROM job_items WHERE job_id=%s AND label LIKE %s ORDER BY id LIMIT 1',
                            (spec['job'], fix['label_like'])).fetchone()
            if row:
                c.execute('UPDATE job_items SET amount=%s, label=COALESCE(%s,label) WHERE id=%s',
                          (fix['amount'], fix.get('label'), row['id']))
                done.append(row['id'])
        items = c.execute('SELECT label, amount, kind FROM job_items WHERE job_id=%s ORDER BY id', (spec['job'],)).fetchall()
    print('JOB_ITEMS', spec['job'], json.dumps([[i['label'][:40], i['amount'], i['kind']] for i in items], ensure_ascii=False), flush=True)
    return {'updated': done}


def apply_segment_diag(bundle):
    """Read-only: prospects of one segment with status and follow-ups (owner, 7 Dec 2026: repeat the UAE carriers campaign)."""
    seg = bundle['segment_diag']
    with db() as c:
        c.execute("CREATE TABLE IF NOT EXISTS system_migrations(key TEXT PRIMARY KEY,applied_at TIMESTAMPTZ NOT NULL)")
        if c.execute('SELECT 1 FROM system_migrations WHERE key=%s', (bundle['key'],)).fetchone():
            return {'already_applied': True}
        c.execute('INSERT INTO system_migrations(key,applied_at) VALUES(%s,%s)', (bundle['key'], utcnow()))
        rows = c.execute('''SELECT id, company_name, phone, email, city, status, batch_date, decided_at, outcome_note
            FROM daily_prospects WHERE segment=%s ORDER BY id''', (seg,)).fetchall()
        fu = {}
        if c.execute("SELECT to_regclass('prospect_followups') t").fetchone()['t']:
            for r in c.execute('SELECT prospect_id, COUNT(*) n, MAX(step) s, MAX(created_at) last FROM prospect_followups GROUP BY prospect_id').fetchall():
                fu[r['prospect_id']] = (r['n'], r['s'], str(r['last'])[:16])
    for r in rows:
        print('SEGMENT_ROW', json.dumps({'id': r['id'], 'name': str(r['company_name'])[:50], 'phone': r['phone'], 'email': r['email'],
                                         'status': r['status'], 'batch': str(r['batch_date']), 'decided': str(r['decided_at'])[:16],
                                         'note': str(r['outcome_note'] or '')[:80], 'followups': fu.get(r['id'])}, ensure_ascii=False), flush=True)
    by = {}
    for r in rows:
        by[r['status']] = by.get(r['status'], 0) + 1
    return {'segment': seg, 'total': len(rows), 'by_status': by}


def apply_zernio_diag(bundle):
    """Read-only (owner, 8 Dec 2026: stop the agent once he writes to a prospect himself): webhook subscriptions and the
    shape of recent OUTGOING messages (keys, direction, sentVia/attribution values; never the text)."""
    import httpx
    from app import zernio_whatsapp as z
    with db() as c:
        c.execute("CREATE TABLE IF NOT EXISTS system_migrations(key TEXT PRIMARY KEY,applied_at TIMESTAMPTZ NOT NULL)")
        if c.execute('SELECT 1 FROM system_migrations WHERE key=%s', (bundle['key'],)).fetchone():
            return {'already_applied': True}
        c.execute('INSERT INTO system_migrations(key,applied_at) VALUES(%s,%s)', (bundle['key'], utcnow()))
    h = {'Authorization': 'Bearer ' + os.getenv('ZERNIO_API_KEY', '')}
    out = {}
    with httpx.Client(timeout=30, headers=h) as cl:
        r = cl.get(z.BASE + '/webhooks/settings')
        for w in (r.json().get('webhooks') or []) if r.is_success else []:
            print('ZDIAG_WEBHOOK', json.dumps({'id': w.get('_id'), 'name': w.get('name'), 'host': str(w.get('url', '')).split('/')[2:3],
                                               'enabled': w.get('isActive', w.get('enabled')), 'events': w.get('events')}, ensure_ascii=False), flush=True)
        out['webhooks_status'] = r.status_code
        r = cl.get(z.BASE + '/inbox/conversations', params={'accountId': z.account_id(), 'platform': 'whatsapp', 'limit': 25})
        convs = (r.json().get('data') or []) if r.is_success else []
        seen = {}
        for conv in convs[:25]:
            m = cl.get(z.BASE + '/inbox/conversations/' + str(conv.get('id')) + '/messages',
                       params={'accountId': z.account_id(), 'sortOrder': 'desc', 'limit': 20})
            for msg in (m.json().get('messages') or []) if m.is_success else []:
                if msg.get('direction') == 'incoming':
                    continue
                attrib = {k: v for k, v in msg.items() if k not in ('text', 'attachments', 'id', 'conversationId', 'accountId',
                          'platformMessageId', 'createdAt', 'updatedAt', 'senderId', 'participantId', 'sender', 'metadata', 'editHistory')
                          and (v is None or isinstance(v, (bool, int)) or (isinstance(v, str) and len(v) < 40))}
                meta = msg.get('metadata') if isinstance(msg.get('metadata'), dict) else {}
                sig = json.dumps({'keys': sorted(msg.keys()), 'attrib': attrib, 'meta_keys': sorted(meta.keys()),
                                  'meta_small': {k: v for k, v in meta.items() if isinstance(v, (bool, int)) or (isinstance(v, str) and len(v) < 30)},
                                  'sender_keys': sorted((msg.get('sender') or {}).keys()) if isinstance(msg.get('sender'), dict) else None},
                                 ensure_ascii=False, sort_keys=True)
                seen[sig] = seen.get(sig, 0) + 1
        for sig, n in sorted(seen.items(), key=lambda x: -x[1])[:15]:
            print('ZDIAG_OUT', n, sig, flush=True)
        out['conversations'] = len(convs)
        out['shapes'] = len(seen)
    return out


def apply_staff_consult(bundle):
    """Owner, 8 Dec 2026: ask the land-ports specialist about one customer's question now."""
    import asyncio
    with db() as c:
        c.execute("CREATE TABLE IF NOT EXISTS system_migrations(key TEXT PRIMARY KEY,applied_at TIMESTAMPTZ NOT NULL)")
        if c.execute('SELECT 1 FROM system_migrations WHERE key=%s', (bundle['key'],)).fetchone():
            return {'already_applied': True}
        c.execute('INSERT INTO system_migrations(key,applied_at) VALUES(%s,%s)', (bundle['key'], utcnow()))
    from app import staff_consult
    q = bundle['staff_consult']
    cid = asyncio.run(staff_consult.open_consult(q['customer'], q['question'], q.get('context', '')))
    return {'consult': cid}


def apply_sales_eval(bundle):
    """Read-only rehearsal (owner, 8 Dec 2026: close deals, talk naturally): run the live customer reply on fixed scenarios
    and print the answers. Nothing is sent to anyone."""
    import asyncio
    with db() as c:
        c.execute("CREATE TABLE IF NOT EXISTS system_migrations(key TEXT PRIMARY KEY,applied_at TIMESTAMPTZ NOT NULL)")
        if c.execute('SELECT 1 FROM system_migrations WHERE key=%s', (bundle['key'],)).fetchone():
            return {'already_applied': True}
        c.execute('INSERT INTO system_migrations(key,applied_at) VALUES(%s,%s)', (bundle['key'], utcnow()))
    from app import whatsapp_natural as n

    async def run():
        out = []
        for i, case in enumerate(bundle['sales_eval']):
            try:
                ans = await n.reply(case['q'], case.get('history', []))
            except Exception as exc:
                ans = f'ERROR {type(exc).__name__}: {str(exc)[:120]}'
            extra = {'reading': n.LAST_READING.get(), 'escalation': n.ESCALATION.get(), 'consult': n.CONSULT.get()}
            print('SALES_EVAL', i + 1, json.dumps({'q': case['q'], 'a': ans, **extra}, ensure_ascii=False), flush=True)
            out.append(bool(ans))
        return out
    got = asyncio.run(run())
    return {'cases': len(got), 'answered': sum(got)}


def apply_conv_diag(bundle):
    """Read-only: the last messages of one conversation (direction, sentVia, time, 20 chars) to see how messages typed
    in the WhatsApp Business app are marked (owner, 8 Dec 2026)."""
    import httpx
    from app import zernio_whatsapp as z
    with db() as c:
        c.execute("CREATE TABLE IF NOT EXISTS system_migrations(key TEXT PRIMARY KEY,applied_at TIMESTAMPTZ NOT NULL)")
        if c.execute('SELECT 1 FROM system_migrations WHERE key=%s', (bundle['key'],)).fetchone():
            return {'already_applied': True}
        c.execute('INSERT INTO system_migrations(key,applied_at) VALUES(%s,%s)', (bundle['key'], utcnow()))
    want = re.sub(r'\D', '', bundle['conv_diag'])[-9:]
    h = {'Authorization': 'Bearer ' + os.getenv('ZERNIO_API_KEY', '')}
    with httpx.Client(timeout=30, headers=h) as cl:
        convs = cl.get(z.BASE + '/inbox/conversations', params={'accountId': z.account_id(), 'platform': 'whatsapp', 'limit': 50}).json().get('data') or []
        conv = next((x for x in convs if re.sub(r'\D', '', str(x.get('participantId')))[-9:] == want), None)
        if not conv:
            return {'found': False, 'scanned': len(convs)}
        msgs = cl.get(z.BASE + '/inbox/conversations/' + str(conv['id']) + '/messages',
                      params={'accountId': z.account_id(), 'sortOrder': 'desc', 'limit': 20}).json().get('messages') or []
        for m in msgs:
            print('CONV_DIAG', json.dumps({'dir': m.get('direction'), 'via': m.get('sentVia'), 'meta': m.get('metadata'),
                                           'at': m.get('sentAt') or m.get('createdAt'), 'sender': m.get('senderName'),
                                           't': str(m.get('message') or m.get('text') or '')[:20]}, ensure_ascii=False), flush=True)
        return {'found': True, 'messages': len(msgs), 'lastMessageAt': conv.get('lastMessageAt'), 'updatedAt': conv.get('updatedAt')}


def run_all():
    key = _key()
    if not key or not ROOT.is_dir():
        return
    from app.prospect_autopilot import system_user
    actor = system_user()
    for path in sorted(ROOT.glob('*.enc')):
        bundle = None
        try:
            bundle = decrypt(path.read_bytes(), key)
            result = (apply_voids(bundle, actor) if 'voids' in bundle else apply_market(bundle) if 'market_prices' in bundle
                      else diagnose(bundle) if 'diagnose_declarations' in bundle
                      else apply_billing(bundle, actor) if 'billing_records' in bundle
                      else apply_prospects(bundle) if 'prospects' in bundle
                      else apply_send_files(bundle) if 'send_files' in bundle
                      else apply_send_email(bundle) if 'send_email' in bundle
                      else apply_active_shipments(bundle) if 'active_shipments' in bundle
                      else apply_group_diag(bundle) if 'group_diag' in bundle
                      else apply_mail_diag(bundle) if 'mail_diag' in bundle
                      else apply_driver_invite(bundle) if 'driver_invite' in bundle
                      else apply_company_profile(bundle) if 'company_profile' in bundle
                      else apply_job_items(bundle) if 'job_items' in bundle
                      else apply_segment_diag(bundle) if 'segment_diag' in bundle
                      else apply_zernio_diag(bundle) if 'zernio_diag' in bundle
                      else apply_staff_consult(bundle) if 'staff_consult' in bundle
                      else apply_sales_eval(bundle) if 'sales_eval' in bundle
                      else apply_conv_diag(bundle) if 'conv_diag' in bundle
                      else apply_print_declaration(bundle) if 'print_declaration' in bundle else apply(bundle, actor))
            print('FINANCE_SEED', path.name, json.dumps(result, ensure_ascii=False, default=str), flush=True)
        except Exception as exc:
            if bundle:
                try:
                    with db() as c:
                        c.execute("UPDATE finance_seed_runs SET status='failed',updated_at=%s WHERE key=%s AND status='running'",
                                  (utcnow(), bundle['key']))
                except Exception:
                    pass
            print('FINANCE_SEED_FAILED', path.name, type(exc).__name__, str(exc)[:300], flush=True)


def register_worker(app):
    @app.on_event('startup')
    def _start():
        if os.getenv('FINANCE_SEED_KEY'):
            threading.Thread(target=lambda: (time.sleep(45), run_all()), daemon=True).start()
