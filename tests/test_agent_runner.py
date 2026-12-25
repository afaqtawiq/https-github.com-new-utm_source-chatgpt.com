import importlib.util, os, pathlib, sys, types
from unittest.mock import Mock, patch
_storage = types.ModuleType('app.storage'); _storage.db = Mock(side_effect=AssertionError('db')); _storage.utcnow = Mock()
with patch.dict(sys.modules, {'app.storage': _storage}):
    _spec = importlib.util.spec_from_file_location('_ar', pathlib.Path(__file__).resolve().parents[1] / 'app' / 'agent_runner.py')
    ar = importlib.util.module_from_spec(_spec); _spec.loader.exec_module(ar)
ar.init = lambda: None


def test_domain_allowlist():
    assert ar.domain_allowed('https://fasah.zatca.gov.sa/ar/broker/2.0/')
    assert ar.domain_allowed('https://www.zatca.gov.sa/x')
    assert not ar.domain_allowed('http://fasah.zatca.gov.sa/')
    assert not ar.domain_allowed('https://zatca.gov.sa.evil.com/')
    assert not ar.domain_allowed('https://bank.example.com/pay')
    assert not ar.domain_allowed('http://127.0.0.1/x')
    with patch.dict(os.environ, {'RUNNER_ALLOW_HTTP_LOOPBACK': '1', 'RUNNER_ALLOWED_DOMAINS': '127.0.0.1'}):
        assert ar.domain_allowed('http://127.0.0.1:9/x')
        assert not ar.domain_allowed('http://localhost:9/x')


def test_create_task_refusals_before_any_storage():
    assert ar.create_task('pay_invoice', {})[0] is None
    assert ar.create_task('read_page', {'url': 'https://evil.example.com'})[0] is None
    tid, msg = ar.create_task('fill_form', {'url': 'https://fasah.zatca.gov.sa/x', 'fields': [{'label': 'كلمة المرور', 'value': 'x'}]})
    assert tid is None and 'كلمات المرور' in msg
    assert ar.create_task('fill_form', {'url': 'https://fasah.zatca.gov.sa/x', 'fields': [{'label': 'IBAN', 'value': 'x'}]})[0] is None


def test_only_known_kinds():
    assert set(ar.KINDS) == {'download_test', 'read_page', 'download_file', 'fill_form', 'fasah_declarations', 'fasah_details', 'fasah_release_notice', 'fasah_authorizations', 'inspect_form', 'fasah_fill', 'fasah_items', 'fasah_declaration', 'platform_signup', 'wa_group_post', 'wa_group_read', 'saber_connect', 'saber_inspect', 'saber_prepare', 'saber_issue'}
    assert 'application/x-msdownload' not in ar.FILE_TYPES


def test_fasah_params_validated_before_storage():
    assert ar.create_task('fasah_details', {'number': 'abc'})[0] is None
    assert ar.create_task('fasah_declarations', {'since': '1/10/2026'})[0] is None


def test_fasah_fill_is_typing_only_and_refuses_secrets_before_storage():
    tid, msg = ar.create_task('fasah_fill', {'fields': [{'label': 'كلمة المرور', 'value': 'x'}]})
    assert tid is None and 'كلمات المرور' in msg
    assert ar.create_task('fasah_fill', {'fields': []})[0] is None
    assert ar.create_task('fasah_fill', {'fields': [{'label': 'رقم الفاتورة', 'value': '  '}]})[0] is None
    assert 'بدون تقديم' in ar.KINDS['fasah_fill']


def test_platform_signup_refusals_before_storage():
    # a site the manager did not approve is never opened
    assert ar.create_task('platform_signup', {'url': 'https://unknown-platform.example.com/register',
                                              'fields': [{'label': 'الاسم', 'value': 'x'}]})[0] is None
    with patch.dict(os.environ, {'RUNNER_ALLOWED_DOMAINS': 'app.gulf-transports.com'}):
        tid, msg = ar.create_task('platform_signup', {'url': 'https://app.gulf-transports.com/register/',
                                                      'fields': [{'label': 'كلمة المرور', 'value': 'x'}]})
        assert tid is None and 'كلمات المرور' in msg
        assert ar.create_task('platform_signup', {'url': 'https://app.gulf-transports.com/register/', 'fields': []})[0] is None


