"""Synthetic-only checks for the Noura cutover; optional real Postgres in CI."""
import asyncio
import datetime as dt
import importlib.util
import os
import pathlib
import sys
import types
import unittest
from contextlib import contextmanager
from decimal import Decimal as D
from unittest.mock import Mock, patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
storage = types.ModuleType('app.storage')
storage.db = Mock(side_effect=AssertionError('unexpected database access'))
storage.log = storage.utcnow = Mock()
with patch.dict(sys.modules, {'app.storage': storage}):
    def load(name):
        spec = importlib.util.spec_from_file_location('_test_noura_' + name, ROOT / 'app' / (name + '.py'))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    na, br, mp = load('noura_accounts'), load('billing_rules'), load('monthly_profit')

DAY = na.START
END = DAY + dt.timedelta(days=1)


def item(number='100', date=str(DAY), **kw):
    return {'number': number, 'kind': 'import', 'date': date, 'party': 'سلة الرحائب',
            'supplier': 'الياسمين', 'invoice_no': 'AB-1', 'invoice_value': '7000',
            'duty': '434.53', 'other': '15', 'claim_amount': '4124.53', **kw}


def normalized(**kw):
    return na.normalize(item(**kw), br.YASMEN, DAY, br, '')


def batch(*rows, problem=''):
    return {'rows_json': list(rows), 'problem': problem}


def project(*batches, **kw):
    with patch.dict(sys.modules, {'app.monthly_profit': mp}):
        return na.project(batches, DAY, END, **kw)


