"""Request #31 (1 Jan 2027): a FASAH task stuck at the manual sign-in alerts at once and re-runs after the sign-in."""
import asyncio, importlib.util, json, pathlib, sys, types
from contextlib import nullcontext
from unittest.mock import AsyncMock, Mock, patch

_storage = types.ModuleType('app.storage'); _storage.db = Mock(side_effect=AssertionError('db')); _storage.utcnow = Mock()
with patch.dict(sys.modules, {'app.storage': _storage}):
    _spec = importlib.util.spec_from_file_location('_ar_login', pathlib.Path(__file__).resolve().parents[1] / 'app' / 'agent_runner.py')
    ar = importlib.util.module_from_spec(_spec); _spec.loader.exec_module(ar)
ar.init = lambda: None

TASK = {'kind': 'fasah_authorizations', 'status': 'running', 'created_by': 'فيصل', 'params_json': json.dumps({'ports': ['جدة']})}
LOGIN_FAIL = {'status': 'failed', 'result': {'error': 'لم يكتمل تسجيل الدخول في فسح خلال 10 دقائق', 'login_required': 'fasah'}}


def _conn(dup=None):
    c = Mock()
    c.execute.return_value.fetchone.return_value = dup
    return c


def test_login_timeout_is_parked_once_as_waiting_login():
    c = _conn()
    with patch.object(ar, 'db', return_value=nullcontext(c)), patch.object(ar, 'utcnow', return_value='t'):
        assert ar.park_for_login(10873, TASK, 'failed', LOGIN_FAIL) is True
    insert = [call for call in c.execute.call_args_list if 'INSERT INTO runner_tasks' in call.args[0]]
    assert len(insert) == 1 and "'waiting_login'" in insert[0].args[0]
    kind, params, actor, _ = insert[0].args[1]
    assert kind == 'fasah_authorizations' and json.loads(params) == {'ports': ['جدة'], 'login_resume_of': 10873}


def test_not_parked_twice_or_for_other_failures():
    with patch.object(ar, 'db', side_effect=AssertionError('no storage')):
        # a real failure, a SABER/WhatsApp task, or a copy that hit the sign-in again: no new copy
        assert not ar.park_for_login(1, TASK, 'failed', {'result': {'error': 'x'}})
        assert not ar.park_for_login(1, TASK, 'done', LOGIN_FAIL)
        assert not ar.park_for_login(1, {**TASK, 'kind': 'wa_group_read'}, 'failed', LOGIN_FAIL)
        again = {**TASK, 'params_json': json.dumps({'ports': ['جدة'], 'login_resume_of': 5})}
        assert not ar.park_for_login(2, again, 'failed', LOGIN_FAIL)
    c = _conn(dup={'?column?': 1})  # the same request already waiting: no duplicate
    with patch.object(ar, 'db', return_value=nullcontext(c)), patch.object(ar, 'utcnow', return_value='t'):
        assert ar.park_for_login(3, TASK, 'failed', LOGIN_FAIL) is True
    assert not any('INSERT' in call.args[0] for call in c.execute.call_args_list)


def test_login_alert_is_immediate_and_deduplicated():
    ar._LOGIN_ALERT[0] = 0.0
    with patch('threading.Thread') as worker:
        assert ar.login_alert(10873, TASK) is True
        assert ar.login_alert(10874, TASK) is False  # one alert per 30 minutes, not one per task
    text = worker.call_args.kwargs['args'][0]
    assert 'فسح يطلب تسجيل الدخول' in text and '#10873' in text and 'تلقائيًا' in text
    assert 'كلمة' not in text  # never asks for a password or code in a message


def test_step_with_login_marker_alerts():
    request = Mock(); request.json = AsyncMock(return_value={'text': 'فسح يطلب تسجيل الدخول', 'ok': False,
                                                             'url': 'https://fasah.zatca.gov.sa/ar/login/1.0/', 'login_required': 'fasah'})
    with patch.object(ar, 'db', return_value=nullcontext(_conn())), patch.object(ar, 'device_for', return_value={'id': 1}), \
         patch.object(ar, 'own_task', return_value=TASK), patch.object(ar, 'utcnow', return_value='t'), \
         patch.object(ar, 'login_alert') as alert:
        assert asyncio.run(ar.step(10873, request)) == {'stop': False}
    alert.assert_called_once_with(10873, TASK)


