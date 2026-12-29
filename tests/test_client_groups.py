"""Owner (29 Dec 2026): Promate's receipt in its group never reached نورة — client groups are read by title."""
import json

from app import agent_runner, client_groups, group_dispatch


def test_client_groups_read_by_title_with_documents(monkeypatch):
    from app import mgmt_group
    monkeypatch.setattr(mgmt_group, 'runner_online', lambda: True)
    agent_runner.init()
    with agent_runner.db() as c:
        c.execute("DELETE FROM runner_tasks WHERE kind='wa_group_read'")
    tid = client_groups.tick()
    assert tid
    assert client_groups.tick() is None  # one at a time
    with agent_runner.db() as c:
        row = c.execute('SELECT params_json FROM runner_tasks WHERE id=%s', (tid,)).fetchone()
    params = json.loads(row['params_json'])
    assert 'PROMATE-KSA-CLEARANCE' in params['groups']
    assert 'Accounts of alyassmine' in params['groups']
    assert params.get('docs') and params.get('client') and not params.get('unread')


def test_is_client_matches_whatsapp_titles():
    assert client_groups.is_client('PROMATE-KSA-CLEARANCE')
    assert client_groups.is_client('Accounts of alyassmine')
    assert not client_groups.is_client('حسابات الشدريسي')


def test_finance_hint_lists_open_claims_of_the_group(monkeypatch):
    monkeypatch.setattr(client_groups, 'open_claims', lambda g: [
        {'invoice_no': '3914', 'customer': 'Promate', 'amount': 1500, 'invoice_date': None}])
    hint = group_dispatch._claims_hint('finance', 'PROMATE-KSA-CLEARANCE')
    assert '3914' in hint and 'record_payment' in hint
    assert group_dispatch._claims_hint('transport', 'PROMATE-KSA-CLEARANCE') == ''
