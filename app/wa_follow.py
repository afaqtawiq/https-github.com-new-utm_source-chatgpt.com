"""Owner (15 Dec 2026): «كل الشغل بقى على الواتساب — خليهم يتابعون الواتساب، كل الرسايل تخص العمل».

Zernio does not see the agent number's groups (coexistence), so every few minutes the work computer reads, read-only, the
WhatsApp groups that have unread messages. shadrisi_exchange.after_read stores them as group messages, and group_dispatch
hands each request nobody answered to its department (transport, clearance, containers, finance, customer service).
Nothing is ever typed in a group. WA_FOLLOW_ENABLED=0 stops it; WA_FOLLOW_MINUTES sets the interval (default 5).
"""
import os

from app.storage import db


def tick():
    if os.getenv('WA_FOLLOW_ENABLED', '1') == '0':
        return None
    from app import agent_runner
    agent_runner.init()
    with db() as c:
        busy = c.execute("""SELECT 1 FROM runner_tasks WHERE kind='wa_group_read' AND status IN ('queued','running')
            AND params_json LIKE %s LIMIT 1""", ('%"unread"%',)).fetchone()
    if busy:
        return None
    tid, error = agent_runner.create_task('wa_group_read', {'unread': True}, 'متابعة الواتساب')
    if not tid:
        print('WA_FOLLOW', error, flush=True)
    return tid


def management_tick():
    """Read the authorised group by title even when WhatsApp has marked it read."""
    from app import agent_runner, mgmt_group
    if not mgmt_group.enabled() or not mgmt_group.runner_online():
        return None
    agent_runner.init()
    groups = [mgmt_group.GROUP_TITLE, 'آفاق طويق الإدارة والمحاسبة']
    with db() as c:
        busy = c.execute("""SELECT 1 FROM runner_tasks WHERE kind='wa_group_read'
            AND status IN ('queued','running') AND (params_json LIKE %s OR params_json LIKE %s) LIMIT 1""",
            tuple('%' + g + '%' for g in groups)).fetchone()
    if busy:
        return None
    tid, error = agent_runner.create_task('wa_group_read', {'groups': groups}, 'متابعة الإدارة والمحاسبة')
    if tid:
        print('MGMT_GROUP_READ_QUEUED', tid, flush=True)
    else:
        print('MGMT_GROUP_READ_FAILED', str(error)[:80], flush=True)
    return tid


SECRETARY_READ_ACTOR = 'متابعة تلقائية سكرتارية'


def secretary_tick():
    """The renamed group must be read even if it has no unread messages or a finance read is stuck."""
    from app import agent_runner, mgmt_group, secretary_group
    if not secretary_group.enabled() or not mgmt_group.runner_online():
        return None
    agent_runner.init()
    with db() as c:
        busy = c.execute("""SELECT 1 FROM runner_tasks WHERE kind='wa_group_read'
            AND created_by=%s AND status IN ('queued','running') LIMIT 1""", (SECRETARY_READ_ACTOR,)).fetchone()
        if busy:
            return None
        anchor = secretary_group.pinned_anchor(c)
    params = {'groups': [secretary_group.TITLE, secretary_group.TITLE.replace('آفاق', 'افاق')]}
    if anchor:
        params['expected_group_anchor'] = anchor
    tid, error = agent_runner.create_task('wa_group_read', params, SECRETARY_READ_ACTOR)
    print('SECRETARY_GROUP_READ_QUEUED' if tid else 'SECRETARY_GROUP_READ_QUEUE_FAILED', tid or str(error)[:80], flush=True)
    return tid


def register_worker(app):
    import asyncio

    async def loop():
        await asyncio.sleep(240)
        while True:
            try:  # Lama, 29 Dec 2026 (#12): a stuck group_files collection is reported, never left on «جاري الفتح»
                from app import group_files
                await asyncio.to_thread(group_files.sweep)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                print('GROUP_FILES_SWEEP', type(exc).__name__, str(exc)[:160], flush=True)
            try:
                await asyncio.to_thread(tick)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                print('WA_FOLLOW_ERROR', type(exc).__name__, str(exc)[:160], flush=True)
            await asyncio.sleep(max(2, int(os.getenv('WA_FOLLOW_MINUTES', '5') or 5)) * 60)

    async def management_loop():
        await asyncio.sleep(15)
        while True:
            try:
                try:
                    await asyncio.to_thread(secretary_tick)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    print('SECRETARY_GROUP_READ_ERROR', type(exc).__name__, flush=True)
                await asyncio.to_thread(management_tick)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                print('MGMT_GROUP_READ_ERROR', type(exc).__name__, flush=True)
            await asyncio.sleep(120)

    @app.on_event('startup')
    async def start():
        app.state.wa_follow_worker = asyncio.create_task(loop())
        app.state.mgmt_group_follow_worker = asyncio.create_task(management_loop())
