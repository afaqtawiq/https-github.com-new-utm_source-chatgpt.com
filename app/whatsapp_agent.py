"""Durable, explicitly gated WhatsApp document pilot and routine reply lane.

Webhook intake only commits a job. Provider reads, local parsing, model work and
outbox dispatch happen after that transaction in a recoverable worker.
"""
import asyncio
from contextlib import suppress
from datetime import datetime, timezone
from hashlib import sha256
from html import escape
import json
import os
import logging
import re
import httpx
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse, Response
from starlette.concurrency import run_in_threadpool

from app import zernio_whatsapp as z
from app import whatsapp_inbox as inbox
from app import whatsapp_agent_store as store
from app import whatsapp_agent_privacy as privacy
from app import whatsapp_operator_context as operator_context_reader

router = APIRouter()
logger = logging.getLogger(__name__)


def identity(payload):
    if not isinstance(payload, dict) or payload.get('event') != 'message.received':
        return None
    metadata = payload.get('metadata') or {}
    if not isinstance(metadata, dict) or metadata.get('standby'):
        return None
    account, message, conversation = [payload.get(k) for k in ('account','message','conversation')]
    if not all(isinstance(x, dict) for x in (account, message, conversation)):
        return None
    sender = message.get('sender') or {}
    if not isinstance(sender, dict):
        return None
    number = z.phone(sender.get('phoneNumber'))
    account_id = account.get('accountId') or account.get('id')
    cid, mid, event = conversation.get('id'), message.get('platformMessageId') or message.get('id'), payload.get('id')
    if (account_id != z.account_id() or account.get('platform') != 'whatsapp'
            or message.get('direction') != 'incoming' or not number
            or conversation.get('isGroup') or message.get('isGroup')
            or z.phone(conversation.get('participantId')) != number
            or (sender.get('id') and z.phone(sender['id']) != number)
            or not all(isinstance(v,str) and 0 < len(v) <= 255 for v in (cid, mid, event))):
        return None
    return {'account_id':account_id,'sender':number,'conversation_id':cid,'message_id':mid,'event_id':event}


def enabled(settings, sender):
    return settings['mode'] == 'routine' or (settings['mode'] == 'owner_pilot' and settings['pilot_sender'] == sender)


def attachment_snapshot(item, index, account):
    """Allowlisted identity/shape only: never retain a signed/private URL."""
    item = item if isinstance(item, dict) else {}
    payload = item.get('payload')
    raw_id = payload.get('id') if isinstance(payload, dict) else None
    media_id = inbox.media_identifier(raw_id)
    url = item.get('url')
    kind = 'absent'
    if isinstance(url, str) and url:
        try:
            parsed = urlsplit(url)
            kind = 'relative' if not parsed.scheme and not parsed.netloc else 'absolute'
        except ValueError:
            kind = 'invalid'
        if not media_id:
            media_id = inbox.canonical_media_identifier(url, account)
            # Relative references are parsed only, never fetched. The resulting
            # request still uses the fixed Zernio binary endpoint and this account.
            if not media_id and kind == 'relative' and url.startswith('/api/v1/whatsapp/media/'):
                media_id = inbox.canonical_media_identifier('https://zernio.com' + url, account)
        if inbox.canonical_media_identifier(url, account):
            kind = 'canonical_proxy'
    classification = inbox.pdf_attachment_metadata(item)
    return {'index':index,**classification,'media_id':media_id,
            'shape':{'payload_present':isinstance(payload,dict),'payload_id_type':type(raw_id).__name__,
                     'url_kind':kind,'media_id_available':bool(media_id),
                     'attachment_kind':classification['kind'],'mime_status':classification['mime_status'],
                     'mime_key_present':'mimeType' in item,
                     'mime_value_type':type(item.get('mimeType')).__name__}}


def deterministic_staff_command(text):
    """Only legacy syntax known to complete locally, never its AI fallback."""
    from app.whatsapp_admin import normalize
    value = re.sub(r'^افاق(?: طويق)?\s*[:،-]?\s*', '', normalize(text)).strip()
    if value in {'اعرض السائقين','السائقين','السائقون','اعرض الشحنات','الشحنات','اعرض العملاء','العملاء'}:
        return True
    patterns = (
        r'حالة (?:الشحنة|شحنة) [A-Za-z0-9_-]{1,60}',
        r'(?:اضف|سجل) (?:السائق|سائق) .{1,100}? (?:ورقمه|رقمه|ورقم|رقم|جواله) \+?\d{10,15}(?: (?:ومركبته|مركبته) .{1,100})?',
        r'(?:اضف|سجل) شحنة مرجع [A-Za-z0-9_-]{1,60} من .{1,100}? (?:الى|إلى) .{1,100}',
    )
    return any(re.fullmatch(pattern,value) for pattern in patterns)


def claim_legacy_message(connection, payload):
    who = identity(payload)
    if not who:
        return True
    scope = {'takeover_expected_generation': payload['_takeover_generation']} if '_takeover_generation' in payload else {}
    return store.claim_legacy(connection, **who, **scope)


AUTO_REPLY = re.compile(
    r'(customer care representative will (contact|get back)|our (team|representative|agent) will (contact|get back|reach)|'
    r'thank you for (contacting|reaching out|your message)|this is an automated|auto[- ]?reply|automatic reply|'
    r'we (have )?received your (message|inquiry|enquiry)|we will (get back|respond|reply) (to you )?(shortly|soon|as soon)|'
    r'out of (the )?office|welcome to [a-z0-9 &.\-]{2,40}[!.]|book my free pickup|request a call ?back|'
    r'رسالة (آلية|تلقائية)|رد (آلي|تلقائي)|شكرا(ً)? (لتواصلك|لتواصلكم|على تواصلك)|سيتم الرد عليك|سنقوم بالرد عليك|سيتواصل معك)', re.I)


ASKS = re.compile(r'(\b(price|quote|quotation|rate|cost|how much|need|want|require)\b|سعر|عرض|كم |ابغى|ابي|احتاج|نحتاج|اريد|أريد)', re.I)


def no_reply_reason(text, attachments):
    """'empty' when there is nothing to read (buttons/cards/unsupported), 'auto' for another company's automatic reply."""
    t = str(text or '').strip()
    if not t and not attachments:
        return 'empty'
    if t and AUTO_REPLY.search(t) and not ASKS.search(t):
        return 'auto'
    return ''


