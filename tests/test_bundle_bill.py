import os
os.environ.setdefault('DATABASE_URL', 'postgresql://x@localhost/x')
from app.load_vision import promote_bill


def test_document_set_with_bill_becomes_shipping_document():
    f = promote_bill({'document_kind': 'commercial_invoice', 'bill_no': 'HLCUSGN2610BNFB3', 'container_numbers': ['TEMU 8961695']})
    assert f['document_kind'] == 'shipping_document'


def test_declaration_stays():
    f = promote_bill({'document_kind': 'customs_declaration', 'declaration_no': '459414', 'bill_no': 'HLCUSGN2610BNFB3',
                      'container_numbers': ['TEMU8961695']})
    assert f['document_kind'] == 'customs_declaration'


def test_no_containers_stays():
    assert promote_bill({'document_kind': 'other', 'bill_no': 'HLCUSGN2610BNFB3'})['document_kind'] == 'other'
