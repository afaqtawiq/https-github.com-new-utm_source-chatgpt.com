"""Owner-only WhatsApp commands. Called only after webhook signature verification.

No model-produced SQL, shell execution, publishing or implicit third-party sending.
All database writes share the receiver's event-deduplication transaction.
"""
import json
import os
import re
import secrets
from urllib.parse import quote, urlsplit

import httpx


def normalize(value):
    value = re.sub(r'[\u064b-\u065f\u0670ـ]', '', str(value or ''))
    return value.translate(str.maketrans('أإآ٠١٢٣٤٥٦٧٨٩', 'ااا0123456789')).strip()


def phone(value):
    value = str(value or '').strip()
    if not re.fullmatch(r'\+?[0-9 ()-]{9,22}', value):
        return ''
    value = re.sub(r'\D', '', value)
    if value.startswith('00'):
        value = value[2:]
    return value if re.fullmatch(r'[1-9][0-9]{8,14}', value) else ''


def is_admin_command(text):
    """Keep explicit management commands separate from a shipper's reply."""
    text = normalize(text)
    return bool(
        re.match(r'^(?:افاق(?: طويق)?|شواهد(?: الهدف)?)(?:\s|[:،-]|$)', text)
        or re.fullmatch(r'نفذ\s+[0-9A-Fa-f]{6}', text)
        or text.casefold() in {
            'الاوامر', 'اوامر', 'مساعدة', 'ادارة', 'help', 'menu',
            'مرحبا', 'السلام عليكم',
        }
    )


def owner_sender(payload):
    """Use provider identity, never text, names, or the business account phone."""
    expected = phone(os.getenv('WHATSAPP_COMMAND_OWNER', ''))
    account_id = os.getenv('WHATSAPP_COMMAND_ACCOUNT_ID', '')
    account = payload.get('account') or {}
    message = payload.get('message') or {}
    conversation = payload.get('conversation') or {}
    sender = message.get('sender') or {}
    actual = phone(sender.get('phoneNumber'))
    if not expected or not account_id or actual != expected:
        return ''
    if (account.get('accountId') or account.get('id')) != account_id:
        return ''
    if account.get('platform') != 'whatsapp' or message.get('direction') != 'incoming':
        return ''
    if conversation.get('isGroup') or message.get('isGroup'):
        return ''
    # A private conversation must identify the same participant as the sender.
    if phone(conversation.get('participantId')) != actual:
        return ''
    if sender.get('id') and phone(sender['id']) != actual:
        return ''
    return actual


def ensure_admin(c):
    c.execute('''CREATE TABLE IF NOT EXISTS whatsapp_admin_audit(
        event_id TEXT PRIMARY KEY, sender TEXT NOT NULL, conversation_id TEXT NOT NULL,
        command TEXT NOT NULL, reply TEXT NOT NULL, created_at TIMESTAMPTZ DEFAULT NOW())''')
    c.execute('''CREATE TABLE IF NOT EXISTS whatsapp_voice_pending(
        token TEXT PRIMARY KEY, sender TEXT NOT NULL, conversation_id TEXT NOT NULL,
        command TEXT NOT NULL, expires_at TIMESTAMPTZ NOT NULL, consumed BOOLEAN DEFAULT FALSE)''')
    _created_column(c)


HELP = '''أوامر الإدارة — آفاق طويق وشواهد الهدف
اكتب الأمر كاملًا، مثل:
آفاق اعرض السائقين
آفاق أضف السائق محمد ورقمه 0501234567
آفاق اعرض الشحنات
آفاق أضف شحنة مرجع REF-123 من الرياض إلى جدة
آفاق حالة الشحنة REF-123
آفاق اعرض العملاء
شواهد اعرض الطلبات
شواهد حالة SH-8
شواهد اعرض نص SH-8
شواهد عدل افتتاحية SH-8 إلى: Planning a cleaner desk setup?

التعديلات للمراجعة. حذف نسخ أرشيف المستندات يحتاج رمز اعتماد صريحًا من المدير. بقية الحذف والصرف من شاشة الاعتماد في البرنامج.
اكتب «الأوامر» لعرض هذه القائمة.'''


