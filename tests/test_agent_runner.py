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
    assert set(ar.KINDS) == {'download_test', 'read_page', 'download_file', 'fill_form', 'fasah_declarations', 'fasah_details', 'fasah_release_notice', 'fasah_authorizations', 'inspect_form', 'fasah_fill', 'fasah_items', 'fasah_declaration', 'fasah_copy', 'fasah_do_check', 'platform_signup', 'wa_group_post', 'wa_group_read', 'saber_connect', 'saber_inspect', 'saber_prepare', 'saber_issue', 'odex_invoices', 'port_manual'}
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
    assert "ORDER BY (created_by='متابعة مروان') DESC" in src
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


def test_port_manual_params_use_only_fixed_portals_and_modes():
    assert ar.port_manual_params({'portal': 'rsgt', 'mode': 'open', 'url': 'https://evil.example'}) == {'portal': 'rsgt', 'mode': 'open'}
    assert ar.port_manual_params({'portal': 'dpworld', 'mode': 'read', 'reference': 'mscu1234565'}) == {'portal': 'dpworld', 'mode': 'read', 'reference': 'MSCU1234565'}
    for params in [
        {'portal': 'other', 'mode': 'open'}, {'portal': 'rsgt', 'mode': 'pay'}, {'portal': ['rsgt'], 'mode': 'open'},
        {'portal': 'rsgt', 'mode': 'read', 'reference': 'abc'}, {'portal': 'rsgt', 'mode': 'issue', 'reference': 'ABC1234', 'button': 'Generate Invoice and Pay'},
        {'portal': 'rsgt', 'mode': 'issue', 'reference': 'ABC1234', 'button': 'سداد'},
    ]:
        assert ar.port_manual_params(params) is None
        assert ar.create_task('port_manual', params)[0] is None
    assert not ar.task_domain_allowed('https://portal.rsgt.com/', 'port_manual')
    assert not ar.domain_allowed('https://portal.rsgt.com/')  # no general browsing allowance


def _port_runner():
    # Isolated AST: no browser, network, Windows storage, live credentials or startup.
    import ast, re
    from urllib.parse import urlparse
    path = pathlib.Path(__file__).resolve().parents[1] / 'desktop-runner' / 'afaq_runner.py'
    tree = ast.parse(path.read_text(encoding='utf-8'))
    names = {'PORT_MANUAL', 'PORT_MANUAL_LABELS', 'PORT_INVOICE_NUMBER', 'SENSITIVE'}
    funcs = {'port_url', 'port_has_ref', 'port_invoice_numbers'}
    nodes = [n for n in tree.body if (isinstance(n, ast.Assign) and any(isinstance(x, ast.Name) and x.id in names for x in n.targets))
             or (isinstance(n, ast.FunctionDef) and n.name in funcs)]
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'Task')
    cls.body = [n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name in {'port_record', 'port_issue_button', 'do_port_manual'}]
    nodes.append(cls)
    ns = {'re': re, 'urlparse': urlparse, 'Stop': type('Stop', (Exception,), {})}
    exec(compile(ast.fix_missing_locations(ast.Module(body=nodes, type_ignores=[])), str(path), 'exec'), ns)
    return ns


def test_port_manual_runner_scope_reference_and_invoice_evidence():
    ns = _port_runner()
    assert {k: tuple(v[1]) for k, v in ns['PORT_MANUAL'].items()} == ar.PORT_MANUAL_HOSTS
    assert ns['PORT_MANUAL_LABELS'] == ar.PORT_MANUAL_LABELS
    for url in ('http://portal.rsgt.com/', 'https://portal.rsgt.com.evil.test/', 'https://x@portal.rsgt.com/', 'https://portal.rsgt.com:444/'):
        assert not ns['port_url'](url, 'rsgt')
    assert ns['port_url']('https://portal.rsgt.com/', 'rsgt')
    assert not ns['port_url']('https://www.dpworld.sa/', 'rsgt')
    assert ns['port_has_ref']('MSCU1234565 | Gate hold', 'MSCU1234565')
    assert not ns['port_has_ref']('MSCU12345650', 'MSCU1234565')
    assert ns['port_invoice_numbers']('Invoice Number: Pending', 'ABC1234') == set()
    assert ns['port_invoice_numbers']('Invoice Number: INV-12344', 'ABC1234') == {'INV-12344'}


def _port_simulation(approve=True, result=True, change=False, mode='issue'):
    ns = _port_runner()
    task = ns['Task']()
    task.params = {'portal': 'rsgt', 'mode': mode, 'reference': 'MSCU1234565', 'button': 'Generate Invoice'}
    page = Mock()
    page.url = 'https://portal.rsgt.com/invoices'
    page.is_closed.return_value = False
    task.context = types.SimpleNamespace(pages=[page])
    task.keep, task.blocked = set(), []
    task.poll, task.wait, task.step = Mock(), Mock(), Mock()
    task.approval = Mock(return_value=approve)
    reports = []
    task.port_report = lambda text, ok=True: (reports.append(text), ok)[1]
    task.safe_for_screenshot = Mock(return_value=True)
    row, button = Mock(), Mock()
    row.is_visible.return_value = True
    button.is_visible.return_value = button.is_enabled.return_value = True
    button.inner_text.return_value = 'Generate Invoice'
    row.locator.return_value.all.return_value = [button]
    page.locator.return_value.all.return_value = [row]
    page.locator.return_value.count.return_value = 1
    before = 'MSCU1234565 | Generate Invoice'
    after = before + ' | Invoice Number: INV-4567' if result else before
    row.inner_text.side_effect = [before, before + ' changed' if change else before, after]
    ok = task.do_port_manual()
    return ok, task, button, reports


def test_port_read_only_never_approves_or_clicks():
    ok, task, button, reports = _port_simulation(mode='read')
    assert ok and 'MSCU1234565' in reports[0]
    task.approval.assert_not_called()
    button.click.assert_not_called()


def test_port_issue_approval_denied_or_changed_screen_never_clicks():
    for opts in [{'approve': False}, {'change': True}]:
        ok, task, button, reports = _port_simulation(**opts)
        assert not ok
        task.approval.assert_called_once()
        button.click.assert_not_called()


def test_port_issue_single_attempt_and_requires_new_invoice_proof():
    ok, task, button, reports = _port_simulation()
    assert ok and 'INV-4567' in reports[0]
    button.click.assert_called_once()
    ok, task, button, reports = _port_simulation(result=False)
    assert not ok and 'لم يثبت' in reports[0]
    button.click.assert_called_once()