def test_whatsapp_group_tasks_are_claimed_before_an_older_backlog():
    import inspect
    from app import agent_runner
    src = inspect.getsource(agent_runner.claim)
    assert "ORDER BY (kind='wa_group_post') DESC" in src
    assert "(kind='wa_group_read') DESC, id" in src


def test_fresh_fasah_task_runs_before_automatic_whatsapp_reads():
    # «افتح فسح» must not wait behind the WhatsApp follow reads that are always queued.
    import inspect
    from app import agent_runner
    src = inspect.getsource(agent_runner.claim)
    post = src.index("(kind='wa_group_post') DESC")
    fasah = src.index("(kind LIKE 'fasah%%' AND created_at>NOW()-INTERVAL '30 minutes') DESC")
    read = src.index("(kind='wa_group_read') DESC")
    assert post < fasah < read


def test_old_queued_fasah_tasks_are_stopped_not_run():
    import inspect
    from app import agent_runner
    src = inspect.getsource(agent_runner.claim)
    assert "kind LIKE 'fasah%%' AND created_at<NOW()-INTERVAL '1 day'" in src and "status='stopped'" in src


def test_successful_group_read_is_silent_but_other_results_still_notify():
    # A read-only WhatsApp task should not put a success receipt in the owner's digest.
    assert ar.should_notify('wa_group_read', 'done', {'result': {}}) is False
    for kind in ar.KINDS:
        if kind != 'wa_group_read':
            assert ar.should_notify(kind, 'done', {'result': {}}) is True
    # Failures and stops remain actionable; keep the existing failure deduplication.
    with patch.object(ar, '_LAST_FAILURE', {}):
        body = {'result': {'error': 'WhatsApp offline'}}
        assert ar.should_notify('wa_group_read', 'failed', body) is True
        assert ar.should_notify('wa_group_read', 'failed', body) is False
        assert ar.should_notify('wa_group_read', 'stopped', {}) is True


def test_finish_group_read_keeps_saved_result_and_processing_without_digest():
    import asyncio
    import json
    import app
    from contextlib import nullcontext
    from unittest.mock import AsyncMock

    owner = types.ModuleType('app.owner_briefing')
    owner.deliver = AsyncMock(side_effect=AssertionError('No notification or WhatsApp call'))
    exchange = types.ModuleType('app.shadrisi_exchange')
    exchange.after_read = Mock(side_effect=AssertionError('No live group processing'))
    for params in ({'unread': True}, {'collect': True, 'groups': ['test group']}):
        task = {'kind': 'wa_group_read', 'status': 'running', 'created_by': 'متابعة الواتساب',
                'params_json': json.dumps(params)}
        request = Mock()
        request.json = AsyncMock(return_value={'status': 'done', 'result': {'file': 'wa_groups.txt'}})
        db_conn = Mock()
        db_conn.execute.return_value.fetchone.return_value = {'n': 1}
        with patch.dict(sys.modules, {'app.owner_briefing': owner, 'app.shadrisi_exchange': exchange}), \
             patch.object(app, 'shadrisi_exchange', exchange, create=True), \
             patch.object(ar, 'db', return_value=nullcontext(db_conn)), \
             patch.object(ar, 'device_for', return_value={'id': 1}), \
             patch.object(ar, 'own_task', return_value=task), \
             patch.object(ar, 'utcnow', return_value='fake timestamp'), \
             patch.object(ar, 'task_text', side_effect=AssertionError('No digest text')) as summary, \
             patch('threading.Thread') as worker:
            assert asyncio.run(ar.finish(1212, request)) == {'status': 'done'}
            db_conn.execute.assert_any_call(
                'UPDATE runner_tasks SET status=%s,result_json=%s,finished_at=%s WHERE id=%s',
                ('done', json.dumps({'file': 'wa_groups.txt'}, ensure_ascii=False), 'fake timestamp', 1212))
            summary.assert_not_called()
            owner.deliver.assert_not_called()
            worker.assert_called_once_with(target=exchange.after_read, args=(1212,), daemon=True)
            worker.return_value.start.assert_called_once_with()
            exchange.after_read.assert_not_called()


