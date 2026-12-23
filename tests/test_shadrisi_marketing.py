"""تسويق وكالة الشدريسي داخل وكيل آفاق — بدون اتصال حقيقي بالمزوّد."""
import datetime as dt
import importlib.util
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1] / 'app'


@pytest.fixture(scope='module')
def mk():
    from PIL import Image
    Image.init()  # register JPEG before sys.modules is touched
    real = importlib.util.module_from_spec(importlib.util.spec_from_file_location('app.storage', ROOT / 'storage.py'))
    saved = {k: sys.modules.get(k) for k in ('app.storage', 'app.daily_poster', 'app.shadrisi_marketing')}
    try:
        sys.modules['app.storage'] = real
        real.__spec__.loader.exec_module(real)
        sys.modules.pop('app.daily_poster', None)
        spec = importlib.util.spec_from_file_location('app.shadrisi_marketing', ROOT / 'shadrisi_marketing.py')
        mod = importlib.util.module_from_spec(spec)
        sys.modules['app.shadrisi_marketing'] = mod
        spec.loader.exec_module(mod)
    finally:
        for k, v in saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v
    mod.init()
    with mod.db() as c:
        c.execute('DELETE FROM shadrisi_posters')
    return mod


def test_slots_only_fire_near_their_time(mk):
    at = lambda h, m: dt.datetime(2026, 12, 23, h, m, tzinfo=mk.RIYADH)
    assert mk.due_slots(at(13, 39)) == []
    assert mk.due_slots(at(13, 45)) == [(dt.date(2026, 12, 23), 0)]
    assert mk.due_slots(at(17, 0)) == []
    assert mk.due_slots(at(23, 59)) == [(dt.date(2026, 12, 23), 1)]


def test_caption_has_contact_and_no_prices(mk):
    for a in mk.ANGLES:
        text = mk.caption(a)
        assert mk.PHONE in text and mk.EMAIL in text
        assert not re.search(r'(ريال|ر\.س|\$|دولار|SAR)', text)


def test_slot_is_published_once_even_if_called_twice(mk, monkeypatch):
    calls = []
    monkeypatch.setenv('SHADRISI_ZERNIO_API_KEY', 'k')
    def fake(key, method, path, payload=None, request_id=None):
        calls.append((method, path))
        if path == '/accounts':
            return {'accounts': [{'_id': 'a' * 24, 'platform': 'facebook', 'isActive': True},
                                 {'_id': 'b' * 24, 'platform': 'instagram', 'isActive': True}]}
        assert payload['platforms'][0]['platform'] == 'facebook' and payload['mediaItems'][0]['type'] == 'image'
        return {'post': {'_id': 'p1'}}
    monkeypatch.setattr(mk, 'provider_request', fake)
    day = dt.date(2026, 12, 24)
    r = mk.run_slot(day, 0)
    assert r['status'] == 'done' and mk.run_slot(day, 0) is None
    assert calls.count(('POST', '/posts')) == 1
    assert 'نُشر' in mk.status_text()


def test_failure_is_recorded_not_retried(mk, monkeypatch):
    monkeypatch.setattr(mk, 'provider_request', lambda *a, **k: {'accounts': []})
    day = dt.date(2026, 12, 25)
    assert mk.run_slot(day, 1)['status'] == 'failed' and mk.run_slot(day, 1) is None


def test_disabled_without_key(mk, monkeypatch):
    monkeypatch.setenv('SHADRISI_POSTER', '1'); monkeypatch.setenv('ENABLE_EXTERNAL_ACTIONS', '1')
    monkeypatch.delenv('SHADRISI_ZERNIO_API_KEY', raising=False)
    assert mk.enabled() is False