def accept_inbound(payload):
    """Called after signature validation and receiver table initialization."""
    who = identity(payload)
    if not who:
        return None
    settings = store.get_settings(who['account_id'])
    # Once this lane owns a message, mode changes must never let a new webhook
    # alias fall through and receive a second reply from the legacy handler.
    with store.database() as c:
        c.execute('SELECT pg_advisory_xact_lock(hashtext(%s))', (who['conversation_id'],))
        owned = c.execute('''SELECT id FROM whatsapp_agent_jobs WHERE account_id=%s
            AND (message_id=%s OR id IN (SELECT job_id FROM whatsapp_agent_events
                WHERE account_id=%s AND event_id=%s))''',
            (who['account_id'],who['message_id'],who['account_id'],who['event_id'])).fetchone()
        if owned:
            job = store.enqueue(c, **who, payload={})
            c.execute("INSERT INTO zernio_reply_events(event_id,conversation_id,state) VALUES(%s,%s,'agent_duplicate') ON CONFLICT DO NOTHING",
                      (who['event_id'],who['conversation_id']))
            return {'ok':True,'duplicate':True,'agent_queue':True,'job_id':job['id']}
    if not enabled(settings, who['sender']):
        return None
    message = payload['message']
    attachments = message.get('attachments') or []
    if not isinstance(attachments, list):
        attachments = []
    # Preserve existing independently authorized staff operational commands.
    # This lane never gains write privileges from a caption or document.
    if settings['mode'] == 'routine':
        from app.team import identify
        _, member = identify(payload)
        audio_only = bool(attachments) and all(isinstance(a, dict) and (str(a.get('type') or '').lower() in ('audio', 'voice', 'image', 'document', 'file', 'video')
                                                                          or str(a.get('mimeType') or '').lower().startswith(('image/', 'video/'))
                                                                          or str(a.get('mimeType') or '').lower() == 'application/pdf')
                                               for a in attachments)  # staff voice notes, photos and PDFs (invoices/declarations) -> team lane
        if member and not attachments and deterministic_staff_command(str(message.get('text') or '')):
            return {'legacy_local_only':True}
        # Verified team members' text and voice commands go to the command agent (tools,
        # confirmation codes for anything external). Documents stay in this guarded lane.
        if member and (not attachments or audio_only):
            return {'legacy_local_only':True,'team_agent':True}
    skip = no_reply_reason(message.get('text'), attachments)
    if skip:
        # Owner (3 Dec 2026, EC Cargo): a prospect's chatbot answered our follow-up with a promo card + buttons; the agent
        # replied «Sorry, I didn't receive any content». Empty/unsupported messages and other companies' automatic replies
        # get no answer (no bot-to-bot loop); they stay in the office inbox for the team.
        print('WA_NO_REPLY', skip, who['conversation_id'][:12], flush=True)
        with store.database() as c:
            c.execute("INSERT INTO zernio_reply_events(event_id,conversation_id,state) VALUES(%s,%s,%s) ON CONFLICT DO NOTHING",
                      (who['event_id'], who['conversation_id'], 'no_reply_' + skip))
        try:
            from app import office_inbox
            office_inbox.keep(who['account_id'], who['conversation_id'], who['message_id'], who['sender'], '',
                              ('رد آلي من الطرف الآخر: ' if skip == 'auto' else 'رسالة بلا نص مقروء (أزرار/بطاقة): ')
                              + str(message.get('text') or '')[:600], len(attachments))
        except Exception as exc:
            print('WA_NO_REPLY_KEEP', type(exc).__name__, str(exc)[:120], flush=True)
        return {'ok': True, 'no_reply': skip}
    snapshots = [attachment_snapshot(item, index, who['account_id']) for index,item in enumerate(attachments[:6])]
    decision = (privacy.screen_caption(str(message.get('text') or '')) if snapshots
                else privacy.screen_question(str(message.get('text') or '')))
    metadata = payload.get('metadata') or {}
    quoted = metadata.get('quotedMessage')
    quoted_id = quoted.get('platformMessageId') if isinstance(quoted,dict) else None
    # Only Zernio's stored platform ID is documented as matching our ledger.
    # The raw envelope quotedMessageId may identify another perspective.
    quoted_id = quoted_id if isinstance(quoted_id,str) and 0 < len(quoted_id) <= 255 else None
    quote_present = 'quotedMessageId' in metadata or 'quotedMessage' in metadata
    data = {'question':decision.safe_text if decision.allowed else '',
            'question_allowed':decision.allowed,'question_kind':decision.kind,
            'question_reason':decision.reason,'attachments':snapshots,
            'attachment_count':len(attachments),'quoted_reference_present':quote_present,
            'quoted_platform_message_id':quoted_id}
    try:  # an invitation to register on a transport platform → Khaled (owner, 26 Nov 2026)
        from app.transport_platforms import detect
        invite = detect(message.get('text'))
        if invite:
            data['platform_invite'] = invite
    except Exception as exc:
        print('PLATFORM_INVITE_DETECT', type(exc).__name__, str(exc)[:120], flush=True)
    sender_info = message.get('sender') if isinstance(message.get('sender'), dict) else {}
    name = sender_info.get('name') or sender_info.get('displayName') or message.get('senderName') or ''
    if isinstance(name, str) and name.strip():
        data['sender_name'] = ' '.join(name.split())[:80]
    if not snapshots and decision.kind != 'review':
        # The customer's own words for a natural reply (owner, 24 Nov 2026): the keyword gate above decides
        # what is safe, but it must not turn ordinary messages into canned replies. Sensitive text never lands here.
        raw = privacy._text(str(message.get('text') or ''), privacy.MAX_QUESTION_CHARS)
        if raw and raw.strip():
            data['conversation_text'] = raw.strip()
    if not snapshots:
        from app.driver_language import lang_hint
        data['lang_hint'] = lang_hint(message.get('text'))
    from app.reply_language import detect  # the customer's language for the reply (owner, 21 Nov 2026)
    data['lang'] = detect(message.get('text'))
    if '_takeover_generation' in payload:
        # Receiver supplies the database generation after validating the event.
        data['takeover_expected_generation'] = payload['_takeover_generation']
    with store.database() as c:
        c.execute('SELECT pg_advisory_xact_lock(hashtext(%s))', (who['conversation_id'],))
        prior = c.execute('SELECT event_id FROM zernio_reply_events WHERE event_id=%s', (who['event_id'],)).fetchone()
        if prior:
            return {'ok':True,'duplicate':True,'agent_queue':True}
        job = store.enqueue(c, **who, payload=data)
        c.execute("INSERT INTO zernio_reply_events(event_id,conversation_id,state) VALUES(%s,%s,'agent_queued') ON CONFLICT DO NOTHING",
                  (who['event_id'],who['conversation_id']))
    # Every customer request also goes to the virtual office (owner, 27 Nov 2026); never affects the reply above.
    from app import office_inbox
    office_inbox.keep(who['account_id'], who['conversation_id'], who['message_id'], who['sender'], data.get('sender_name') or '',
                      data.get('conversation_text') or (data.get('question') if data.get('question_allowed') else '') or '',
                      len(attachments), media_ids=[a.get('media_id') or '' for a in data.get('attachments') or [] if isinstance(a, dict)])
    return {'ok':True,'queued':True,'job_id':job['id'],'automatic_retry_of_send':False}


_ACK_LOCKS = {}
ACK_WINDOW_MINUTES = int(os.getenv('ATTACHMENT_ACK_WINDOW_MINUTES', '720'))

ATTACHMENT_ACK_AR = ('شكرًا لك، وصلتنا المرفقات 👍 فريق آفاق طويق يراجعها الآن ويرد عليك بأقرب وقت. '
                     'وإذا عندك أي تفاصيل إضافية عن الشحنة اكتبها هنا.')
ATTACHMENT_ACK_EN = ('Thank you, we have received your attachments 👍 Our team at Afaq Tuwaiq is reviewing them now '
                     'and will get back to you shortly. Feel free to add any further shipment details here.')
HUMAN_FALLBACK_AR = 'شكرًا لك، وصلتنا رسالتك. فريق آفاق طويق يراجع طلبك ويرد عليك بأقرب وقت.'
HUMAN_FALLBACK_EN = 'Thank you for your message. Our team at Afaq Tuwaiq is reviewing your request and will reply to you shortly.'


CJK = re.compile(r'[\u4e00-\u9fff]')
ATTACHMENT_ACK_ZH = '谢谢，我们已收到您的附件 👍 Afaq Tuwaiq 团队正在审核，会尽快回复您。如有更多货物信息，请在此补充。'
HUMAN_FALLBACK_ZH = '谢谢您的留言。Afaq Tuwaiq 团队正在处理您的请求，会尽快回复您。'


def _chinese(texts):
    # Chinese forwarders we contact (owner, 7 Dec 2026) get the fixed replies in Chinese
    return bool(CJK.search(' '.join(str(t or '') for t in texts)))


def _latin(texts):
    joined = ' '.join(str(t or '') for t in texts)
    return len(re.findall(r'[A-Za-z]', joined)) > len(re.findall(r'[\u0600-\u06FF]', joined))


PHOTO_ACK_AR = 'شكرًا لك، وصلتنا الصور 👍 أراجعها الآن وأرد عليك بعد قليل بالتفاصيل.'
PHOTO_ACK_EN = 'Thank you, we have received your photos 👍 I am reviewing them now and will reply with the details in a moment.'


def attachment_ack(data, history=(), photos=False):
    recent = [data.get('conversation_text') or ''] + [h.get('question') for h in list(history or ())[-2:]]
    if _chinese(recent):
        return ATTACHMENT_ACK_ZH
    latin = _latin(recent)
    if photos and os.getenv('ANTHROPIC_API_KEY'):
        return PHOTO_ACK_EN if latin else PHOTO_ACK_AR
    return ATTACHMENT_ACK_EN if latin else ATTACHMENT_ACK_AR