class NouraTests(unittest.TestCase):
    def test_existing_formula_and_customs_excluded(self):
        row = normalized()
        self.assertEqual(row['problem'], '')
        d = project(batch(row), expense_minor=5000, expense_count=1)
        self.assertEqual(d['income'], D('3675'))
        self.assertEqual(d['passthrough'], D('449.53'))
        self.assertEqual(d['share'], D('825'))
        self.assertEqual(d['profit'], D('2800'))

    def test_history_only_not_income(self):
        r = normalized(date='2026-12-16')
        d = project(batch(r))
        self.assertEqual((d['included'], d['historical'], d['profit']), (0, 1, 0))

    def test_conflicting_old_date_held(self):
        d = project(batch(normalized()), batch(normalized(date='2026-12-16')))
        self.assertEqual((d['included'], d['review']), (0, 1))

    def test_identical_overlap_once(self):
        row = normalized()
        d = project(batch(row), batch(row))
        self.assertEqual((d['included'], d['duplicates']), (1, 1))

    def test_conflicting_amount_holds_declaration(self):
        d = project(batch(normalized()), batch(normalized(claim_amount='1')))
        self.assertEqual((d['included'], d['review']), (0, 1))

    def test_no_missing_or_future_date(self):
        for date in ('', None, '2026-12-18', 'invalid'):
            self.assertTrue(normalized(date=date)['problem'])

    def test_invalid_or_missing_party(self):
        for party in ('', None):
            self.assertTrue(normalized(party=party)['problem'])

    def test_mismatch_total_holds_batch(self):
        self.assertTrue(na.total_problem([item()], '100'))
        self.assertEqual(na.total_problem([item()], '4124.53'), '')
        self.assertEqual(project(batch(normalized(), problem='total mismatch'))['included'], 0)

    def test_receipt_is_not_profit_and_duplicate_ref_is_counted_once(self):
        r = na.normalize_payment({'date': str(DAY), 'ref': 'BANK-1', 'amount': '2500'}, br.YASMEN, DAY)
        d = project(batch(r), batch(r))
        self.assertEqual((d['receipts'], d['profit'], d['duplicates'], d['included']), (D('2500'), 0, 1, 0))
        self.assertTrue(na.normalize_payment({'date': str(DAY), 'amount': '2500'}, br.YASMEN, DAY)['problem'])

    def test_empty_and_non_sar_not_profit(self):
        d = project(batch(problem='payment statement'), foreign_count=1)
        self.assertEqual((d['included'], d['profit'], d['review'], d['foreign_count']), (0, 0, 1, 1))

    def test_new_omran_contract_preserved(self):
        r = na.normalize(item(supplier='عمران', invoice_no='IR-1', invoice_value='1000',
                              duty=0, other=0, claim_amount='650'), br.OMRAN, DAY, br, br.OMRAN_500)
        d = project(batch(r))
        self.assertEqual((d['income'], d['share'], d['profit']), (D('650'), D('675'), D('-25')))

    def test_cutoff_at_riyadh_midnight(self):
        self.assertEqual(na.CUTOFF.astimezone(dt.timezone.utc).isoformat(), '2026-12-16T21:00:00+00:00')
        with self.assertRaises(ValueError):
            # The date guard must run before init, extraction, or any write.
            import app
            from unittest.mock import AsyncMock
            si = types.SimpleNamespace(extract_result=AsyncMock())
            with patch.object(app, 'billing_rules', br, create=True), patch.object(app, 'statement_import', si, create=True):
                asyncio.run(na.ingest(b'fake', 'text/csv', 'old.csv', received_at=na.CUTOFF-dt.timedelta(seconds=1)))

    @unittest.skipUnless(os.getenv('NOURA_TEST_DATABASE_URL'), 'isolated Postgres not available')
    def test_postgres_archive_intake_and_queue(self):
        import uuid
        import psycopg
        from psycopg import sql
        from psycopg.rows import dict_row
        url = os.environ['NOURA_TEST_DATABASE_URL']
        schema = 'noura_test_' + uuid.uuid4().hex
        with psycopg.connect(url, autocommit=True) as conn:
            conn.execute(sql.SQL('CREATE SCHEMA {}').format(sql.Identifier(schema)))

        @contextmanager
        def database():
            with psycopg.connect(url, row_factory=dict_row) as c:
                c.execute(sql.SQL('SET search_path TO {}').format(sql.Identifier(schema)))
                yield c

        try:
            with database() as c:
                c.execute('CREATE TABLE billing_declarations(id INT, info TEXT)')
                c.execute("INSERT INTO billing_declarations VALUES(1,'historical')")
                c.execute('CREATE TABLE finance_documents(kind TEXT,currency TEXT,amount_minor INT,created_at TIMESTAMPTZ,document_date DATE,status TEXT)')
                c.execute("INSERT INTO finance_documents VALUES('expense','SAR',100000,%s,%s,'posted'),('expense','SAR',5000,%s,%s,'posted')",
                          (na.CUTOFF-dt.timedelta(seconds=1), DAY, na.CUTOFF, DAY))
                c.execute('CREATE TABLE billing_contract_marks(number TEXT,contract TEXT)')
            import app
            from unittest.mock import AsyncMock
            si = types.SimpleNamespace(extract_result=AsyncMock(return_value=([item()], '4124.53')),
                                       content_for=lambda *args: [], table_text=lambda *args: 'test',
                                       party_from=lambda name: br.YASMEN)
            def outbox(c):
                c.execute('''CREATE TABLE IF NOT EXISTS owner_outbox(id BIGSERIAL PRIMARY KEY, body TEXT NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), sent_at TIMESTAMPTZ)''')
            owner = types.SimpleNamespace(_outbox=outbox)
            with patch.object(na, 'db', database), patch.object(br, 'db', database), patch.object(br, 'init', lambda: None), \
                patch.object(app, 'billing_rules', br, create=True), patch.object(app, 'statement_import', si, create=True), \
                patch.object(app, 'owner_briefing', owner, create=True), patch.dict(sys.modules, {'app.monthly_profit': mp, 'app.owner_briefing': owner}), \
                patch.dict(os.environ, {'NOURA_ACCOUNTS_ENABLED':'1'}):
                na.init()
                with database() as c:
                    c.execute("UPDATE billing_declarations SET info='changed' WHERE id=1")
                a = asyncio.run(na.ingest(b'number,amount\n100,4124.53', 'text/csv', 'test.csv', received_at=na.CUTOFF))
                b = asyncio.run(na.ingest(b'number,amount\n100,4124.53', 'text/csv', 'test.csv', received_at=na.CUTOFF))
                self.assertIn('حُفظ أصل', a)
                self.assertIn('مسبقًا', b)
                d = na.compute(DAY, END)
                self.assertEqual((d['included'], d['profit']), (1, D('2800')))
                with database() as c:
                    bid = c.execute('SELECT id FROM noura_statement_batches').fetchone()['id']
                na.review_batch(bid, 'exclude', 1, 'duplicate review')
                self.assertEqual(na.compute(DAY, END)['included'], 0)
                na.review_batch(bid, 'restore', 1, 'review confirmed')
                self.assertEqual(na.compute(DAY, END)['included'], 1)
                with database() as c:
                    self.assertEqual(c.execute('SELECT COUNT(*) n FROM noura_batch_reviews').fetchone()['n'], 2)
                    self.assertEqual(c.execute('SELECT COUNT(*) n FROM noura_statement_batches').fetchone()['n'], 1)
                self.assertTrue(na.queue_daily(DAY))
                self.assertFalse(na.queue_daily(DAY))
                with database() as c:
                    self.assertEqual(c.execute("SELECT row_data->>'info' info FROM noura_archive WHERE source_table='billing_declarations'").fetchone()['info'], 'historical')
                    self.assertEqual(c.execute('SELECT COUNT(*) n FROM owner_outbox').fetchone()['n'], 1)
                    self.assertEqual(c.execute('SELECT COUNT(*) n FROM billing_declarations').fetchone()['n'], 1)
        finally:
            with psycopg.connect(url, autocommit=True) as conn:
                conn.execute(sql.SQL('DROP SCHEMA {} CASCADE').format(sql.Identifier(schema)))


if __name__ == '__main__':
    unittest.main()
