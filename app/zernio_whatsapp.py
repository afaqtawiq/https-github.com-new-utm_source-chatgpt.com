"""Transport WhatsApp adapter. Provider acceptance is not delivery confirmation."""
import asyncio
import inspect
import logging
import math
import os
import re
import time
import uuid
from contextlib import AsyncExitStack, asynccontextmanager, contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime
from html import escape
from urllib.parse import quote, parse_qs

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

BASE = 'https://zernio.com/api/v1'
router = APIRouter()
logger = logging.getLogger(__name__)
_READ_ATTEMPTS = 3
_READ_BUDGET_SECONDS = 90
_BATCH_WAIT_BUDGET_SECONDS = 180
_BATCH_BUDGET_SECONDS = 300
_CACHE_SECONDS = 30
_sleep = asyncio.sleep
_monotonic = time.monotonic
_wall_time = time.time
_batch = ContextVar('zernio_transport_batch', default=None)
_dispatch_guard = ContextVar('zernio_dispatch_guard', default=None)
_manual_dispatch = ContextVar('zernio_manual_dispatch', default=False)
_automation_origin = ContextVar('zernio_automation_origin', default=None)
# Installed by bootstrap; standalone adapter tests do not require a database.
automation_snapshot = None
automation_guard = None


@contextmanager
def manual_dispatch():
    """Only for reviewed sends after the existing permission/MFA guard."""
    token = _manual_dispatch.set(True)
    try:
        yield
    finally:
        _manual_dispatch.reset(token)


@contextmanager
def automation_origin(account, recipient, generation):
    token = _automation_origin.set((account, phone(recipient), generation))
    try:
        yield
    finally:
        _automation_origin.reset(token)


async def automated_snapshot(account, target):
    if _manual_dispatch.get() or automation_snapshot is None or _internal_recipient(target):
        return None
    state = await automation_snapshot(account, target)
    origin = _automation_origin.get()
    if origin and origin[:2] == (account, target):
        state = {**state, 'generation': origin[2]}
    return state


@asynccontextmanager
async def automated_send(account, cid, target, snapshot):
    # 10 Dec 2026: the owner's own chat kept a stale «owner took over» pause, so every alert to him was refused
    # («الرد الآلي موقوف لهذه المحادثة») even after #446. A pause protects a customer; it never applies to the owner.
    if _manual_dispatch.get() or automation_guard is None or _internal_recipient(target):
        yield
    else:
        async with automation_guard(account, cid, target, snapshot):
            yield



class WhatsAppBlocked(RuntimeError):
    """A preflight or explicit rejection proves no message was accepted."""


class WhatsAppPreflightBlocked(WhatsAppBlocked):
    """A read/rate gate failed before the send POST was attempted."""

    def __init__(self, diagnostic, *, retryable):
        super().__init__('تعذر التحقق من إعداد واتساب لدى Zernio؛ لم تُرسل الرسالة')
        self.diagnostic = dict(diagnostic)
        self.retryable = bool(retryable)


class WhatsAppSendUncertain(RuntimeError):
    """The POST happened, but its response did not prove provider acceptance."""

    def __init__(self, http_status):
        super().__init__('نتيجة إرسال واتساب غير مؤكدة؛ راجع المزود قبل إعادة المحاولة')
        self.http_status = http_status


class WhatsAppDocumentSendUncertain(WhatsAppSendUncertain):
    """A document POST was attempted; durable callers must freeze, never retry."""

    def __init__(self, http_status, reason='uncertain', *, provider_ids=(), public_attachment_url_present=False):
        if reason not in ('uncertain', 'invalid_receipt', 'receipt_mismatch', 'contradictory_response'):
            raise ValueError('Invalid document outcome category')
        super().__init__(http_status)
        self.reason = reason
        self.provider_ids = list(provider_ids)
        self.public_attachment_url_present = bool(public_attachment_url_present)


class _TransportState:
    def __init__(self, *, cache=False):
        self.account = account_id()
        self.cache_enabled = cache
        self.cache = {}
        self.windows = {}
        self.auth_error = None
        self.lock = asyncio.Lock()
        self.not_before = 0
        self.wait_spent = 0
        self.deadline = _monotonic() + _BATCH_BUDGET_SECONDS
        self.rate_hints = {}
        self.stack = AsyncExitStack()
        self.client = None

    async def get_client(self):
        async with self.lock:
            if self.client is None:
                self.client = await self.stack.enter_async_context(client())
                self.client._afaaq_whatsapp_state = self
        return self.client


@asynccontextmanager
async def transport_batch():
    """Share a lazy client and short account-scoped read cache within one batch."""
    existing = _batch.get()
    if existing is not None:
        _check_account(existing, '/accounts')
        yield existing
        return
    state = _TransportState(cache=True)
    token = _batch.set(state)
    try:
        async with state.stack:
            yield state
    finally:
        _batch.reset(token)


@contextmanager
def dispatch_guard(callback):
    """Run a caller's ownership/stop check immediately before the only send POST."""
    token = _dispatch_guard.set(callback)
    try:
        yield
    finally:
        _dispatch_guard.reset(token)


def _state_for(c):
    state = getattr(c, '_afaaq_whatsapp_state', None)
    if state is None:
        state = _TransportState()
        c._afaaq_whatsapp_state = state
    return state


def _endpoint(path):
    if path == '/accounts': return 'accounts'
    if path == '/whatsapp/templates': return 'templates'
    if path == '/inbox/conversations': return 'conversations'
    if path.startswith('/inbox/conversations/') and path.endswith('/messages'):
        return 'conversation_messages'
    return 'other'