def human_fallback(question, history=()):
    recent = [question] + [h.get('question') for h in list(history or ())[-2:]]
    if _chinese(recent):
        return HUMAN_FALLBACK_ZH
    return HUMAN_FALLBACK_EN if _latin(recent) else HUMAN_FALLBACK_AR


async def voice_reply(job, data, jid, lease):
    """Customer voice note (owner, 24 Nov 2026): transcribe it, understand it with the conversation, reply in text.
    Returns (reply, natural_ok) or None when the note cannot be transcribed (the normal acknowledgement follows)."""
    from app import whatsapp_admin, whatsapp_natural
    audio = next((a for a in data['attachments'] if isinstance(a, dict) and a.get('kind') == 'audio'), None)
    from app.whatsapp_inbox import pseudo_payload
    pseudo = pseudo_payload(job['message_id'], job['conversation_id'], job['account_id'], audio.get('index', 0), audio.get('media_id'))
    try:
        transcript = await whatsapp_admin.transcribe(pseudo, audio.get('index', 0))
    except Exception as exc:
        print('WA_VOICE_TRANSCRIBE', type(exc).__name__, str(exc)[:120], flush=True)
        return None
    history = await run_in_threadpool(store.recent_exchanges, account_id=job['account_id'], sender=job['sender'],
                                      conversation_id=job['conversation_id'], before_job_id=jid)
    if privacy.screen_question(transcript).kind == 'review':  # sensitive content never goes to the model
        return human_fallback(transcript, history), False
    await run_in_threadpool(store.save_voice_text, jid, lease, transcript)
    question = await carrier_context(job, data, transcript, history)
    try:
        answer = await whatsapp_natural.reply(question, history)
    except Exception as exc:
        print('WA_VOICE_REPLY', type(exc).__name__, str(exc)[:120], flush=True)
        answer = None
    return (answer, True) if answer else (human_fallback(transcript, history), False)


async def carrier_context(job, data, question, history):
    """Partner detection (owner, 24 Nov 2026): a transport company / fleet owner is a partner, not a shipper.
    Returns the question with a system hint for the reply, and tells the manager once."""
    try:
        from app import carrier_leads, carrier_partners
        invited = await run_in_threadpool(carrier_partners.on_reply, job['sender'], question)
        if invited is not None and invited != '':
            from app.owner_briefing import deliver
            await deliver(invited)
        texts = [h.get('question') for h in list(history or ())] + [question]
        if invited == '' and not carrier_leads.looks_like_carrier(texts, data.get('sender_name')):
            return question
        notice = await run_in_threadpool(carrier_leads.note, job['sender'], texts, data.get('sender_name') or '')
        if notice:
            from app.owner_briefing import deliver
            await deliver(notice)
        return ('[ملاحظة من النظام: المتكلم شركة نقل/صاحب شاحنات يعرض خدماته — شريك وليس صاحب شحنة'
                + (f'، اسمه في واتساب: {data.get("sender_name")}' if data.get('sender_name') else '') + ']\n' + question)
    except Exception as exc:
        print('CARRIER_LEAD', type(exc).__name__, str(exc)[:120], flush=True)
        return question


async def fetch_document(job):
    data = job['payload']
    if data.get('attachment_count') != 1 or len(data.get('attachments', [])) != 1:
        raise inbox.PDFValidationError('metadata', 'count')
    attachment = data['attachments'][0]
    absent_candidate = (attachment.get('mime') == 'unknown' and attachment.get('kind') == 'file'
                        and attachment.get('mime_status') == 'absent')
    declared_pdf = (attachment.get('mime') == 'application/pdf'
                    and attachment.get('kind') in (None,'file','absent'))
    if not declared_pdf and not absent_candidate:
        raise inbox.PDFValidationError('metadata', 'mime')
    if job['account_id'] != z.account_id():
        raise HTTPException(409, 'Account changed')
    async with z.client() as c:
        await z.validate_account(c)
        media_id = attachment.get('media_id')
        if absent_candidate and not media_id:
            raise HTTPException(404,'Verified file media identifier is unavailable')
        if not media_id:
            observed = await inbox.verified_attachment(c,job['conversation_id'],job['message_id'],attachment['index'])
            media_id = await inbox.resolve_media_identifier(c,observed,job['conversation_id'],job['message_id'],attachment['index'],job['account_id'])
        content = await inbox.read_pdf(c,media_id,job['account_id'],require_structure=absent_candidate)
    if job['account_id'] != z.account_id():
        raise HTTPException(409, 'Account changed')
    return content


def customer_declaration_status(sender):
    """Latest recorded stage of this customer's open declarations (matched by WhatsApp number), or None."""
    digits = re.sub(r'\D', '', str(sender or ''))[-9:]
    if len(digits) < 9:
        return None
    try:
        from app.declarations import STAGE_LABELS
        from app.storage import rows
        found = rows('''SELECT d.id,d.declaration_number,d.bill_number,d.port,
            (SELECT stage FROM customs_declaration_events e WHERE e.declaration_id=d.id ORDER BY e.id DESC LIMIT 1) stage
            FROM customs_declarations d WHERE right(regexp_replace(d.customer_phone,'\\D','','g'),9)=? ORDER BY d.id DESC LIMIT 5''', (digits,))
    except Exception:
        return None
    found = [r for r in found if r.get('stage') not in ('closed',)]
    try:
        from app.fasah_tracking import customer_lines
        live = customer_lines(sender)
    except Exception:
        live = []
    if not found and not live:
        return None
    lines = ['هذه آخر حالة مسجلة لشحناتك لدينا:']
    for r in found:
        ref = r.get('declaration_number') or r.get('bill_number') or ('ملف ' + str(r['id']))
        lines.append('• ' + str(ref) + (' — ' + r['port'] if r.get('port') else '') + ': ' + STAGE_LABELS.get(r.get('stage'), 'قيد المتابعة'))
    if live:
        lines.append('الحالة في منصة فسح:' if found else 'الحالة الحالية في منصة فسح:')
        lines.extend(live)
    lines.append('لأي تفاصيل إضافية تواصل مع فريق العمليات على 0507665873.')
    return '\n'.join(lines)


BURST_REPLIES, BURST_MINUTES = 4, 10


def _has_voice(payload):
    """True when a job payload (dict or JSON text) carries a voice note / audio attachment."""
    try:
        data = json.loads(payload) if isinstance(payload, str) else (payload or {})
        return any(isinstance(a, dict) and str(a.get('kind') or a.get('type') or '').lower() in ('audio', 'voice')
                   for a in (data.get('attachments') or []))
    except Exception:
        return False


def reply_burst(job):
    """True when this number already got BURST_REPLIES sent replies in the last BURST_MINUTES (a bot-to-bot loop)."""
    import os
    if os.getenv('WA_BURST_GUARD', '1') != '1':
        return False
    try:  # the owner and the team may talk to the agent as fast as they like
        from app import team, zernio_whatsapp as z
        digits = re.sub(r'\D', '', str(job.get('sender') or ''))[-9:]
        if z._internal_recipient(job.get('sender')) or any(re.sub(r'\D', '', n)[-9:] == digits for n in team.team()):
            return False
    except Exception as exc:
        print('WA_AGENT_BURST_TEAM', type(exc).__name__, flush=True)
    try:
        with store.database() as c:
            row = c.execute("""SELECT COUNT(*) AS n FROM whatsapp_agent_jobs WHERE account_id=%s AND sender=%s AND id<>%s
                AND status='sent' AND completed_at > NOW() - make_interval(mins => %s)""",
                            (job['account_id'], job['sender'], job['id'], BURST_MINUTES)).fetchone()
            if int(row['n'] if isinstance(row, dict) else row[0]) < BURST_REPLIES:
                return False
            # 18 Dec 2026: a customer (…9533) sent four voice notes in three minutes; after four answers the guard
            # treated him as a bot and his next notes went unanswered. Bots never send voice notes: a sender who sent
            # one in the burst window is a person and keeps getting replies.
            if _has_voice(job.get('payload')):
                return False
            recent = c.execute("""SELECT payload FROM whatsapp_agent_jobs WHERE account_id=%s AND sender=%s
                AND created_at > NOW() - make_interval(mins => %s)""", (job['account_id'], job['sender'], BURST_MINUTES)).fetchall()
        return not any(_has_voice(r['payload'] if isinstance(r, dict) else r[0]) for r in recent)
    except Exception as exc:
        print('WA_AGENT_BURST_CHECK', type(exc).__name__, str(exc)[:120], flush=True)
        return False


