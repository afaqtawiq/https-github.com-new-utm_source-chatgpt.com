import importlib.util, os, sys, types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load():
    spec = importlib.util.spec_from_file_location('app.office_manager', os.path.join(ROOT, 'app', 'office_manager.py'))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _fake_office(monkeypatch, reply=None, boom=False):
    calls = []

    def ask(key, text, author, **kw):
        calls.append((key, text, author))
        if boom:
            raise RuntimeError('x')
        return reply
    vo = types.SimpleNamespace(ask=ask, owner_chat=lambda: None)
    monkeypatch.setitem(sys.modules, 'app.virtual_office', vo)
    import app
    monkeypatch.setattr(app, 'virtual_office', vo, raising=False)
    return calls


def test_hind_reports_and_keeps_codes(monkeypatch):
    om = _load()
    calls = _fake_office(monkeypatch, reply='وصل طلب نقل، خالد جهّز السعر. ينتظر موافقتك.')
    out = om.supervise('📥 عميل: نقل\n➡️ خالد: السعر 900 — نفذ ABC123')
    assert calls and calls[0][0] == 'admin' and 'هند' in calls[0][2]
    assert 'نفذ ABC123' in out and 'خالد' in out


def test_fallback_on_error(monkeypatch):
    om = _load()
    _fake_office(monkeypatch, boom=True)
    assert om.supervise('النص الأصلي') == 'النص الأصلي'
    assert om.supervise('') == ''