def _diagnostic(path, category, *, retryable, status=None, attempt=0, hints=None):
    # Strictly allowlisted categories and numeric headers; never URLs, IDs, bodies,
    # request/exception text, recipient data, or credentials in logs or persistence.
    return {'phase': 'preflight', 'endpoint': _endpoint(path), 'http_status': status,
            'error_category': category, 'attempts': attempt, 'retryable': bool(retryable), **(hints or {})}


def _blocked(path, category, *, retryable, status=None, attempt=0, hints=None):
    diagnostic = _diagnostic(path, category, retryable=retryable, status=status, attempt=attempt, hints=hints)
    logger.warning('Zernio WhatsApp preflight blocked: %s', diagnostic)
    return WhatsAppPreflightBlocked(diagnostic, retryable=retryable)


def _number(value):
    try:
        value = float(value)
        return value if math.isfinite(value) and value >= 0 else None
    except (ValueError, TypeError, OverflowError):
        return None


def _observe_rate(state, response):
    """Honor documented Zernio headers on GET and POST, without parsing bodies."""
    # https://docs.zernio.com/guides/rate-limits (Reset is Unix seconds).
    now, hints = _wall_time(), {}
    for header, key in (('X-RateLimit-Limit', 'rate_limit'),
                        ('X-RateLimit-Remaining', 'rate_remaining'),
                        ('X-RateLimit-Reset', 'rate_reset_unix')):
        value = _number(response.headers.get(header))
        if value is not None: hints[key] = value
    retry = response.headers.get('Retry-After')
    delay = _number(retry)
    if delay is None and retry:
        try:
            delay = max(0, parsedate_to_datetime(retry).timestamp() - now)
        except (ValueError, TypeError, OverflowError):
            pass
    if delay is not None: hints['retry_after_seconds'] = delay
    if hints.get('rate_remaining') == 0:
        reset_delay = (max(0, hints['rate_reset_unix'] - now) if 'rate_reset_unix' in hints
                       else delay if delay is not None else 60)
        delay = max(delay or 0, reset_delay)
    if delay is not None:
        state.not_before = max(state.not_before, _monotonic() + delay)
    state.rate_hints = hints
    return hints


def _check_account(state, path):
    if state.account != account_id():
        raise _blocked(path, 'account_changed', retryable=False)
    if state.auth_error is not None:
        raise WhatsAppPreflightBlocked(state.auth_error, retryable=False)


def _check_window(state, path, target, cid, proof):
    if cid is None:
        return
    if (not proof or proof[:3] != (state.account, target, str(cid))
            or not timedelta(0) <= datetime.now(timezone.utc) - proof[3] < timedelta(hours=23, minutes=55)):
        raise _blocked(path, 'conversation_window_expired', retryable=False)


def _check_deadline(state, path, deadline, *, attempt=0, status=None):
    if _monotonic() >= min(deadline, state.deadline):
        raise _blocked(path, 'batch_budget_exhausted' if _monotonic() >= state.deadline else 'read_budget_exhausted',
                       retryable=True, status=status, attempt=attempt, hints=state.rate_hints)


async def _wait_ready(state, path, deadline, *, attempt=0, backoff=0, status=None):
    _check_account(state, path)
    _check_deadline(state, path, deadline, attempt=attempt, status=status)
    deadline = min(deadline, state.deadline)
    delay = max(0, state.not_before - _monotonic(), backoff)
    remaining = deadline - _monotonic()
    if delay >= remaining:
        raise _blocked(path, 'rate_wait_exceeds_budget' if delay else 'read_budget_exhausted',
                       retryable=True, status=status, attempt=attempt, hints=state.rate_hints)
    if state.wait_spent + delay > _BATCH_WAIT_BUDGET_SECONDS:
        raise _blocked(path, 'batch_wait_exceeds_budget', retryable=True,
                       status=status, attempt=attempt, hints=state.rate_hints)
    if delay:
        state.wait_spent += delay
        await _sleep(delay)
    _check_deadline(state, path, deadline, attempt=attempt, status=status)
    _check_account(state, path)


def account_id():
    return os.getenv('ZERNIO_WHATSAPP_ACCOUNT_ID', '') or os.getenv('WHATSAPP_COMMAND_ACCOUNT_ID', '')


def configured():
    return bool(os.getenv('ZERNIO_API_KEY') and account_id() and os.getenv('ZERNIO_WEBHOOK_SECRET'))


def phone(value):
    value = re.sub(r'[ ()+-]', '', str(value or ''))
    return value if re.fullmatch(r'[1-9][0-9]{8,14}', value) else ''


