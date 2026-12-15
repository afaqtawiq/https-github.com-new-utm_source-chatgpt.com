"""Signed Zernio WhatsApp intake. Separate from browser/session authentication."""
import asyncio
import hashlib
import hmac
import json
import logging
import os
import re
from urllib.parse import quote
import httpx
from fastapi import APIRouter, Request
from starlette.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from app.storage import db, get_session
from fastapi.responses import HTMLResponse, RedirectResponse
from html import escape

router = APIRouter()
# Installed by the production team integration; runs before customer/driver routing.
team_reply = None
# Optional durable lane, installed only by the production bootstrap.
durable_inbound = None
durable_legacy_claim = None
takeover_inbound = None

def valid_signature(raw, signature, secret):
    return bool(secret and signature and hmac.compare_digest(
        hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest(), signature))

def control_text(text):
    text = re.sub(r"[\u064b-\u065f\u0670ـ]", "", text.casefold())
    return " ".join(re.sub(r"[^\w\s]", " ", text).split())

def is_menu_request(text):
    return control_text(text) in {
        "hi", "hello", "hey", "start", "menu", "restart", "back",
        "مرحبا", "اهلا", "أهلا", "السلام عليكم", "السلام عليكم ورحمة الله وبركاته",
        "القائمة", "القايمة", "القائمه", "القايمه", "القائمة الرئيسية", "القايمة الرئيسية", "البداية", "ابدأ", "ابدا", "رجوع"}

def explicit_agent(text, interactive=""):
    if interactive == "route_afaaq": return "afaaq"
    if interactive == "route_shawahid": return "shawahid"
    value = control_text(text)
    if value in {"آفاق طويق", "افاق طويق", "آفاق", "افاق", "afaaq", "afaaq tuwaiq"}:
        return "afaaq"
    if value in {"شواهد الهدف", "شواهد", "shawahid", "shawahid alhadaf", "shawahid al hadaf"}:
        return "shawahid"
    return None

def choose_agent(text, interactive="", previous=None):
    from app.transport_intake import is_transport_request
    if is_transport_request(text): return 'afaaq'
    selected = explicit_agent(text, interactive)
    if selected: return selected
    if is_menu_request(text): return None
    return previous if previous in ("afaaq", "shawahid") else None

def response_body(agent):
    if agent == "afaaq":
        return {"message":"مرحبًا بك في آفاق طويق للتخليص الجمركي والنقل والشحن والتخزين. أرسل الخدمة المطلوبة، نقطة الانطلاق والوجهة، نوع البضاعة والوزن والموعد المتوقع. الأسعار والحجوزات تحتاج مراجعة قبل اعتمادها."}
    if agent == "shawahid":
        return {"message":"Welcome to Shawahid Alhadaf. What would you like to achieve? Please share your business, target audience, required service, budget range, and deadline."}
    return {"message":"Welcome. Choose your team / اختر الجهة المطلوبة:", "buttons":[
        {"type":"postback","title":"Shawahid Alhadaf","payload":"route_shawahid"},
        {"type":"postback","title":"آفاق طويق","payload":"route_afaaq"}]}

