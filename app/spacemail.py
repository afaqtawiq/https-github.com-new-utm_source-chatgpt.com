"""Afaaq's official mailbox. TLS only; credentials never leave server-side code."""
import asyncio
import base64
import email.policy
import hashlib
import imaplib
import os
import re
import datetime as dt
import smtplib
import ssl
from contextlib import suppress
from email import message_from_bytes
from email.message import EmailMessage
from email.utils import formatdate, make_msgid

from cryptography.fernet import Fernet
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool
from app.storage import db, one, rows, utcnow
from app.social_content import auth, e, page, parse
from app.social_publishing import csrf, hidden_csrf
from app.fine_permissions import has_permission
from app.mfa_stepup import recent_stepup
from app.live_activity import observe
from app.mail_delivery import MailRecipientRejected, MailConnectionFailed
from app.mail_sent_copy import save_to_sent

router = APIRouter()
from app.official_mailbox import ADDRESS, DOMAIN, PREVIOUS
HOST = 'mail.spacemail.com'
PATH = '/settings/email/spacemail'

with db() as c:
    c.execute('''CREATE TABLE IF NOT EXISTS spacemail_connections(
        user_id BIGINT PRIMARY KEY REFERENCES users(id), password_enc TEXT NOT NULL,
        enabled BOOLEAN NOT NULL DEFAULT TRUE, updated_at TIMESTAMPTZ NOT NULL,
        synced_at TIMESTAMPTZ, sync_error TEXT, test_status TEXT, test_id TEXT)''')
    # Rows saved before this column existed hold the password of the previous mailbox.
    c.execute("ALTER TABLE spacemail_connections ADD COLUMN IF NOT EXISTS address TEXT NOT NULL DEFAULT 'afaq@shodai.cc'")
    c.execute('''CREATE TABLE IF NOT EXISTS spacemail_inbox(
        id BIGSERIAL PRIMARY KEY, user_id BIGINT NOT NULL REFERENCES users(id),
        uidvalidity TEXT NOT NULL, uid BIGINT NOT NULL, message_id TEXT,
        sender TEXT, subject TEXT, body TEXT, received TEXT,
        imported_at TIMESTAMPTZ NOT NULL, UNIQUE(user_id,uidvalidity,uid))''')


from app.official_sales import init as init_official_sales
init_official_sales()
from app.mail_review import init as init_mail_review, router as mail_review_router
init_mail_review()
router.include_router(mail_review_router)


def admin(request):
    s = auth(request)
    if s.get('role') != 'admin' or not has_permission(s, 'manage_gmail'):
        raise HTTPException(403)
    return s


def cipher():
    key = os.getenv('TOKEN_ENCRYPTION_KEY', '')
    if not key:
        raise RuntimeError('Mailbox encryption is not configured')
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(('afaaq-spacemail:' + key).encode()).digest()))


def connection(uid):
    r = one('SELECT enabled,address FROM spacemail_connections WHERE user_id=?', (uid,))
    if r:
        status = 'reconnect_required' if r['address'] != ADDRESS else 'connected' if r['enabled'] else 'disconnected'
        return {'provider':'spacemail', 'sender_email':r['address'], 'status':status, 'scope':'imap'}
    return None


def password(uid):
    r = one('SELECT password_enc,enabled,address FROM spacemail_connections WHERE user_id=?', (uid,))
    if not r or not r['enabled'] or r['address'] != ADDRESS:
        raise RuntimeError('Official mailbox is not connected')
    return cipher().decrypt(r['password_enc'].encode()).decode()


def smtp_login(secret):
    client = smtplib.SMTP_SSL(HOST, 465, timeout=25, context=ssl.create_default_context())
    try:
        client.login(ADDRESS, secret)
        return client
    except Exception:
        client.close()
        raise


def imap_login(secret):
    client = imaplib.IMAP4_SSL(HOST, 993, ssl_context=ssl.create_default_context(), timeout=25)
    try:
        client.login(ADDRESS, secret)
        status, _ = client.select('INBOX', readonly=True)
        if status != 'OK':
            raise RuntimeError('Inbox unavailable')
        return client
    except Exception:
        with suppress(Exception):
            client.logout()
        raise


def validate(secret):
    # Authentication only: saving settings never sends a message.
    client = smtp_login(secret)
    client.close()
    client = imap_login(secret)
    with suppress(Exception):
        client.logout()


