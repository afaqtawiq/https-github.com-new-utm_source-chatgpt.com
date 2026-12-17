"""Owner request (20 Nov 2026): «ليش نورة ما ترسل كشف الحساب اليومي على شكل PDF». Every evening Noura sends the
owner the current month's account statements (الياسمين، عمران، سلة الرحائب) as PDF files in his WhatsApp chat with
the agent, plus the text summary. When the PDFs cannot be delivered (chat unknown / window closed) the summary with
the printable links is sent instead and the reason is said.
"""
import asyncio
import datetime as dt
import os

RIYADH = dt.timezone(dt.timedelta(hours=3))
HOUR = int(os.getenv('DAILY_STATEMENTS_HOUR', '21'))


def run():
    from app import billing_rules, statement_import, statement_pdf
    from app.virtual_office import owner_chat
    now = dt.datetime.now(RIYADH)
    month = now.strftime('%Y-%m')
    # Owner (2 Dec 2026): «كل يوم تحدث لي كشوف الحسابات». On 1 Dec the current month was still empty and nothing
    # was sent; the previous month keeps being sent during the first 10 days while its claims are still being settled.
    months = ([(now.replace(day=1) - dt.timedelta(days=1)).strftime('%Y-%m')] if now.day <= 10 else []) + [month]
    text = statement_import.all_statements(months)
    if not text:
        return ''
    statements = [statement_import.statement(p, m) for m in months for p in billing_rules.all_parties()]
    statements = [s for s in statements if s.get('lines')]
    month = ' و'.join(months)
    chat = owner_chat()
    sent, failed = (statement_pdf.send_to_requester(chat, statements) if chat and chat[1] else ([], [s['party'] for s in statements]))
    head = '📊 نورة — كشوفات الحسابات اليومية لشهر ' + month
    if sent:
        head += '\n📎 أرسلت لك ملفات PDF: ' + '، '.join('كشف ' + p for p in sent) + '.'
    if failed:
        head += ('\n⚠️ تعذر إرسال PDF لـ' + '، '.join(failed) + ' (نافذة محادثتك مع الوكيل مغلقة أو غير معروفة). '
                 'أرسل أي رسالة للوكيل ثم اكتب لنورة «أرسل الكشوفات» لتصلك الملفات.')
    try:  # owner, 22 Nov 2026: say every day how many FASAH declarations are still missing from the accounts and why
        from app import billing_gap
        gap = billing_gap.report(month)
        if 'غير مسجلة: 0' not in gap:
            text += '\n\n' + gap
    except Exception as exc:
        print('BILLING_GAP', type(exc).__name__, str(exc)[:120], flush=True)
    return head + '\n\n' + text


def register_worker(app):
    async def loop():
        from starlette.concurrency import run_in_threadpool
        from app.owner_briefing import deliver
        await asyncio.sleep(120)
        done = None
        while True:
            try:
                now = dt.datetime.now(RIYADH)
                from app import noura_accounts as na
                if na.enabled():
                    if now.hour >= HOUR and done != now.date():
                        await run_in_threadpool(na.queue_daily, now.date())
                        done = now.date()
                elif now.hour == HOUR and done != now.date():
                    done = now.date()
                    text = await run_in_threadpool(run)
                    if text:
                        await deliver(text)
                    print('DAILY_STATEMENTS', 'sent' if text else 'empty', flush=True)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                print('DAILY_STATEMENTS', type(exc).__name__, str(exc)[:160], flush=True)
            await asyncio.sleep(300)

    @app.on_event('startup')
    async def start():
        from starlette.concurrency import run_in_threadpool
        from app import noura_accounts as na
        if na.enabled():
            # Fail closed if the initial archival transaction fails: never start the
            # new daily worker before the preserved legacy-account snapshot exists.
            counts = await run_in_threadpool(na.archive_counts)
            print('NOURA_ACCOUNTS_READY', na.START.isoformat(), 'archived_tables=' + str(len(counts)),
                  'archived_rows=' + str(sum(r['n'] for r in counts)), flush=True)
        app.state.daily_statements_worker = asyncio.create_task(loop())