def test_finish_parks_and_skips_the_failure_message():
    owner = types.ModuleType('app.owner_briefing'); owner.deliver = AsyncMock(side_effect=AssertionError('no failure message'))
    request = Mock(); request.json = AsyncMock(return_value=LOGIN_FAIL)
    with patch.dict(sys.modules, {'app.owner_briefing': owner}), \
         patch.object(ar, 'db', return_value=nullcontext(_conn())), patch.object(ar, 'device_for', return_value={'id': 1}), \
         patch.object(ar, 'own_task', return_value=TASK), patch.object(ar, 'utcnow', return_value='t'), \
         patch.object(ar, 'park_for_login', return_value=True) as park:
        assert asyncio.run(ar.finish(10873, request)) == {'status': 'failed'}
    park.assert_called_once()
    owner.deliver.assert_not_called()


def test_login_ready_requeues_parked_fasah_tasks():
    c = Mock(); c.execute.return_value.fetchall.return_value = [{'id': 20001}]
    request = Mock(); request.json = AsyncMock(return_value={'portal': 'fasah'})
    ar._LOGIN_ALERT[0] = 123.0
    with patch.object(ar, 'db', return_value=nullcontext(c)), patch.object(ar, 'device_for', return_value={'id': 1}):
        assert asyncio.run(ar.login_ready(request)) == {'queued': 1}
    sql = c.execute.call_args.args[0]
    assert "SET status='queued'" in sql and "status='waiting_login'" in sql and "kind LIKE 'fasah%%'" in sql
    assert ar._LOGIN_ALERT[0] == 0.0


def test_claim_stops_parked_tasks_after_a_day_and_never_claims_them():
    import inspect
    src = inspect.getsource(ar.claim)
    assert "WHERE status='waiting_login' AND created_at<NOW()-INTERVAL '1 day'" in src
    assert "SELECT id FROM runner_tasks WHERE status='queued'" in src


def test_runner_reports_login_and_watches_for_sign_in():
    src = (pathlib.Path(__file__).resolve().parents[1] / 'desktop-runner' / 'afaq_runner.py').read_text(encoding='utf-8')
    assert src.count('self.fasah_wait_login(page') == 2  # both FASAH entry points share the same sign-in wait
    assert "login_required='fasah'" in src and "raise FasahLoginRequired(" in src
    assert "result['login_required'] = 'fasah'" in src
    assert 'watch_fasah_login(context, api)' in src and "'/api/runner/login-ready'" in src
    assert ar.RUNNER_REV in src  # the work computer updates itself to this version


def test_runner_watch_needs_two_signed_in_looks_then_requeues():
    import pytest
    pytest.importorskip('requests')
    spec = importlib.util.spec_from_file_location('_rn_login', pathlib.Path(__file__).resolve().parents[1] / 'desktop-runner' / 'afaq_runner.py')
    rn = importlib.util.module_from_spec(spec); spec.loader.exec_module(rn)

    class Page:
        def __init__(self, url): self.url = url
        def is_closed(self): return False
        def evaluate(self, js): return 120

    api = Mock(); ctx = Mock()
    ctx.pages = [Page('https://fasah.zatca.gov.sa/ar/login/1.0/')]
    assert not rn.watch_fasah_login(ctx, api)  # nothing parked: nothing to watch
    rn._FASAH_LOGIN_PENDING[0] = True
    assert not rn.watch_fasah_login(ctx, api)  # still on the sign-in page
    ctx.pages = [Page('https://fasah.zatca.gov.sa/ar/broker/2.0/')]
    assert not rn.watch_fasah_login(ctx, api)  # first signed-in look
    assert rn.watch_fasah_login(ctx, api)  # second look: the sign-in is done
    api.post.assert_called_once_with('/api/runner/login-ready', {'portal': 'fasah'})
    assert rn._FASAH_LOGIN_PENDING[0] is False