@observe('إرسال البريد الرسمي', 'قبل خادم البريد الرسالة — التسليم غير مؤكد')
def send(uid, recipient, subject, body, attachment=None, *, in_reply_to=None, references=None, automatic=False, html_body=None, dispatch_check=None, internal_notice=False):
    if os.getenv('ENABLE_EXTERNAL_ACTIONS', '0') != '1':
        raise RuntimeError('External actions are disabled')
    msg = EmailMessage()
    msg['From'], msg['To'], msg['Subject'] = ADDRESS, recipient, subject
    msg['Date'], msg['Message-ID'] = formatdate(localtime=False), make_msgid(domain=DOMAIN)
    if automatic:
        msg['Auto-Submitted'] = 'auto-replied'
        msg['X-Auto-Response-Suppress'] = 'All'
    if in_reply_to:
        from app.mail_threads import message_id, references as parse_references
        if not message_id(in_reply_to):
            raise ValueError('Invalid reply identity')
        msg['In-Reply-To'] = in_reply_to
        msg['References'] = ' '.join(dict.fromkeys(parse_references(references) + [in_reply_to]))
    msg.set_content(body)
    if html_body:
        msg.add_alternative(html_body, subtype='html')
    # One (filename, media_type, content) tuple, or a list of them (a request with all the consignee's documents).
    for filename, media_type, content in ([attachment] if isinstance(attachment, tuple) else (attachment or [])):
        main, sub = media_type.split('/', 1) if '/' in media_type else ('application', 'octet-stream')
        msg.add_attachment(bytes(content), maintype=main, subtype=sub, filename=filename)
    try:
        secret = password(uid)
        client = smtp_login(secret)
    except Exception:
        raise MailConnectionFailed() from None
    try:
        if dispatch_check is not None:
            dispatch_check()
    except Exception:
        with suppress(Exception):
            client.close()
        raise
    try:
        refused = client.send_message(msg)
        if refused:
            raise smtplib.SMTPRecipientsRefused(refused)
    except smtplib.SMTPRecipientsRefused as exc:
        response = next(iter(exc.recipients.values()), (450, b''))
        raise MailRecipientRejected(response[0]) from None
    except Exception:
        # Do not leak provider responses or credentials. Callers must not retry blindly.
        raise RuntimeError('تعذر تأكيد إرسال البريد الرسمي؛ راجع سجل الإرسال قبل المحاولة مجددًا.') from None
    finally:
        with suppress(Exception):
            client.close()
    save_to_sent(HOST, ADDRESS, secret, msg)
    # Internal secretary tickets have their own restricted audit table. Never attach
    # their text or destination to customer shipment activity or colleague mail routing.
    if not internal_notice:
        from app.office_mail import record
        record(recipient, subject, str(msg['Message-ID']))
        from app import shipment_activity
        shipment_activity.mail_out(recipient, subject, body,
                                   len([attachment] if isinstance(attachment, tuple) else (attachment or [])))
    return str(msg['Message-ID'])


