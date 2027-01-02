"""Approved independent balances must not double count pre-checkpoint activity."""
import datetime as dt
import os
import types
import sys
import unittest
from unittest.mock import Mock, patch

storage=types.ModuleType('app.storage')
storage.db=Mock(side_effect=AssertionError('unexpected database access'))
with patch.dict(sys.modules,{'app.storage':storage}):
    from app import noura_confirmed as nc

DAY=dt.date(2026,12,29)
NEXT=dt.date(2027,1,2)

def form(**kwargs):
    return dict(owner_id='1',party_id='3',currency='SAR',side='receivable',kind='checkpoint',
                day=DAY.isoformat(),amount='100.25',reference='statement-1',declaration='',
                source_note='approved statement',confirmed='yes') | kwargs

def row(i, **kwargs):
    return nc.parse(form(**kwargs),NEXT) | dict(id=i,owner_name='Owner',party_name='Client')

class ConfirmedTests(unittest.TestCase):
    def test_checkpoint_plus_claim_minus_receipt(self):
        rows=[row(1),row(2,kind='increase',day=NEXT.isoformat(),amount='34.13',
                         reference='AB1',declaration='100'),
              row(3,kind='decrease',day=NEXT.isoformat(),amount='20.00',reference='transfer1')]
        a=nc.project(rows,NEXT)[0]
        self.assertEqual(a['balance_minor'],11438)
        self.assertEqual(nc.project(rows,DAY)[0]['balance_minor'],10025)
        self.assertIn('114.38 SAR',nc.text([a]))

    def test_duplicate_and_historical_are_rejected(self):
        r=row(1)
        claim=row(2,kind='increase',day=NEXT.isoformat(),amount='34.13',reference='AB1',declaration='100')
        for x in (r,claim | {'day':DAY},claim | {'ref_key':'increase:newref'}):
            prev=[r,claim] if x['ref_key']=='increase:newref' else [r]
            with self.assertRaises(ValueError):
                nc.validate_history(x,prev)
        with self.assertRaises(ValueError):
            nc.validate_history(claim,[])
        nc.validate_history(claim,[r])

    def test_same_day_only_with_exact_checkpoint_anchor(self):
        checkpoint=row(10,side='payable',day=NEXT.isoformat(),amount='9000.25')
        payment=row(11,side='payable',kind='decrease',day=NEXT.isoformat(),amount='2500',reference='FINANCE-DOC-77')
        for candidate in (payment,payment | {'after_checkpoint_id':9}):
            with self.assertRaises(ValueError):
                nc.validate_history(candidate,[checkpoint])
            self.assertEqual(nc.project([checkpoint,candidate],NEXT)[0]['balance_minor'],900025)
        approved=payment | {'after_checkpoint_id':10,'official_document_id':77}
        nc.validate_history(approved,[checkpoint])
        self.assertEqual(nc.project([checkpoint,approved],NEXT)[0]['balance_minor'],650025)
        with self.assertRaises(ValueError):
            nc.validate_history(approved,[checkpoint,approved])

    def test_future_missing_confirmation_and_non_exact_fail(self):
        for changes in ({'confirmed':''},{'day':'2027-01-03'},{'amount':'1.001'},{'amount':'--5'},{'source_note':''}):
            with self.assertRaises(ValueError):
                nc.parse(form(**changes),NEXT)
        self.assertEqual(nc.parse(form(amount='0'),NEXT)['amount_minor'],0)
        self.assertEqual(nc.parse(form(amount='-1.15'),NEXT)['amount_minor'],-115)

    @unittest.skipUnless(os.getenv('NOURA_TEST_DATABASE_URL'),'isolated Postgres not available')
    def test_postgres_approved_writes_and_read(self):
        import uuid
        import psycopg
        from psycopg import sql
        from psycopg.rows import dict_row
        from contextlib import contextmanager
        schema='noura_confirmed_'+uuid.uuid4().hex
        url=os.environ['NOURA_TEST_DATABASE_URL']
        with psycopg.connect(url,autocommit=True) as c:
            c.execute(sql.SQL('CREATE SCHEMA {}').format(sql.Identifier(schema)))
        @contextmanager
        def database():
            with psycopg.connect(url,row_factory=dict_row) as c:
                c.execute(sql.SQL('SET search_path TO {}').format(sql.Identifier(schema)))
                c.commit()
                yield c
        try:
            with database() as c:
                c.execute("CREATE TABLE finance_party_display(id bigint,name text,kind text,confirmed boolean)")
                c.execute("INSERT INTO finance_party_display VALUES (1,'Owner','owner',true),(3,'Client','counterparty',true)")
                c.execute("CREATE TABLE finance_documents(id bigint)")
                c.execute("INSERT INTO finance_documents VALUES (99)")
            with patch.object(nc,'db',database),patch.object(nc.na,'today',return_value=NEXT),patch.dict(os.environ,{'NOURA_ACCOUNTS_ENABLED':'1'}):
                nc.insert(form(),42)
                claim=form(kind='increase',day=NEXT.isoformat(),amount='34.13',reference='AB1',declaration='100')
                nc.insert(claim,42)
                with self.assertRaises(ValueError):
                    nc.insert(claim,42)
                with self.assertRaises(ValueError):
                    nc.insert(form(party_id='4'),42)
                parties,rows=nc.workspace()
                self.assertEqual(len(rows),2)
                self.assertEqual(nc.project(rows,NEXT)[0]['balance_minor'],13438)
                self.assertTrue(all(r['actor']==42 for r in rows))
                with database() as c:
                    self.assertEqual(c.execute('SELECT id FROM finance_documents').fetchone()['id'],99)
        finally:
            with psycopg.connect(url,autocommit=True) as c:
                c.execute(sql.SQL('DROP SCHEMA {} CASCADE').format(sql.Identifier(schema)))

    def test_later_checkpoint_replaces_not_adds_and_keeps_other_accounts_separate(self):
        rows=[row(1),row(2,kind='increase',day='2026-12-30',amount='31.00',reference='N1'),
              row(3,day='2026-12-31',amount='80.00',reference='statement-2'),
              row(4,party_id='4',amount='20.00'),row(5,kind='increase',day=NEXT.isoformat(),amount='1.00',reference='N2')]
        result=nc.project(rows,NEXT)
        self.assertEqual([r['balance_minor'] for r in result],[8100,2000])
        nc.validate_history(rows[2],rows[:2])

if __name__=='__main__':
    unittest.main()
