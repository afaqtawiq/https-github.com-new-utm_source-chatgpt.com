"""Synthetic acceptance tests for the all-company balance control."""
import datetime as dt
import importlib.util
import pathlib
import sys
import types
import unittest
from unittest.mock import Mock, patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
storage = types.ModuleType('app.storage')
storage.db = Mock(side_effect=AssertionError('unexpected database access'))
with patch.dict(sys.modules, {'app.storage': storage}):
    from app import noura_balances as nb
    from app import noura_accounts as na

DAY = na.START

def doc(i, kind, amount, *, status='posted', party=1, owner=1, currency='SAR', **kw):
    return dict(id=i, owner_id=owner, owner_name='آفاق', counterparty_id=party,
        party_name=f'Company {party}', currency=currency, kind=kind, status=status,
        amount_minor=amount, document_date=DAY, source_role='detail', confirmed=True, **{}) | kw

def entry(i, d, signed, side='receivable', phase='posting', when=DAY):
    return dict(id=i, document_id=d, signed_minor=signed, side=side, phase=phase,
        created_at=dt.datetime.combine(when, dt.time.min, na.RIYADH))

class AllBalancesTests(unittest.TestCase):
    def test_claim_receipt_and_paid_expense_separate(self):
        docs = [doc(1,'claim',10000), doc(2,'receipt',3000), doc(3,'expense',5000,party=2),
                doc(4,'payment',5000,party=2), doc(5,'payable',7000,party=3),
                doc(6,'claim',9000,status='draft',party=4)]
        entries = [entry(1,1,10000),entry(2,2,-3000),entry(3,3,5000,'payable'),
                   entry(4,4,-5000,'payable'),entry(5,5,7000,'payable')]
        p = nb.project(docs,entries,DAY)
        t = p['totals'][0]
        self.assertEqual((t['receivable'],t['payable'],t['net'],t['draft_receivable']), (7000,7000,0,9000))
        self.assertEqual(len(p['accounts']),4)

    def test_advances_not_hidden_and_currency_owner_not_combined(self):
        docs=[doc(1,'claim',10000),doc(2,'receipt',12000,party=2),
              doc(3,'payable',4000,currency='USD'),doc(4,'claim',5000,owner=2)]
        entries=[entry(1,1,10000),entry(2,2,-12000),entry(3,3,4000,'payable'),entry(4,4,5000)]
        p=nb.project(docs,entries,DAY)
        self.assertEqual(len(p['totals']),3)
        t=next(t for t in p['totals'] if t['owner_id']==1 and t['currency']=='SAR')
        self.assertEqual((t['receivable'],t['customer_advance'],t['net']),(10000,12000,-2000))

    def test_reversals_as_of_and_excluded(self):
        docs=[doc(1,'claim',10000,status='reversed'),doc(2,'claim',500,confirmed=False),
              doc(3,'claim',100,document_date=DAY-dt.timedelta(days=1)),
              doc(4,'claim',100,status='void'),doc(5,'claim',100,status='draft',source_role='summary')]
        entries=[entry(1,1,10000),entry(2,1,-10000,phase='reversal',when=DAY+dt.timedelta(days=1))]
        p=nb.project(docs,entries,DAY)
        self.assertEqual(p['totals'][0]['receivable'],10000)
        self.assertEqual(p['excluded'],[2,3,5])
        self.assertEqual(nb.project(docs,entries,DAY+dt.timedelta(days=1))['totals'][0]['receivable'],0)

    def test_no_posted_is_unavailable_not_zero(self):
        p=nb.project([doc(1,'claim',100,status='draft')],[],DAY)
        p.update(as_of=DAY,statements=dict(parties={},sources=0,review=0,historical=0,duplicates=0))
        self.assertIn('لا حركات مرحّلة',nb.text(p))
        self.assertIn('الأرصدة غير معلومة',nb.text(p))
        self.assertIn('مسودات لنا 1.00 SAR',nb.text(p))

    def test_duplicate_entries_rejected(self):
        with self.assertRaises(ValueError):
            nb.project([doc(1,'claim',10000)],[entry(1,1,10000),entry(1,1,10000)],DAY)

    def test_statement_source_is_not_added_to_posted(self):
        p=nb.project([doc(1,'claim',10000)],[entry(1,1,10000)],DAY)
        from decimal import Decimal
        p.update(as_of=DAY,statements=dict(parties={'Company 1':dict(claim=Decimal(100),payable=Decimal(10),receipt=Decimal(30))},
            sources=1,review=0,historical=0,duplicates=0))
        s=nb.text(p)
        self.assertIn('لا تُجمع أرقامهما',s)
        self.assertIn('100.00 SAR',s)
        self.assertIn('100.00 ريال',s)
        self.assertNotIn('200.00',s)
        self.assertIn('صافي الكشوف غير مؤكد',s)

if __name__=='__main__':
    unittest.main()