@observe('مزامنة البريد الوارد', 'انتهت مزامنة البريد الوارد')
def sync(uid):
    client = imap_login(password(uid))
    try:
        validity = client.response('UIDVALIDITY')[1]
        if not validity or not validity[0]:
            raise RuntimeError('Inbox identity unavailable')
        validity = validity[0].decode('ascii')
        status, data = client.uid('search', None, 'ALL')
        if status != 'OK':
            raise RuntimeError('Inbox search failed')
        # First sync imports the newest 50; subsequent scans advance through all new UIDs.
        last = one('SELECT MAX(uid) AS n FROM spacemail_inbox WHERE user_id=? AND uidvalidity=?', (uid, validity))['n']
        ids = [int(v) for v in (data[0] or b'').split()]
        pending = [i for i in ids if i > last][:50] if last else ids[-50:]
        # Upgrade a bounded batch of previously imported content without changing
        # IMAP flags, creating replies, or reimporting the same message as new.
        legacy = rows('''SELECT uid FROM spacemail_inbox WHERE user_id=? AND uidvalidity=?
            AND content_version=0 AND uid=ANY(?) ORDER BY uid DESC LIMIT 20''', (uid,validity,ids)) if ids else []
        refresh = [row['uid'] for row in legacy if row['uid'] not in pending]
        new_mail = []
        for uidnum in pending + refresh:
            status, parts = client.uid('fetch', str(uidnum), '(BODY.PEEK[]<0.262144>)')
            if status != 'OK':
                raise RuntimeError('Inbox fetch failed')
            payload = next((p[1] for p in parts if isinstance(p, tuple) and isinstance(p[1], bytes)), None)
            if payload is None:
                raise RuntimeError('Inbox content missing')
            msg = message_from_bytes(payload, policy=email.policy.default)
            from app.official_replies import eligible_message
            try:
                reply_address = eligible_message(msg)
            except (LookupError, UnicodeError, ValueError):
                # A broken charset is ineligible for automatic acknowledgement,
                # but must not block safe preview ingestion or later messages.
                reply_address = None
            from app.mail_threads import headers
            identity = headers(msg, ADDRESS)
            from app.mail_content import extract_content
            content = extract_content(msg)
            if content['notice_kind'] != 'none':
                reply_address = None
                identity['manual_reply_address'] = None
            with db() as c:
                c.execute('SELECT user_id FROM spacemail_connections WHERE user_id=%s FOR UPDATE', (uid,))
                duplicate = c.execute('SELECT id FROM spacemail_inbox WHERE user_id=%s AND BTRIM(message_id)=%s ORDER BY id LIMIT 1',
                    (uid, identity['message_id'])).fetchone() if identity['message_id'] else None
                stored = c.execute('''INSERT INTO spacemail_inbox(user_id,uidvalidity,uid,message_id,sender,subject,body,received,imported_at,
                    reply_address,in_reply_to,message_references,sender_address,manual_reply_address,duplicate_of,
                    body_format,notice_kind,notice_recipient,notice_message_id,content_version)
                    VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,1)
                    ON CONFLICT(user_id,uidvalidity,uid) DO UPDATE SET body=excluded.body,
                      body_format=excluded.body_format,notice_kind=excluded.notice_kind,
                      notice_recipient=excluded.notice_recipient,notice_message_id=excluded.notice_message_id,
                      content_version=1,
                      reply_address=CASE WHEN excluded.notice_kind<>'none' THEN NULL ELSE spacemail_inbox.reply_address END,
                      manual_reply_address=CASE WHEN excluded.notice_kind<>'none' THEN NULL ELSE spacemail_inbox.manual_reply_address END
                    WHERE spacemail_inbox.content_version=0
                      AND COALESCE(BTRIM(spacemail_inbox.message_id),'')=COALESCE(BTRIM(excluded.message_id),'') RETURNING id''',
                    (uid, validity, uidnum, identity['message_id'] or str(msg.get('Message-ID',''))[:500], str(msg.get('From',''))[:500],
                     str(msg.get('Subject',''))[:1000], content['body'], str(msg.get('Date',''))[:200], utcnow(),
                     None if duplicate else reply_address, identity['in_reply_to'], identity['message_references'],
                     identity['sender_address'], None if duplicate else identity['manual_reply_address'],
                     duplicate['id'] if duplicate else None, content['body_format'],content['notice_kind'],
                     content['notice_recipient'],content['notice_message_id'])).fetchone()
                if (stored and uidnum in refresh and content['notice_kind'] == 'none'
                        and identity['manual_reply_address'] and identity['message_id']):
                    # A legacy HTML placeholder may have hidden an explicit STOP.
                    # Apply only opt-out protection, never a reply/qualification
                    # upgrade, and only through an existing exact owned thread.
                    from app.prospect_outreach import stop_requested, ingest_reply
                    if stop_requested(content['body']):
                        saved = c.execute('''SELECT i.*,l.prospect_id FROM spacemail_inbox i
                            JOIN official_mail_links l ON l.inbox_id=i.id AND l.user_id=i.user_id
                            JOIN outbound_messages m ON m.id=l.matched_outbound_id
                              AND m.mail_user_id=i.user_id AND m.prospect_id=l.prospect_id
                              AND m.recipient=i.manual_reply_address AND m.status='sent'
                            WHERE i.user_id=%s AND i.uidvalidity=%s AND i.uid=%s
                              AND l.status='linked' AND l.reason='exact_thread'
                              AND i.manual_reply_address=i.sender_address AND i.duplicate_of IS NULL
                              AND i.notice_kind='none' ''',(uid,validity,uidnum)).fetchone()
                        if saved and saved['manual_reply_address'] == identity['manual_reply_address']:
                            ingest_reply(c,saved,{'prospect_id':saved['prospect_id']})
                if stored and not duplicate:
                    new_mail.append((str(msg.get('From', '')), str(msg.get('Subject', '')), content['body'] or ''))
        from app import shipment_activity
        from app import line_mail
        for sender, subject, body in new_mail:
            shipment_activity.mail_in(sender, subject, body[:4000])
            line_mail.alert(sender, subject, body[:4000])  # shipping-line mail goes to the owner at once (5 Dec 2026)
        from app.official_sales import ingest
        ingest(uid)
        try:
            sync_trusted_spam(client, uid)
        except Exception as exc:
            print('SPACEMAIL_SPAM_SYNC_FAILED', type(exc).__name__, str(exc)[:120], flush=True)
        with db() as c:
            c.execute('UPDATE spacemail_connections SET synced_at=%s,sync_error=NULL WHERE user_id=%s', (utcnow(),uid))
    finally:
        with suppress(Exception):
            client.logout()


