"""Faisal, 27 Dec 2026: ask_document always failed (ValueError) on parts 3/4 of a split SABER certificate."""
import asyncio
import datetime as dt

import httpx

from app import staff_documents


class _Client:
    calls = []
    script = []

    def __init__(self, *a, **k):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def post(self, url, json=None, headers=None):
        _Client.calls.append(json)
        status, payload = _Client.script.pop(0)
        return httpx.Response(status, json=payload, request=httpx.Request('POST', url))


def _row(i, name):
    return {'id': i, 'sender': '966500000001', 'filename': name, 'mime': 'application/pdf', 'data': b'%PDF-1.4 x %%EOF',
            'created_at': dt.datetime(2026, 12, 27, 9, 0)}


def test_retry_alone_after_refusal_or_empty(monkeypatch):
    monkeypatch.setenv('ANTHROPIC_API_KEY', 'k')
    monkeypatch.setattr(httpx, 'AsyncClient', _Client)
    monkeypatch.setattr(staff_documents, 'companions', lambda row: [_row(1, 'جزء1.pdf'), _row(2, 'جزء2.pdf')])
    monkeypatch.setattr(staff_documents, '_content', lambda row, lite=False: [{'type': 'text', 'text': row['filename'] + (' lite' if lite else '')}])
    row = _row(3, 'سابر-جزء3.pdf')
    _Client.calls, _Client.script = [], [(400, {'error': {'message': 'too large'}}), (200, {'content': [{'type': 'text', 'text': 'المنتجات: 2'}]})]
    assert asyncio.run(staff_documents._ask_model(row, 'كم منتج؟')) == 'المنتجات: 2'
    first, second = [[b['text'] for b in c['messages'][0]['content']] for c in _Client.calls]
    assert 'جزء1.pdf' in first and 'سابر-جزء3.pdf lite' in second and not any('جزء1' in t for t in second)
    _Client.calls, _Client.script = [], [(200, {'content': []}), (200, {'content': []})]
    try:
        asyncio.run(staff_documents._ask_model(row, 'x'))
        raise AssertionError('expected ValueError')
    except ValueError as exc:
        assert 'إعادة المحاولة' in str(exc) and len(_Client.calls) == 2