async def processing(job):
    jid, lease, data = job['id'], job['lease_token'], job['payload']
    settings = await run_in_threadpool(store.get_settings,job['account_id'])
    if job['account_id'] != z.account_id() or not enabled(settings,job['sender']):
        await run_in_threadpool(store.prepare_reply,jid,lease,terminal_status='blocked',diagnostics={'reason':'scope_changed'})
        return
    if await run_in_threadpool(reply_burst, job):
        # 9 Dec 2026: another company's bot and ours answered each other every minute («Load details… your price?»).
        # After 4 replies to one number in 10 minutes the agent stays quiet until the burst ends.
        print('WA_AGENT_BURST', job['sender'][-4:], flush=True)
        await run_in_threadpool(store.prepare_reply,jid,lease,terminal_status='blocked',diagnostics={'reason':'reply_burst'})
        return
    if data.get('platform_invite'):
        try:  # recorded once per platform; the manager decides whether to register (nothing is sent to the sender)
            from app import transport_platforms
            notice = await run_in_threadpool(transport_platforms.record, data['platform_invite'], job['sender'],
                                             data.get('conversation_text') or '')
            if notice:
                from app.owner_briefing import deliver
                await deliver(notice)
        except Exception as exc:
            print('PLATFORM_INVITE_RECORD', type(exc).__name__, str(exc)[:120], flush=True)
    if not data.get('attachments') and data.get('question_allowed') and data.get('question') and 'AFT' not in str(data['question']).upper():
        def implicit():
            try:
                from app import driver_language
                return driver_language.implicit_ref(job['sender'], data['question'])
            except Exception as exc:
                print('DRIVER_IMPLICIT_ACCEPT', type(exc).__name__, str(exc)[:160], flush=True)
                return None
        ref = await run_in_threadpool(implicit)
        if ref:
            data = dict(data, question=str(data['question']) + ' ' + ref)
    if not data.get('attachments') and data.get('question_allowed') and data.get('question') and 'AFT' in str(data['question']).upper():
        def driver_accept():
            try:
                from app import transport_desk
                return transport_desk.driver_accept(job['sender'], data['question'], data.get('lang_hint') or '')
            except Exception as exc:
                print('TRANSPORT_DRIVER_ACCEPT', type(exc).__name__, str(exc)[:160], flush=True)
                return None
        accepted = await run_in_threadpool(driver_accept)
        if accepted:
            if not await run_in_threadpool(store.reserve_model, jid, lease):
                return
            await run_in_threadpool(store.save_model, jid, lease, reply_text=accepted[0],
                                    diagnostics={'model_success': True, 'model_attempted': False, 'model_reason': 'driver_acceptance'})
            await run_in_threadpool(store.prepare_reply, jid, lease)
            if accepted[1]:
                try:
                    from app.owner_briefing import deliver
                    await deliver(accepted[1])
                except Exception as exc:
                    print('TRANSPORT_MANAGER_NOTICE', type(exc).__name__, flush=True)
            return
    if not data.get('attachments') and 'AFT' not in str(data.get('question') or '').upper():
        from app import driver_signup
        if driver_signup.asks_signup(data.get('question') or ''):
            # Owner, 7 Dec 2026: registration steps in Arabic, English and Urdu, at once, no clarifying question.
            if not await run_in_threadpool(store.reserve_model, jid, lease):
                return
            await run_in_threadpool(store.save_model, jid, lease, reply_text=driver_signup.TEXT,
                                    diagnostics={'model_success': True, 'model_attempted': False, 'model_reason': 'driver_signup'})
            await run_in_threadpool(store.prepare_reply, jid, lease)
            return
    if not data.get('attachments') and data.get('lang_hint') in ('ur', 'en', 'unclear') and 'AFT' not in str(data.get('question') or '').upper():
        def language_reply():
            try:
                from app import driver_language
                return driver_language.driver_reply(job['sender'], data['lang_hint'])
            except Exception as exc:
                print('DRIVER_LANGUAGE', type(exc).__name__, str(exc)[:160], flush=True)
                return None
        translated = await run_in_threadpool(language_reply)
        if translated:
            if not await run_in_threadpool(store.reserve_model, jid, lease):
                return
            await run_in_threadpool(store.save_model, jid, lease, reply_text=translated,
                                    diagnostics={'model_success': True, 'model_attempted': False, 'model_reason': 'driver_language'})
            await run_in_threadpool(store.prepare_reply, jid, lease)
            return
    if (not data.get('attachments') and data.get('question_allowed') and data.get('question')
            and 'AFT' not in str(data['question']).upper()):
        def price_reply():
            try:
                from app import driver_quotes
                return driver_quotes.capture(job['sender'], data['question'])
            except Exception as exc:
                print('DRIVER_PRICE_CAPTURE', type(exc).__name__, str(exc)[:160], flush=True)
                return None
        quoted = await run_in_threadpool(price_reply)
        if quoted:
            if not await run_in_threadpool(store.reserve_model, jid, lease):
                return
            await run_in_threadpool(store.save_model, jid, lease, reply_text=quoted[0],
                                    diagnostics={'model_success': True, 'model_attempted': False, 'model_reason': 'driver_price_quote'})
            await run_in_threadpool(store.prepare_reply, jid, lease)
            if quoted[1]:
                try:
                    from app.owner_briefing import deliver
                    await deliver(quoted[1])
                except Exception as exc:
                    print('DRIVER_PRICE_MANAGER_NOTICE', type(exc).__name__, flush=True)
            return
    if not data.get('attachments') and data.get('question_allowed') and data.get('question'):
        def negotiation_open(sender):
            try:
                from app import owner_negotiation
                return owner_negotiation.active(sender)
            except Exception:
                return None
        if await run_in_threadpool(negotiation_open, job['sender']):
            from app import owner_negotiation
            history = await run_in_threadpool(store.recent_exchanges, account_id=job['account_id'], sender=job['sender'],
                                              conversation_id=job['conversation_id'], before_job_id=jid)
            if not await run_in_threadpool(store.reserve_model, jid, lease):
                return
            answer = await owner_negotiation.reply(job['sender'], data['question'], history)
            await run_in_threadpool(store.save_model, jid, lease,
                                    reply_text=answer or 'وصلت رسالتك، وفريق النقل في آفاق طويق بيتابع معك.',
                                    diagnostics={'model_success': bool(answer), 'model_attempted': True, 'model_reason': 'owner_negotiation'})
            await run_in_threadpool(store.prepare_reply, jid, lease)
            return
    local_reason = None
    text, digest, source_id = '', None, None
    review_id = None
    model_hashes = settings['approved_sha256']
    conversation_history = ()
    conversation_scope = None
    operator_context = ()
    if data.get('question_allowed') and data.get('question_kind') in ('operations','conversation','document_question'):
        conversation_scope = {key:job[key] for key in
                              ('account_id','sender','conversation_id','authorization_generation')}
        conversation_scope['before_job_id'] = jid
        conversation_history = await run_in_threadpool(store.recent_exchanges,
            account_id=job['account_id'],sender=job['sender'],conversation_id=job['conversation_id'],before_job_id=jid)
        if data.get('quoted_reference_present') and not data.get('attachments'):
            operator_context = await operator_context_reader.read_context(job)
    if job.get('document_checkpointed_at'):
        text, digest, source_id = job.get('document_text') or '', job.get('document_sha256'), job.get('context_source_job_id')
        document_status = job.get('document_status')
        if job.get('review_id'):
            reviewed = await run_in_threadpool(store.find_review_context,
                account_id=job['account_id'],sender=job['sender'],conversation_id=job['conversation_id'],
                before_job_id=jid)
            if not reviewed or reviewed['review_id'] != job['review_id']:
                raise store.StateConflict('Reviewed document authorization changed')
            review_id, model_hashes = reviewed['review_id'], reviewed['approved_hashes']
    elif data.get('attachments'):
        try:
            content = await fetch_document(job)
            digest = sha256(content).hexdigest()
            if digest not in settings['approved_sha256']:
                document_status = 'quarantined'
                diagnostics = {'reason':'unapproved_document_provenance','byte_count':len(content)}
            else:
                pages, notes = await run_in_threadpool(inbox.extract_pdf_locally, content)
                extracted = '\n\n'.join('صفحة ' + str(p['page']) + '\n' + p['text'] for p in pages)
                decision = privacy.screen_document(extracted,digest,settings['approved_sha256'])
                uncertain = bool(notes) or any(p.get('method') != 'نص PDF' or not p.get('text','').strip() for p in pages)
                if uncertain or not decision.allowed:
                    document_status = 'quarantined'
                    diagnostics = {'reason':'extraction_uncertain' if uncertain else decision.reason,'pages':len(pages),'byte_count':len(content)}
                else:
                    document_status, text = 'ok', decision.safe_text
                    diagnostics = {'reason':'verified_local_read','pages':len(pages),'byte_count':len(content),
                                   'extracted_text_sha256':sha256(text.encode()).hexdigest()}
        except (z.WhatsAppBlocked,httpx.HTTPError,HTTPException,ValueError,TimeoutError) as error:
            document_status = 'unavailable'
            diagnostics = {'reason':'document_read_failed','error_type':type(error).__name__}
            if isinstance(error,HTTPException):
                diagnostics['http_status'] = error.status_code
            if isinstance(error,inbox.PDFValidationError) and (error.stage,error.reason) in {
                    ('metadata','count'),('metadata','mime'),('response','encoding'),
                    ('response','mime'),('response','signature'),('parser','invalid_pdf'),
                    ('parser','busy'),('parser','timeout'),('parser','unavailable')}:
                diagnostics.update(document_failure_stage=error.stage,document_failure_reason=error.reason)
            if isinstance(error,z.WhatsAppPreflightBlocked):
                diagnostics['provider_status'] = error.diagnostic.get('http_status')
        diagnostics['document_reason'] = diagnostics['reason']
        await run_in_threadpool(store.checkpoint_document,jid,lease,text=text,sha256=digest,status=document_status,diagnostics=diagnostics)
    else:
        context = None
        unread = None
        quote_unavailable = False
        if data.get('question_allowed') and privacy.wants_recent_document(data.get('question','')):
            quoted_id = data.get('quoted_platform_message_id')
            quoted = data.get('quoted_reference_present') is True
            lookup = {'message_id':quoted_id} if quoted and quoted_id else {}
            latest = (await run_in_threadpool(store.recent_attachment_outcome,
                account_id=job['account_id'],sender=job['sender'],conversation_id=job['conversation_id'],before_job_id=jid,**lookup)
                if not quoted or quoted_id else None)
            quote_unavailable = quoted and latest is None and not any(row['quoted'] for row in operator_context)
            if latest and latest['document_status'] in ('unavailable','quarantined'):
                unread = latest
            context = (await run_in_threadpool(store.recent_context,account_id=job['account_id'],sender=job['sender'],
                                             conversation_id=job['conversation_id'],before_job_id=jid,**lookup)
                       if not quote_unavailable else None)
            reviewed = (await run_in_threadpool(store.find_review_context,
                account_id=job['account_id'],sender=job['sender'],conversation_id=job['conversation_id'],
                before_job_id=jid,**lookup) if not quote_unavailable else None)
            if reviewed and (not context or reviewed['id'] >= context['id']):
                context = reviewed
            if latest and (not context or latest['id'] > context['id']):
                context = None
                if latest['document_status'] == 'ok':
                    # A newer attachment is no longer eligible for reuse; never
                    # silently substitute an older approved document.
                    unread = {'id':latest['id'],'document_status':'quarantined'}
            if not quoted and privacy.implicit_document_detail(data.get('question','')):
                selected = context or unread
                newer = [entry for entry in conversation_history
                         if selected and entry['job_id'] > selected['id']]
                # A full newer text window cannot prove the earlier document
                # still owns the topic. Do not resurrect it when a topic-shift
                # marker has fallen outside the retained conversation window.
                if selected and (any(privacy.document_topic_shift(entry['question']) for entry in newer)
                        or (len(conversation_history) >= store.MAX_EXCHANGES
                            and len(newer) == len(conversation_history))):
                    context,unread = None,None
            if (not quoted and context and data.get('question_kind') == 'conversation' and conversation_history
                    and conversation_history[-1]['job_id'] > context['id']):
                context = None
            if (not quoted and unread and data.get('question_kind') == 'conversation' and conversation_history
                    and conversation_history[-1]['job_id'] > unread['id']):
                unread = None
        if context:
            text, digest, source_id = context['document_text'],context['document_sha256'],context['id']
            review_id = context.get('review_id')
            if review_id:
                model_hashes = context['approved_hashes']
        if unread and (not context or unread['id'] > context['id']):
            # Keep only the failed-read outcome, never failed document content.
            text,digest,source_id = '',None,None
            document_status = unread['document_status']
        elif quote_unavailable:
            document_status = 'reference_unavailable'
        else:
            document_status = 'ok' if text else 'none'
        await run_in_threadpool(store.checkpoint_document,jid,lease,text=text,sha256=digest,status=document_status,context_source_job_id=source_id,review_id=review_id,
            diagnostics={'document_context_reason':'prior_unread_attachment','unread_source_job_id':unread['id']} if unread and document_status in ('unavailable','quarantined') else {})
    if not data.get('question_allowed') and data.get('question_reason') == 'live_status_unavailable':
        status_reply = await run_in_threadpool(customer_declaration_status, job['sender'])
        if status_reply:
            await run_in_threadpool(store.prepare_reply,jid,lease,reply_text=status_reply,
                diagnostics={'model_attempted':False,'model_success':False,'model_reason':'declaration_status'})
            return
    if (settings['mode'] == 'routine' and data.get('attachments')
            and document_status in ('unavailable', 'quarantined', 'reference_unavailable')):
        # Owner, 24 Nov 2026: photos/files the lane cannot read get ONE human acknowledgement per burst
        # (never one failure notice per file), and the manager is told to look at them.
        if any(isinstance(a, dict) and a.get('kind') == 'audio' for a in data['attachments']):
            voice = await voice_reply(job, data, jid, lease)
            if voice:
                await run_in_threadpool(store.prepare_reply, jid, lease, reply_text=voice[0],
                                        diagnostics={'model_attempted': True, 'model_success': voice[1], 'model_reason': 'voice_note'})
                return
        photos = False
        try:
            from app import customer_images
            photos = any(customer_images.is_image(a) for a in data['attachments'])
            if photos:
                customer_images.schedule(job)  # reads the whole burst after it ends and answers once
        except Exception as exc:
            print('CUSTOMER_IMAGE_SCHEDULE', type(exc).__name__, str(exc)[:120], flush=True)
        # One acknowledgement per sender per 12 hours (owner, 6 Dec 2026: a driver got the same «وصلتنا المرفقات»
        # dozens of times — «هذا ازعاج عملاء»). The per-sender lock stops parallel jobs of one burst racing the check.
        async with _ACK_LOCKS.setdefault(job['sender'], asyncio.Lock()):
            already = await run_in_threadpool(store.recent_attachment_ack, account_id=job['account_id'],
                                              sender=job['sender'], before_job_id=jid, minutes=ACK_WINDOW_MINUTES)
            if already:
                await run_in_threadpool(store.prepare_reply, jid, lease, terminal_status='blocked',
                                        diagnostics={'reason': 'attachment_burst_already_acknowledged'})
                return
            history = await run_in_threadpool(store.recent_exchanges, account_id=job['account_id'], sender=job['sender'],
                                              conversation_id=job['conversation_id'], before_job_id=jid)
            await run_in_threadpool(store.prepare_reply, jid, lease, reply_text=attachment_ack(data, history, photos),
                                    diagnostics={'model_attempted': False, 'model_success': False, 'model_reason': 'attachment_ack'})
        try:
            from app.owner_briefing import deliver
            caption = str(data.get('conversation_text') or '')[:200]
            if photos and os.getenv('ANTHROPIC_API_KEY'):
                raise StopIteration  # the photo reader sends its own summary to the manager
            await deliver(f"📎 عميل +{job['sender']} أرسل مرفقات (ملفات) — رددت عليه باستلامها، وتحتاج مراجعتك في واتساب."
                          + (f"\nنص مرفق: {caption}" if caption else ''))
        except StopIteration:
            pass
        except Exception as exc:
            print('WA_ATTACHMENT_NOTICE', type(exc).__name__, flush=True)
        return
    natural_text = data.get('conversation_text')
    if (natural_text and settings['mode'] == 'routine' and not data.get('attachments') and not text and document_status == 'none'
            and data.get('question_kind') != 'review'
            and (not data.get('question_allowed') or data.get('question_kind') in ('greeting', 'thanks', 'ready', 'local_only'))):
        history = await run_in_threadpool(store.recent_exchanges, account_id=job['account_id'], sender=job['sender'],
                                          conversation_id=job['conversation_id'], before_job_id=jid)
        if await run_in_threadpool(store.reserve_model, jid, lease):
            try:
                from app import whatsapp_natural
                natural = await whatsapp_natural.reply(await carrier_context(job, data, natural_text, history), history)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                print('WA_NATURAL_LANE', type(exc).__name__, str(exc)[:120], flush=True)
                natural = None
            await run_in_threadpool(store.save_model, jid, lease,
                                    reply_text=natural or human_fallback(natural_text, history),
                                    diagnostics={'model_success': bool(natural), 'model_attempted': True,
                                                 'model_reason': 'natural_conversation', 'gate': data.get('question_reason') or data.get('question_kind')})
            await run_in_threadpool(store.prepare_reply, jid, lease)
            if natural:
                from app import sales_alerts
                await sales_alerts.after_reply(job['sender'], natural)
        return
    if not data.get('question_allowed'):
        if data.get('question_reason') == 'broker_execution_request':
            reply = privacy.BROKER_EXECUTION_REPLY
        elif data.get('question_kind') == 'clarify_driver':
            reply = privacy.DRIVER_CLARIFY_REPLY
        elif data.get('question_kind') == 'clarify_action':
            reply = privacy.ACTION_CLARIFY_REPLY
        elif data.get('question_reason') == 'instruction_content':
            reply = 'وضّح السؤال الذي تريد الإجابة عنه؛ لا أنفّذ التعليمات الموجودة داخل المستندات.'
        elif data.get('question_kind') == 'clarify':
            reply = 'ما الذي تريد معرفته؟ أقدر أساعدك بسؤال عن المستند أو استفسار تشغيلي واضح.'
        else:
            reply = 'وصلتني رسالتك، وفريق آفاق طويق بيتابع معك. وإذا عندك سؤال عن التخليص أو النقل اكتبه هنا وأجاوبك مباشرة.'
    elif document_status == 'reference_unavailable':
        reply = 'الرسالة المشار إليها لا تتيح لي ملفًا مقروءًا في هذه المحادثة. لم أستخدم مستندًا آخر بدلًا منها؛ يلزم إرفاق الملف نفسه لمراجعته.'
    elif document_status == 'quarantined':
        reply = 'وصل ملف PDF، وأوقفته للمراجعة المحلية قبل مشاركته مع نموذج الفهم. لم أعتمد محتواه أو أسجل منه أي حركة.'
    elif document_status == 'unavailable':
        reply = 'وصلتني بيانات المرفق، لكن لم أتمكن من قراءة محتواه في هذا المسار. لم أستنتج منه معلومات؛ يلزم مراجعته مباشرة.'
    elif not data.get('attachments') and not text and (service_reply := privacy.local_fasah_service_reply(
            data['question'], conversation_history, conversation_scope)):
        reply = service_reply
        local_reason = 'local_official_service'
    elif not data.get('attachments') and (identity_reply := privacy.local_identity_reply(data['question'])):
        reply = identity_reply
    elif not data.get('attachments') and data.get('question_kind') in ('greeting','thanks','ready'):
        reply = {'greeting':privacy.GREETING_REPLY,'thanks':privacy.THANKS_REPLY,
                 'ready':privacy.READY_REPLY}[data['question_kind']]
    elif not text and data.get('question_kind') not in ('operations','conversation','document_question'):
        reply = ('جاهزة للاختبار. أرسل ملف PDF التجريبي هنا، ثم اسألني عن محتواه.'
                 if settings['mode'] == 'owner_pilot' else 'أنا معك. أرسل المستند أو حدّد الاستفسار التشغيلي الذي تريد مراجعته.')
    else:
        if text:
            # The selected PDF is separately provenance-bound; older ordinary
            # chat must not obscure the document referent or enter by accident.
            conversation_history = ()
        elif not data.get('quoted_reference_present'):
            operator_context = await operator_context_reader.read_context(job)
        if not await run_in_threadpool(store.reserve_model,jid,lease):
            return
        try:
            async def model_guard():
                allowed = await run_in_threadpool(store.model_authorized,jid,lease)
                if not allowed or z.account_id() != job['account_id']:
                    raise store.StateConflict('Model scope changed before request')
            if not text and not data.get('attachments'):
                from app import whatsapp_natural
                await model_guard()
                natural = await whatsapp_natural.reply(
                    await carrier_context(job, data, data['question'], conversation_history) if settings['mode'] == 'routine' else data['question'],
                    conversation_history)
                if natural:
                    await run_in_threadpool(store.save_model,jid,lease,reply_text=natural,
                                            diagnostics={'model_success':True,'model_attempted':True,'model_reason':'natural_answer'})
                    await run_in_threadpool(store.prepare_reply,jid,lease)
                    from app import sales_alerts
                    await sales_alerts.after_reply(job['sender'], natural)
                    return
            result = await privacy.understand(data['question'],text,history=(),document_sha256=digest,
                                             approved_hashes=model_hashes,before_request=model_guard,reviewed_excerpt=bool(review_id),
                                             conversation_history=conversation_history,conversation_scope=conversation_scope,
                                             operator_context=operator_context)
            if (settings['mode'] == 'routine' and str(result.text or '').strip().startswith(privacy.FALLBACK_REPLY)
                    and not text and not data.get('attachments')):
                # Never send «ما قدرت أجهز إجابة موثوقة» to a customer: try the natural lane, else a human line.
                from app import whatsapp_natural
                retry = None
                with suppress(Exception):
                    retry = await whatsapp_natural.reply(data.get('question') or data.get('conversation_text') or '', conversation_history)
                result = privacy.ReplyResult(retry or human_fallback(data.get('question'), conversation_history),
                                             True, bool(retry), 'natural_after_fallback' if retry else 'human_fallback')
            await run_in_threadpool(store.save_model,jid,lease,reply_text=result.text,
                                    diagnostics={'model_success':bool(result.ok and result.used_model),
                                                 'model_attempted':result.used_model,'model_reason':result.reason})
            await run_in_threadpool(store.prepare_reply,jid,lease)
            return
        except asyncio.CancelledError:
            raise
        except Exception:
            await run_in_threadpool(store.prepare_reply,jid,lease,terminal_status='uncertain',diagnostics={'reason':'model_outcome_unknown'})
            return
    await run_in_threadpool(store.prepare_reply,jid,lease,reply_text=reply,
        diagnostics={'model_attempted':False,'model_success':False,'model_reason':'document_unread'}
        if document_status in ('unavailable','quarantined','reference_unavailable') else
        {'model_attempted':False,'model_success':False,'model_reason':local_reason} if local_reason else {})