# Shipping lines, ports and government senders that the mailbox filter wrongly puts in Spam (owner, 31 Dec 2026:
# Hapag-Lloyd's empty-return approval for TEMU8961695 sat in Spam 15 minutes while the truck waited at the depot).
TRUSTED_SPAM = re.compile(r'@(?:[\w.-]+\.)?(?:hlag\.com|hapag-lloyd\.com|fasah\.sa|zatca\.gov\.sa|dpworld\.com|dpworldsa\.com|'
                          r'rsgt\.com|trident-freight\.com|odexglobal\.com|inqlha\.com|mawani\.gov\.sa|saber\.sa)(?![\w.-])', re.I)


def spam_folder(client):
    """The mailbox's Junk folder name, or None."""
    status, data = client.list()
    if status != 'OK':
        return None
    found = None
    for raw in data or []:
        line = raw.decode('utf-8', 'replace') if isinstance(raw, bytes) else str(raw)
        m = re.match(r'\((?P<flags>[^)]*)\)\s+(?:"[^"]*"|NIL)\s+(?P<name>.+)$', line)
        if not m:
            continue
        name = m.group('name').strip().strip('"')
        leaf = re.split(r'[./]', name)[-1].lower()
        if '\\junk' in m.group('flags').lower():
            return name
        if leaf in ('spam', 'junk') and not found:
            found = name
    return found


def _recent(msg, days=3):
    from email.utils import parsedate_to_datetime
    try:
        when = parsedate_to_datetime(str(msg.get('Date', '')))
        return (dt.datetime.now(dt.timezone.utc) - when.astimezone(dt.timezone.utc)).days < days
    except Exception:
        return False


