"""Owner (3 Dec 2026): سلة الرحائب has three customers — الياسمين (AB), Abid Fast Cargo (AFCT), عمران (the rest)."""
from decimal import Decimal

from app import billing_rules as b


def test_abid_claim_matches_payment_request_456403():
    d = {'number': '456403', 'party': 'مؤسسة سلة الرحائب للتجارة', 'invoice_no': 'AFCT - 1064', 'invoice_value': '29517',
         'duty': '2432.65', 'other': '0'}
    items = b.compute(d)
    claim = items[0]
    assert claim['party'] == b.ABID and claim['kind'] == 'claim'
    assert claim['amount'] == Decimal('10098.13')  # 2,432.65 + 800 + 1,400 + 300 + 4,427.55 + 737.93
    assert items[1]['party'] == b.SALLA and items[1]['kind'] == 'payable'


def test_afct_invoice_never_goes_to_omran_and_mark_forces_abid():
    d = {'number': '459414', 'party': 'سلة الرحائب', 'invoice_no': 'NO/AFCT - 1066', 'invoice_value': '32577', 'duty': '100'}
    assert b.compute(d)[0]['party'] == b.ABID
    d2 = {'number': '1', 'party': 'سلة الرحائب', 'invoice_no': 'X-1', 'invoice_value': '1000', 'contract': b.ABID_MARK}
    assert b.compute(d2)[0]['party'] == b.ABID
    d3 = {'number': '2', 'party': 'سلة الرحائب', 'invoice_no': 'IR-7231', 'invoice_value': '1000'}
    assert b.compute(d3)[0]['party'] == b.OMRAN
    assert b.ABID in b.all_parties()


def test_abid_group_declarations_are_marked(monkeypatch):
    calls = []
    monkeypatch.setattr(b, 'contract_mark', lambda n: '')
    monkeypatch.setattr(b, 'set_contract', lambda nums, contract, who, actor: calls.append((nums, contract, who)) or 'ok')
    import app.prospect_autopilot as pa
    monkeypatch.setattr(pa, 'system_user', lambda: 1)
    assert b.mark_from_group('A bid groun', 'رسالة مُعاد توجيهها 459414.pdf') == ['459414']  # the real group name
    calls.clear()
    assert b.mark_from_group('ABID FAST CARGO', 'بيان 459414 حاوية MSKU1234567 جوال 0551234567 ومرجع 20261129741871') == ['459414']
    assert calls == [(['459414'], b.ABID_MARK, 'قروب ABID FAST CARGO')]
    assert b.mark_from_group('قروب الياسمين', 'بيان 459999') == []