async def read(client, path, params=None):
    state = _state_for(client)
    deadline = min(_monotonic() + _READ_BUDGET_SECONDS, state.deadline)
    key = (state.account, path, tuple(sorted((params or {}).items())))
    cacheable = state.cache_enabled and path in ('/accounts', '/whatsapp/templates', '/inbox/conversations')
    async with state.lock:
        _check_account(state, path)
        cached = state.cache.get(key) if cacheable else None
        if cached and cached[0] > _monotonic():
            return cached[1]
        status, backoff = None, 0
        for attempt in range(1, _READ_ATTEMPTS + 1):
            await _wait_ready(state, path, deadline, attempt=attempt - 1, backoff=backoff, status=status)
            status, hints = None, {}
            try:
                response = await asyncio.wait_for(client.get(BASE + path, params=params),
                                                 timeout=deadline - _monotonic())
                status = response.status_code
                hints = _observe_rate(state, response)
                response.raise_for_status()
                payload = response.json()
                if not isinstance(payload, dict):
                    raise ValueError('Expected a JSON object')
            except httpx.HTTPStatusError:
                category = ('authentication' if status in (401, 403) else 'rate_limited' if status == 429
                            else 'server_error' if status >= 500 else 'http_error')
                retryable = status == 429 or 500 <= status < 600
            except (httpx.TimeoutException, asyncio.TimeoutError):
                category, retryable = 'timeout', True
            except httpx.RequestError:
                category, retryable = 'network_error', True
            except ValueError:
                category, retryable = 'invalid_json', True
            else:
                if cacheable:
                    state.cache[key] = (_monotonic() + _CACHE_SECONDS, payload)
                return payload
            diagnostic = _diagnostic(path, category, retryable=retryable, status=status, attempt=attempt, hints=hints)
            logger.warning('Zernio WhatsApp GET failed: %s', diagnostic)
            if category == 'authentication':
                # An account/template cache cannot override a later failed auth
                # check. Stop every subsequent recipient in this batch before IO.
                state.cache.clear()
                state.windows.clear()
                state.auth_error = diagnostic
            if not retryable or attempt == _READ_ATTEMPTS:
                raise WhatsAppPreflightBlocked(diagnostic, retryable=retryable) from None
            backoff = 2 ** (attempt - 1)


def client():
    if not configured():
        raise WhatsAppBlocked('إعداد حساب واتساب في Zernio غير مكتمل؛ لم تُرسل الرسالة')
    return httpx.AsyncClient(timeout=20, headers={'Authorization': 'Bearer ' + os.environ['ZERNIO_API_KEY']})


_ACCOUNT_OK = {}
_TEMPLATES = {}


def _ttl(name, default):
    try:
        return max(0, int(os.getenv(name, default)))
    except ValueError:
        return default


async def validate_account(c):
    # A successful check is reused briefly: every send used to call /accounts, which hit Zernio's
    # 60 requests/minute limit (429) and dropped replies (24 Nov 2026). Failures are never cached.
    import time as _time
    key = account_id()
    if _ttl('ZERNIO_ACCOUNT_CACHE_SECONDS', 0) and _ACCOUNT_OK.get(key, 0) > _time.monotonic():
        return
    accounts = (await read(c, '/accounts')).get('accounts', [])
    if not any(a.get('_id') == account_id() and a.get('platform') == 'whatsapp'
               and a.get('isActive') is True for a in accounts):
        _ACCOUNT_OK.pop(key, None)
        raise WhatsAppBlocked('حساب الإرسال المحدد ليس حساب واتساب نشطًا؛ لم تُرسل الرسالة')
    _ACCOUNT_OK[key] = _time.monotonic() + _ttl('ZERNIO_ACCOUNT_CACHE_SECONDS', 0)


async def templates(c):
    import time as _time
    key = account_id()
    hit = _TEMPLATES.get(key)
    if hit and hit[0] > _time.monotonic() and _ttl('ZERNIO_TEMPLATES_CACHE_SECONDS', 0):
        return hit[1]
    found = (await read(c, '/whatsapp/templates', {'accountId': account_id()})).get('templates', [])
    ttl = _ttl('ZERNIO_TEMPLATES_CACHE_SECONDS', 0)
    if ttl:
        _TEMPLATES[key] = (_time.monotonic() + ttl, found)
    return found


def required_templates():
    from app.transport_owner import OWNER_INQUIRY_TEMPLATE, inquiry, legacy_v2_inquiry, short_inquiry
    from app.transport_test import DISCLAIMER
    return [
        {'name': OWNER_INQUIRY_TEMPLATE, 'language': 'ar', 'category': 'MARKETING',
         'components': [{'type': 'body', 'text': inquiry('{{1}}', '{{2}}'),
                         'example': {'body_text': [['جدة', 'دبي']]}}]},
        {'name': 'afaaq_transport_owner_inquiry_v3_ar', 'language': 'ar', 'category': 'MARKETING',
         'components': [{'type': 'body', 'text': short_inquiry('{{1}}', '{{2}}'),
                         'example': {'body_text': [['جدة', 'الشارقة']]}}]},
        {'name': 'afaaq_transport_test_owner_inquiry_v1_ar', 'language': 'ar', 'category': 'MARKETING',
         'components': [{'type': 'body', 'text': DISCLAIMER + '\n' + short_inquiry('{{1}}', '{{2}}'),
                         'example': {'body_text': [['جدة', 'الشارقة']]}}]},
        {'name': 'afaaq_transport_owner_inquiry_v2_ar', 'language': 'ar', 'category': 'MARKETING',
         'components': [{'type': 'body', 'text': legacy_v2_inquiry('{{1}}', '{{2}}'),
                         'example': {'body_text': [['رابغ', 'دبي']]}}]},
        {'name': 'afaaq_transport_driver_offer_v1_ar', 'language': 'ar', 'category': 'MARKETING',
         'components': [{'type': 'body', 'text': 'عرض حمولة من آفاق طويق — {{1}}\nالمسار: {{2}} → {{3}}\nالوزن: {{4}} طن\nسعر السائق: {{5}} ريال\nالتنزيل: {{6}}\nالدفع: {{7}}\nللرغبة اكتب: موافق {{1}}\nشكرًا لتعاونك.',
                         'example': {'body_text': [['NQ-19', 'رابغ', 'دبي', '20', '1,850.00', 'دبي', 'عند التسليم']]}}]},
    ]