def ensure_tables():
    with db() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS zernio_reply_events(
            event_id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL,
            state TEXT NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW())""")
        c.execute("""CREATE TABLE IF NOT EXISTS zernio_conversation_agents(
            conversation_id TEXT PRIMARY KEY, agent TEXT NOT NULL,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW())""")

@router.get("/webhooks/zernio")
async def health():
    return {"receiver":"zernio", "routing_version":"staff-first-context-v3", "requires_signature":True,
            "owner_commands_configured":bool(os.getenv("WHATSAPP_COMMAND_OWNER") and os.getenv("WHATSAPP_COMMAND_ACCOUNT_ID")),
            "voice_commands_configured":bool(os.getenv("OPENAI_API_KEY")),
            "configured":bool(os.getenv("ZERNIO_API_KEY") and os.getenv("ZERNIO_WEBHOOK_SECRET"))}

@router.post("/webhooks/zernio")
async def receive(request: Request):
    raw = await request.body()
    if len(raw) > 1048576:
        return JSONResponse({"error":"Payload too large"}, status_code=413)
    secret = os.getenv("ZERNIO_WEBHOOK_SECRET", "")
    signature = request.headers.get("x-zernio-signature") or request.headers.get("x-late-signature") or ""
    if not secret:
        return JSONResponse({"error":"Receiver configuration missing"}, status_code=503)
    if not valid_signature(raw, signature, secret):
        return JSONResponse({"error":"Invalid webhook signature"}, status_code=401)
    try:
        p = json.loads(raw)
        if not isinstance(p, dict): raise ValueError()
    except (ValueError, TypeError):
        return JSONResponse({"error":"Invalid payload"}, status_code=400)
    if p.get("event") == "webhook.test":
        return {"ok":True,"test":True}
    if p.get("event") == "comment.received":
        from app import comment_store
        try:
            await run_in_threadpool(comment_store.init_storage)
            return await run_in_threadpool(comment_store.enqueue, p)
        except ValueError:
            return JSONResponse({"error":"Invalid comment payload"}, status_code=400)
        except Exception:
            return JSONResponse({"error":"Comment storage unavailable"}, status_code=503)
    if p.get("event") != "message.received":
        return {"ok":True,"ignored":"not_inbound_message"}
    metadata = p.get("metadata") or {}
    account = p.get("account") or {}
    message = p.get("message") or {}
    try:  # 15 Dec 2026: files the owner sent never reached the archive — trace every inbound message with files
        _att = message.get('attachments') if isinstance(message.get('attachments'), list) else []
        if _att:
            print('WA_IN_FILES', str(((message.get('sender') or {}).get('phoneNumber')) or '')[-4:],
                  [(str(a.get('type') or '')[:10], str(a.get('mimeType') or '')[:30]) for a in _att if isinstance(a, dict)][:4],
                  'dir=' + str(message.get('direction') or ''), 'standby=' + str(bool(metadata.get('standby'))),
                  'group=' + str(bool((p.get('conversation') or {}).get('isGroup') or message.get('isGroup'))), flush=True)
    except Exception:
        pass
    if metadata.get("standby") or message.get("direction") in ("outbound", "outgoing"):
        return {"ok":True,"ignored":"standby_or_outbound"}
    if account.get("platform") != "whatsapp":
        return {"ok":True,"ignored":"not_whatsapp"}
    key = os.getenv("ZERNIO_API_KEY", "")
    if not key:
        return JSONResponse({"error":"Zernio API key not configured"}, status_code=503)
    event_id = p.get("id")
    conversation_id = (p.get("conversation") or {}).get("id")
    account_id = account.get("accountId") or account.get("id")
    if not all(isinstance(x,str) and 0 < len(x) <= 255 for x in (event_id,conversation_id,account_id)):
        return JSONResponse({"error":"Missing event or conversation identifiers"}, status_code=400)
    ensure_tables()
    ensure_intake_tables()
    if (p.get("conversation") or {}).get("isGroup") or (p.get("message") or {}).get("isGroup"):
        # Groups are watched (important messages nobody answered → owner alert); the agent never replies there.
        from app import group_watch
        group_watch.capture(p)
    takeover = await takeover_inbound(p) if takeover_inbound is not None else None
    if takeover and takeover.get('held'):
        # 15 Dec 2026: the owner's own chat with the agent was paused («يتولى الموظف المحادثة»), so every file and
        # command he sent was held for an operator and never reached the office. A pause is for customer chats:
        # a verified team member (owner included) always reaches the agent.
        try:
            from app.team import identify as _team_identify
            _member = _team_identify(p)[1]
        except Exception:
            _member = None
        if _member:
            num = re.sub(r'\D', '', str(((message.get('sender') or {}).get('phoneNumber')) or ''))
            print('WA_TEAM_CHAT_RESUMED', num[-4:], flush=True)
            try:  # the team chat's pause is lifted (audited), so the agent's replies reach him again
                from app import whatsapp_takeover as _tk
                from app import zernio_whatsapp as _z
                await run_in_threadpool(_tk.set_paused, account_id, conversation_id, False, 'system:team-chat',
                                        int(takeover.get('generation') or 0),
                                        sender=_z.phone((message.get('sender') or {}).get('phoneNumber')))
                takeover = await takeover_inbound(p)
            except Exception as exc:
                print('WA_TEAM_CHAT_RESUME_FAILED', type(exc).__name__, str(exc)[:120], flush=True)
            takeover = {**(takeover or {}), 'held': False}
        else:
            if message.get('attachments'):
                print('WA_IN_FILES_HELD_FOR_OPERATOR', flush=True)
            return {'ok': True, 'held_for_operator': True, 'automatic_retry_of_send': False}
    # Overwrite any webhook-supplied value; only the database snapshot grants scope.
    p.pop('_takeover_generation', None)
    if takeover is not None:
        p['_takeover_generation'] = takeover['generation']
    legacy_local_only = False
    queued = None
    if durable_inbound is not None:
        queued = await run_in_threadpool(durable_inbound, p)
        if queued is not None and queued.get('legacy_local_only') is True:
            legacy_local_only = queued.get('team_agent') is not True
        elif queued is not None:
            return queued
    attachments = message.get('attachments')
    if isinstance(attachments, list) and attachments:
        print('WA_IN_FILES_ROUTE', 'queued=' + str(queued)[:80], 'takeover=' + str(bool(takeover)), flush=True)
    if queued is not None and queued.get('team_agent') is True and isinstance(attachments, list) and attachments:
        # Team documents (PDFs, photos) take minutes to read: the provider gives up after ~5 s (499) and a restart
        # used to roll the whole message back (owner, 25 Nov 2026: Promate documents never reached Faisal).
        # Save the message first, answer the webhook at once, process in the background, resume after a restart.
        if not await run_in_threadpool(_enqueue_job, p, takeover, legacy_local_only):
            return {'ok': True, 'duplicate': True}
        _spawn(event_id)
        return {'ok': True, 'queued': True, 'background': True}
    return await process(p, takeover, legacy_local_only)


JOBS_TABLE = '''CREATE TABLE IF NOT EXISTS zernio_inbound_jobs(event_id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL,
    payload TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'pending', attempts INT NOT NULL DEFAULT 0, result TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW())'''
_TASKS = set()


def _enqueue_job(p, takeover, legacy_local_only):
    with db() as c:
        c.execute(JOBS_TABLE)
        row = c.execute('''INSERT INTO zernio_inbound_jobs(event_id,conversation_id,payload) VALUES(%s,%s,%s)
            ON CONFLICT DO NOTHING RETURNING event_id''',
            (p['id'], (p.get('conversation') or {}).get('id') or '',
             json.dumps({'p': p, 'takeover': takeover, 'legacy': legacy_local_only}, ensure_ascii=False, default=str))).fetchone()
    return bool(row)


def _claim_job(event_id):
    with db() as c:
        row = c.execute('''UPDATE zernio_inbound_jobs SET state='running',attempts=attempts+1,updated_at=NOW()
            WHERE event_id=%s AND state IN ('pending','running') AND attempts<3 RETURNING payload''', (event_id,)).fetchone()
    return json.loads(row['payload']) if row else None


def _finish_job(event_id, state, result):
    with db() as c:
        c.execute("UPDATE zernio_inbound_jobs SET state=%s,result=%s,updated_at=NOW() WHERE event_id=%s",
                  (state, str(result)[:500], event_id))


async def run_job(event_id):
    job = await run_in_threadpool(_claim_job, event_id)
    if not job:
        return None
    try:
        result = await process(job['p'], job['takeover'], job['legacy'])
        await run_in_threadpool(_finish_job, event_id, 'done', json.dumps(result, ensure_ascii=False, default=str))
        return result
    except Exception as exc:
        logging.getLogger(__name__).exception('Background WhatsApp job %s failed', event_id)
        print('ZERNIO_JOB_FAILED', event_id, type(exc).__name__, str(exc)[:160], flush=True)
        await run_in_threadpool(_finish_job, event_id, 'failed', type(exc).__name__)
        return None


def _spawn(event_id):
    task = asyncio.create_task(run_job(event_id))
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)


def unfinished_jobs(min_age_seconds=60):
    with db() as c:
        c.execute(JOBS_TABLE)
        return [r['event_id'] for r in c.execute('''SELECT event_id FROM zernio_inbound_jobs WHERE state IN ('pending','running')
            AND attempts<3 AND created_at > NOW() - INTERVAL '3 hours' AND updated_at < NOW() - make_interval(secs => %s)
            ORDER BY created_at''', (min_age_seconds,)).fetchall()]


def register_worker(app):
    """After a restart, finish team messages that were saved but not processed (prepare_reply's claim makes a re-run of
    an already answered message a no-op, so a resume never answers twice)."""
    async def resume():
        await asyncio.sleep(45)
        try:
            for event_id in await run_in_threadpool(unfinished_jobs):
                print('ZERNIO_JOB_RESUME', event_id, flush=True)
                await run_job(event_id)
        except Exception as exc:
            print('ZERNIO_JOB_RESUME_FAILED', type(exc).__name__, str(exc)[:160], flush=True)

    @app.on_event('startup')
    async def start():
        app.state.zernio_job_resume = asyncio.create_task(resume())


async def process(p, takeover, legacy_local_only):
    metadata = p.get("metadata") or {}
    account = p.get("account") or {}
    message = p.get("message") or {}
    key = os.getenv("ZERNIO_API_KEY", "")
    event_id = p.get("id")
    conversation_id = (p.get("conversation") or {}).get("id")
    account_id = account.get("accountId") or account.get("id")
    from app.whatsapp_admin import owner_sender, admin_reply, is_admin_command
    sender = owner_sender(p)
    transport_action = {}
    def prepare_reply():
        with db() as c:
            c.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (conversation_id,))
            if durable_legacy_claim is not None and not durable_legacy_claim(c, p):
                return None
            claim = c.execute("INSERT INTO zernio_reply_events(event_id,conversation_id,state) VALUES(%s,%s,'sending') ON CONFLICT DO NOTHING RETURNING event_id",(event_id,conversation_id)).fetchone()
            if not claim: return None
            if team_reply is not None:
                internal = asyncio.run(team_reply(c, p))
                if internal is not None:
                    return 'owner', internal
            from app.transport_intake import is_transport_request
            text = str(message.get('text') or '')
            from app.zernio_whatsapp import account_id as transport_account, phone as transport_phone
            identity = message.get('sender') or {}
            conversation = p.get('conversation') or {}
            contact = transport_phone(identity.get('phoneNumber'))
            private_transport = (account_id == transport_account() and contact
                and message.get('direction') == 'incoming'
                and not conversation.get('isGroup') and not message.get('isGroup')
                and transport_phone(conversation.get('participantId')) == contact
                and (not identity.get('id') or transport_phone(identity['id']) == contact))
            if private_transport:
                from app.campaign_cadence import record_whatsapp_reply
                record_whatsapp_reply(c, '+' + contact, event_id, text)
            if private_transport and not sender:
                from app.driver_test_context import reply_for_driver_test
                from app.transport_owner import quoted_receipt
                interactive = str(metadata.get('interactiveId') or '')
                new_request = (is_transport_request(text) or explicit_agent(text,interactive) is not None
                    or control_text(text) in {'menu','start','restart','back','القائمة','القايمة','القائمه','القايمه','القائمة الرئيسية','القايمة الرئيسية','البداية','ابدأ','ابدا','رجوع'})
                test_reply = reply_for_driver_test(c,'+' + contact,text,quoted_receipt(p),
                    account_id,event_id,message,explicit_new_request=new_request)
                if test_reply is not None:
                    return 'afaaq', test_reply
            if private_transport and (not sender or not is_admin_command(text)) and text.strip() and not is_transport_request(text) and not is_menu_request(text) and not explicit_agent(text):
                from app.logistics_parsing import accepts_offer
                from app.transport_test import accepts_test_offer, DISCLAIMER
                if not sender and re.search(r'(?:NQ-\d+|WA-[A-F0-9]{12})', text.upper()) and (accepts_offer(text) or accepts_test_offer(text)):
                    from app.freight_workflow import accept_driver_reply
                    if accept_driver_reply('+' + contact, text, connection=c, event_id=event_id, inbound_message_id=message.get('id')):
                        if accepts_test_offer(text):
                            return 'afaaq', {'message': DISCLAIMER + '؛ تم تسجيل نجاح رد الاختبار فقط، ولم يتم تعيينك لتنفيذ شحنة.'}
                        return 'afaaq', {'message': 'تم تسجيل موافقتك على عرض النقل وربطك بالشحنة. سنتابع معك تفاصيل التنفيذ.'}
                from app.transport_owner import select_pending, clarification, quoted_receipt
                quote_id = quoted_receipt(p)
                pending = c.execute("""SELECT s.id,s.reference,s.is_test,s.origin,s.destination,n.provider_message_id FROM shipments s
                    JOIN freight_negotiations n ON n.shipment_id=s.id
                    WHERE n.owner_phone=%s AND n.contact_channel='whatsapp'
                    AND n.status='awaiting_owner' AND n.record_kind='shipment_request'
                    AND COALESCE(n.owner_message_provider,'') IN ('','zernio')
                    AND (COALESCE(n.owner_message_account_id,'')='' OR n.owner_message_account_id=%s)
                    AND (COALESCE(n.owner_message_conversation_id,'')='' OR n.owner_message_conversation_id=%s)
                    """, ('+' + contact, account_id, conversation_id)).fetchall()
                if pending:
                    selected = select_pending(pending, text, quote_id)
                    if selected is None:
                        return 'afaaq', {'message': clarification(pending)}
                    # Match the established shipment -> negotiation lock order.
                    # Inserting the event also takes a shipment FK lock; locking
                    # only n first would deadlock with a concurrent manual edit.
                    c.execute('SELECT id FROM shipments WHERE id=%s FOR UPDATE', (selected['id'],)).fetchone()
                    contact_record = c.execute('SELECT * FROM freight_negotiations WHERE shipment_id=%s FOR UPDATE', (selected['id'],)).fetchone()
                    from app.owner_delivery import bind_reply, reply_identity_matches
                    if (not reply_identity_matches(contact_record, account_id=account_id,
                            conversation_id=conversation_id, owner_phone='+' + contact)
                            or contact_record.get('provider_message_id') != selected.get('provider_message_id')):
                        return 'afaaq', {'message': 'تغير سجل التواصل أثناء معالجة الرد؛ لم يُعتمد اتفاق. أرسل ردك على رسالة الشحنة المقصودة.'}
                    saved_reply = c.execute('''INSERT INTO shipment_events(shipment_id,event_type,summary,stage,happened_at)
                        VALUES(%s,'owner_whatsapp_reply',%s,'awaiting_owner',NOW()) RETURNING id''', (selected['id'], text[:4000])).fetchone()
                    bind_reply(c, contact_record, saved_reply['id'], account_id=account_id,
                        conversation_id=conversation_id, owner_phone='+' + contact,
                        inbound_event_id=event_id, inbound_message_id=message.get('id'))
                    transport_action.update(kind='owner_reply', shipment_id=selected['id'],
                                            reference=selected['reference'], phone='+' + contact, text=text, quoted_message_id=quote_id)
                    if selected.get('is_test'):
                        return 'afaaq', {'message': DISCLAIMER + '؛ حُفظ رد الاختبار للمراجعة دون التزام نقل أو إرسال للسائقين.'}
                    return 'afaaq', {'message': 'وصل ردك وتم حفظه للمراجعة واستكمال الاتفاق على السعر وشروط النقل.'}
            transport_mode = is_transport_request(text)
            if sender and not transport_mode:
                pending_transport = c.execute("SELECT fields FROM zernio_requests WHERE conversation_id=%s AND agent='afaaq'", (conversation_id,)).fetchone()
                transport_mode = bool(pending_transport and (pending_transport['fields'] or {}).get('_transport_draft'))
            if sender and not transport_mode:
                agent = "owner"
                reply = asyncio.run(admin_reply(c, p, sender))
            else:
                previous = c.execute("SELECT agent FROM zernio_conversation_agents WHERE conversation_id=%s",(conversation_id,)).fetchone()
                text = str(message.get("text") or "")
                interactive = str(metadata.get("interactiveId") or "")
                selection = explicit_agent(text, interactive) is not None
                agent = 'afaaq' if transport_mode else choose_agent(text, interactive, previous["agent"] if previous else None)
                if agent:
                    c.execute("INSERT INTO zernio_conversation_agents(conversation_id,agent) VALUES(%s,%s) ON CONFLICT(conversation_id) DO UPDATE SET agent=EXCLUDED.agent,updated_at=NOW()", (conversation_id,agent))
                else:
                    c.execute("DELETE FROM zernio_conversation_agents WHERE conversation_id=%s", (conversation_id,))
                previous_transport = c.execute("SELECT fields FROM zernio_requests WHERE conversation_id=%s AND agent='afaaq'", (conversation_id,)).fetchone() if agent == 'afaaq' else None
                previous_ref = ((previous_transport or {}).get('fields') or {}).get('_last_transport_reference')
                reply = intake_reply(c, agent, conversation_id, event_id, text, selection, message)
                if agent == 'afaaq':
                    saved = c.execute("SELECT fields FROM zernio_requests WHERE conversation_id=%s AND agent='afaaq'", (conversation_id,)).fetchone()
                    values = dict(saved['fields'] or {})
                    new_ref = values.get('_last_transport_reference')
                    if private_transport and new_ref and new_ref != previous_ref:
                        shipment = c.execute("SELECT id FROM shipments WHERE reference=%s", (new_ref,)).fetchone()
                        if shipment:
                            transport_action.update(kind='contact_owner', shipment_id=shipment['id'], reference=new_ref)
                    values['_whatsapp_account_id'] = account_id
                    c.execute("""UPDATE zernio_requests SET fields=%s::jsonb
                        WHERE conversation_id=%s AND agent='afaaq'""",
                        (json.dumps(values, ensure_ascii=False), conversation_id))
        return agent, reply
    model_token = None
    if legacy_local_only:
        from app.command_ai import LEGACY_MODEL_DISABLED
        model_token = LEGACY_MODEL_DISABLED.set(True)
    from app import zernio_whatsapp as transport
    try:
        with transport.automation_origin(account_id, (takeover or {}).get('sender', ''), (takeover or {}).get('generation', 0)):
            prepared = await run_in_threadpool(prepare_reply)
    finally:
        if model_token is not None:
            LEGACY_MODEL_DISABLED.reset(model_token)
    if prepared is None:
        if takeover_inbound is not None:
            await takeover_inbound(p)  # Retain a receipt if pause won the intake race.
        return {"ok":True,"duplicate":True}
    agent, reply = prepared
    if transport_action:
        # Only an action selected by the verified private intake transaction may
        # cross into the transport workflow after commit.
        from app import zernio_whatsapp as transport
        with transport.automation_origin(account_id, (takeover or {}).get('sender', ''), (takeover or {}).get('generation', 0)):
            reply = await advance_transport(transport_action, reply)
    from app import zernio_whatsapp as transport
    try:
        async with transport.automated_send(account_id, conversation_id,
                (takeover or {}).get('sender', ''), takeover):
            async with httpx.AsyncClient(timeout=15) as client:
                result = await client.post("https://zernio.com/api/v1/inbox/conversations/"+quote(conversation_id,safe="")+"/messages",
                    headers={"Authorization":"Bearer "+key,"Idempotency-Key":"shawahid-"+event_id},
                    json={"accountId":account_id, **reply})
            state = "sent" if result.is_success else "rejected"
    except transport.WhatsAppBlocked:
        state = "blocked"
    except httpx.HTTPError:
        state = "uncertain"
    with db() as c:
        c.execute("UPDATE zernio_reply_events SET state=%s,updated_at=NOW() WHERE event_id=%s",(state,event_id))
    if state == "sent" and agent == "owner" and isinstance(reply, dict) and reply.get("message"):
        try:  # voice in, voice out (owner, 8 Dec 2026)
            from app.whatsapp_admin import audio_index
            if audio_index(message) is not None:
                from app import driver_voice
                who = (message.get("sender") or {}).get("phoneNumber") or ""
                asyncio.get_running_loop().create_task(
                    driver_voice.manager_voice(reply["message"], who, account_id, conversation_id, event_id))
        except Exception as exc:
            print('MANAGER_VOICE_SCHEDULE', type(exc).__name__, str(exc)[:120], flush=True)
    # An uncertain send is never retried automatically; reconcile with provider first.
    return {"ok":state=="sent","state":state,"agent":agent,"retry_automatically":False}


async def advance_transport(action, reply):
    """Run a committed, verified transport action and report only saved evidence."""
    sid = action['shipment_id']
    reference = action['reference']
    try:
        from app.freight_workflow import contact_owner, advance_owner_whatsapp_reply
        if action['kind'] == 'owner_reply':
            advanced = await advance_owner_whatsapp_reply(action['phone'], action['text'], shipment_id=sid, quoted_message_id=action.get('quoted_message_id'))
            if not advanced:
                return reply
            if advanced.get('is_test'):
                return {'message': advanced['blocked']}
            if advanced.get('missing'):
                return {'message': 'وصل ردك. لاستكمال عرض النقل للسائقين أرسل: ' + '، '.join(advanced['missing']) + '.'}
            if advanced.get('needs_review'):
                return {'message': 'وصل ردك وحُفظ للمراجعة؛ لم نعتمد اتفاقًا أو نرسل عرضًا للسائقين.'}
            if advanced.get('broadcast_sent'):
                broadcast = advanced['broadcast']
                return {'message': 'تم تسجيل الاتفاق وتجهيز عرض الحمولة. قبل مزود واتساب إرسال العرض إلى '
                        + str(broadcast['sent_count']) + ' من ' + str(broadcast['recipient_count'])
                        + ' سائقين مسجلين. سنعتمد أول سائق يوافق على العرض.'}
            return {'message': 'تم حفظ الاتفاق، لكن لم يتأكد إرسال عرض للسائقين. '
                    + advanced.get('blocked', 'بقي العرض للمراجعة التشغيلية.')}
        await contact_owner(sid, approved=True, user_id=None)
        with db() as c:
            saved = c.execute("SELECT status,provider_message_id FROM freight_negotiations WHERE shipment_id=%s", (sid,)).fetchone()
        if saved and saved['status'] == 'awaiting_owner' and saved['provider_message_id']:
            return {'message': reply['message'].replace('لم يبدأ التواصل بعد.', 'قبل مزود واتساب رسالة التواصل، وننتظر رد صاحب الشحنة.')}
        return reply
    except Exception:
        # Do not lose the intake acknowledgement or expose provider credentials in
        # an error. Record the selected shipment, never the latest row by phone.
        logging.getLogger(__name__).exception('Transport advance failed for shipment %s', sid)
        try:
            with db() as c:
                c.execute("""INSERT INTO shipment_events(shipment_id,event_type,summary,stage,happened_at)
                    VALUES(%s,'transport_auto_advance_failed',%s,'needs_review',NOW())""",
                    (sid, 'تعذر استكمال مسار النقل تلقائيًا؛ يلزم التحقق من الحالة قبل إعادة الإرسال'))
        except Exception:
            logging.getLogger(__name__).exception('Unable to record transport failure for shipment %s', sid)
        return {'message': reference + ': حُفظ ردك، وتعذر استكمال مسار النقل تلقائيًا. يلزم التحقق من حالة الإرسال قبل إعادة المحاولة.'}


# Stateful intake: customer information is collected explicitly, never guessed.
FIELDS = {
    "afaaq": [("service", "ما الخدمة المطلوبة؟"), ("route", "ما نقطة الانطلاق والوجهة أو المنفذ الجمركي؟"),
              ("cargo", "ما نوع البضاعة والوزن أو الكمية؟"), ("deadline", "ما الموعد المطلوب؟")],
    "shawahid": [("service", "What marketing service do you need?"),
                 ("business", "What is your business and target audience?"),
                 ("budget", "What is your budget range? You may say undecided."),
                 ("deadline", "What is your deadline?")]
}

def ensure_intake_tables():
    with db() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS zernio_requests(
            id BIGSERIAL PRIMARY KEY, conversation_id TEXT NOT NULL, agent TEXT NOT NULL,
            fields JSONB NOT NULL DEFAULT '{}', status TEXT NOT NULL DEFAULT 'collecting',
            pending_field TEXT, created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            UNIQUE(conversation_id,agent))""")
        c.execute("""CREATE TABLE IF NOT EXISTS zernio_request_messages(
            event_id TEXT PRIMARY KEY, request_id BIGINT NOT NULL REFERENCES zernio_requests(id),
            body TEXT NOT NULL, reply TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW())""")
        # Reversible repair of legacy greetings misclassified as intake answers.
        # Scope strictly to Afaaq intake; preserve original values and history.
        from app.afaaq_customer_reply import repair_legacy_fields, QUESTIONS
        for item in c.execute("""SELECT id,fields FROM zernio_requests WHERE agent='afaaq'
            AND status IN ('collecting','ready_for_review') ORDER BY id FOR UPDATE""").fetchall():
            fields, invalid = repair_legacy_fields(item['fields'])
            if not invalid:
                continue
            pending = next((key for key, _ in QUESTIONS if not fields.get(key)), None)
            c.execute("""UPDATE zernio_requests SET fields=%s::jsonb,pending_field=%s,
                status='collecting',updated_at=NOW() WHERE id=%s""",
                (json.dumps(fields,ensure_ascii=False),pending,item['id']))
            c.execute("""INSERT INTO zernio_request_messages(event_id,request_id,body,reply)
                VALUES(%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                ('afaaq-intake-repair-v1-' + str(item['id']),item['id'],
                 'تصحيح بيانات ترحيب قديمة: ' + json.dumps(invalid,ensure_ascii=False),
                 'ملاحظة داخلية: حُفظت القيم القديمة في السجل، وأعيد الطلب لاستكمال بياناته. لم تُرسل رسالة للعميل.'))

def explicit_updates(agent, text):
    """Only labelled customer fields are updates; prose is never a budget."""
    labels = {key: key for key, _ in FIELDS[agent]}
    labels.update({"الميزانية": "budget", "الموعد": "deadline",
                   "الخدمة": "service", "النشاط": "business", "التعديل": "revision",
                   "revision": "revision"})
    allowed = {key for key, _ in FIELDS[agent]} | {"revision"}
    pattern = r"(?im)^\s*(" + "|".join(map(re.escape, labels)) + r")\s*:\s*"
    matches = list(re.finditer(pattern, text))
    updates = {}
    for index, match in enumerate(matches):
        key = labels[match.group(1).casefold()]
        value = text[match.end():matches[index + 1].start() if index + 1 < len(matches) else len(text)].strip()
        if key in allowed and value:
            updates[key] = value[:12000]
    return updates


def next_reply(agent, fields, pending, text, selection=False):
    if agent == "afaaq":
        from app.afaaq_customer_reply import reply
        return reply(fields, pending, text, selection,
                     explicit_updates(agent, text) if not selection else {}, is_menu_request(text))
    fields = dict(fields)
    normalized = text.strip()
    control = normalized.casefold()
    status_query = control in ("status", "حالة الطلب", "متابعة", "الحالة")
    updates = explicit_updates(agent, normalized) if not selection and not status_query else {}
    if updates:
        fields.update(updates)
    elif pending and normalized and not selection and not status_query and not is_menu_request(text):
        fields[pending] = normalized[:12000]
    missing = [(key, question) for key, question in FIELDS[agent] if not fields.get(key)]
    if missing:
        key, question = missing[0]
        return fields, key, "collecting", question
    if normalized and not selection and not status_query and not pending:
        if updates:
            changes = "\n".join(key + ": " + value for key, value in updates.items())
            reply = (("تم تحديث طلبك الحالي:\n" if agent == "afaaq" else "Your existing request has been updated:\n") + changes)
        else:
            fields["latest_follow_up"] = normalized[:12000]
            reply = ("تم حفظ رسالتك الإضافية مع طلبك الحالي للمراجعة." if agent == "afaaq"
                     else "Your follow-up has been saved with your existing request for review.")
        reply += ("\nلم يتم النشر أو تأكيد دفع أو حجز. التعديلات على المواد تحتاج مراجعة."
                  if agent == "afaaq" else
                  "\nNo publishing, payment or booking has been authorized by this update. Creative revisions are recorded for review; revised materials are not yet generated.")
        return fields, None, "ready_for_review", reply
    summary = "\n".join(key + ": " + str(fields[key]) for key, _ in FIELDS[agent])
    if agent == "afaaq":
        reply = "تم حفظ تفاصيل طلبك للمراجعة:\n" + summary + "\nلم يتم تأكيد سعر أو حجز أو دفع. أي تفاصيل إضافية ترسلها ستُحفظ مع الطلب."
    else:
        reply = "Your request is saved for review:\n" + summary + "\nNo price, booking or payment has been confirmed. Further messages will be added to your request."
    return fields, None, "ready_for_review", reply

def intake_reply(c, agent, conversation_id, event_id, text, selection, message):
    if agent not in FIELDS:
        return response_body(agent)
    c.execute("""INSERT INTO zernio_requests(conversation_id,agent)
        VALUES(%s,%s) ON CONFLICT DO NOTHING""", (conversation_id,agent))
    row = c.execute("""SELECT * FROM zernio_requests WHERE conversation_id=%s
        AND agent=%s FOR UPDATE""", (conversation_id,agent)).fetchone()
    if agent == 'afaaq':
        from app.transport_intake import transport_reply
        transport = transport_reply(c, row['fields'], text, event_id, conversation_id, message)
        if transport is not None:
            fields, status, reply = transport
            c.execute("""UPDATE zernio_requests SET fields=%s::jsonb,pending_field=NULL,
                status=%s,updated_at=NOW() WHERE id=%s""", (json.dumps(fields,ensure_ascii=False),status,row['id']))
            c.execute("""INSERT INTO zernio_request_messages(event_id,request_id,body,reply)
                VALUES(%s,%s,%s,%s)""", (event_id,row['id'],text[:20000],reply))
            return {'message': reply}
    # All initial context is retained, but not incorrectly assigned to an unasked field.
    ref = ("AF-" if agent == "afaaq" else "SH-") + str(row["id"])
    references = re.findall(r"(?i)\b(?:SH|AF)-\d+\b", text)
    if any(value.upper() != ref for value in references):
        reply = ref + "\n" + ("رقم الطلب المذكور لا يطابق طلبك الحالي؛ لم يتم إجراء تعديلات."
                               if agent == "afaaq" else
                               "The request reference does not match your current request. No changes were made.")
        c.execute("""INSERT INTO zernio_request_messages(event_id,request_id,body,reply)
            VALUES(%s,%s,%s,%s)""", (event_id,row["id"],text[:20000],reply))
        return {"message": reply}
    fields, pending, status, reply = next_reply(agent, row["fields"], row["pending_field"], text, selection)
    if agent == "shawahid" and not selection and explicit_updates(agent, text).get("revision"):
        from app.material_bridge import material_reply
        reply = material_reply(c, row["id"], event_id, fields["revision"])
        if explicit_updates(agent, text).get("budget"):
            reply = "Budget updated: " + fields["budget"] + "\n\n" + reply
    if not text.strip() and not selection:
        reply = ("يرجى إرسال التفاصيل كتابةً؛ المرفقات لم تُحلّل تلقائيًا. " if agent=="afaaq"
                 else "Please send the details as text; attachments are not automatically analyzed. ") + reply
    ref = ("AF-" if agent=="afaaq" else "SH-") + str(row["id"])
    reply = ref + "\n" + reply
    c.execute("""UPDATE zernio_requests SET fields=%s::jsonb,pending_field=%s,
        status=%s,updated_at=NOW() WHERE id=%s""",
        (json.dumps(fields,ensure_ascii=False),pending,status,row["id"]))
    c.execute("""INSERT INTO zernio_request_messages(event_id,request_id,body,reply)
        VALUES(%s,%s,%s,%s)""", (event_id,row["id"],text[:20000],reply))
    return {"message":reply}

@router.get("/whatsapp-requests", response_class=HTMLResponse)
def requests_page(request: Request):
    session = get_session(request.cookies.get("gla_session"))
    if not session:
        return RedirectResponse("/login",303)
    if session.get("role") != "admin":
        return HTMLResponse("Administrator access required",status_code=403)
    ensure_intake_tables()
    agent = request.query_params.get("agent","")
    with db() as c:
        items = c.execute("""SELECT * FROM zernio_requests
            WHERE (%s='' OR agent=%s) ORDER BY updated_at DESC LIMIT 100""",(agent,agent)).fetchall()
        cards = []
        for item in items:
            messages = c.execute("""SELECT m.*,e.state FROM zernio_request_messages m
                LEFT JOIN zernio_reply_events e ON e.event_id=m.event_id
                WHERE request_id=%s ORDER BY m.created_at DESC LIMIT 50""",(item["id"],)).fetchall()
            ref = ("AF-" if item["agent"]=="afaaq" else "SH-")+str(item["id"])
            history = "".join("<details><summary>"+escape(str(m["created_at"]))+" — "+escape(m["state"] or "pending")+"</summary><pre>"+escape(m["body"])+"</pre><pre>"+escape(m["reply"])+"</pre></details>" for m in reversed(messages))
            tracking_link = f"<p><a href='/whatsapp-requests/{item['id']}/tracking'>رفع نتيجة التتبع وإرسالها للعميل</a></p>" if item['agent'] == 'afaaq' else ''
            cards.append("<section><h2>"+ref+" — "+escape(item["agent"])+"</h2><p>"+escape(item["status"])+"</p>"+tracking_link+"<pre>"+escape(json.dumps(item["fields"],ensure_ascii=False,indent=2))+"</pre>"+history+"</section>")
    return HTMLResponse('<!doctype html><html lang="ar" dir="rtl"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>طلبات واتساب</title><style>body{font:17px Tahoma;background:#0b2031;color:#fff;padding:24px}a{color:#ffd978;margin:12px}section{padding:20px;border:1px solid #496071;border-radius:12px;margin:16px 0}pre{white-space:pre-wrap;overflow-wrap:anywhere}details{padding:8px}</style><h1>طلبات واتساب — شواهد وآفاق</h1><p>جمع متطلبات ومراجعة فقط؛ لا تأكيد دفع أو تنفيذ تجاري. آخر 100 طلب و50 رسالة لكل طلب.</p><nav><a href="/dashboard">الرئيسية</a><a href="?agent=shawahid">شواهد</a><a href="?agent=afaaq">آفاق</a><a href="/whatsapp-requests">الجميع</a></nav>'+("".join(cards) or "<p>لا توجد طلبات بعد. تُسجل الرسائل الجديدة بعد تفعيل هذه النسخة.</p>")+"</html>",headers={"Cache-Control":"no-store"})

@router.get("/api/shawahid/intake-feed")
def intake_feed(request: Request):
    import time
    stamp = request.headers.get("x-intake-time", "")
    signature = request.headers.get("x-intake-signature", "")
    after = request.query_params.get("after", "0")
    secret = os.getenv("SHAWAHID_INTAKE_SECRET", "")
    try:
        fresh = abs(time.time() - int(stamp)) <= 120
        cursor = max(0, int(after))
    except ValueError:
        return JSONResponse({"error":"Invalid request"},status_code=401)
    signed = ("shawahid-intake-v1:" + stamp + ":" + str(cursor)).encode()
    if not fresh or not valid_signature(signed, signature, secret):
        return JSONResponse({"error":"Invalid signature"},status_code=401)
    ensure_intake_tables()
    with db() as c:
        rows = c.execute("SELECT id,fields,status,updated_at FROM zernio_requests WHERE agent='shawahid' AND id>%s ORDER BY id LIMIT 100",(cursor,)).fetchall()
    return JSONResponse({"requests":[{"id":r["id"],"fields":r["fields"],"status":r["status"],"updatedAt":str(r["updated_at"])} for r in rows]},headers={"Cache-Control":"no-store"})

from app.material_bridge import router as material_router
router.include_router(material_router)

from app.manual_tracking import router as tracking_router
router.include_router(tracking_router)