def run_command(c, raw, event_id):
    text = normalize(raw)
    if len(text) > 2000:
        return 'الأمر طويل؛ أرسل أمرًا واحدًا في رسالة قصيرة.'
    if text.casefold() in ('الاوامر', 'اوامر', 'مساعدة', 'ادارة', 'help', 'menu', 'مرحبا', 'السلام عليكم'):
        voice = 'جاهز' if os.getenv('OPENAI_API_KEY') else 'غير مفعّل؛ يحتاج ربط مفتاح تحويل الصوت'
        return HELP + '\nالملاحظات الصوتية: ' + voice
    if text in ('افاق', 'افاق طويق', 'شواهد', 'شواهد الهدف'):
        return HELP
    # Require the target program in every command; never infer from customer intake state.
    match = re.match(r'^(افاق(?: طويق)?|شواهد(?: الهدف)?)\s*[:،-]?\s+(.+)$', text, re.S)
    if not match:
        return 'ابدأ الأمر باسم البرنامج: آفاق أو شواهد.\n\n' + HELP
    target, command = match.groups()
    if target.startswith('افاق'):
        return afaaq_command(c, command)
    return shawahid_command(c, command, event_id, raw)


def afaaq_command(c, command):
    if command in ('اعرض السائقين', 'السائقين', 'السائقون'):
        items = c.execute('SELECT id,driver_name,whatsapp_phone,availability FROM drivers ORDER BY id DESC LIMIT 10').fetchall()
        return 'آخر 10 سائقين:\n' + ('\n'.join(f"{x['id']} · {x['driver_name']} · {x['whatsapp_phone']} · {x['availability']}" for x in items) or 'لا يوجد سائقون.')
    match = re.fullmatch(r'(?:اضف|سجل) (?:السائق|سائق) (.{1,100}?) (?:ورقمه|رقمه|ورقم|رقم|جواله) (\+?\d{10,15})(?: (?:ومركبته|مركبته) (.{1,100}))?', command)
    if match:
        name, number, vehicle = match.groups()
        if re.fullmatch(r'05\d{8}', number):
            number = '966' + number[1:]
        number = phone(number)
        if not re.fullmatch(r'9665\d{8}', number):
            return 'رقم السائق غير صالح؛ استخدم رقم جوال سعودي كاملًا.'
        number = '+' + number
        row = c.execute('''INSERT INTO drivers(driver_name,whatsapp_phone,vehicle_type,
            availability,offer_consent,notes,created_at,updated_at)
            VALUES(%s,%s,%s,'متاح',1,'أضيف بأمر واتساب من المالك؛ مسجل لاستقبال عروض الحمولات',NOW(),NOW())
            ON CONFLICT(whatsapp_phone) DO NOTHING RETURNING id''', (name, number, vehicle or 'غير محدد')).fetchone()
        if not row:
            return 'هذا الرقم مسجل لسائق بالفعل؛ لم أنشئ سجلًا مكررًا.'
        return f"تمت إضافة السائق {name} برقم {number}. رقم السجل: {row['id']}."
    if command in ('اعرض الشحنات', 'الشحنات'):
        items = c.execute('SELECT reference,origin,destination,status FROM shipments ORDER BY id DESC LIMIT 10').fetchall()
        return 'آخر 10 شحنات:\n' + ('\n'.join(f"{x['reference']} · {x['origin']} ← {x['destination']} · {x['status']}" for x in items) or 'لا توجد شحنات.')
    match = re.fullmatch(r'(?:اضف|سجل) شحنة مرجع ([A-Za-z0-9_-]{1,60}) من (.{1,100}?) (?:الى|إلى) (.{1,100})', command)
    if match:
        reference, origin, destination = match.groups()
        row = c.execute('''INSERT INTO shipments(reference,service_type,origin,destination,status,created_at,updated_at)
            VALUES(%s,'نقل',%s,%s,'new',NOW(),NOW()) ON CONFLICT(reference) DO NOTHING RETURNING id''', (reference, origin, destination)).fetchone()
        return (f'تم إنشاء الشحنة {reference}: من {origin} إلى {destination}. لم يتم اعتماد سعر أو حجز.'
                if row else f'الشحنة {reference} موجودة؛ لم أنشئ سجلًا مكررًا.')
    match = re.fullmatch(r'حالة (?:الشحنة|شحنة) ([A-Za-z0-9_-]{1,60})', command)
    if match:
        return shipment_status(c, match[1])
    if command in ('اعرض العملاء', 'العملاء'):
        items = c.execute('SELECT id,name,status FROM accounts ORDER BY id DESC LIMIT 10').fetchall()
        return 'آخر 10 عملاء:\n' + ('\n'.join(f"{x['id']} · {x['name']} · {x['status']}" for x in items) or 'لا يوجد عملاء في سجل الحسابات.')
    return 'لم أنفذ الأمر. استخدم إحدى الصيغ التالية:\n' + HELP