def template_parameters(template, message):
    """Match the entire reviewed message; never substitute a different offer."""
    parts = template.get('components') or []
    if not parts or any(p.get('type', '').upper() not in ('BODY', 'FOOTER') for p in parts):
        return None
    text = '\n'.join(p.get('text', '') for p in parts)
    text = ' '.join(text.split())
    seen, pattern, offset = [], '', 0
    for m in re.finditer(r'\{\{([1-9][0-9]*)\}\}', text):
        index = m.group(1)
        pattern += re.escape(text[offset:m.start()])
        if index in seen:
            pattern += '(?P=p' + index + ')'
        else:
            if int(index) != len(seen) + 1:
                return None
            seen.append(index)
            pattern += '(?P<p' + index + '>.+?)'
        offset = m.end()
    pattern += re.escape(text[offset:])
    match = re.fullmatch(pattern, ' '.join(message.split()))
    return [match.group('p' + i) for i in seen] if match else None


def _human_outgoing(messages, now, hours=12):
    """The newest outgoing message a person sent (sentVia other than api) within `hours`, or None."""
    import os as _os
    if _os.getenv('OWNER_TOUCH_PAUSE', '1') != '1':
        return None
    for msg in messages or []:
        if not isinstance(msg, dict) or msg.get('direction') != 'outgoing':
            continue
        meta = msg.get('metadata') if isinstance(msg.get('metadata'), dict) else {}
        via = str(msg.get('sentVia') or meta.get('sentVia') or '').strip().lower()
        if str(meta.get('source') or '').lower() == 'whatsapp_business_app':
            via = 'whatsapp_business_app'  # typed on the phone (seen 8 Dec 2026: sentVia null, metadata.source set)
        if not via or via == 'api':
            continue
        try:
            at = datetime.fromisoformat(str(msg.get('sentAt') or msg.get('createdAt')).replace('Z', '+00:00'))
        except ValueError:
            continue
        if timedelta(0) <= now - at < timedelta(hours=hours):
            return {'id': str(msg.get('id')), 'via': via}
    return None


def _internal_recipient(target):
    """The owner's own number (WHATSAPP_COMMAND_OWNER). Staff messages typed in his chat from the office/WhatsApp Web
    are not a customer takeover: seen 9 Dec 2026, ~30 owner alerts blocked by the 12-hour pause and sent by email."""
    owner = re.sub(r'\D', '', os.getenv('WHATSAPP_COMMAND_OWNER', ''))[-9:]
    return bool(owner) and len(owner) == 9 and re.sub(r'\D', '', str(target or ''))[-9:] == owner


async def open_conversation(c, target):
    cursor, visited = None, set()
    for _ in range(50):
        params = {'accountId': account_id(), 'platform': 'whatsapp', 'limit': 100}
        if cursor: params['cursor'] = cursor
        payload = await read(c, '/inbox/conversations', params)
        if (payload.get('meta') or {}).get('accountsFailed'):
            raise WhatsAppBlocked('تعذر التحقق من محادثات حساب واتساب؛ لم تُرسل الرسالة')
        for row in payload.get('data', []):
            if (row.get('accountId') == account_id() and row.get('platform') == 'whatsapp'
                    and not row.get('isGroup') and phone(row.get('participantId')) == target):
                cid = row.get('id')
                messages = await read(c, '/inbox/conversations/' + quote(str(cid), safe='') + '/messages',
                                      {'accountId': account_id(), 'sortOrder': 'desc', 'limit': 100})
                now = datetime.now(timezone.utc)
                human = None if (_manual_dispatch.get() or _internal_recipient(target)) else _human_outgoing(messages.get('messages', []), now)
                if human is not None:
                    # Owner, 8 Dec 2026: «قلنا لك في حالة تدخلنا أوقف الوكيل». A person wrote to this contact from the
                    # WhatsApp Business app or the inbox in the last 12 hours: no automated message goes out.
                    try:
                        from app import owner_touch
                        asyncio.get_running_loop().create_task(owner_touch.step_back(str(cid), target, human))
                    except Exception as exc:
                        print('OWNER_TOUCH_SCHEDULE', type(exc).__name__, flush=True)
                    raise WhatsAppBlocked('المدير يتواصل مع هذا العميل بنفسه؛ أوقفت الرد الآلي معه ولم تُرسل الرسالة')
                for msg in messages.get('messages', []):
                    if (not isinstance(msg, dict)
                            or msg.get('accountId', account_id()) != account_id()
                            or msg.get('conversationId', cid) != cid
                            or msg.get('platform', 'whatsapp') != 'whatsapp'):
                        raise WhatsAppBlocked('هوية رسالة نافذة المحادثة غير مطابقة؛ لم تُرسل الرسالة')
                    if msg.get('direction') != 'incoming' or phone(msg.get('senderId')) != target:
                        continue
                    try:
                        at = datetime.fromisoformat(msg['createdAt'].replace('Z', '+00:00'))
                        if timedelta(0) <= now - at < timedelta(hours=23, minutes=55):
                            _state_for(c).windows[(target, str(cid))] = (account_id(), target, str(cid), at)
                            return cid
                    except (KeyError, ValueError, TypeError):
                        continue
                return None
        pagination = payload.get('pagination') or {}
        if not pagination.get('hasMore'): return None
        cursor = pagination.get('nextCursor')
        if not cursor or cursor in visited: break
        visited.add(cursor)
    raise WhatsAppBlocked('تعذر إكمال التحقق من المحادثة؛ لم تُرسل الرسالة')


