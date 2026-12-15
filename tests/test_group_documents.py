"""Owner (4 Dec 2026): documents posted in the work groups go straight into the shipment files."""
import json

from app import group_documents as gd, load_vision, shipment_files
from app.storage import db, utcnow


def test_group_pdf_opens_and_files_the_shipment(monkeypatch):
    shipment_files.init()
    gd.init()
    with db() as c:
        c.execute("DELETE FROM shipment_files WHERE bill_no='CMAGRP123456'")
        c.execute("DELETE FROM group_document_reads WHERE message_id='gmsg-1'")
    monkeypatch.setenv('ZERNIO_API_KEY', 'k')
    monkeypatch.setattr(gd, 'download', lambda m, i, client, key: b'%PDF-1.4 fake')

    async def fake_extract(data):
        return {'document_kind': 'shipping_document', 'bill_no': 'CMAGRP123456', 'consignee': 'KOBAC GENERAL TRADING LLC',
                'container_numbers': ['BEAU6111122'], 'shipping_line': 'CMA CGM', 'pod': 'JEDDAH'}
    monkeypatch.setattr(load_vision, 'extract_pdf', fake_extract)
    m = {'message_id': 'gmsg-1', 'media': 1, 'media_ids': 'mid1', 'account_id': 'a', 'conversation_id': 'c',
         'group_name': 'ميناء جدة', 'text': ''}
    out = gd.ingest(m)
    assert out and out[0][0] == 'CMAGRP123456'
    row = shipment_files.find('CMAGRP123456')[0]
    assert 'KOBAC' in row['customer'] and 'ميناء جدة' in row['history']
    assert gd.ingest(m) == []  # read once


def test_whatsapp_web_group_file_is_not_asked_from_the_provider(monkeypatch):
    """15 Dec 2026: files of the groups read from WhatsApp Web («waweb:…») were requested from Zernio → 400/404."""
    monkeypatch.setenv('ZERNIO_API_KEY', 'k')
    asked = []
    monkeypatch.setattr(gd, 'download', lambda *a: asked.append(a) or b'')
    assert gd.ingest({'message_id': 'waweb:gd-1', 'media': 1, 'media_ids': '', 'account_id': 'waweb',
                      'conversation_id': 'waweb:Abid fast / Afaq twiq', 'group_name': 'Abid fast / Afaq twiq', 'text': ''}) == []
    assert asked == []


def test_whatsapp_web_groups_in_the_unanswered_watch(monkeypatch):
    """15 Dec 2026: أمجد's work groups alerted the managers as unanswered customers, and every WhatsApp Web group was
    looked up at the provider (400). A customer group still alerts, unless somebody else answered in it."""
    import asyncio
    import datetime as dt
    from app import group_watch as gw, no_wait
    t0 = dt.datetime(2031, 5, 6, 9, 0, tzinfo=dt.timezone.utc)
    m = dt.timedelta(minutes=1)
    ask = 'Please confirm the clearance charges for this shipment'

    def clean():
        with db() as c:
            c.execute("DELETE FROM whatsapp_group_messages WHERE message_id LIKE 'waweb:watch-%%'")

    def put(i, group, who, text, at):
        assert gw.store('waweb', 'waweb:' + group, group, f'waweb:watch-{i}', 'incoming', '', who, text, 0, at)

    async def provider(*a, **k):
        raise AssertionError('a WhatsApp Web group must not be read from the provider')
    sent = []

    async def deliver(text):
        sent.append(text)
    monkeypatch.setattr(no_wait, 'answered_after', provider)
    gw.init()
    clean()
    try:
        put(1, 'تحاويل شدرة', 'ابو عوض', ask, t0)
        put(2, 'Abid fast / Afaq twiq', 'Abid', ask, t0)
        put(3, 'A bid two', 'Abid', ask, t0)
        put(4, 'A bid two', 'Faris', 'ok', t0 + 5 * m)
        asyncio.run(gw.check(t0 + 35 * m, deliver))
        assert len(sent) == 1 and 'Abid fast' in sent[0]
        assert 'شدرة' not in gw.list_text(t0 + 35 * m)
    finally:
        clean()
