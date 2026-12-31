"""Owner (23 Nov 2026): «المدير يتابع القروبات ويوزعها على الأقسام» — two declarations were posted in the Jeddah-port
group yesterday and nobody worked on them; Khaled should have priced the transport.

Every important group message (question / request / document) nobody from Afaq answered is taken by the general
manager after 3 minutes: he reads the attached PDFs, picks the department (transport → خالد, clearance → فيصل,
containers/line → سلطان, finance → نورة, otherwise خدمة العملاء), hands the request to that employee, and sends the
owner ONE bundled update with the employee's result. Nothing is ever posted in a group from here; any message to an
outside party still needs «نفذ».
"""
import asyncio
import datetime as dt
import json
import os
import re
import threading

import httpx

from app.storage import db, utcnow

WAIT_MINUTES = 3
_LOCK = threading.Lock()
ROUTES = [
    ('transport', re.compile(r'نقل|سطح|تريل|شاحن|دينا|لوري|سواق|سائق|توصيل|ترحيل|حمول|من الميناء الى|من الميناء إلى|truck|trailer|transport|delivery', re.I)),
    ('clearance', re.compile(r'بيان|بند|تعرف|فسح|تخليص|جمرك|رسوم|hs ?code|customs|declaration|sfda|غذاء|دواء', re.I)),
    ('containers', re.compile(r'حاوي|بوليص|ميرسك|مسك|وكيل|ملاح|اذن تسليم|إذن تسليم|ارضيات|أرضيات|container|b/?l|bill of lading|maersk|msc|cosco|d/?o', re.I)),
    ('finance', re.compile(r'فاتور|سداد|كشف|حساب|تحويل|مبلغ|invoice|payment|statement', re.I)),
]
ASK = {
    'transport': ('اطلب أسعار نقل من السائقين المسجلين (أداة driver_price_request) لهذا الطلب، ثم أعطني أقل سعر وصل والسائق، '
                  'وإن لم تصل أسعار بعد فاذكر ما طلبته ومتى ترجع بالنتيجة. حدد نوع الشاحنة والمسار من المستندات.'),
    'saber': 'راجعي مستندات سابر، وطابقي الفاتورة والبنود والكميات. حددي نوع الشهادة والنواقص؛ جهزي مسودة داخلية من مرجع حقيقي عند الحاجة وخطة الإصدار، دون تقديم أو سداد، ثم سلّمي فيصل نتيجة المطابقة.',
    'clearance': 'راجع البيان/البند/الاشتراطات المطلوبة وأعطني النتيجة والخطوة التالية.',
    'containers': 'تحقق من البوليصة/الحاويات/الوكيل الملاحي ووصول الشحنة وأعطني النتيجة والخطوة التالية.',
    'finance': 'راجع المطلوب ماليًا (فاتورة/سداد/كشف) وأعطني النتيجة.',
    'service': 'افهم الطلب وأعطني الرد المقترح والخطوة التالية.',
    'archive': 'احفظي المستند في أرشيف الشركة المعنية (client_docs save) واذكري نوعه ورقمه وتاريخ انتهائه.',
}


def init():
    with db() as c:
        c.execute("ALTER TABLE whatsapp_group_messages ADD COLUMN IF NOT EXISTS dispatched_at TIMESTAMPTZ")
        c.execute("ALTER TABLE whatsapp_group_messages ADD COLUMN IF NOT EXISTS dispatch_dept TEXT")


CLASSES = {
    'saber': 'شهادة سابر، شهادة إرسالية أو مطابقة منتج، طلب إصدارها أو مراجعتها، اشتراطات سابر للمنتجات (وليس أمر سداد أو إدخال بيان فسح)',
    'clearance': 'بيان جمركي، فسح، فاتورة تجارية/قائمة تعبئة/شهادة منشأ لشحنة نخلصها، بنود ورسوم جمركية',
    'transport': 'طلب نقل أو تسعير شاحنة، بوليصة شحن بري، إذن نقل، بيانات سائق ومركبة',
    'containers': 'بوليصة شحن بحري، إذن تسليم D/O، فاتورة وكيل ملاحي، أرضيات، حاويات، مواني',
    'finance': 'فاتورة لنا أو علينا، إيصال سداد أو تحويل بنكي، كشف حساب، مطالبة',
    'archive': 'مستند شركة: سجل تجاري، رخصة، شهادة ضريبية/زكاة، عنوان وطني، تفويض، هوية منشأة',
    'service': 'طلب عميل عام يخص خدمات آفاق ولا ينتمي لقسم محدد',
}