def sync_trusted_spam(client, uid):
    """Import Spam-folder mail from trusted senders only, never auto-answered, and alert like any line email.
    Stored under a folder-tagged uidvalidity so INBOX housekeeping (moving to folders) never touches it."""
    folder = spam_folder(client)
    if not folder:
        return 0
    status, _ = client.select(f'"{folder}"', readonly=True)
    if status != 'OK':
        return 0
    validity = (client.response('UIDVALIDITY')[1] or [b''])[0]
    if not validity:
        return 0
    tag = 'spam#' + validity.decode('ascii')
    status, data = client.uid('search', None, 'ALL')
    if status != 'OK':
        return 0
    ids = [int(v) for v in (data[0] or b'').split()]
    with db() as c:
        c.execute('''CREATE TABLE IF NOT EXISTS spacemail_spam_scan(user_id BIGINT NOT NULL, tag TEXT NOT NULL,
            last_uid BIGINT NOT NULL, PRIMARY KEY(user_id, tag))''')
        row = c.execute('SELECT last_uid FROM spacemail_spam_scan WHERE user_id=%s AND tag=%s', (uid, tag)).fetchone()
    last = row['last_uid'] if row else None
    pending = [i for i in ids if i > last][:60] if last is not None else ids[-40:]
    from app.mail_content import extract_content
    from app.mail_threads import headers
    from app import shipment_activity, line_mail
    imported = 0
    for uidnum in pending:
        status, parts = client.uid('fetch', str(uidnum), '(BODY.PEEK[HEADER.FIELDS (FROM)])')
        head = next((p[1] for p in parts if isinstance(p, tuple) and isinstance(p[1], bytes)), b'') if status == 'OK' else b''
        if not TRUSTED_SPAM.search(head.decode('utf-8', 'replace')):
            continue
        status, parts = client.uid('fetch', str(uidnum), '(BODY.PEEK[]<0.262144>)')
        payload = next((p[1] for p in parts if isinstance(p, tuple) and isinstance(p[1], bytes)), None) if status == 'OK' else None
        if payload is None:
            continue
        msg = message_from_bytes(payload, policy=email.policy.default)
        sender = str(msg.get('From', ''))
        if not TRUSTED_SPAM.search(sender):
            continue
        identity = headers(msg, ADDRESS)
        content = extract_content(msg)
        with db() as c:
            stored = c.execute('''INSERT INTO spacemail_inbox(user_id,uidvalidity,uid,message_id,sender,subject,body,received,imported_at,
                reply_address,in_reply_to,message_references,sender_address,manual_reply_address,duplicate_of,
                body_format,notice_kind,notice_recipient,notice_message_id,content_version)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,NULL,%s,%s,%s,NULL,
                  (SELECT id FROM spacemail_inbox WHERE user_id=%s AND BTRIM(message_id)=%s AND %s<>'' ORDER BY id LIMIT 1),
                  %s,%s,%s,%s,1)
                ON CONFLICT(user_id,uidvalidity,uid) DO NOTHING RETURNING id, duplicate_of''',
                (uid, tag, uidnum, identity['message_id'] or str(msg.get('Message-ID', ''))[:500], sender[:500],
                 str(msg.get('Subject', ''))[:1000], content['body'], str(msg.get('Date', ''))[:200], utcnow(),
                 identity['in_reply_to'], identity['message_references'], identity['sender_address'],
                 uid, identity['message_id'] or '', identity['message_id'] or '',
                 content['body_format'], content['notice_kind'], content['notice_recipient'], content['notice_message_id'])).fetchone()
        if not stored:
            continue
        imported += 1
        print('SPACEMAIL_SPAM_TRUSTED', sender[:80], str(msg.get('Subject', ''))[:80], flush=True)
        if stored['duplicate_of'] is None and _recent(msg):
            shipment_activity.mail_in(sender, str(msg.get('Subject', '')), (content['body'] or '')[:4000])
            line_mail.alert(sender, str(msg.get('Subject', '')), (content['body'] or '')[:4000])
    if pending:
        with db() as c:
            c.execute('''INSERT INTO spacemail_spam_scan(user_id,tag,last_uid) VALUES(%s,%s,%s)
                ON CONFLICT(user_id,tag) DO UPDATE SET last_uid=GREATEST(spacemail_spam_scan.last_uid,excluded.last_uid)''',
                (uid, tag, max(pending)))
    return imported


async def form(request, session):
    raw = await request.body()
    if len(raw) > 8192:
        raise HTTPException(413)
    data = parse(raw)
    csrf(session, data)
    return data