async def send(recipient, message, *, template_prefix='afaaq_transport_', expected_account=None, expected_conversation=None, idempotency_key=None):
    if template_prefix not in ('afaaq_transport_', 'afaaq_marketing_'):
        raise WhatsAppBlocked('نوع قالب الإرسال غير مسموح')
    if idempotency_key is not None and not re.fullmatch(r'wa-agent-[0-9a-f]{64}', idempotency_key):
        raise WhatsAppBlocked('معرف محاولة الإرسال غير صالح')
    target = phone(recipient)
    if not target or not message.strip():
        raise WhatsAppBlocked('رقم المستلم أو نص الرسالة غير صالح')
    if expected_account is not None and expected_account != account_id():
        raise WhatsAppBlocked('تغير حساب واتساب؛ لم تُرسل الرسالة')
    takeover = await automated_snapshot(account_id(), target)
    async with transport_batch() as batch:
        c = await batch.get_client()
        await validate_account(c)
        cid = await open_conversation(c, target)
        if expected_conversation is not None and (not cid or str(cid) != expected_conversation):
            raise WhatsAppBlocked('المحادثة تغيرت أو نافذة الرد مغلقة؛ لم تُرسل الرسالة')
        proof = batch.windows.get((target, str(cid)))
        body = {'accountId': account_id()}
        if cid:
            path = '/inbox/conversations/' + quote(cid, safe='') + '/messages'
            body['message'] = message
        else:
            options = await templates(c)
            selected = None
            # A real-owner inquiry must use the current v4 schema. A broad
            # approved placeholder must never swallow its fixed questions/footer.
            from app.transport_owner import OWNER_INQUIRY_TEMPLATE, inquiry
            owner_body = inquiry('{{1}}', '{{2}}')
            owner_spec = {'components': [{'type': 'BODY', 'text': owner_body}]}
            owner_params = template_parameters(owner_spec, message) if template_prefix == 'afaaq_transport_' else None
            for template in options:
                if not template.get('name', '').startswith(template_prefix) or template.get('language') != 'ar':
                    continue
                if owner_params is not None:
                    components = template.get('components') or []
                    if (template.get('name') != OWNER_INQUIRY_TEMPLATE
                            or len(components) != 1
                            or components[0].get('type', '').upper() != 'BODY'
                            or components[0].get('text') != owner_body):
                        continue
                    params = owner_params
                else:
                    params = template_parameters(template, message)
                if params is not None and template.get('status') == 'APPROVED':
                    selected = (template, params)
                    break
            if selected is None:
                raise WhatsAppBlocked('لا توجد نافذة محادثة مفتوحة ولا قالب معتمد مطابق للرسالة؛ راجع اعتماد Meta في صفحة قناة واتساب. لم تُرسل الرسالة')
            template, params = selected
            path = '/inbox/conversations'
            body.update(participantId=target, templateName=template['name'], templateLanguage='ar', templateParams=params)
        # The rate gate and optional caller guard are still BEFORE the sending
        # boundary. No automatic retry after that boundary, even with idempotency.
        async with batch.lock:
            deadline = min(_monotonic() + _READ_BUDGET_SECONDS, batch.deadline)
            await _wait_ready(batch, path, deadline)
            _check_window(batch, path, target, cid, proof)
            guard = _dispatch_guard.get()
            if guard is not None:
                result = guard()
                if inspect.isawaitable(result):
                    await result
            # A guard can itself await; never let that extend a freeform window.
            _check_deadline(batch, path, deadline)
            _check_account(batch, path)
            _check_window(batch, path, target, cid, proof)
            async with automated_send(batch.account, cid, target, takeover):
                if guard is not None and automation_guard is not None and not _manual_dispatch.get():
                    checked = guard()
                    if inspect.isawaitable(checked):
                        await checked
                _check_account(batch, path)
                _check_window(batch, path, target, cid, proof)
                response = await c.post(BASE + path, json=body, headers={'Idempotency-Key': idempotency_key or 'afaaq-' + uuid.uuid4().hex})
            _observe_rate(batch, response)
        if 400 <= response.status_code < 500 and response.status_code not in (408, 409):
            error = WhatsAppBlocked('رفض مزود واتساب الإرسال (HTTP ' + str(response.status_code) + ')؛ راجع القالب وصلاحية الحساب')
            error.http_status = response.status_code
            raise error
        try:
            response.raise_for_status()
        except httpx.HTTPStatusError as error:
            error.http_status = response.status_code
            raise
        try:
            data = response.json()
        except ValueError:
            raise WhatsAppSendUncertain(response.status_code) from None
        receipt = data.get('data') if isinstance(data, dict) else None
        mid = receipt.get('messageId') if isinstance(receipt, dict) else None
        if (not isinstance(data, dict) or data.get('success') is not True or not isinstance(mid, str)
                or not mid.strip() or receipt.get('partialFailure')):
            raise WhatsAppSendUncertain(response.status_code)
        return {'provider': 'zernio', 'messages': [{'id': mid}], 'conversation_id': receipt.get('conversationId'),
                'http_status': response.status_code, 'account_id': batch.account}


MAX_DOCUMENT_BYTES = 20 * 1024 * 1024


def _document_receipt_ids(receipt):
    def valid(value):
        return (isinstance(value, str) and len(value) <= 1024 and '://' not in value
                and not value.lower().startswith(('http:', 'https:', 'ftp:', 'file:', 'data:', 'mailto:', 'www.', '/'))
                and re.fullmatch(r'[A-Za-z0-9_.:+/=\-]+', value) is not None)
    mid = receipt.get('messageId')
    ids = receipt.get('messageIds', [mid])
    if (not valid(mid) or not isinstance(ids, list) or not 1 <= len(ids) <= 5
            or not all(valid(value) for value in ids) or ids[0] != mid or len(set(ids)) != len(ids)):
        return None
    return ids


