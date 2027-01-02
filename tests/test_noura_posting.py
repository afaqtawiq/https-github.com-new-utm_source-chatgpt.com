"""Private Noura posting: transaction, same-day cutoff and duplicate controls."""
import datetime as dt
import os
import unittest
from unittest.mock import patch

DAY=dt.date(2027,1,2)

@unittest.skipUnless(os.getenv('NOURA_TEST_DATABASE_URL'),'isolated Postgres not available')
class PostingTest(unittest.TestCase):
    def test_existing_debt_payment_only_and_atomic_replay(self):
        import uuid
        import psycopg
        from psycopg import sql
        from psycopg.rows import dict_row
        from contextlib import contextmanager, ExitStack
        # Import production storage against the isolated CI connection only.
        with patch.dict(os.environ,{'DATABASE_URL':os.environ['NOURA_TEST_DATABASE_URL']}):
            from app import finance_schema as schema, finance_service as ledger
            from app import noura_confirmed as nc, noura_posting as np

        namespace='noura_posting_'+uuid.uuid4().hex
        url=os.environ['NOURA_TEST_DATABASE_URL']
        with psycopg.connect(url,autocommit=True) as c:
            c.execute(sql.SQL('CREATE SCHEMA {}').format(sql.Identifier(namespace)))
        @contextmanager
        def database():
            with psycopg.connect(url,row_factory=dict_row) as c:
                c.execute(sql.SQL('SET search_path TO {}').format(sql.Identifier(namespace)))
                c.commit()
                yield c
        try:
            with database() as c:
                c.execute('CREATE TABLE users(id bigint PRIMARY KEY,role text)')
                c.execute("INSERT INTO users VALUES(7,'admin'),(8,'employee')")
                c.execute('CREATE TABLE shipments(id bigint PRIMARY KEY,is_test boolean)')
            with ExitStack() as stack:
                for module in (schema,ledger,nc,np):
                    stack.enter_context(patch.object(module,'db',database))
                stack.enter_context(patch.object(nc.na,'today',return_value=DAY))
                stack.enter_context(patch.dict(os.environ,{'NOURA_ACCOUNTS_ENABLED':'1'}))
                schema.init_storage()
                owner=ledger.create_party(dict(name='Owner',kind='owner',identity_ref='A',confirmed='1'),7)
                party=ledger.create_party(dict(name='Example supplier',kind='counterparty',identity_ref='B',confirmed='1'),7)
                nc.insert(dict(owner_id=owner,party_id=party,currency='SAR',side='payable',kind='checkpoint',
                    day=DAY.isoformat(),amount='9000.25',reference='statement',source_note='owner statement',confirmed='yes'),7)
                def doc(kind):
                    return ledger.create_document(dict(owner_id=owner,counterparty_id=party,kind=kind,currency='SAR',
                        amount='2500',document_date=DAY.isoformat(),source_ref=kind+' partial payment',source_locator='chat',
                        economic_ref=kind.upper()+':supplier:payment-1',source_role='detail',amount_basis='net',
                        idempotency_key=str(uuid.uuid4())),7)
                expense,payment=doc('expense'),doc('payment')
                for ids,mode,ack,actor in [([payment],'existing_balance',False,7),([expense],'existing_balance',True,7),
                    ([payment,expense],'existing_balance',True,7),([payment],'existing_balance',True,8)]:
                    with self.assertRaises(ValueError):
                        np.preview(ids,mode,ack,actor)
                plan,preview=np.preview([payment],'existing_balance',True,7)
                self.assertIn('6500.25 SAR',preview)
                self.assertIn(f'#{expense}',preview)
                # A failed secondary ledger write rolls back the reviewed/posted entry and the void.
                real_audit=ledger.audit
                def fail_final(c,actor,action,*args):
                    if action=='noura_confirmed_post':
                        raise RuntimeError('synthetic failure')
                    return real_audit(c,actor,action,*args)
                with patch.object(ledger,'audit',fail_final),self.assertRaises(RuntimeError):
                    np.execute(plan,7)
                with database() as c:
                    self.assertEqual({r['status'] for r in c.execute('SELECT status FROM finance_documents').fetchall()},{'draft'})
                    self.assertEqual(c.execute('SELECT count(*) n FROM finance_entries').fetchone()['n'],0)
                    self.assertEqual(len(nc.read_rows(c)),1)
                # Confirmation fails if evidence changes after preview.
                with database() as c:
                    c.execute("UPDATE finance_documents SET notes='changed after preview' WHERE id=%s",(payment,))
                with self.assertRaises(ValueError):
                    np.execute(plan,7)
                plan,preview=np.preview([payment],'existing_balance',True,7)
                result=np.execute(plan,7)
                self.assertIn('6500.25 SAR',result)
                with self.assertRaises(ValueError):
                    np.execute(plan,7)
                with database() as c:
                    states={r['id']:r['status'] for r in c.execute('SELECT id,status FROM finance_documents').fetchall()}
                    self.assertEqual(states,{expense:'void',payment:'posted'})
                    entry=c.execute('SELECT * FROM finance_entries').fetchone()
                    self.assertEqual((entry['document_id'],entry['signed_minor'],entry['actor_id']),(payment,-250000,7))
                    self.assertEqual(nc.project(nc.read_rows(c),DAY)[0]['balance_minor'],650025)
                    self.assertEqual(len(nc.read_rows(c)),2)
        finally:
            with psycopg.connect(url,autocommit=True) as c:
                c.execute(sql.SQL('DROP SCHEMA {} CASCADE').format(sql.Identifier(namespace)))
