"""Attachments are re-read through the working /whatsapp/media/{id} URL (the /attachments/{n} path answers 404)."""
from app import group_watch, manager_actions


def test_pseudo_payload_carries_media_url():
    p = manager_actions.pseudo_payload('wamid.X', 'conv1', 'acc1', 2, 'abc123')
    atts = p['message']['attachments']
    assert len(atts) == 3 and atts[2]['url'] == '/api/v1/whatsapp/media/abc123?accountId=acc1'
    assert manager_actions.pseudo_payload('m', 'c', 'a', 0, None)['message']['attachments'] == []


def test_group_media_ids():
    atts = [{'payload': {'id': 'm1'}}, {'url': 'https://zernio.com/api/v1/whatsapp/media/m2?accountId=acc'}, {'fileName': 'x.pdf'}]
    assert group_watch.media_ids(atts, 'acc') == 'm1,m2,'