def render(session, error=None):
    row = one('SELECT enabled,updated_at,synced_at,sync_error,test_status,address FROM spacemail_connections WHERE user_id=?', (session['user_id'],))
    stale = bool(row and row['address'] != ADDRESS)
    body = '<h1>البريد الرسمي لآفاق طويق</h1><p dir="ltr">' + ADDRESS + '</p><p>إرسال SMTP مشفّر: 465 · استقبال IMAP مشفّر: 993 · mail.spacemail.com</p>'
    if error:
        body += '<p role="alert">' + e(error) + '</p>'
    if stale:
        body += ('<p role="alert"><b>الحالة: يحتاج إعادة ربط.</b> الربط المحفوظ يخص البريد السابق ' + e(row['address']) +
                 '؛ لا يُستخدم للإرسال أو الاستقبال. أدخل كلمة مرور ' + ADDRESS + ' أدناه لإكمال النقل.</p>')
    else:
        body += '<p>الحالة: ' + ('متصل — تم اختبار الدخول للإرسال والاستقبال' if row and row['enabled'] else 'لم يكتمل الربط') + '</p>'
    body += '<p>مزامنة الوارد كل دقيقة، دون حذف الرسائل أو تعليمها كمقروءة. أول مزامنة تجلب أحدث 50 رسالة. إرسال الردود يتم عبر اعتماد الرسائل، وتنبيهات الإنتاج حسب إعداداتها.</p>'
    body += '<a href="/official-inbox">صندوق الوارد الرسمي</a> · <a href="/production-monitor">متابعة الإنتاج</a>'
    body += '<form method="post" action="' + PATH + '/network">' + hidden_csrf(session) + '<button>فحص الوصول إلى خوادم البريد دون كلمة مرور</button></form>'
    if recent_stepup(session['id']):
        body += '<form method="post" action="' + PATH + '">' + hidden_csrf(session)
        body += '<label>البريد<input type="email" name="email" value="' + ADDRESS + '" readonly autocomplete="username"></label><label>كلمة مرور البريد<input type="password" name="password" autocomplete="current-password" required maxlength="1024"></label><button>اختبار الاتصال وحفظ الربط</button></form>'
        if row and row['enabled'] and not stale:
            body += '<form method="post" action="' + PATH + '/test">' + hidden_csrf(session) + '<p>اختبار واحد: إرسال رسالة من البريد الرسمي إلى نفسه والتحقق من ظهورها في الوارد.</p><button>اختبار الإرسال والاستقبال</button></form>'
    else:
        body += '<p><a href="/mfa/step-up?next=' + PATH + '">التحقق عبر Authenticator لربط البريد</a></p>'
    if row and not stale:
        body += '<p>آخر مزامنة: ' + e(row['synced_at']) + ' · ' + e(row['sync_error']) + '</p><p>اختبار الإرسال: ' + e(row['test_status'] or 'لم ينفذ') + '</p>'
    return HTMLResponse(page(body), headers={'Cache-Control':'no-store'})


@router.get(PATH, response_class=HTMLResponse)
def settings(request: Request):
    return render(admin(request))


@router.post(PATH)
async def save(request: Request):
    s = admin(request)
    data = await form(request, s)
    secret = data.get('password', '')
    if data.get('email') != ADDRESS or not 1 <= len(secret) <= 1024:
        raise HTTPException(400)
    try:
        encrypted = cipher().encrypt(secret.encode()).decode()
        await run_in_threadpool(validate, secret)
    except smtplib.SMTPAuthenticationError:
        return render(s, 'رفض خادم SMTP بيانات الدخول. تحقق من كلمة مرور صندوق البريد وتفعيل SMTP. لم يتغير الربط.')
    except imaplib.IMAP4.error:
        return render(s, 'لم يقبل خادم IMAP تسجيل الدخول أو فتح الوارد. تحقق من صلاحية الوصول. لم يتغير الربط.')
    except (TimeoutError, OSError):
        return render(s, 'تعذر الاتصال الشبكي بخادم البريد أو انتهت مهلة الاتصال. لم تُحفظ كلمة المرور. استخدم فحص الوصول إلى الخوادم.')
    except Exception:
        return render(s, 'لم ينجح اختبار اتصال البريد. لم تتغير الإعدادات ولم تُحفظ كلمة المرور.')
    with db() as c:
        c.execute('''INSERT INTO spacemail_connections(user_id,password_enc,updated_at,address) VALUES(%s,%s,%s,%s)
            ON CONFLICT(user_id) DO UPDATE SET password_enc=EXCLUDED.password_enc,enabled=TRUE,updated_at=EXCLUDED.updated_at,
            address=EXCLUDED.address,test_status=CASE WHEN spacemail_connections.address=EXCLUDED.address THEN spacemail_connections.test_status END,
            sync_error=NULL''', (s['user_id'],encrypted,utcnow(),ADDRESS))
        # Never continue delivering official alerts through the previous Gmail identity.
        c.execute('UPDATE production_monitor_settings SET sender=%s,recipient=%s,updated_at=%s WHERE user_id=%s', (ADDRESS, ADDRESS, utcnow(), s['user_id']))
    return RedirectResponse(PATH, 303)