SABER = re.compile(r'سابر|\bsaber\b|شهاد[ةه]\s+(?:[اإ]رسالي[ةه]|مطابق[ةه])|shipment conformity certificate|product conformity certificate', re.I)
SABER_ADDRESS = re.compile(r'^\s*(?:يا\s+)?[س]ار[ةه](?:\s|[:：،]|$)', re.I)
FINANCE_REQUEST = re.compile(r'سداد|كشف حساب|تحويل بنكي|مطالب[ةه] مالي[ةه]|مدير المالي[ةه]', re.I)
OTHER_REQUEST = re.compile(r'سداد|كشف حساب|تحويل بنكي|مطالب[ةه] مالي[ةه]|مدير المالي[ةه]|إدخال البيان|ادخال البيان|فسح|تخليص|تسعير نقل|طلب نقل|إذن تسليم|اذن تسليم', re.I)


def saber_evidence(text, docs):
    return bool(SABER.search(str(text or '')) or any(
        d.get('document_kind') == 'saber_certificate' or d.get('saber_included') or SABER.search(str(d.get('file', '')))
        for d in (docs or [])))


def primary_saber(text, docs):
    text = str(text or '')
    if SABER_ADDRESS.search(text):
        return True
    if OTHER_REQUEST.search(text):
        return False
    if SABER.search(text):
        return True
    return bool(docs and all(d.get('document_kind') == 'saber_certificate' for d in docs))


def classify(text, docs, names=()):
    """Owner (16 Dec 2026): «أي مستند يجي على واتساب الوكيل يفحصوه — تابع لأي قسم — ويشتغلوا عليه، ولو ما يخص المكتب ما
    يعيروه اعتبار». Returns a department key, or 'none' for something that is not office work (personal, ads, greetings,
    unrelated files). Falls back to the keyword route when the model is unavailable."""
    blob = (str(text or '') + ' ' + ' '.join(names) + ' ' + json.dumps(docs or [], ensure_ascii=False))[:6000]
    if not SABER_ADDRESS.search(str(text or '')) and FINANCE_REQUEST.search(str(text or '')) and saber_evidence(text, docs):
        return 'finance'
    if primary_saber(text, docs) or (not OTHER_REQUEST.search(str(text or '')) and primary_saber(' '.join(names), docs)):
        return 'saber'
    key = os.getenv('ANTHROPIC_API_KEY', '')
    if not key:
        return route(text) if saber_evidence(text, docs) and OTHER_REQUEST.search(str(text or '')) else route(blob)
    prompt = ('أنت مدير مكتب آفاق طويق للتخليص الجمركي والنقل في السعودية. صنّف هذا الوارد على واتساب الشركة إلى قسم واحد. '
              'الأقسام:\n' + '\n'.join(f'- {k}: {v}' for k, v in CLASSES.items())
              + '\n- none: لا يخص عمل المكتب (شخصي، إعلان، تهنئة، صورة أو ملف لا علاقة له بشحنة أو عميل أو مالية الشركة)\n'
              'أجب بكلمة واحدة فقط من: ' + ' | '.join(list(CLASSES) + ['none']) + '\n\nالوارد:\n' + blob)
    try:
        with httpx.Client(timeout=40) as client:
            r = client.post('https://api.anthropic.com/v1/messages', headers={'x-api-key': key, 'anthropic-version': '2023-06-01'},
                            json={'model': os.getenv('COMMAND_AI_MODEL', 'claude-sonnet-5'), 'max_tokens': 10,
                                  'messages': [{'role': 'user', 'content': prompt}]})
            r.raise_for_status()
            word = ''.join(b.get('text', '') for b in r.json().get('content', [])).strip().lower()
        word = re.sub(r'[^a-z]', '', word)
        return word if word in CLASSES or word == 'none' else route(blob)
    except Exception as exc:
        print('OFFICE_CLASSIFY', type(exc).__name__, str(exc)[:120], flush=True)
        return route(text) if saber_evidence(text, docs) and OTHER_REQUEST.search(str(text or '')) else route(blob)


