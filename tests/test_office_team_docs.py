"""Owner, 29 Dec 2026: a shipment PDF from the team reaches both سلطان and فيصل, even when it carries a SABER certificate."""
from app.office_inbox import dispatch_departments


def test_combined_pdf_with_saber_goes_to_both_desks():
    combined = {'document_kind': 'shipping_document', 'bill_no': 'NGF587002JVT', 'saber_included': True}
    assert dispatch_departments('containers', True, '', [combined]) == ['containers', 'saber', 'clearance']


def test_team_shipment_document_without_keywords_reaches_both():
    assert dispatch_departments('containers', True, '', [{'document_kind': 'other'}]) == ['containers', 'clearance']
