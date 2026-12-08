from app.owner_touch import is_human


def test_api_messages_are_the_agent():
    assert not is_human({'direction': 'outgoing', 'sentVia': 'api'})
    assert not is_human({'direction': 'outgoing', 'metadata': {'sentVia': 'API'}})


def test_app_message_is_the_owner():
    assert is_human({'direction': 'outgoing', 'sentVia': 'whatsapp_app'})
    assert is_human({'direction': 'outgoing', 'metadata': {'sentVia': 'inbox'}})


def test_incoming_or_unknown_is_ignored():
    assert not is_human({'direction': 'incoming', 'sentVia': 'app'})
    assert not is_human({'direction': 'outgoing'})


def test_send_path_detects_recent_human_message():
    from datetime import datetime, timedelta, timezone
    from app.zernio_whatsapp import _human_outgoing
    now = datetime(2026, 12, 8, 14, 40, tzinfo=timezone.utc)
    msgs = [{'direction': 'outgoing', 'sentVia': 'api', 'createdAt': '2026-12-08T14:35:00Z', 'id': 'a'},
            {'direction': 'outgoing', 'sentVia': 'whatsapp_app', 'createdAt': '2026-12-08T14:34:00Z', 'id': 'b'}]
    assert _human_outgoing(msgs, now) == {'id': 'b', 'via': 'whatsapp_app'}
    old = [{'direction': 'outgoing', 'sentVia': 'app', 'createdAt': (now - timedelta(hours=13)).isoformat(), 'id': 'c'}]
    assert _human_outgoing(old, now) is None
    assert _human_outgoing([{'direction': 'incoming', 'sentVia': 'app', 'createdAt': '2026-12-08T14:34:00Z'}], now) is None


def test_business_app_message_shape_seen_live():
    from datetime import datetime, timezone
    from app.zernio_whatsapp import _human_outgoing
    live = {'direction': 'outgoing', 'sentVia': None, 'metadata': {'source': 'whatsapp_business_app'},
            'sentAt': '2026-12-08T14:34:46.000Z', 'id': 'x'}
    assert is_human(live)
    assert _human_outgoing([live], datetime(2026, 12, 8, 14, 40, tzinfo=timezone.utc))['via'] == 'whatsapp_business_app'