def shipment_status(c, reference):
    """Read only the requested shipment; provider acceptance is not delivery."""
    row = c.execute('''SELECT s.id,s.reference,s.origin,s.destination,s.status,s.is_test,
        n.status negotiation_status,n.contact_channel,n.provider_message_id,
        n.provider_call_id,n.contacted_at,b.id broadcast_id,b.status broadcast_status
        FROM shipments s LEFT JOIN freight_negotiations n ON n.shipment_id=s.id
        LEFT JOIN driver_broadcasts b ON b.id=(SELECT MAX(x.id) FROM driver_broadcasts x WHERE x.shipment_id=s.id)
        WHERE s.reference=%s''', (reference,)).fetchone()
    if not row:
        return 'لم أجد هذه الشحنة.'
    heading = f"{row['reference']}\nمن {row['origin']} إلى {row['destination']}"
    if row.get('is_test'):
        from app.transport_test import DISCLAIMER
        heading = DISCLAIMER + '\n' + heading
    if not row['negotiation_status']:
        return heading + f"\nالحالة: {row['status']}"
    labels = {
        'ready_to_contact': 'جاهزة للتواصل مع صاحب الشحنة',
        'contact_ready': 'جاهزة للتواصل مع صاحب الشحنة',
        'needs_contact_approval': 'بانتظار استكمال متطلبات التواصل',
        'missing_owner_phone': 'رقم صاحب الشحنة غير مكتمل',
        'needs_manual_data': 'بانتظار تصحيح بيانات الشحنة',
        'contacting': 'جارٍ طلب التواصل مع صاحب الشحنة',
        'contact_blocked': 'تعذر بدء التواصل مع صاحب الشحنة',
        'contact_failed': 'فشل طلب التواصل مع صاحب الشحنة',
        'contact_uncertain': 'نتيجة التواصل غير مؤكدة؛ تحتاج مراجعة',
        'awaiting_owner': 'بانتظار رد أو استكمال تفاصيل صاحب الشحنة',
        'owner_delivery_failed': 'فشل تسليم رسالة صاحب الشحنة؛ يحتاج مراجعة',
        'owner_delivery_unknown': 'إيصال صاحب الشحنة غير مؤكد؛ يحتاج مراجعة',
        'owner_agreed': 'تم تسجيل اتفاق صاحب الشحنة',
        'needs_review': 'بانتظار المراجعة',
        'carrier_offer': 'عرض ناقل يبحث عن حمولة',
        'driver_offer_pending_approval': 'عرض السائقين مسودة بانتظار الاعتماد',
        'draft': 'عرض السائقين مسودة بانتظار الاعتماد',
        'sending': 'جارٍ إرسال عرض السائقين',
        'awaiting_driver': 'بانتظار قبول سائق',
        'awaiting_test_driver_reply': 'الاستعادة انتهت؛ بانتظار رد اختبار من سائق',
        'recovery_prepared': 'الاستعادة مجهزة وبانتظار اعتماد الإدارة',
        'recovery_sending': 'جارٍ إرسال الاستعادة المعتمدة',
        'recovery_needs_review': 'الاستعادة انتهت دون إيصال مؤهل للقبول؛ راجع السجل',
        'recovery_stopped': 'توقفت الاستعادة؛ راجع سجل المحاولات',
        'completed_with_errors': 'إرسال عرض السائقين انتهى بأخطاء؛ يحتاج مراجعة',
        'driver_accepted': 'تم قبول سائق وربطه بالشحنة',
        'driver_assigned': 'تم تعيين سائق',
        'test_pending': 'اختبار ينتظر الاستكمال، دون التزام نقل',
        'test_completed': 'نجح رد الاختبار، دون تعيين سائق لشحنة فعلية',
    }
    # Dispatch progresses independently of negotiation. Later shipment stages
    # (including delivered/closed) must not regress to the old negotiation stage.
    from app.transport_status import snapshot, evidence_lines, current_status
    broadcast = c.execute('SELECT * FROM driver_broadcasts WHERE id=%s', (row['broadcast_id'],)).fetchone() if row.get('broadcast_id') else None
    evidence = snapshot(c,broadcast)
    from app.owner_delivery import snapshot as owner_snapshot, evidence_lines as owner_lines
    owner_evidence = owner_snapshot(c,row['id'])
    stage = current_status(row['status'],row['negotiation_status'],evidence,owner_evidence)
    lines = [heading, f"الحالة التشغيلية: {labels.get(stage, stage)} ({stage})"]
    lines.extend(owner_lines(owner_evidence))
    lines.extend(evidence_lines(evidence))
    return '\n'.join(lines)


