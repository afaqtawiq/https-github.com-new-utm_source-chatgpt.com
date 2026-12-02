"""New عمران contract (marked declarations only) and the estimated monthly profit."""
from decimal import Decimal

from app import billing_rules as br


def test_new_contract_amounts():
    base = {'number': '1', 'kind': 'import', 'party': 'سلة الرحائب', 'invoice_value': '10000', 'supplier': 'X TRADING'}
    old = br.compute(base)
    new = br.compute({**base, 'contract': br.OMRAN_500})
    assert old[0]['amount'] == Decimal('2300.00') and old[1]['amount'] == Decimal('1050.00')   # 800+1500 ; (600+1500)/2
    assert new[0]['amount'] == Decimal('2000.00') and new[0]['components']['registry'] == Decimal('500.00')
    assert new[1]['party'] == br.SALLA and new[1]['amount'] == Decimal('1350.00')               # 600 + 1500/2
    # Afaq: 2000 - 1350 = 650 = half the VAT (750) - 100 on the registry
    assert new[0]['amount'] - new[1]['amount'] == Decimal('650.00')


def test_yasmen_untouched_by_contract():
    d = {'number': '2', 'kind': 'import', 'party': 'سلة الرحائب', 'invoice_value': '1000', 'invoice_no': 'AB1', 'contract': br.OMRAN_500}
    assert br.compute(d)[0]['party'] == br.YASMEN


def test_profit_report_empty_month():
    from app import monthly_profit
    assert 'لا توجد بيانات' in monthly_profit.report('1999-01') or 'الربح' in monthly_profit.report('1999-01')
