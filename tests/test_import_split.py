"""Split of an import statement by party (no model): AB → الياسمين, other → عمران, another customer's declarations out."""
from decimal import Decimal

from app import import_split as s

ROWS = [
    {'sr': 1, 'date': '01/11/26', 'declaration': '417967', 'invoice': 'AB-584', 'value': '7000', 'zakat': '140', 'registry': '700', 'vat': '1050', 'other': '200', 'total': '1690'},
    {'sr': 2, 'date': '02/11/26', 'declaration': '418899', 'invoice': 'IR-7231', 'value': '20500', 'zakat': '410', 'registry': '800', 'vat': '3075', 'other': '200', 'total': '4085'},
    {'sr': 3, 'date': '10/11/26', 'declaration': '430034', 'invoice': 'INV/360 IR-7321', 'value': '', 'zakat': '', 'registry': '', 'vat': '', 'other': '', 'total': ''},
    {'sr': 4, 'date': '27/11/26', 'declaration': '456403', 'invoice': 'AFCT - 1064', 'value': '29517', 'zakat': '590.34', 'registry': '800', 'vat': '4428', 'other': '200', 'total': '5618'},
    {'sr': 5, 'date': '28/11/26', 'declaration': '458150', 'invoice': 'AB-596', 'value': '3000', 'zakat': '60', 'registry': '800', 'vat': '450', 'other': '200', 'total': '1110'},
    {'sr': 6, 'date': '28/11/26', 'declaration': '458151', 'invoice': 'AB-597', 'value': '5000', 'zakat': '100', 'registry': '700', 'vat': '750', 'other': '200', 'total': '1350'},
    {'sr': 7, 'date': '29/11/26', 'declaration': '459414', 'invoice': 'NO/AFCT - 1066', 'value': '32577', 'zakat': '651.54', 'registry': '800', 'vat': '4887', 'other': '200', 'total': '6138'},
    {'sr': 8, 'date': '29/11/26', 'declaration': '460000', 'invoice': 'IR-1', 'value': '1000', 'zakat': '30', 'registry': '800', 'vat': '150', 'other': '200', 'total': '780'},
]


def test_split():
    rows = s.check(ROWS)
    g = s.classify(rows, {'456403': 'Abid Fast Cargo Shipping LLC'})
    assert [r['declaration'] for r in g['الياسمين']] == ['417967', '458150', '458151']
    assert [r['declaration'] for r in g['عمران']] == ['418899', '430034', '460000']
    assert [r['declaration'] for r in g['Abid Fast Cargo Shipping LLC']] == ['456403']
    assert [r['declaration'] for r in g['للتأكيد']] == ['459414'] and 'Abid' in g['للتأكيد'][0]['issues'][0]
    assert s.total(g['الياسمين']) == Decimal('4150')
    issues = {r['declaration']: r['issues'] for rows_ in g.values() for r in rows_}
    assert issues['430034'] == ['بدون قيم في الكشف']
    assert any('الزكاة' in i for i in issues['460000'])            # 30 is not 2% of 1000
    assert any('السجل 800 بدل 700' in i for i in issues['458150'])  # Yasmen registry differs from the usual
    text = s.summary(g, Decimal('20771.34'))
    assert 'الياسمين: 3 بيان — 4,150.00' in text and 'مستبعد' in text and 'للمراجعة' in text
    assert s.pdf('الياسمين', g['الياسمين'], 'نوفمبر').startswith(b'%PDF')