def shawahid_command(c, command, event_id, original=''):
    if command in ('اعرض الطلبات', 'الطلبات'):
        items = c.execute("SELECT id,status FROM zernio_requests WHERE agent='shawahid' ORDER BY updated_at DESC LIMIT 10").fetchall()
        return 'آخر 10 طلبات شواهد:\n' + ('\n'.join(f"SH-{x['id']} · {x['status']}" for x in items) or 'لا توجد طلبات.')
    match = re.fullmatch(r'(حالة|اعرض نص|عدل افتتاحية)\s+SH-(\d{1,12})(?:\s+الى\s*:\s*(.+))?', command, re.I | re.S)
    if not match:
        return 'لم أنفذ الأمر. جرّب: شواهد حالة SH-8، أو شواهد اعرض نص SH-8.\nاكتب «الأوامر» لبقية الصيغ.'
    action, request_id, opening = match.groups()
    row = c.execute("SELECT id,status,fields FROM zernio_requests WHERE id=%s AND agent='shawahid' FOR UPDATE", (int(request_id),)).fetchone()
    if not row:
        return 'لم أجد طلب شواهد بهذا الرقم.'
    if action == 'حالة':
        fields = row['fields'] or {}
        return f"SH-{row['id']}\nالحالة: {row['status']}\nالخدمة: {str(fields.get('service', 'غير محددة'))[:700]}\nالميزانية: {str(fields.get('budget', 'غير محددة'))[:300]}\nالموعد: {str(fields.get('deadline', 'غير محدد'))[:300]}"
    from app.material_bridge import ensure_materials, material_reply
    ensure_materials(c)
    if action == 'عدل افتتاحية':
        original_opening = re.split(r'\s+(?:إلى|الى)\s*:\s*', original, maxsplit=1)
        if len(original_opening) == 2:
            opening = original_opening[1].strip()
        if not opening or len(opening) > 500 or any(x in opening for x in ('\n', '"', '“', '”')):
            return 'اكتب: شواهد عدل افتتاحية SH-8 إلى: ثم الجملة الجديدة في سطر واحد.'
        # Existing mirror preserves URLs/disclosures and syncs changes back to the project.
        result = material_reply(c, int(request_id), event_id,
            'Change the opening of Promotional Caption 1 to: “' + opening + '”')
        return f'SH-{request_id}\n' + result
    state = c.execute('SELECT state FROM shawahid_materials WHERE request_id=%s', (int(request_id),)).fetchone()
    if not state:
        return 'مواد المشروع غير مرتبطة بهذا الطلب بعد.'
    state = state['state']
    for artifact in state.get('artifacts', []):
        edit = next((x for x in state.get('edits', []) if x['id'] == artifact['id']), None)
        document = edit['text'] if edit else artifact['text']
        match = re.search(r'(?im)^\s*(?:\d+[.)]\s*)?Promotional Caption 1\s*\n+', document)
        if match:
            section = document[match.end():]
            end = re.search(r'(?m)^\s*\d+[.)]\s+[^\n]+\n', section)
            section = section[:end.start()] if end else section
            if len(section) > 3400:
                return 'النص أطول من رسالة واحدة؛ افتحه في صفحة المشروع للحفاظ على النص والرابط كاملين.'
            return f'SH-{request_id} — نص للمراجعة:\n\n' + section.strip()
    return 'لم أجد Promotional Caption 1 في المواد المرتبطة.'


def audio_index(message):
    for index, attachment in enumerate(message.get('attachments') or []):
        if isinstance(attachment, dict) and (attachment.get('type') in ('audio', 'voice') or str(attachment.get('mimeType', '')).startswith('audio/')):
            return index
    return None


def safe_media_url(url):
    p = urlsplit(str(url or ''))
    host = p.hostname or ''
    # No arbitrary URLs or redirects, no authorization headers forwarded to CDNs.
    return p.scheme == 'https' and p.port in (None, 443) and not p.username and not p.password and (
        host in ('zernio.com', 'lookaside.fbsbx.com') or host.endswith('.fbcdn.net') or host.endswith('.whatsapp.net'))