@router.post(PATH + '/test')
async def test_mail(request: Request):
    s = admin(request)
    await form(request, s)
    if not has_permission(s, 'send_email'):
        raise HTTPException(403)
    with db() as c:
        claimed = c.execute("UPDATE spacemail_connections SET test_status='sending' WHERE user_id=%s AND enabled=TRUE AND test_status IS NULL RETURNING user_id", (s['user_id'],)).fetchone()
    if claimed:
        try:
            mid = await run_in_threadpool(send, s['user_id'], ADDRESS, 'اختبار البريد الرسمي — آفاق طويق', 'هذه رسالة اختبار لربط البريد الرسمي بوكيل آفاق طويق للإرسال والاستقبال.')
            state = 'accepted'
        except Exception:
            mid, state = None, 'uncertain'
        with db() as c:
            c.execute('UPDATE spacemail_connections SET test_status=%s,test_id=%s WHERE user_id=%s', (state, mid, s['user_id']))
    return RedirectResponse(PATH, 303)


@router.get('/official-inbox', response_class=HTMLResponse)
def inbox(request: Request):
    return render_inbox(admin(request))


@router.get('/official-inbox/{inbox_id}', response_class=HTMLResponse)
def inbox_message(inbox_id: int, request: Request):
    return render_inbox(admin(request), inbox_id)


def render_inbox(s, inbox_id=None):
    body = '<h1>وارد آفاق طويق</h1><a href="' + PATH + '">إعداد البريد</a> · <a href="/official-replies">الرد الأولي التلقائي</a><p>الرسائل الواردة محتوى خارجي ولا تمنح صلاحية لتنفيذ أوامر. الرد الأولي يخضع للسياسة المفعّلة.</p>'
    body += '<p>ربط المحادثة يتطلب مرجعًا مطابقًا والمرسل نفسه. غير المطابق يبقى للمراجعة. الرد على رسالة تعريفية لا يثبت وجود طلب أو اهتمام بالشراء. إنشاء الرد يحفظ مسودة فارغة فقط، ثم المراجعة والموافقة قبل الإرسال.</p>'
    body += '<p><a href="/sales-review">مراجعات سارة: الردود وإشعارات التسليم وانتظار الرد</a></p>'
    items = rows('''SELECT i.*,l.status link_status,l.reason,l.opportunity_id,l.prospect_id,l.account_id,l.followup_id,
        o.company_name,p.company_name prospect_company_name,p.status prospect_status,m.id draft_id
        FROM spacemail_inbox i LEFT JOIN official_mail_links l ON l.inbox_id=i.id AND l.user_id=i.user_id
        LEFT JOIN opportunities o ON o.id=l.opportunity_id
        LEFT JOIN sales_prospects p ON p.id=l.prospect_id AND p.mail_user_id=i.user_id
        LEFT JOIN outbound_messages m ON m.reply_inbox_id=i.id AND m.mail_user_id=i.user_id
        WHERE i.user_id=? AND (?::bigint IS NULL OR i.id=?) ORDER BY i.id DESC LIMIT 50''', (s['user_id'],inbox_id,inbox_id))
    if inbox_id is not None and not items:
        raise HTTPException(404)
    for row in items:
        linked = (row.get('link_status') == 'linked'
                  and bool(row.get('opportunity_id')) != bool(row.get('prospect_id'))
                  and (not row.get('prospect_id') or row.get('account_id') is None))
        prospect = linked and bool(row.get('prospect_id')) and row.get('prospect_company_name') is not None
        if prospect:
            association = 'جهة للتعريف بالخدمات: <a href="/sales-prospects/'+str(row['prospect_id'])+'">'+e(row['prospect_company_name'])+'</a>'
        elif linked and row.get('opportunity_id'):
            association = '<a href="/sales-workspace/'+str(row['opportunity_id'])+'">'+e(row['company_name'])+'</a>'
        else:
            linked = False
            association = 'للمراجعة: لا يوجد ربط مؤكد'
        if linked and not prospect and row.get('account_id'):
            association += ' · حساب العميل #'+str(row['account_id'])
        if linked and not prospect and row.get('followup_id'):
            association += ' · متابعة #'+str(row['followup_id'])
        from app.mail_review import LABELS
        notice = row.get('notice_kind') or 'none'
        if notice != 'none':
            association += ' · '+e(LABELS.get(notice, LABELS['delivery_notice']))+'؛ ليس رد عميل ولا إثبات وصول'
        if row.get('body_format') == 'html_text':
            association += ' · عرض نصي آمن مستخرج من HTML؛ الصور والروابط الخارجية لا تُحمّل'
        action = '<p><a href="/sales-review/inbox/'+str(row['id'])+'">مراجعة المصدر وتسجيل الخطوة التالية يدويًا</a></p>'
        if row.get('draft_id') and notice == 'none':
            action += '<a href="/outbound/'+str(row['draft_id'])+'">فتح مسودة الرد وحالة الاعتماد</a>'
        elif linked and notice == 'none' and row.get('prospect_status') != 'stopped' and has_permission(s, 'send_email'):
            action += '<form method="post" action="/official-inbox/'+str(row['id'])+'/draft">'+hidden_csrf(s)+'<button>كتابة رد مخصص للمراجعة</button></form>'
        body += '<div class="card"><h2>' + e(row['subject']) + '</h2><p>' + e(row['sender']) + ' · ' + e(row['received']) + '</p><p>'+association+'</p><pre style="white-space:pre-wrap">' + e(row['body']) + '</pre>'+action+'</div>'
    return HTMLResponse(page(body), headers={'Cache-Control':'no-store'})


