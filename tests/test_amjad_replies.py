"""Owner, 15 Dec 2026: أمجد answers in «حسابات تحاويل شدرة» — text with text, voice with voice."""
import base64
import datetime as dt

import pytest

from app import amjad_replies as ar
from app import shadrisi_exchange as sx


def test_candidates_only_new_recent_not_ours():
    now = dt.datetime.now(sx.RIYADH)
    meta = f"[{now:%I}:{now:%M} م, {now:%d/%m/%Y}] ابو عوض: "
    msgs = [{'id': 'false_g_1', 'meta': meta, 'text': 'كم الرصيد؟'},
            {'id': 'true_g_2', 'meta': meta, 'text': 'رد سابق'},
            {'id': 'false_g_3', 'meta': '', 'text': '', 'voice': 1, 'audio': 'AAAA'},
            {'id': 'false_g_4', 'meta': meta.replace('ابو عوض', 'آفاق طويق'), 'text': 'منا'},
            {'id': 'false_g_5', 'meta': meta, 'text': 'شفته'}]
    got = ar.candidates('حسابات تحاويل شدرة', msgs, {'waweb:false_g_5'}, sx.parse_meta)
    assert [g['id'] for g in got] == ['waweb:false_g_1', 'waweb:false_g_3']
    assert got[1]['audio'] == 'AAAA' and ar.is_reply_group('حسابات تحاويل الشدريسي')


def test_handle_text_and_voice(monkeypatch):
    try:
        ar.init()
        from app.storage import db
    except Exception as exc:
        pytest.skip(f'database unavailable: {type(exc).__name__}')
    from app import agent_runner
    posts = []
    monkeypatch.setattr(ar, '_answer', lambda g, who, text, voice: 'SKIP' if 'شكرا' in text else 'الرصيد 1,000,000 جنيه')
    monkeypatch.setattr(ar, 'transcribe', lambda b: 'كم الرصيد يا أمجد')
    monkeypatch.setattr(ar, 'speak', lambda text: b'OggS-voice')
    monkeypatch.setattr(agent_runner, 'create_task', lambda kind, params, actor='': posts.append((kind, params)) or (99, None))
    with db() as c:
        c.execute("DELETE FROM amjad_group_replies WHERE message_id LIKE 'waweb:test-ar-%%'")
    n = ar.handle('حسابات تحاويل شدرة', [
        {'id': 'waweb:test-ar-1', 'who': 'ابو عوض', 'text': 'كم الرصيد؟', 'audio': '', 'voice': False},
        {'id': 'waweb:test-ar-2', 'who': 'ابو عوض', 'text': '', 'audio': base64.b64encode(b'x').decode(), 'voice': True},
        {'id': 'waweb:test-ar-3', 'who': 'ابو عوض', 'text': 'شكرا', 'audio': '', 'voice': False}])
    again = ar.handle('حسابات تحاويل شدرة', [{'id': 'waweb:test-ar-1', 'who': 'x', 'text': 'كم الرصيد؟', 'audio': '', 'voice': False}])
    with db() as c:
        c.execute("DELETE FROM amjad_group_replies WHERE message_id LIKE 'waweb:test-ar-%%'")
    assert n == 2 and again == 0
    assert posts[0][1]['text'] == 'الرصيد 1,000,000 جنيه' and 'audio_b64' not in posts[0][1]
    assert base64.b64decode(posts[1][1]['audio_b64']) == b'OggS-voice'