async def transcribe(payload, index):
    key = os.getenv('OPENAI_API_KEY', '')
    eleven = os.getenv('ELEVENLABS_API_KEY', '')  # owner, 6 Dec 2026: read voice notes with ElevenLabs Scribe
    if not key and not eleven:
        raise ValueError('الملاحظات الصوتية غير مفعّلة: يلزم ربط مفتاح ElevenLabs أو OpenAI بخادم واتساب. اكتب الأمر أو استخدم إملاء لوحة مفاتيح الجوال مؤقتًا.')
    message, account = payload['message'], payload['account']
    message_id = message.get('platformMessageId')
    if not message_id:
        raise ValueError('لم أجد معرف التسجيل الصوتي؛ أعد إرساله أو اكتب الأمر.')
    path = '/inbox/conversations/' + quote(payload['conversation']['id'], safe='') + '/messages/' + quote(message_id, safe='') + f'/attachments/{index}'
    async with httpx.AsyncClient(timeout=20, follow_redirects=False) as client:
        resolved = await client.get('https://zernio.com/api/v1' + path,
            params={'accountId': account.get('accountId') or account['id'], 'format': 'json'},
            headers={'Authorization': 'Bearer ' + os.environ['ZERNIO_API_KEY']})
        resolved.raise_for_status()
        url = resolved.json().get('url')
        if not safe_media_url(url):
            raise ValueError('رابط التسجيل غير مدعوم بأمان؛ أرسل الأمر كتابةً.')
        async with client.stream('GET', url) as response:
            response.raise_for_status()
            mime = response.headers.get('content-type', '').split(';')[0]
            formats = {'audio/ogg': 'ogg', 'audio/mpeg': 'mp3', 'audio/mp4': 'm4a', 'audio/wav': 'wav', 'audio/x-wav': 'wav', 'audio/webm': 'webm'}
            if mime not in formats:
                raise ValueError('صيغة التسجيل غير مدعومة؛ أرسل ملاحظة صوتية قصيرة.')
            chunks, size = [], 0
            async for chunk in response.aiter_bytes():
                size += len(chunk)
                if size > 4 * 1024 * 1024:
                    raise ValueError('التسجيل كبير؛ أرسل أمرًا صوتيًا قصيرًا أقل من 4 ميجابايت.')
                chunks.append(chunk)
        audio = ('command.' + formats[mime], b''.join(chunks), mime)
        if eleven:
            result = await client.post('https://api.elevenlabs.io/v1/speech-to-text', timeout=60,
                headers={'xi-api-key': eleven}, data={'model_id': os.getenv('ELEVENLABS_STT_MODEL', 'scribe_v1')},
                files={'file': audio})
        else:
            result = await client.post('https://api.openai.com/v1/audio/transcriptions',
                headers={'Authorization': 'Bearer ' + key},
                data={'model': 'gpt-4o-mini-transcribe', 'response_format': 'json'},
                files={'file': audio})
        result.raise_for_status()
        text = str(result.json().get('text') or '').strip()
        if not text or len(text) > 2000:
            raise ValueError('لم أستخلص أمرًا قصيرًا واضحًا. اكتب الأمر أو أعد تسجيله.')
        return text


