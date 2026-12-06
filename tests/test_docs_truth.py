import os
os.environ.setdefault('DATABASE_URL', 'postgresql://x@localhost/x')
from app import shipment_workflow as w


def test_filed_declaration_means_no_missing_documents():
    assert w.missing_docs({'docs': '["bl"]', 'declaration_no': '1210501', 'stage': 'arrived', 'steps': '{}'}) == []
    assert w.missing_docs({'docs': '["bl"]', 'declaration_no': '', 'stage': 'booked',
                           'steps': '{"delivery_order": {"status": "sent"}}'}) == []


def test_before_filing_documents_are_listed():
    assert w.missing_docs({'docs': '["bl"]', 'declaration_no': '', 'stage': 'booked', 'steps': '{}'}) == ['invoice', 'packing', 'origin']
