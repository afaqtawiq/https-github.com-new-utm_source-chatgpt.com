"""Client WhatsApp groups read by title (owner, 29 Dec 2026).

«شركة promate حولت المبلغ العليه وارسلت ايصال السداد في القروب ليش المكتب ما شافو» — «وقروب الياسمين ضيفو».

wa_follow reads only the groups WhatsApp Web shows as unread. The agent number is also open on the team's phone
(coexistence), so a client group read there first is never picked up and its receipts never reach نورة. The groups here
are read by title every CLIENT_GROUPS_MINUTES (default 10), whether read or not, with their new documents downloaded;
shadrisi_exchange.after_read stores the messages and group_dispatch hands each document nobody answered to its
department: a payment receipt goes to نورة together with the open claims followed in that group.
Read-only: nothing is typed in a group. CLIENT_GROUPS_ENABLED=0 stops it; CLIENT_WATCH_GROUPS adds names (comma separated).
"""
import os

from app.storage import db

# Titles as WhatsApp shows them: «PROMATE-KSA-CLEARANCE» and «Accounts of alyassmine» (الياسمين).
DEFAULT = ('PROMATE-KSA-CLEARANCE', 'Accounts of alyassmine')
ACTOR = 'متابعة قروبات العملاء'
MAX_GROUPS = 6  # agent_runner keeps at most six groups per read


def enabled():
    return os.getenv('CLIENT_GROUPS_ENABLED', '1') != '0'


def _collection_groups():
    """Client groups of the claims followed on WhatsApp Web (invoice_collection, channel group)."""
    try:
        from app import invoice_collection as ic
        ic.init()
        with db() as c:
            rows = c.execute("""SELECT DISTINCT group_conv FROM invoice_collections WHERE status='open' AND channel='group'
                AND group_conv LIKE %s""", (ic.WEB + '%',)).fetchall()
        return [r['group_conv'][len(ic.WEB):] for r in rows]
    except Exception as exc:
        print('CLIENT_GROUPS_COLLECTIONS', type(exc).__name__, str(exc)[:120], flush=True)
        return []


def names():
    extra = [x for x in os.getenv('CLIENT_WATCH_GROUPS', '').split(',')]
    out = []
    for g in list(DEFAULT) + extra + _collection_groups():
        g = ' '.join(str(g or '').split())[:60]
        if len(g) >= 3 and not any(g.lower() in o.lower() or o.lower() in g.lower() for o in out):
            out.append(g)
    return out[:MAX_GROUPS]


def is_client(name, groups=None):
    n = str(name or '').lower()
    return bool(n) and any(g.lower() in n for g in (groups if groups is not None else names()))


def open_claims(group):
    """Open claims followed in this group, for نورة to match a receipt against."""
    try:
        from app import invoice_collection as ic
        ic.init()
        with db() as c:
            rows = c.execute("""SELECT invoice_no, customer, amount, invoice_date, group_conv, group_name FROM invoice_collections
                WHERE status='open' AND channel='group' ORDER BY created_at""").fetchall()
    except Exception:
        return []
    g = str(group or '').lower()
    out = []
    for r in rows:
        title = str(r.get('group_name') or str(r.get('group_conv') or '').split(':', 1)[-1]).lower().strip()
        if g and title and (title in g or g in title):
            out.append(r)
    return out


def tick():
    """Queue one read of the client groups unless one is already waiting. Returns the task id or None."""
    if not enabled():
        return None
    from app import agent_runner, mgmt_group
    if not mgmt_group.runner_online():
        return None
    agent_runner.init()
    with db() as c:
        busy = c.execute("""SELECT 1 FROM runner_tasks WHERE kind='wa_group_read' AND created_by=%s
            AND status IN ('queued','running') LIMIT 1""", (ACTOR,)).fetchone()
    if busy:
        return None
    groups = names()
    if not groups:
        return None
    tid, error = agent_runner.create_task('wa_group_read', {'groups': groups, 'client': True}, ACTOR)
    print('CLIENT_GROUPS_READ_QUEUED' if tid else 'CLIENT_GROUPS_READ_FAILED', tid or str(error)[:80], groups, flush=True)
    return tid


def register_worker(app):
    import asyncio

    async def loop():
        await asyncio.sleep(90)
        while True:
            try:
                await asyncio.to_thread(tick)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                print('CLIENT_GROUPS_ERROR', type(exc).__name__, str(exc)[:160], flush=True)
            await asyncio.sleep(max(3, int(os.getenv('CLIENT_GROUPS_MINUTES', '10') or 10)) * 60)

    @app.on_event('startup')
    async def start():
        app.state.client_groups_worker = asyncio.create_task(loop())
