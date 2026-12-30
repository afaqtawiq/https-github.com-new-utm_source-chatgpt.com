"""طلبا لمى #14 و#19 (30 Dec 2026): send_whatsapp to a WhatsApp group by its name, only after «نفذ»."""
import json
from pathlib import Path

import pytest

NAMES = ['افاق طويق لوجستيك', 'تخليص معاملات الديار', 'Abid fast/Afaq twiq', 'سكرتارية آفاق طويق',
         'افاق طويق الادارة والمحاسبة', 'ميناء جدة مكتب آفاق طويق للتخليص مواقيد']


def test_match_folds_spelling_and_never_guesses():
    from app import client_group_send as g
    assert g.match('افاق طويق لوجستيك', NAMES)[0] == 'افاق طويق لوجستيك'
    assert g.match('آفاق طويق لوجستيك', NAMES)[0] == 'افاق طويق لوجستيك'
    assert g.match('قروب تخليص معاملات الديار', NAMES)[0] == 'تخليص معاملات الديار'
    assert g.match('الديار', NAMES)[0] == 'تخليص معاملات الديار'
    group, candidates = g.match('افاق طويق', NAMES)
    assert group is None and len(candidates) > 1
    assert g.match('شركة غير موجودة', NAMES) == (None, [])
    assert g.match('اب', NAMES) == (None, [])


def test_reserved_groups_keep_their_own_tools():
    from app import client_group_send as g
    assert g._reserved('سكرتارية افاق طويق') and g._reserved('آفاق طويق الإدارة والمحاسبة')
    assert not g._reserved('افاق طويق لوجستيك')


def test_runner_refuses_a_group_that_is_not_exactly_named():
    src = Path(__file__).resolve().parents[1].joinpath('desktop-runner', 'afaq_runner.py').read_text(encoding='utf-8')
    assert "'X-Afaq-Exact-Group': '1'" in src and "self.params.get('exact_group')" in src


def test_prepare_then_confirm_posts_from_the_work_computer(monkeypatch):
    try:
        from app.storage import db
        from app import agent_runner, client_group_send, group_watch, mgmt_group
        agent_runner.init()
        group_watch.init()
    except Exception as exc:
        pytest.skip(f'database unavailable: {type(exc).__name__}')
    with db() as c:
        c.execute('''INSERT INTO whatsapp_group_messages(account_id,conversation_id,group_name,message_id,received_at,created_at)
            VALUES('t','test-cgs','افاق طويق لوجستيك','test-cgs-1',NOW(),NOW()) ON CONFLICT DO NOTHING''')
        made = []
        handled, reply = client_group_send.prepare(c, 'آفاق طويق لوجستيك', 'تم استلام EIR للحاوية TEMU8961695', '', 'x',
                                                   lambda action: made.append(action) or 'ABC123')
        none_handled, _ = client_group_send.prepare(c, 'شركة لا يعرفها الوكيل', 'نص', '', 'x', lambda a: 'X')
    assert handled and 'ABC123' in reply and 'نفذ' in reply
    assert made == [{'tool': 'send_whatsapp_group', 'group': 'افاق طويق لوجستيك', 'text': 'تم استلام EIR للحاوية TEMU8961695'}]
    assert none_handled is False
    monkeypatch.setattr(mgmt_group, 'runner_online', lambda seconds=45: True)
    out = client_group_send.execute(made[0])
    tid = int(out.split('#')[1].split(')')[0])
    with db() as c:
        task = c.execute('SELECT kind, params_json FROM runner_tasks WHERE id=%s', (tid,)).fetchone()
        c.execute('DELETE FROM runner_tasks WHERE id=%s', (tid,))
        c.execute("DELETE FROM whatsapp_group_messages WHERE message_id='test-cgs-1'")
    params = json.loads(task['params_json'])
    assert task['kind'] == 'wa_group_post'
    assert params == {'group': 'افاق طويق لوجستيك', 'text': 'تم استلام EIR للحاوية TEMU8961695',
                      'purpose': 'client_group', 'exact_group': True}


def test_offline_computer_sends_nothing(monkeypatch):
    from app import client_group_send, mgmt_group
    monkeypatch.setattr(mgmt_group, 'runner_online', lambda seconds=45: False)
    out = client_group_send.execute({'group': 'افاق طويق لوجستيك', 'text': 'x'})
    assert 'غير متصل' in out and 'لم يُرسل' in out


def test_client_group_post_needs_exact_match():
    try:
        from app import agent_runner
        agent_runner.init()
    except Exception as exc:
        pytest.skip(f'database unavailable: {type(exc).__name__}')
    tid, error = agent_runner.create_task('wa_group_post', {'group': 'افاق طويق', 'text': 'x', 'purpose': 'client_group'}, 't')
    assert tid is None and 'الاسم الكامل' in error


def test_failed_client_post_is_never_resent_privately(monkeypatch):
    from app import mgmt_group
    called = []
    monkeypatch.setattr(mgmt_group, 'notify', lambda *a, **k: called.append(a))
    mgmt_group.fallback({'purpose': 'client_group', 'text': 'x'})
    assert called == []
