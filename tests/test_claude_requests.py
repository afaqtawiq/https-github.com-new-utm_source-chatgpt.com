import importlib.util, os, sys
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load(name):
    spec = importlib.util.spec_from_file_location('app.' + name, os.path.join(ROOT, 'app', name + '.py'))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def cr(monkeypatch):
    storage = _load('storage')
    monkeypatch.setitem(sys.modules, 'app.storage', storage)
    mod = _load('claude_requests')
    mod.init()
    with storage.db() as c:
        c.execute('DELETE FROM claude_requests')
    return mod


def test_create_list_update(cr):
    rid = cr.create('سلطان ما يقدر يرسل في القروبات', 'مثال: قروب مدى التطوير', 'الحاويات', 'سلطان', 'عاجل')
    assert rid
    assert cr.create('  ') is None
    t = cr.text()
    assert f'#{rid}' in t and 'عاجل' in t and 'جديد' in t
    assert cr.update(rid, 'done', 'أضيفت أداة الإرسال للقروب (PR)')
    assert 'تم' in cr.text() and 'PR' in cr.text()
    assert not cr.update(rid, 'weird')
    assert [r['id'] for r in cr.rows(('open', 'in_progress'))] == []


def test_api_key_required(cr, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    app = FastAPI(); app.include_router(cr.router)
    client = TestClient(app)
    monkeypatch.delenv('CLAUDE_QUEUE_KEY', raising=False)
    assert client.get('/api/claude-queue').status_code == 403
    monkeypatch.setenv('CLAUDE_QUEUE_KEY', 'k1')
    assert client.get('/api/claude-queue', headers={'x-claude-key': 'bad'}).status_code == 403
    rid = cr.create('طلب', 'تفاصيل')
    r = client.get('/api/claude-queue', headers={'x-claude-key': 'k1'})
    assert r.status_code == 200 and r.json()['requests'][0]['id'] == rid
    assert client.post(f'/api/claude-queue/{rid}', json={'status': 'in_progress'}, headers={'x-claude-key': 'k1'}).json()['ok']