async def send_document(recipient, content, filename, caption='', *, expected_account,
                        expected_conversation, idempotency_key):
    """One direct multipart PDF POST. Partial/warning results are frozen outcomes."""
    import unicodedata
    target = phone(recipient)
    if (not target or not isinstance(expected_account, str) or not expected_account
            or expected_account != account_id() or not isinstance(expected_conversation, str)
            or not expected_conversation or len(expected_conversation) > 255
            or expected_conversation in ('.', '..')
            or any(ord(char) < 32 or ord(char) == 127 for char in expected_conversation)):
        raise WhatsAppBlocked('هوية المستلم أو الحساب أو المحادثة غير صالحة؛ لم يُرسل الملف')
    if not isinstance(idempotency_key, str) or not re.fullmatch(r'wa-document-[0-9a-f]{64}', idempotency_key):
        raise WhatsAppBlocked('معرف محاولة إرسال الملف غير صالح')
    if not isinstance(content, bytes) or not content.startswith(b'%PDF-') or len(content) > MAX_DOCUMENT_BYTES:
        raise WhatsAppBlocked('يلزم ملف PDF ضمن حد 20 ميجابايت؛ لم يُرسل الملف')
    if (not isinstance(filename, str) or not 4 < len(filename) <= 180
            or len(filename.encode('utf-8', errors='replace')) > 255
            or filename != filename.strip() or not filename.lower().endswith('.pdf')
            or any(char in '/\\' or unicodedata.category(char).startswith('C') for char in filename)):
        raise WhatsAppBlocked('اسم ملف PDF غير صالح؛ لم يُرسل الملف')
    if not isinstance(caption, str) or len(caption) > 1024:
        raise WhatsAppBlocked('وصف الملف غير صالح؛ لم يُرسل الملف')
    if _dispatch_guard.get() is None:
        raise WhatsAppBlocked('يلزم التحقق من صلاحية إرسال الملف قبل المحاولة')
    takeover = await automated_snapshot(expected_account, target)
    from app.whatsapp_inbox import validate_pdf_locally
    from starlette.concurrency import run_in_threadpool
    try:
        await run_in_threadpool(validate_pdf_locally, content)
    except (HTTPException, ValueError, OSError):
        raise WhatsAppBlocked('تعذر التحقق المحلي من ملف PDF؛ لم يُرسل الملف') from None
    return await _post_attachment(target, content, filename, 'application/pdf', caption, expected_account,
                                  expected_conversation, idempotency_key, takeover)


def validate_xlsx_locally(content):
    """Noura generated plain OOXML only: no external relationships, macro payloads, or zip expansion bombs."""
    import io
    import zipfile
    import re as _re
    if not isinstance(content,bytes) or not content.startswith(b'PK\x03\x04') or len(content)>MAX_DOCUMENT_BYTES:
        raise ValueError('invalid XLSX bytes')
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            items=archive.infolist()
            names=[item.filename for item in items]
            if (len(items)>1000 or len(set(names))!=len(names) or sum(i.file_size for i in items)>64*1024*1024
                    or not {'[Content_Types].xml','xl/workbook.xml'}.issubset(names)
                    or not any(_re.fullmatch(r'xl/worksheets/sheet[1-9]\d*\.xml',n) for n in names)):
                raise ValueError('invalid XLSX structure')
            for item in items:
                name=item.filename
                if (name.startswith(('/', '\\')) or '\\' in name or '..' in name.split('/') or item.flag_bits&1
                        or name.lower().endswith(('.bin','.exe','.dll','.vbs','.js')) or name.startswith(('xl/externalLinks/','xl/embeddings/'))):
                    raise ValueError('unsafe XLSX content')
                if name.endswith('.rels') and b'TargetMode="External"' in archive.read(item):
                    raise ValueError('external XLSX relationship')
        from openpyxl import load_workbook
        wb=load_workbook(io.BytesIO(content),read_only=True,keep_links=False)
        try:
            if not wb.sheetnames:
                raise ValueError('empty workbook')
        finally:
            wb.close()
    except (zipfile.BadZipFile,KeyError,OSError) as exc:
        raise ValueError('invalid XLSX document') from exc


