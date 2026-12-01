"""Video outcome follow-up: a pending Zernio publication gets its real result and a failure is told once (no network)."""
import datetime as dt
import json

from app import agent_runner, social_publishing as sp
from app.storage import db, utcnow


def test_follow_up(monkeypatch):
    sp_now = utcnow()
    with db() as c:
        try:
            uid = c.execute("SELECT id FROM users ORDER BY id LIMIT 1").fetchone()['id']
        except Exception:
            return
        cid = c.execute('''INSERT INTO social_content(title,platform,content_type,body,media_url,scheduled_at,status,created_by,created_at,updated_at)
            VALUES('t','YouTube','video','b','u',%s,'publishing',%s,%s,%s) RETURNING id''', (sp_now, uid, sp_now, sp_now)).fetchone()['id']
        c.execute('''INSERT INTO social_publications(content_id,request_id,status,scheduled_at,payload_json,approved_by,created_at,updated_at,provider_post_id)
            VALUES(%s,'r-test-follow','publishing',%s,%s,%s,%s,%s,'0123456789abcdef01234567')''',
                  (cid, sp_now, json.dumps({'platforms': [{'platform': 'youtube', 'accountId': 'a'}]}), uid, sp_now - dt.timedelta(hours=2),
                   sp_now - dt.timedelta(hours=2)))
    told = []
    monkeypatch.setattr(sp, 'connection', lambda row=None: ('k', None))
    monkeypatch.setattr(sp, 'provider_request', lambda *a, **k: {})
    monkeypatch.setattr(sp, 'publication_result', lambda resp, platforms: ('0123456789abcdef01234567', 'failed', [{'platform': 'youtube', 'status': 'failed', 'error': 'video too long'}]))
    monkeypatch.setattr(agent_runner, 'notify', lambda text: told.append(text))
    try:
        assert sp.follow_up() >= 1
        assert len([t for t in told if 'video too long' in t]) == 1
        with db() as c:
            assert c.execute('SELECT status FROM social_publications WHERE content_id=%s', (cid,)).fetchone()['status'] == 'failed'
        told.clear()
        sp.follow_up()
        assert not told
    finally:
        with db() as c:
            c.execute('DELETE FROM social_publications WHERE content_id=%s', (cid,))
            c.execute('DELETE FROM social_content WHERE id=%s', (cid,))
