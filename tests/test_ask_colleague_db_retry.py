"""Hind (30 Dec 2026): an urgent free-time alert to Sultan failed once with OperationalError; a retry worked."""
import psycopg
import pytest

from app import command_agent as ca, virtual_office as vo


@pytest.fixture
def office(monkeypatch):
    monkeypatch.setattr(ca, '_member', lambda: {'name': 'هند', 'manager': True})
    monkeypatch.setattr(ca, '_colleague_sleep', lambda s: None)
    token = ca.OFFICE.set({'key': 'admin'})
    yield
    ca.OFFICE.reset(token)


def _ask_script(monkeypatch, outcomes):
    calls = []
    def fake_ask(key, request, author, **kw):
        calls.append((key, request))
        out = outcomes[len(calls) - 1]
        if isinstance(out, Exception):
            raise out
        return out
    monkeypatch.setattr(vo, 'ask', fake_ask)
    return calls


REQ = {'colleague': 'سلطان', 'request': 'الحاوية CICU6768179 تجاوزت المدة المجانية؛ ما الوضع؟'}


def test_dropped_connection_is_retried_once_and_answer_returned(office, monkeypatch):
    calls = _ask_script(monkeypatch, [psycopg.OperationalError('server closed the connection unexpectedly'), 'الحاوية في الساحة.'])
    out = ca.tool_ask_colleague(None, REQ)
    assert len(calls) == 2 and calls[0] == calls[1]
    assert out.startswith('رد سلطان:') and 'الحاوية في الساحة.' in out
    assert ca.COLLEAGUE_DEPTH.get() == 0


def test_idle_timeout_also_retried(office, monkeypatch):
    calls = _ask_script(monkeypatch, [psycopg.errors.IdleInTransactionSessionTimeout('idle'), 'تم.'])
    assert 'تم.' in ca.tool_ask_colleague(None, REQ) and len(calls) == 2


def test_two_failures_give_clear_arabic_message_not_raw_error(office, monkeypatch):
    calls = _ask_script(monkeypatch, [psycopg.OperationalError('x'), psycopg.OperationalError('y'), 'لن يصل'])
    out = ca.tool_ask_colleague(None, REQ)
    assert len(calls) == 2
    assert 'سلطان' in out and 'لم يصل رده' in out and 'OperationalError' not in out
    assert ca.COLLEAGUE_DEPTH.get() == 0


def test_other_errors_are_not_retried(office, monkeypatch):
    calls = _ask_script(monkeypatch, [ValueError('bad'), 'لا'])
    with pytest.raises(ValueError):
        ca.tool_ask_colleague(None, REQ)
    assert len(calls) == 1 and ca.COLLEAGUE_DEPTH.get() == 0


def test_normal_answer_called_once(office, monkeypatch):
    calls = _ask_script(monkeypatch, ['جاهز.'])
    assert ca.tool_ask_colleague(None, REQ) == 'رد سلطان:\nجاهز.' and len(calls) == 1