def _offline(seen_minutes, queued=(), stuck=()):
    import datetime as dt
    from contextlib import nullcontext
    now = dt.datetime(2026, 12, 17, 3, 40, tzinfo=dt.timezone.utc)
    ran = []

    class C:
        def execute(self, sql, params=()):
            ran.append(sql)
            rows = queued if "status='queued'" in sql else stuck if "status='running'" in sql else ()
            return types.SimpleNamespace(fetchone=lambda: {'s': now - dt.timedelta(minutes=seen_minutes)},
                                         fetchall=lambda: [{'id': i} for i in rows])
    with patch.object(ar, 'init'), patch.object(ar, 'db', lambda: nullcontext(C())):
        return ar.offline_alerts(now), ran


def test_a_task_stopped_in_the_middle_is_reported():
    text, _ = _offline(20, stuck=(2058,))
    assert '#2058' in text and 'في منتصف' in text


def test_a_short_silence_is_not_an_outage_and_queued_alert_is_unchanged():
    text, ran = _offline(2, stuck=(2058,))
    assert text is None and not any("status='running'" in s for s in ran)
    text, _ = _offline(20, queued=(7,), stuck=(6,))
    assert '#7' in text and 'لم تبدأ' in text


def test_a_claimed_task_can_be_reported_again():
    import inspect
    assert 'offline_alerted=FALSE' in inspect.getsource(ar.claim)


def test_failed_secretariat_statement_alerts_the_owner_but_not_other_notices():
    # 24 Dec 2026 (طلب أمجد #5): tasks 6187–6208 failed silently; أمجد saw «مهمة 6208» and nothing arrived.
    import asyncio
    import json
    import app
    from contextlib import nullcontext
    from unittest.mock import AsyncMock

    owner = types.ModuleType('app.owner_briefing')
    owner.deliver = AsyncMock(side_effect=AssertionError('No private copy of the group post'))
    exchange = types.ModuleType('app.shadrisi_exchange')
    exchange.post_failed = Mock()
    secretary = types.ModuleType('app.secretary_group')
    secretary.init = Mock()
    for params, alerted in (({'purpose': 'secretary_group', 'file_name': 'كشف الشدريسي 2026-12.pdf', 'file_b64': 'x'}, True),
                            ({'purpose': 'secretary_group', 'text': 'سكرتارية آفاق طويق — تنبيه'}, False)):
        task = {'kind': 'wa_group_post', 'status': 'running', 'created_by': 'سكرتارية آفاق طويق',
                'params_json': json.dumps(params, ensure_ascii=False)}
        request = Mock()
        request.json = AsyncMock(return_value={'status': 'failed', 'result': {'error': 'Connection aborted.'}})
        db_conn = Mock()
        with patch.dict(sys.modules, {'app.owner_briefing': owner, 'app.shadrisi_exchange': exchange,
                                      'app.secretary_group': secretary}), \
             patch.object(app, 'shadrisi_exchange', exchange, create=True), \
             patch.object(app, 'secretary_group', secretary, create=True), \
             patch.object(ar, 'db', return_value=nullcontext(db_conn)), \
             patch.object(ar, 'device_for', return_value={'id': 1}), \
             patch.object(ar, 'own_task', return_value=task), \
             patch.object(ar, 'utcnow', return_value='fake timestamp'), \
             patch('threading.Thread') as worker:
            assert asyncio.run(ar.finish(6208, request)) == {'status': 'failed'}
            targets = [c.kwargs.get('target') for c in worker.call_args_list]
            assert (exchange.post_failed in targets) is alerted
            owner.deliver.assert_not_called()
