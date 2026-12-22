"""Keep a copy of what the agent sends in the official mailbox's Sent folder (SMTP alone files none).

Owner, 22 Dec 2026: «شيكت الايميل ما حصلت اي ايميل مرسل لمواني دبي» — the mails were accepted by the server but
never showed in Spacemail. No database, no app imports: safe to test on its own."""
import email.policy
import imaplib
import ssl
import time
from contextlib import suppress

SENT_NAMES = ('Sent', 'Sent Items', 'Sent Messages', 'INBOX.Sent')


def sent_folder(listing):
    """The mailbox's Sent folder from an IMAP LIST reply: the \\Sent special-use flag first, then the usual names."""
    names = []
    for raw in listing or []:
        line = raw.decode('utf-8', 'replace') if isinstance(raw, bytes) else str(raw or '')
        head, _, rest = line.partition(')')
        name = rest.strip().split(' ', 1)[-1].strip() if rest.strip() else ''
        name = name.strip('"')
        if not name:
            continue
        if '\\sent' in head.lower():
            return name
        names.append(name)
    return next((n for want in SENT_NAMES for n in names if n.lower() == want.lower()), None)


def save_to_sent(host, address, secret, msg):
    """Put a copy of a message the server accepted in the mailbox's Sent folder, so the owner sees in Spacemail what
    the agent sent (SMTP alone never files a copy; owner 22 Dec 2026). Best effort: never raises, never re-sends."""
    client = None
    try:
        client = imaplib.IMAP4_SSL(host, 993, ssl_context=ssl.create_default_context(), timeout=25)
        client.login(address, secret)
        status, listing = client.list()
        folder = sent_folder(listing) if status == 'OK' else None
        if not folder:
            return False
        quoted = '"' + folder.replace('\\', '\\\\').replace('"', '\\"') + '"'
        status, _ = client.append(quoted, '(\\Seen)', imaplib.Time2Internaldate(time.time()),
                                  msg.as_bytes(policy=email.policy.SMTP))
        return status == 'OK'
    except Exception:
        return False
    finally:
        if client is not None:
            with suppress(Exception):
                client.logout()