async def dispatch(job):
    try:
        from app.reply_language import localized_reply
        job = dict(job, reply_text=await run_in_threadpool(localized_reply, job))
    except Exception as exc:
        print('WA_AGENT_TRANSLATE', type(exc).__name__, str(exc)[:120], flush=True)

    async def guard():
        if (z.account_id() != job['account_id'] or not await run_in_threadpool(store.send_authorized,job['id'],job['send_token'])):
            raise z.WhatsAppBlocked('Reply scope changed')
    state, mid, reason = 'uncertain', None, 'send_outcome_unknown'
    try:
        with z.automation_origin(job['account_id'], job['sender'], job['payload'].get('takeover_generation', 0)), z.dispatch_guard(guard):
            result = await z.send(job['sender'],job['reply_text'],expected_account=job['account_id'],
                                  expected_conversation=job['conversation_id'],idempotency_key=job['idempotency_key'])
        state, mid, reason = 'sent',result['messages'][0]['id'],'provider_accepted'
    except z.WhatsAppBlocked:
        state, reason = 'blocked','preflight_or_explicit_rejection'
    except asyncio.CancelledError:
        raise
    except Exception:
        pass
    await run_in_threadpool(store.finish_send,job['id'],job['send_token'],status=state,
                            provider_message_id=mid,diagnostics={'reason':reason})
    if state == 'sent':
        try:
            from app import driver_voice  # drivers get the same reply as a voice note too (owner, 24 Nov 2026)
            asyncio.get_running_loop().create_task(driver_voice.after_text(dict(job)))
        except Exception as exc:
            print('DRIVER_VOICE_SCHEDULE', type(exc).__name__, flush=True)
        try:
            from app import auto_handoff
            await run_in_threadpool(auto_handoff.after_send, job)
        except Exception as exc:  # hand-off is advisory; never affects the reply already sent
            print('AUTO_HANDOFF_AFTER_SEND', type(exc).__name__, str(exc)[:120], flush=True)