@router.post('/official-inbox/{inbox_id}/draft')
async def reply_draft(inbox_id: int, request: Request):
    session = admin(request)
    await form(request, session)
    from app.official_sales import create_draft
    mid = create_draft(inbox_id, session)
    return RedirectResponse('/outbound/'+str(mid), 303)


def tick():
    for row in rows('''SELECT s.user_id FROM spacemail_connections s JOIN users u ON u.id=s.user_id WHERE s.enabled=TRUE AND s.address=%s AND u.is_active=1 AND u.role='admin' ''', (ADDRESS,)):
        try:
            sync(row['user_id'])
            with db() as c:
                c.execute("""UPDATE spacemail_connections s SET test_status='received' WHERE s.user_id=%s AND s.test_status='accepted'
                    AND EXISTS(SELECT 1 FROM spacemail_inbox i WHERE i.user_id=s.user_id AND i.message_id=s.test_id)""", (row['user_id'],))
        except Exception:
            with db() as c:
                c.execute('UPDATE spacemail_connections SET sync_error=%s WHERE user_id=%s', ('تعذرت مزامنة البريد؛ راجع الاتصال وكلمة مرور الصندوق.', row['user_id']))


def register_worker(app):
    async def loop():
        while True:
            try:
                await run_in_threadpool(tick)
            except Exception:
                pass
            await asyncio.sleep(60)
    @app.on_event('startup')
    async def start():
        app.state.spacemail_worker = asyncio.create_task(loop())
    @app.on_event('shutdown')
    async def stop():
        app.state.spacemail_worker.cancel()
        with suppress(asyncio.CancelledError):
            await app.state.spacemail_worker


def smtp_starttls_probe():
    client = smtplib.SMTP(HOST,587,timeout=8)
    try:
        client.ehlo()
        client.starttls(context=ssl.create_default_context())
        return client
    except Exception:
        client.close()
        raise


def probe_network():
    result = []
    for name, factory in (
        ('SMTP 465', lambda: smtplib.SMTP_SSL(HOST,465,timeout=8,context=ssl.create_default_context())),
        ('SMTP 587 STARTTLS', smtp_starttls_probe),
        ('IMAP 993', lambda: imaplib.IMAP4_SSL(HOST,993,timeout=8,ssl_context=ssl.create_default_context())),
    ):
        try:
            client = factory()
            if name.startswith('SMTP'):
                client.close()
            else:
                with suppress(Exception):
                    client.logout()
            result.append(name + ': نجح الاتصال المشفّر بالخادم')
        except TimeoutError:
            result.append(name + ': انتهت مهلة الوصول إلى الخادم قبل تسجيل الدخول')
        except ssl.SSLError:
            result.append(name + ': تعذر التحقق من الاتصال المشفّر')
        except OSError:
            result.append(name + ': تعذر الوصول الشبكي إلى الخادم')
        except Exception:
            result.append(name + ': لم يكتمل فحص الاتصال')
    return ' · '.join(result)


@router.post(PATH + '/network')
async def network(request: Request):
    s = admin(request)
    await form(request, s)
    return render(s, await run_in_threadpool(probe_network))