PENDING_LABELS = {
    'archive_delete': ('حذف نسخ من أرشيف المستندات', ('حذف', 'احذف', 'امسح', 'المكرر', 'الملفات المكررة')),
    'shipment_step': ('رسالة سير الشحنة', ('التفويض', 'المستندات', 'الوصول', 'البيان', 'التسليم', 'الشحنه', 'الشحنة')),
    'shadrisi_send': ('إرسال كشف الشدريسي للقروب', ('كشف', 'الشدريسي', 'القروب', 'قروب')),
    'statement_group_send': ('إرسال كشف للقروب', ('كشف', 'القروب', 'قروب', 'الياسمين', 'عمران')),
    'customer_care_send': ('دفعة رسائل العملاء الحاليين', ('العملاء', 'استرجاع', 'دفعه', 'دفعة', 'الحاليين')),
    'send_whatsapp': ('إرسال رسالة واتساب', ('رساله', 'رسالة', 'ارسل', 'واتساب', 'العرض', 'تقييم', 'تذكير')),
    'send_email': ('إرسال بريد', ('بريد', 'ايميل', 'إيميل')),
    'load_offer': ('عرض حمولة على السائقين ومحادثة صاحبها', ('حموله', 'حمولة', 'السواقين', 'السائقين', 'عرض')),
    'collection_reminder': ('تذكير تحصيل فاتورة', ('فاتوره', 'فاتورة', 'تحصيل', 'تذكير', 'سداد')),
    'mail_reply': ('رد على بريد وارد', ('رد', 'الرد', 'بريد', 'ايميل', 'إيميل')),
    'teach_answer': ('تعليم الوكيل جوابًا معتمدًا', ('جواب', 'الجواب', 'علم', 'تعليم', 'الوكيل')),
    'driver_price_request': ('سؤال السائقين عن الأسعار', ('السواقين', 'السائقين', 'اسعار', 'أسعار', 'تسعير', 'سعر')),
    'record_bank_payments': ('تسجيل حوالات كشف البنك', ('البنك', 'بنك', 'الحوالات', 'حوالات', 'المطابقه', 'المطابقة')),
    'record_billing': ('تسجيل في الحسابات', ('تسجيل', 'سجل', 'الحسابات', 'بيان', 'فوتره')),
    'publish_video': ('نشر فيديو', ('فيديو', 'نشر', 'انشر')),
    'negotiate_owner': ('التفاوض مع صاحب الحمولة', ('فاوض', 'تفاوض', 'الحموله', 'الحمولة')),
    'assign_driver': ('إسناد سائق', ('اسند', 'سائق', 'السائق')),
    'broadcast_load': ('إرسال الحمولة للسائقين', ('السائقين', 'حموله', 'حمولة')),
    'runner_approve': ('موافقة جهاز العمل', ('جهاز', 'موافقه', 'موافقة')),
    'agent_email_send': ('مراسلة وكيل الملاحة', ('تمديد', 'الوكيل', 'وكيل', 'اعتراض', 'غرامه', 'غرامة', 'تذكير')),
}


_HAS_CREATED = None


def _created_column(c):
    """PostgreSQL: do the pending codes carry their creation time? (SQLite test databases: no.) Checked without DDL:
    an ALTER TABLE on every «نفذ» took an exclusive lock for the whole transaction and blocked new deployments."""
    global _HAS_CREATED
    if 'psycopg' not in type(c).__module__:
        return False
    if _HAS_CREATED is None:
        if not c.execute('''SELECT 1 FROM information_schema.columns WHERE table_name='whatsapp_voice_pending'
                AND column_name='created_at' ''').fetchone():
            c.execute('ALTER TABLE whatsapp_voice_pending ADD COLUMN IF NOT EXISTS created_at TIMESTAMPTZ DEFAULT NOW()')
        _HAS_CREATED = True
    return _HAS_CREATED