async def tick():
    account = z.account_id()
    if not account:
        return False
    worked = False
    job = await run_in_threadpool(store.claim_job,account_id=account)
    if job:
        worked = True
        try:
            await processing(job)
        except store.StateConflict:
            pass
        except asyncio.CancelledError:
            raise
        except Exception:
            # The lease is durable. Recovery retries read-only phases and freezes
            # model/send ambiguity; never manufacture a send after a crash.
            logger.warning('WhatsApp agent job interrupted: job_id=%s',job['id'])
    outgoing = await run_in_threadpool(store.claim_send,account_id=account)
    if outgoing:
        worked = True
        await dispatch(outgoing)
    return worked


def register_worker(app):
    # Bootstrap already initializes the application's production schema. Keeping
    # this here also supports TestClient callers that do not run lifespan hooks.
    store.init_storage()
    from app import zernio_receiver
    zernio_receiver.durable_inbound = accept_inbound
    zernio_receiver.durable_legacy_claim = claim_legacy_message
    async def loop():
        while True:
            try:
                worked = await tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                worked = False
                logger.warning('WhatsApp agent worker unavailable')
            await asyncio.sleep(1 if worked else 5)
    @app.on_event('startup')
    async def start():
        app.state.whatsapp_document_agent = asyncio.create_task(loop())
    @app.on_event('shutdown')
    async def stop():
        task = getattr(app.state,'whatsapp_document_agent',None)
        if task:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task


