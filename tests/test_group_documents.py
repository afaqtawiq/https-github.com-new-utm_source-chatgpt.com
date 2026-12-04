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
