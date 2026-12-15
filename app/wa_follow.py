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
    from app import agent_runner, group_intake
    agent_runner.init()
    with db() as c:
        busy = c.execute("""SELECT 1 FROM runner_tasks WHERE kind='wa_group_read' AND status IN ('queued','running')
            AND params_json LIKE %s LIMIT 1""", ('%"unread"%',)).fetchone()
    if busy:
        return None
    params = group_intake.scan_params() if group_intake.enabled() else {'unread': True}
    tid, error = agent_runner.create_task('wa_group_read', params, 'متابعة الواتساب')
    if tid and params.get('archive'):
        group_intake.mark_requested(params.get('groups') or [])
    if not tid:
        print('WA_FOLLOW', error, flush=True)
    return tid


def register_worker(app):
    import asyncio

    async def loop():
        await asyncio.sleep(240)
        while True:
            try:
                await asyncio.to_thread(tick)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                print('WA_FOLLOW_ERROR', type(exc).__name__, str(exc)[:160], flush=True)
            await asyncio.sleep(max(2, int(os.getenv('WA_FOLLOW_MINUTES', '5') or 5)) * 60)

    async def intake_loop():
        # Independent of the five-minute reader: slow document extraction
        # must never stop the next group scan from being scheduled.
        from app import group_intake
        await asyncio.sleep(30)
        while True:
            try:
                if os.getenv('WA_FOLLOW_ENABLED', '1') != '0':
                    await asyncio.to_thread(group_intake.run_round)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                print('WA_GROUP_INTAKE_ERROR', type(exc).__name__, flush=True)
            await asyncio.sleep(30)

    @app.on_event('startup')
    async def start():
        app.state.wa_follow_worker = asyncio.create_task(loop())
        app.state.wa_group_intake_worker = asyncio.create_task(intake_loop())