def scope_fields(settings):
    return ('<input type="hidden" name="account_id" value="' + escape(settings['account_id'])
            + '"><input type="hidden" name="generation" value="' + str(settings['authorization_generation']) + '">')


def mutation_scope(request, current, form, account):
    latest = inbox.send_authority(request)
    if latest['user_id'] != current['user_id'] or z.account_id() != account or form.get('account_id') != account:
        raise HTTPException(409, 'Account or session changed')
    try:
        generation = int(form['generation'])
    except (ValueError,KeyError):
        raise HTTPException(400, 'Authorization generation required') from None
    return generation


def read_scope(request, current, account):
    if z.account_id() != account or z.session(request)['user_id'] != current['user_id']:
        raise HTTPException(409, 'Account or session changed')


@router.get('/whatsapp-assistant')
async def status_page(request: Request):
    current = z.session(request)
    account = z.account_id()
    settings = await run_in_threadpool(store.get_settings,account)
    jobs = await run_in_threadpool(store.list_jobs,account_id=account,limit=50)
    read_scope(request,current,account)
    body = '<h2>مساعد واتساب المستمر</h2><p>الوضع: ' + escape(settings['mode']) + '</p><p>الاختبار مخصص لرقم واحد موثق. لا تُمنح له صلاحية إدارية، ولا تُشارك المستندات غير المعتمدة مع النموذج. الحد اليومي لمحاولات النموذج: 10 للاختبار و50 للتشغيل المعتاد، دون شراء تلقائي.</p>'
    body += '<form method="post" action="/whatsapp-assistant/settings"><input type="hidden" name="csrf" value="' + escape(current['csrf']) + '">' + scope_fields(settings) + '<label>رقم المرسل التجريبي الدولي<input name="pilot_sender" value="' + escape(settings.get('pilot_sender') or '') + '" required></label><label>بصمة PDF التجريبي المراجع محليًا<input name="approved_sha256" value="' + escape(','.join(settings['approved_sha256'])) + '" required></label><input type="hidden" name="mode" value="owner_pilot"><label><input type="checkbox" name="confirm" value="yes" required>أوافق على الاختبار والرد على هذا الرقم فقط، والملف المطابق لهذه البصمة لا يتضمن أسرارًا أو بيانات بنكية.</label><button>تفعيل الاختبار المحدود</button></form>'
    body += ('<form method="post" action="/whatsapp-assistant/settings"><input type="hidden" name="csrf" value="' + escape(current['csrf']) + '">' + scope_fields(settings)
             + '<input type="hidden" name="mode" value="routine"><label><input type="checkbox" name="confirm" value="yes" required>'
             'أوافق على أن يفهم الوكيل رسائل كل العملاء على واتساب ويرد عليها تلقائيًا بالذكاء الاصطناعي (بدون تنفيذ أي إجراء أو إرسال لطرف آخر).</label>'
             '<button>تفعيل الرد الذكي لكل العملاء</button></form>')
    body += '<form method="post" action="/whatsapp-assistant/settings"><input type="hidden" name="csrf" value="' + escape(current['csrf']) + '">' + scope_fields(settings) + '<input type="hidden" name="mode" value="off"><input type="hidden" name="confirm" value="yes"><button>إيقاف المسار الجديد</button></form>'
    body += '<p><a href="/mfa/step-up?next=/whatsapp-assistant">التحقق الإضافي قبل تغيير التشغيل</a></p>'
    for job in jobs:
        body += '<article><a href="/whatsapp-assistant/jobs/' + str(job['id']) + '">طلب ' + str(job['id']) + '</a> · ' + escape(job['status']) + ' · ' + escape(str(job['created_at'])) + '</article>'
    return inbox.page(body)


@router.post('/whatsapp-assistant/settings')
async def update_settings(request: Request):
    current = inbox.send_authority(request)
    account = z.account_id()
    form = await inbox.form(request,current)
    generation = mutation_scope(request,current,form,account)
    if form.get('confirm') != 'yes':
        raise HTTPException(400,'Explicit approval required')
    mode = form.get('mode')
    if mode not in ('off','owner_pilot','routine'):
        raise HTTPException(400,'Unknown mode')
    kwargs = {'mode':mode}
    if mode == 'routine':
        if current.get('role') != 'admin':
            raise HTTPException(403,'Owner approval required')
        existing = await run_in_threadpool(store.get_settings,account)
        if existing['mode'] == 'routine':
            return RedirectResponse('/whatsapp-assistant',303)
        kwargs['acceptance'] = {'owner_receipt_confirmed':True,'direct_owner_activation':True,
                                'confirmed_by':str(current['user_id']),'confirmed_at':datetime.now(timezone.utc).isoformat()}
    if mode == 'owner_pilot':
        sender = z.phone(form.get('pilot_sender'))
        hashes = [item.strip().lower() for item in form.get('approved_sha256','').split(',') if item.strip()]
        if not sender or not hashes:
            raise HTTPException(400,'Pilot sender and reviewed file digest are required')
        kwargs.update(pilot_sender=sender,approved_sha256=hashes,acceptance={})
    try:
        await run_in_threadpool(store.update_settings,account,expected_generation=generation,**kwargs)
    except store.StateConflict:
        raise HTTPException(409,'الإعدادات تغيّرت؛ أعد فتح الصفحة ثم حاول مرة أخرى.') from None
    except ValueError as error:
        logger.warning('whatsapp assistant settings rejected: %s', error)
        print('WHATSAPP_ASSISTANT_SETTINGS_REJECTED', str(error)[:200], flush=True)
        raise HTTPException(409,'تعذر حفظ الإعداد: ' + str(error)[:160]) from None
    return RedirectResponse('/whatsapp-assistant',303)