def _runner_file(ref):
    """«rf:<task>:<name>» → the bytes of a file the work computer downloaded from WhatsApp Web."""
    try:
        _, tid, name = ref.split(':', 2)
        with db() as c:
            row = c.execute('SELECT data FROM runner_files WHERE task_id=%s AND name=%s ORDER BY id DESC LIMIT 1',
                            (int(tid), name)).fetchone()
        return bytes(row['data']) if row else b''
    except Exception:
        return b''


def _staff_file(ref):
    """«sd:<id>» → a document a team member sent to the agent WhatsApp (staff_documents)."""
    try:
        from app import staff_documents
        row = staff_documents.by_id(int(ref.split(':', 1)[1]))
        return bytes(row['data']) if row else b''
    except Exception:
        return b''


def route(text):
    if SABER.search(str(text or '')) and FINANCE_REQUEST.search(str(text or '')) and not SABER_ADDRESS.search(str(text or '')):
        return 'finance'
    if primary_saber(text, []):
        return 'saber'
    for key, rx in ROUTES:
        if rx.search(text or ''):
            return key
    return 'service'


def pending(now=None):
    """Bursts (same sender, same group) with an important unanswered message, older than WAIT_MINUTES, last 2 days."""
    now = now or utcnow()
    with db() as c:
        # Groups read from WhatsApp Web go to the departments too (owner, 15–16 Dec 2026), the «آفاق طويق» management
        # group included («كتير مستندات حتجي عليه») — only أمجد's Shadrisi groups (his bookkeeping) stay out.
        heads = c.execute('''SELECT * FROM whatsapp_group_messages WHERE important AND dispatched_at IS NULL
            AND NOT (conversation_id LIKE 'waweb:%%' AND group_name ~* 'شدري|شدر|تحاويل')
            AND NOT (group_name ~ 'سكرتارية\\s+[آا]فاق\\s+طويق')
            AND received_at > %s AND received_at <= %s ORDER BY received_at LIMIT 6''',
                          (now - dt.timedelta(days=2), now - dt.timedelta(minutes=WAIT_MINUTES))).fetchall()
        out, seen = [], set()
        for h in heads:
            key = (h['conversation_id'], h['sender'])
            if key in seen:
                continue
            seen.add(key)
            burst = c.execute('''SELECT * FROM whatsapp_group_messages WHERE conversation_id=%s AND sender=%s AND direction='incoming'
                AND dispatched_at IS NULL AND received_at BETWEEN %s AND %s ORDER BY received_at''',
                              (h['conversation_id'], h['sender'], h['received_at'] - dt.timedelta(minutes=30),
                               h['received_at'] + dt.timedelta(minutes=30))).fetchall()
            out.append(burst)
        return out