def pending_without_code(c, typed, sender, conversation):
    """«نفذ» without the code: run the only waiting action of this chat, or the one the words name.
    Returns (row, note). Nothing runs when it is ambiguous."""
    import json as _json
    m = re.fullmatch(r'(?:نفذ|نفّذ|اعتمد|موافق|تمام نفذ)(?:\s+(.*))?', typed)
    if not m:
        return None, None
    words = (m.group(1) or '').strip()
    if _created_column(c):
        rows = c.execute('''SELECT token, command, created_at,
            (created_at > NOW() - INTERVAL '15 minutes') fresh FROM whatsapp_voice_pending WHERE sender=%s AND conversation_id=%s
            AND NOT consumed AND expires_at>NOW() AND command LIKE '__agent_action__:%%'
            ORDER BY created_at DESC NULLS LAST, expires_at DESC LIMIT 20''', (sender, conversation)).fetchall()
    else:
        rows = c.execute('''SELECT token, command FROM whatsapp_voice_pending WHERE sender=%s AND conversation_id=%s
            AND NOT consumed AND expires_at>NOW() AND command LIKE '__agent_action__:%%' ORDER BY expires_at DESC LIMIT 20''',
                         (sender, conversation)).fetchall()
    items = []
    for r in rows:
        try:
            tool = _json.loads(r['command'].split(':', 1)[1]).get('tool')
        except (ValueError, AttributeError, IndexError):
            tool = None
        items.append((r, tool))
    if words:
        picked = [it for it in items if it[1] in PENDING_LABELS and any(k in words for k in PENDING_LABELS[it[1]][1])]
        if not picked:
            return None, None  # an ordinary command that starts with «نفذ»
        if len({it[1] for it in picked}) > 1 or (len(picked) > 1 and picked[0][1] != 'customer_care_send'):
            items = picked
        else:
            items = picked[:1]
    elif not items:
        return None, 'لا يوجد أمر ينتظر التأكيد الآن (الرموز تنتهي مدتها). اطلب تجهيزه من جديد.'
    # Unlike routine actions, archival deletion always needs its explicit code.
    if any(tool == 'archive_delete' for _, tool in items):
        lines = ['حذف الأرشيف يحتاج رمز اعتماد محددًا؛ اكتب «نفذ» مع الرمز:']
        for r, tool in items[:8]:
            lines.append(f"• {PENDING_LABELS.get(tool, (tool or 'أمر', ()))[0]}: نفذ {r['token']}")
        return None, '\n'.join(lines)
    if len(items) > 1 and not words:
        # Owner (3 Dec 2026): the agent said «اكتب نفذ» for the D/O email and the bare «نفذ» got a list of older codes.
        # A bare «نفذ» answers the request prepared just now: the newest one, when it is fresh (15 min) and at least
        # a minute newer than the others.
        first, second = dict(items[0][0]), dict(items[1][0])
        if first.get('fresh') and first.get('created_at') and second.get('created_at') and \
                (first['created_at'] - second['created_at']).total_seconds() >= 60:
            items = items[:1]
    if len(items) == 1:
        row = c.execute('''UPDATE whatsapp_voice_pending SET consumed=TRUE WHERE token=%s AND NOT consumed AND expires_at>NOW()
            RETURNING command''', (items[0][0]['token'],)).fetchone()
        return row, None
    lines = ['عندك أكثر من أمر ينتظر التأكيد؛ اكتب «نفذ» مع الرمز:']
    for r, tool in items[:8]:
        lines.append(f"• {PENDING_LABELS.get(tool, (tool or 'أمر', ()))[0]}: نفذ {r['token']}")
    return None, '\n'.join(lines)


async def admin_reply(c, payload, sender):
    # Recheck at the privilege boundary, even if called independently in the future.
    if not sender or owner_sender(payload) != sender:
        raise PermissionError('Owner identity required')
    ensure_admin(c)
    event_id, conversation = payload['id'], payload['conversation']['id']
    message = payload['message']
    raw = str(message.get('text') or '').strip()
    index = audio_index(message)
    if index is not None:
        try:
            raw = await transcribe(payload, index)
            # Voice runs like text. Anything leaving the company still asks for «نفذ CODE».
            reply = f'🎙 سمعت: {raw}\n\n' + run_command(c, raw, event_id)
        except ValueError as error:
            reply = str(error)
        except (httpx.HTTPError, KeyError, TypeError):
            reply = 'تعذر تحويل الصوت الآن؛ لم أنفذ أي أمر. أرسله كتابةً.'
    elif raw:
        # Accept «نفذ CODE», «نفذCODE» and the bare code; Arabic-Indic digits too.
        typed = normalize(raw).translate(str.maketrans('٠١٢٣٤٥٦٧٨٩', '0123456789')).strip()
        confirmation = re.fullmatch(r'(نفذ|نفّذ)?\s*[:،-]?\s*([0-9A-Fa-f]{6})', typed)
        row = None
        if confirmation:
            row = c.execute('''UPDATE whatsapp_voice_pending SET consumed=TRUE
                WHERE token=%s AND sender=%s AND conversation_id=%s AND NOT consumed AND expires_at>NOW()
                RETURNING command''', (confirmation[2].upper(), sender, conversation)).fetchone()
        bare_note = None
        if not confirmation:
            row, bare_note = pending_without_code(c, typed, sender, conversation)
        if bare_note:
            reply = bare_note
        elif row:
            reply = run_command(c, row['command'], event_id)
        elif confirmation and confirmation[1]:
            reply = 'رمز التأكيد غير صالح أو استُخدم أو انتهت مدته؛ لم أنفذ الأمر.'
        else:
            reply = run_command(c, raw, event_id)
    else:
        reply = 'أرسل أمرًا مكتوبًا أو تسجيلًا صوتيًا.\n' + HELP
    c.execute('''INSERT INTO whatsapp_admin_audit(event_id,sender,conversation_id,command,reply)
        VALUES(%s,%s,%s,%s,%s)''', (event_id, sender, conversation, raw[:2000], reply))
    return {'message': reply}