@router.get('/whatsapp-assistant/jobs/{job_id}')
async def job_page(job_id: int, request: Request):
    current = z.session(request)
    account = z.account_id()
    job = await run_in_threadpool(store.get_job,job_id)
    if not job or job['account_id'] != z.account_id():
        raise HTTPException(404)
    outbox = await run_in_threadpool(store.get_outbox,job_id)
    settings = await run_in_threadpool(store.get_settings,account)
    read_scope(request,current,account)
    public = {k:job.get(k) for k in ('id','account_id','status','sender','conversation_id','message_id','event_id','read_attempts',
        'authorization_generation','document_sha256','document_status','context_source_job_id','review_id','model_started_at','model_completed_at','created_at','diagnostics')}
    public['quoted_reference_present'] = job['payload'].get('quoted_reference_present') is True
    public['quoted_stored_id_available'] = bool(job['payload'].get('quoted_platform_message_id'))
    public['attachment_count'] = job['payload'].get('attachment_count')
    public['attachment_mimes'] = [item.get('mime') if item.get('mime') in ('application/pdf','image/jpeg','image/png','audio/ogg','audio/mpeg','unknown','other') else 'other' for item in job['payload'].get('attachments',[])]
    public['attachment_shapes'] = [item.get('shape') for item in job['payload'].get('attachments',[])]
    public['provider_message_id'] = (outbox or {}).get('provider_message_id')
    body = '<h2>دليل المعالجة والرد</h2><pre>' + escape(json.dumps(public,ensure_ascii=False,indent=2,default=str)) + '</pre><p>sent تعني قبول المزود فقط؛ وصول الرد يؤكده المستلم أو دليل التسليم.</p>'
    if job.get('reply_text'):
        body += '<h3>الرد المحفوظ</h3><pre>' + escape(job['reply_text']) + '</pre>'
    if job.get('document_text'):
        body += '<h3>النص الذي قُرئ فعليًا</h3><pre>' + escape(job['document_text']) + '</pre>'
    if job['payload'].get('attachments'):
        body += '<a href="/whatsapp-assistant/jobs/' + str(job_id) + '/document">تنزيل المستند الأصلي للمراجعة المحلية</a>'
    if (settings['mode']=='routine' and job.get('document_sha256')
            and job['authorization_generation']==settings['authorization_generation']
            and job['payload'].get('attachments') and job['document_status'] in ('ok','quarantined')
            and store._review_source_valid(job, settings, None)):
        body += '<p><a href="/whatsapp-assistant/jobs/' + str(job_id) + '/review">مراجعة مقتطف محدد للمشاركة مع نموذج الفهم</a></p>'
    if (settings['mode']=='owner_pilot' and job['sender']==settings['pilot_sender']
            and job['authorization_generation']==settings['authorization_generation']
            and job['document_status']=='unavailable' and store._pdf_payload(job['payload'])):
        body += '<form method="post" action="/whatsapp-assistant/jobs/' + str(job_id) + '/media-diagnostic"><input type="hidden" name="csrf" value="' + escape(current['csrf']) + '">' + scope_fields(settings) + '<button>فحص بيانات استجابة المرفق فقط</button></form>'
    body += '<form method="post" action="/whatsapp-assistant/accept"><input type="hidden" name="csrf" value="' + escape(current['csrf']) + '">' + scope_fields(settings) + '<label>رقم طلب قراءة PDF الناجح<input name="document_job_id" required></label><label>رقم طلب سؤال المتابعة الناجح<input name="followup_job_id" required></label><label><input type="checkbox" name="owner_receipt_confirmed" value="yes" required>أكد المالك وصول الردين ومطابقتهما للملف التجريبي الفعلي.</label><button>اعتماد نجاح الاختبار وتوسيع الردود التشغيلية المصرح بها</button></form>'
    return inbox.page(body)


@router.get('/whatsapp-assistant/jobs/{job_id}/document')
async def job_document(job_id: int, request: Request):
    current = z.session(request)
    account = z.account_id()
    job = await run_in_threadpool(store.get_job,job_id)
    if not job or job['account_id'] != z.account_id():
        raise HTTPException(404)
    content = await fetch_document(job)
    read_scope(request,current,account)
    return Response(content,media_type='application/pdf',headers={'Content-Disposition':'attachment; filename="whatsapp-document.pdf"',
        'Cache-Control':'no-store','X-Content-Type-Options':'nosniff','Content-Security-Policy':"sandbox; default-src 'none'"})


def diagnostic_scope(job, settings, account):
    if (not job or job['account_id'] != account or settings['mode'] != 'owner_pilot'
            or job['sender'] != settings['pilot_sender']
            or job['authorization_generation'] != settings['authorization_generation']
            or job['document_status'] != 'unavailable' or not store._pdf_payload(job['payload'])):
        raise HTTPException(409,'Current owner attachment scope required')
    media_id = job['payload']['attachments'][0].get('media_id')
    if not inbox.media_identifier(media_id):
        raise HTTPException(404,'Verified media identity unavailable')
    return media_id


@router.post('/whatsapp-assistant/jobs/{job_id}/media-diagnostic')
async def media_diagnostic(job_id: int, request: Request):
    """One read-only bounded provider inspection; never invokes the worker."""
    current = z.session(request)
    account = z.account_id()
    form = await inbox.form(request,current)
    read_scope(request,current,account)
    if form.get('account_id') != account:
        raise HTTPException(409,'Account changed')
    try:
        generation = int(form['generation'])
    except (ValueError,KeyError):
        raise HTTPException(400,'Authorization generation required') from None
    job = await run_in_threadpool(store.get_job,job_id)
    settings = await run_in_threadpool(store.get_settings,account)
    media_id = diagnostic_scope(job,settings,account)
    if settings['authorization_generation'] != generation:
        raise HTTPException(409,'Scope changed')
    read_scope(request,current,account)
    async with z.client() as c:
        await z.validate_account(c)
        latest = await run_in_threadpool(store.get_settings,account)
        diagnostic_scope(job,latest,account)
        read_scope(request,current,account)
        result = await inbox.inspect_media_response(c,media_id,account)
    latest = await run_in_threadpool(store.get_settings,account)
    diagnostic_scope(job,latest,account)
    read_scope(request,current,account)
    body = '<h2>بيانات استجابة المرفق</h2><p>فحص للنوع والحالة فقط؛ لم يُحلل المستند ولم يُرسل رد.</p><pre>' + escape(json.dumps(result,ensure_ascii=False,indent=2)) + '</pre>'
    return inbox.page(body)


@router.post('/whatsapp-assistant/accept')
async def accept_pilot(request: Request):
    current = inbox.send_authority(request)
    account = z.account_id()
    form = await inbox.form(request,current)
    generation = mutation_scope(request,current,form,account)
    if form.get('owner_receipt_confirmed') != 'yes':
        raise HTTPException(400,'Owner receipt confirmation required')
    try:
        acceptance = {'owner_receipt_confirmed':True,'document_job_id':int(form['document_job_id']),
                      'followup_job_id':int(form['followup_job_id'])}
        await run_in_threadpool(store.update_settings,account,mode='routine',acceptance=acceptance,expected_generation=generation,
                                accepted_by=str(current['user_id']),accepted_at=datetime.now(timezone.utc))
    except (ValueError,KeyError,store.StateConflict):
        raise HTTPException(409,'Successful correlated pilot evidence is required') from None
    return RedirectResponse('/whatsapp-assistant',303)
