import importlib.util
import json
import pathlib
import types


def test_customer_shipping_document_reaches_both_desks(monkeypatch):
    from app import office_inbox, group_dispatch
    monkeypatch.setattr(group_dispatch, 'saber_evidence', lambda text, docs: False)
    docs = [{'bill_no': 'NGF587002JVT', 'container_numbers': ['ECNU4026386']}]
    assert office_inbox.dispatch_departments('finance', False, 'فاتورة', docs) == ['finance', 'containers', 'clearance']
    assert office_inbox.dispatch_departments('containers', False, '', docs) == ['containers', 'clearance']
    assert office_inbox.dispatch_departments('service', False, 'سلام', []) == ['service']


def _runner():
    path = pathlib.Path(__file__).resolve().parents[1] / 'desktop-runner' / 'afaq_runner.py'
    spec = importlib.util.spec_from_file_location('afaq_runner_t', path)
    mod = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(mod)
    except SystemExit:
        pass
    return mod


def test_runner_reads_groups_whose_last_line_changed(tmp_path):
    mod = _runner()
    fake = types.SimpleNamespace(dir=tmp_path / 'task-1')
    pick = lambda rows: mod.Task.wa_active_groups(fake, rows)
    rows = [{'name': 'A', 'unread': False, 'sig': 'A 3:06 x'}, {'name': 'B', 'unread': True, 'sig': 'B 1'}]
    assert pick(rows) == ['B']                      # first look: only badges
    assert pick(rows) == ['B']                      # badge still there
    rows[0]['sig'] = 'A 5:32 new'; rows[1]['unread'] = False
    assert pick(rows) == ['A']                      # read on the phone, but the line changed
    assert pick(rows) == []
    assert json.loads((tmp_path / 'wa_seen.json').read_text(encoding='utf-8'))['A'] == 'A 5:32 new'