def _read_pdfs(burst, limit=3):
    """Download the burst's attachments from the provider and read PDFs (same reader as the WhatsApp documents)."""
    from app import load_vision, saber_certificate
    def read(data):
        try:
            certificate = saber_certificate.read(data)
        except Exception:
            certificate = ''
        fields = {}
        if certificate:
            # Owner, 29 Dec 2026: one PDF often holds the B/L, invoice, packing list AND the SABER certificate — the shipping
            # pages must still be read, or the shipment never reaches سلطان/فيصل and no shipment file opens.
            try:
                fields = asyncio.run(load_vision.extract_pdf(data)) or {}
            except Exception:
                fields = {}
            fields = {k: v for k, v in fields.items() if v not in (None, '', [], {})}
            if fields.get('bill_no') or fields.get('container_numbers'):
                return dict(fields, saber_summary=certificate[:12000], saber_included=True)
            return {'document_kind': 'saber_certificate', 'saber_summary': certificate[:12000]}
        fields = asyncio.run(load_vision.extract_pdf(data))
        return {k: v for k, v in (fields or {}).items() if v not in (None, '', [], {})}
    out = []
    for m in burst:  # files the work computer downloaded from WhatsApp Web groups, or a team member sent the agent
        for ref in [x for x in str(m.get('media_ids') or '').split(',') if x.startswith(('rf:', 'sd:'))]:
            if len(out) >= limit:
                return out
            data = _runner_file(ref) if ref.startswith('rf:') else _staff_file(ref)
            if data.startswith(b'%PDF'):
                try:
                    out.append({'file': ref.split(':', 2)[-1], 'source_reference': ref, **read(data)})
                except Exception as exc:
                    print('GROUP_DISPATCH_PDF', type(exc).__name__, str(exc)[:120], flush=True)
    key = os.getenv('ZERNIO_API_KEY', '')
    if not key:
        return out
    with httpx.Client(timeout=30, follow_redirects=False) as client:
        for m in burst:
            if str(m.get('media_ids') or '').startswith(('rf:', 'sd:')) or str(m.get('conversation_id') or '').startswith('waweb:'):
                continue  # a WhatsApp Web group is unknown to the provider (400/404): its files come from the work computer only
            for i in range(min(int(m['media'] or 0), 3)):
                if len(out) >= limit:
                    return out
                try:
                    ids = str(m.get('media_ids') or '').split(',')
                    media_id = ids[i] if i < len(ids) else ''
                    if media_id:  # the working media endpoint (the /attachments/{n} path answers 404 on coexistence numbers)
                        r = client.get(f'https://zernio.com/api/v1/whatsapp/media/{media_id}', params={'accountId': m['account_id']},
                                       headers={'Authorization': 'Bearer ' + key}, follow_redirects=True)
                        r.raise_for_status()
                        data = r.content
                    else:
                        path = (f"https://zernio.com/api/v1/inbox/conversations/{m['conversation_id']}/messages/"
                                f"{m['message_id']}/attachments/{i}")
                        r = client.get(path, params={'accountId': m['account_id'], 'format': 'json'}, headers={'Authorization': 'Bearer ' + key})
                        r.raise_for_status()
                        url = r.json().get('url')
                        if not url or not str(url).startswith('https://'):
                            continue
                        data = client.get(url).content
                    if not data.startswith(b'%PDF'):
                        continue
                    out.append(read(data))
                except Exception as exc:
                    print('GROUP_DISPATCH_PDF', type(exc).__name__, str(exc)[:120], flush=True)
    return out