async def send_spreadsheet(recipient,content,filename,caption='',*,expected_account,expected_conversation,idempotency_key):
    """Direct multipart XLSX transport with the same recipient, window and receipt checks as PDF."""
    import unicodedata
    target=phone(recipient)
    if (not target or not isinstance(expected_account,str) or not expected_account or expected_account!=account_id()
            or not isinstance(expected_conversation,str) or not expected_conversation or len(expected_conversation)>255
            or expected_conversation in ('.','..') or any(ord(ch)<32 or ord(ch)==127 for ch in expected_conversation)):
        raise WhatsAppBlocked('هوية المستلم أو الحساب أو المحادثة غير صالحة؛ لم يُرسل الملف')
    if not isinstance(idempotency_key,str) or not re.fullmatch(r'wa-document-[0-9a-f]{64}',idempotency_key):
        raise WhatsAppBlocked('معرف محاولة إرسال الملف غير صالح')
    if (not isinstance(filename,str) or not 5<len(filename)<=180 or len(filename.encode('utf-8',errors='replace'))>255
            or filename!=filename.strip() or not filename.lower().endswith('.xlsx')
            or any(ch in '/\\' or unicodedata.category(ch).startswith('C') for ch in filename)):
        raise WhatsAppBlocked('اسم ملف Excel غير صالح؛ لم يُرسل الملف')
    if not isinstance(caption,str) or len(caption)>1024 or _dispatch_guard.get() is None:
        raise WhatsAppBlocked('صلاحية إرسال Excel أو الوصف غير صالح')
    takeover=await automated_snapshot(expected_account,target)
    from starlette.concurrency import run_in_threadpool
    try:
        await run_in_threadpool(validate_xlsx_locally,content)
    except Exception:
        raise WhatsAppBlocked('تعذر التحقق المحلي من ملف Excel؛ لم يُرسل الملف') from None
    return await _post_attachment(target,content,filename,'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        caption,expected_account,expected_conversation,idempotency_key,takeover)


async def _post_attachment(target, content, filename, mime, caption, expected_account, expected_conversation,
                           idempotency_key, takeover):
    async with transport_batch() as batch:
        # Parsing awaited in a worker: never adopt an account changed while the
        # reviewed bytes were being checked, including an existing batch scope.
        if batch.account != expected_account or account_id() != expected_account:
            raise WhatsAppBlocked('تغير حساب واتساب أثناء مراجعة الملف؛ لم يُرسل الملف')
        c = await batch.get_client()
        await validate_account(c)
        cid = await open_conversation(c, target)
        if not cid or str(cid) != expected_conversation:
            raise WhatsAppBlocked('المحادثة تغيرت أو نافذة الرد مغلقة؛ لم يُرسل الملف')
        path = '/inbox/conversations/' + quote(expected_conversation, safe='') + '/messages'
        proof = batch.windows.get((target, str(cid)))
        async with batch.lock:
            deadline = min(_monotonic() + _READ_BUDGET_SECONDS, batch.deadline)
            await _wait_ready(batch, path, deadline)
            _check_window(batch, path, target, cid, proof)
            guard = _dispatch_guard.get()
            if guard is None:
                raise WhatsAppBlocked('صلاحية إرسال الملف لم تعد متاحة؛ لم يُرسل الملف')
            checked = guard()
            if inspect.isawaitable(checked):
                await checked
            _check_deadline(batch, path, deadline)
            _check_account(batch, path)
            _check_window(batch, path, target, cid, proof)
            # Caller has durably reserved this key and marked its exact reviewed
            # document as sending. No retry exists beyond this boundary.
            try:
                async with automated_send(batch.account, cid, target, takeover):
                    if automation_guard is not None and not _manual_dispatch.get():
                        checked = guard()
                        if inspect.isawaitable(checked):
                            await checked
                    _check_account(batch, path)
                    _check_window(batch, path, target, cid, proof)
                    response = await c.post(BASE + path,
                        data={'accountId': batch.account, 'message': caption},
                        files={'attachment': (filename, content, mime)},
                        headers={'Idempotency-Key': idempotency_key}, follow_redirects=False)
            except (httpx.HTTPError, TimeoutError, asyncio.CancelledError):
                raise WhatsAppDocumentSendUncertain(None) from None
            _observe_rate(batch, response)
        status = response.status_code
        try:
            data = response.json()
        except ValueError:
            data = None
        receipt = data.get('data') if isinstance(data, dict) else None
        provider_ids = _document_receipt_ids(receipt) if isinstance(receipt, dict) else None
        attachments = receipt.get('attachments', []) if isinstance(receipt, dict) else []
        public_url = (isinstance(attachments, list) and any(isinstance(item, dict)
            and isinstance(item.get('url'), str) and bool(item['url']) for item in attachments))
        acceptance_evidence = ((isinstance(data, dict) and data.get('success') is True)
            or (isinstance(receipt, dict) and any(receipt.get(key) is not None
                for key in ('messageId', 'messageIds', 'partialFailure'))) or public_url)
        if 400 <= status < 500 and status not in (408, 409) and not acceptance_evidence:
            error = WhatsAppBlocked('رفض مزود واتساب إرسال الملف (HTTP ' + str(status) + ')')
            error.http_status = status
            raise error
        if not 200 <= status < 300:
            raise WhatsAppDocumentSendUncertain(status,
                'contradictory_response' if acceptance_evidence else 'uncertain',
                provider_ids=provider_ids or [], public_attachment_url_present=public_url)
        if not isinstance(data, dict) or data.get('success') is not True or not isinstance(receipt, dict):
            raise WhatsAppDocumentSendUncertain(status, 'invalid_receipt',
                provider_ids=provider_ids or [], public_attachment_url_present=public_url)
        # URL presence is separate privacy evidence. It cannot turn an invalid,
        # mismatched or partially accepted receipt into a successful receipt.
        if provider_ids is None or not isinstance(attachments, list):
            raise WhatsAppDocumentSendUncertain(status, 'invalid_receipt',
                provider_ids=provider_ids or [], public_attachment_url_present=public_url)
        elif receipt.get('conversationId', expected_conversation) != expected_conversation:
            raise WhatsAppDocumentSendUncertain(status, 'receipt_mismatch',
                provider_ids=provider_ids, public_attachment_url_present=public_url)
        elif receipt.get('partialFailure') is not None:
            outcome = 'partial'
        elif public_url:
            outcome = 'public_link_warning'
        else:
            outcome = 'accepted'
        return {'status': outcome, 'provider': 'zernio', 'provider_ids': provider_ids or [],
                'http_status': status, 'account_id': batch.account,
                'conversation_id': expected_conversation, 'public_attachment_url_present': public_url}



async def send_voice(recipient, content, filename='voice.ogg', *, expected_account, expected_conversation, idempotency_key):
    """One spoken reply (OGG/Opus voice note) inside an open conversation (owner, 24 Nov 2026: drivers cannot read
    while driving). Same guards and no-retry boundary as documents; the text reply is always sent first."""
    target = phone(recipient)
    if (not target or expected_account != account_id() or not isinstance(expected_conversation, str)
            or not expected_conversation or len(expected_conversation) > 255):
        raise WhatsAppBlocked('هوية المستلم أو المحادثة غير صالحة؛ لم يُرسل الصوت')
    if not isinstance(idempotency_key, str) or not re.fullmatch(r'wa-document-[0-9a-f]{64}', idempotency_key):
        raise WhatsAppBlocked('معرف محاولة إرسال الصوت غير صالح')
    if not isinstance(content, bytes) or not content.startswith(b'OggS') or len(content) > 5 * 1024 * 1024:
        raise WhatsAppBlocked('يلزم مقطع صوتي OGG أصغر من 5 ميجابايت؛ لم يُرسل')
    if _dispatch_guard.get() is None:
        raise WhatsAppBlocked('يلزم التحقق من صلاحية الإرسال قبل المحاولة')
    takeover = await automated_snapshot(expected_account, target)
    return await _post_attachment(target, content, filename, 'audio/ogg', '', expected_account,
                                  expected_conversation, idempotency_key, takeover)

def session(request):
    from app.storage import get_session
    value = get_session(request.cookies.get('gla_session'))
    if not value: raise HTTPException(401)
    if value.get('role') != 'admin': raise HTTPException(403)
    return value


@router.get('/settings/whatsapp/channel', response_class=HTMLResponse)
async def channel_page(request: Request):
    from app.transport_owner import OWNER_INQUIRY_TEMPLATE
    s = session(request)
    error, listing = '', []
    try:
        async with client() as c:
            await validate_account(c)
            listing = await templates(c)
    except (WhatsAppBlocked, httpx.HTTPError):
        error = 'تعذر التحقق من المزود؛ تأكد من ربط حساب واتساب والمفتاح.'
    lines = ''.join('<tr><td>' + escape(str(t.get('name'))) + '</td><td>' + escape(str(t.get('status'))) + '</td></tr>'
                    for t in listing if t.get('name', '').startswith('afaaq_transport_'))
    from app.freight_workflow import _page
    return HTMLResponse(_page('قناة واتساب', f'''<div class=card><h1>قناة واتساب للنقل</h1>
    <p>المزود: {escape(os.getenv('WHATSAPP_PROVIDER', 'meta'))} · قناة أصحاب الحمولات: {escape(os.getenv('FREIGHT_OWNER_CONTACT_CHANNEL', 'retell'))}</p>
    <p>{escape(error or 'تم التحقق من حساب Zernio وقراءة حالة القوالب.')}</p>
    <p>الإرسال الحر متاح عند وجود رسالة حديثة من المستلم. بدء التواصل يحتاج قالبًا مطابقًا ومعتمدًا. قبول الإرسال لا يعني التسليم.</p>
    <table><tr><th>القالب</th><th>حالة Meta</th></tr>{lines}</table>
    <p>تعريف صاحب الحمولة الجديد: معك آفاق طويق للتخليص الجمركي والنقل. يلزم اعتماد Meta للقالب {OWNER_INQUIRY_TEMPLATE} قبل بدء التواصل بهذه الصيغة.</p>
    <form method=post action=/settings/whatsapp/channel/templates><input type=hidden name=csrf value="{escape(s['csrf'])}"><input type=hidden name=template_name value="{OWNER_INQUIRY_TEMPLATE}"><button>تجهيز قالب التخليص الجمركي والنقل فقط (v4)</button></form>
    <form method=post action=/settings/whatsapp/channel/templates><input type=hidden name=csrf value="{escape(s['csrf'])}"><button>تجهيز قوالب أصحاب الحمولات والسائقين الناقصة</button></form>
    <p>هذا الإجراء يرفع القوالب للمراجعة فقط، ولا يرسل رسائل للعملاء أو السائقين.</p>
    <p><a href=/freight-workflow>الشحنات</a> · <a href=/readiness>جاهزية التشغيل</a></p></div>'''))


@router.post('/settings/whatsapp/channel/templates')
async def provision_templates(request: Request):
    from app.transport_owner import OWNER_INQUIRY_TEMPLATE
    s = session(request)
    form = parse_qs((await request.body()).decode(), keep_blank_values=True)
    if form.get('csrf', [''])[0] != s['csrf']: raise HTTPException(403)
    required = required_templates()
    if 'template_name' in form:
        # A malformed or unexpected selector must never fall back to bulk
        # registration. The new scoped control may create only current v4.
        if form['template_name'] != [OWNER_INQUIRY_TEMPLATE]:
            raise HTTPException(400, 'اختيار قالب الاستفسار غير صالح؛ لم يتم تجهيز أي قالب')
        required = [t for t in required if t['name'] == OWNER_INQUIRY_TEMPLATE]
    async with client() as c:
        await validate_account(c)
        listing = await templates(c)
        for template in required:
            if any(t.get('name') == template['name'] and t.get('language') == 'ar' for t in listing):
                continue
            response = await c.post(BASE + '/whatsapp/templates', json={'accountId': account_id(), **template})
            if not response.is_success:
                from app.freight_workflow import _page
                try:
                    failure = response.json()
                    detail = str(failure.get('error') or failure.get('message') or '')
                except (ValueError, AttributeError):
                    detail = ''
                detail = detail.replace(os.getenv('ZERNIO_API_KEY', 'not-a-key'), '[redacted]')[:600]
                return HTMLResponse(_page('تعذر تجهيز القالب',
                    '<div class=card><h1>لم يتم تأكيد إنشاء القالب</h1><p>HTTP ' + str(response.status_code) + '</p><p>' + escape(detail) +
                    '</p><p>لم تُرسل رسائل إلى العملاء أو السائقين.</p><a href=/settings/whatsapp/channel>العودة إلى حالة القوالب</a></div>'))
    return RedirectResponse('/settings/whatsapp/channel', status_code=303)