def dispatch(burst):
    from app import virtual_office
    head = burst[-1]
    group = head['group_name'] or 'قروب'
    who = head['sender_name'] or ('+' + head['sender'] if head['sender'] else 'عضو')
    text = ' '.join(' '.join(str(m['text']).split()) for m in burst if m['text'])[:1500]
    docs = _read_pdfs(burst) if any(m['media'] for m in burst) else []
    files = sum(int(m['media'] or 0) for m in burst)
    from app import secretary_group
    # Request #21 (30 Dec 2026): the secretariat group carries the platform's own notices and the managers' commands
    # (answered by secretary_group); its messages, and a notice anywhere, are never handed to a department.
    if secretary_group.is_secretariat_name(group) or any(secretary_group.is_notice(m['text']) for m in burst):
        with db() as c:
            c.execute("UPDATE whatsapp_group_messages SET dispatched_at=%s, dispatch_dept='notice' WHERE id = ANY(%s)",
                      (utcnow(), [m['id'] for m in burst]))
        print('OFFICE_NOTICE_SKIPPED group', group[:40], flush=True)
        return ''
    key = classify(text, docs)
    if key == 'none':  # not office work: nobody spends time on it, the owner is not told
        with db() as c:
            c.execute("UPDATE whatsapp_group_messages SET dispatched_at=%s, dispatch_dept='none' WHERE id = ANY(%s)",
                      (utcnow(), [m['id'] for m in burst]))
        print('OFFICE_IGNORED group', group[:40], text[:80], flush=True)
        return ''
    from app import office_inbox
    keys = office_inbox.dispatch_departments(key, False, text, docs)
    opened = office_inbox.open_files(docs, text) if 'containers' in keys and office_inbox.shipping_docs(docs) else []
    if office_inbox.shipping_docs(docs):
        try:
            from app import office_autopilot
            office_autopilot.ack(group, docs)  # owner 31 Dec 2026: the customer hears at once that the office has it
        except Exception as exc:
            print('OFFICE_GROUP_ACK_FAILED', type(exc).__name__, str(exc)[:120], flush=True)
    answered = all(m['answered_at'] is not None for m in burst)
    notes = []
    for k in keys:
        person = virtual_office.DEPARTMENTS[k].get('person') or k
        ask = office_inbox.TEAM_ASK.get(k) if office_inbox.shipping_docs(docs) and k in office_inbox.TEAM_ASK else ASK[k]
        request = (f'طلب وصل في قروب «{group}» من {who}' + (' (رد عليه أحد من الفريق في القروب)' if answered else ' ولم يرد عليه أحد من آفاق')
                   + f':\n«{text or "(مرفقات بدون نص)"}»'
                   + (f'\nالمرفقات: {files}' if files else '')
                   + (('\nملف الشحنة فُتح/حُدّث: ' + '، '.join(b for b in opened if b)) if any(opened) else '')
                   + (('\nما قرأته من المستندات:\n' + json.dumps(docs, ensure_ascii=False)[:3500]) if docs else '')
                   + '\n\nالمطلوب منك: ' + ask
                   + '\nلا ترسل في القروب بنفسك (تأكيد الاستلام للعميل يرسله المكتب). طلبات الخط الملاحي والناقل تُرسل فورًا بموافقة المالك الدائمة؛ غيرها برمز «نفذ». ردك يصل للمالك عن طريق المدير.')
        try:
            reply = virtual_office.ask(k, request, 'هند مديرة المكتب (متابعة القروبات)', manager=True, channel='قروب',
                                       chat=virtual_office.owner_chat())
        except Exception as exc:
            reply = 'تعذر الحصول على رد الموظف الآن (' + type(exc).__name__ + ').'
        notes.append(f'➡️ {person}:\n{reply[:1500]}')
    with db() as c:
        c.execute('UPDATE whatsapp_group_messages SET dispatched_at=%s, dispatch_dept=%s WHERE id = ANY(%s)',
                  (utcnow(), ','.join(keys), [m['id'] for m in burst]))
    from app import office_manager
    work = (f'📥 قروب «{group}» — {who}: «{text[:300] or "مرفقات"}»' + (f' (+{files} مرفق)' if files else '')
            + '\n' + '\n\n'.join(notes))
    return '👩‍💼 ' + office_manager.NAME + '\n' + office_manager.supervise(work)


def run_round():
    """One pass (never two at once). Returns how many requests were handed to departments."""
    if os.getenv('GROUP_DISPATCH_ENABLED', '1') == '0' or not _LOCK.acquire(blocking=False):
        return 0
    try:
        init()
        n = 0
        from app import office_inbox
        for burst in pending():
            if office_inbox.runs_today() >= office_inbox.daily_cap():
                print('GROUP_DISPATCH_CAP', office_inbox.daily_cap(), flush=True)
                break
            unanswered = any(m['answered_at'] is None for m in burst)
            text = dispatch(burst)
            if not text:
                continue
            print('GROUP_DISPATCHED', burst[-1]['conversation_id'][:12], len(burst), unanswered, flush=True)
            # The owner hears about it when nobody from Afaq answered in the group or a «نفذ» code waits for him;
            # otherwise the work is in the department's history in the office.
            if True:  # owner 23 Dec 2026: هند comes back with every result (one digest message)
                try:
                    from app.owner_briefing import deliver
                    asyncio.run(deliver(text))
                except Exception as exc:
                    print('GROUP_DISPATCH_DELIVER', type(exc).__name__, str(exc)[:120], flush=True)
            n += 1
        return n
    except Exception as exc:
        print('GROUP_DISPATCH', type(exc).__name__, str(exc)[:160], flush=True)
        return 0
    finally:
        _LOCK.release()


def kick():
    threading.Thread(target=run_round, daemon=True).start()
