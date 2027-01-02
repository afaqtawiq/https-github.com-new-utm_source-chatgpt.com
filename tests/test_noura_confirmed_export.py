"""Approved Noura PDFs/XLSX are exact synthetic snapshots, not legacy ledger totals."""
import asyncio
from datetime import date
import io
import os
import sys
import types
import unittest
from contextlib import contextmanager, nullcontext
from unittest.mock import Mock, AsyncMock, patch
import app

storage=types.ModuleType('app.storage')
storage.db=Mock(side_effect=AssertionError('unexpected database access'))
with patch.dict(sys.modules,{'app.storage':storage}):
    from app import noura_confirmed_export as ex

DAY=date(2027,1,2)

def row(i,kind,amount,**kw):
    return dict(id=i,owner_id=1,owner_name='Example owner',party_id=2,party_name='Example supplier',
        currency='SAR',side='payable',kind=kind,day=DAY,amount_minor=amount,reference='ref-'+str(i),
        declaration='',source_note='synthetic evidence') | kw

def rows():
    return [row(1,'checkpoint',900025),row(2,'decrease',250000,after_checkpoint_id=1,official_document_id=77),
            row(3,'checkpoint',8000,party_id=4,party_name='Example customer',currency='USD',side='receivable',
                source_note='=HYPERLINK("https://example.invalid","do not execute")')]

class NouraExportTests(unittest.TestCase):
    def test_exact_report_pdf_excel_and_no_formula_injection(self):
        from openpyxl import load_workbook
        from pypdf import PdfReader
        data=ex.report(rows(),DAY)
        self.assertEqual(len(data['totals']),2)
        a=next(a for a in data['accounts'] if a['currency']=='SAR')
        self.assertEqual(a['balance_minor'],650025)
        self.assertTrue(data['rows'][-1]['active'])
        self.assertIn('6,500.25 SAR',ex.summary(data))
        assets=ex.build(data)
        self.assertTrue(assets['pdf'].startswith(b'%PDF-'))
        self.assertGreaterEqual(len(PdfReader(io.BytesIO(assets['pdf'])).pages),1)
        wb=load_workbook(io.BytesIO(assets['xlsx']))
        try:
            self.assertEqual(wb.sheetnames,['الإجماليات','الأرصدة','الحركات'])
            self.assertTrue(wb['الأرصدة'].sheet_view.rightToLeft)
            values=list(wb['الأرصدة'].values)
            self.assertIn(6500.25,[r[8] for r in values[3:]])
            self.assertIn(80,[r[8] for r in values[3:]])
            formula=next(c for cells in wb['الحركات'].iter_rows() for c in cells if isinstance(c.value,str) and c.value.startswith('=HYPERLINK'))
            self.assertEqual(formula.data_type,'s')
        finally: wb.close()
        specific=ex.report(rows(),DAY,'example supplier')
        self.assertEqual(len(specific['accounts']),1)
        self.assertEqual(specific['totals'][0]['payable'],650025)
        with self.assertRaises(ValueError):
            ex.report(rows(),DAY,'Example')
        self.assertEqual(ex.report([],DAY)['totals'],[])
        self.assertIn('غير معلوم',ex.summary(ex.report([],DAY)))

    def test_owner_only_recipient(self):
        with patch.dict(os.environ,{'WHATSAPP_COMMAND_OWNER':'0500000001'}):
            self.assertEqual(ex.verified_chat(('+966500000001','c1')),('966500000001','c1'))
            for chat in (None,('966500000009','c1'),('966500000001',''),('group:966500000001','c1')):
                self.assertIsNone(ex.verified_chat(chat))

    @unittest.skipUnless(os.getenv('NOURA_TEST_DATABASE_URL'),'isolated Postgres required')
    def test_stored_pair_is_immutable_and_whatsapp_attempts_once(self):
        import uuid
        import psycopg
        from psycopg import sql
        from psycopg.rows import dict_row
        schema='noura_export_'+uuid.uuid4().hex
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
            with patch.object(ex,'db',database),patch.dict(os.environ,{'WHATSAPP_COMMAND_OWNER':'0500000001'}):
                data=ex.report(rows(),DAY)
                assets=ex.build(data)
                token=ex.save(data,assets)
                for k in ex.MIMES:
                    self.assertEqual(ex.get(token,k),(ex.filename(DAY,k),assets[k]))
                self.assertIsNone(ex.get('invalid','pdf'))
                self.assertIsNone(ex.get(token,'other'))
                z=types.ModuleType('app.zernio_whatsapp')
                z.WhatsAppBlocked=type('WhatsAppBlocked',(Exception,),{})
                z.account_id=lambda:'synthetic-account'
                z.dispatch_guard=lambda guard:nullcontext()
                z.send_document=AsyncMock(return_value={'status':'accepted'})
                z.send_spreadsheet=AsyncMock(return_value={'status':'partial'})
                with patch.object(app,'zernio_whatsapp',z,create=True),patch.dict(sys.modules,{'app.zernio_whatsapp':z}):
                    bad=asyncio.run(ex.deliver(('966500000009','c1'),token,data,assets))
                    self.assertEqual(bad,{'pdf':'no_chat','xlsx':'no_chat'})
                    z.send_document.assert_not_called()
                    good=asyncio.run(ex.deliver(('966500000001','c1'),token,data,assets))
                    self.assertEqual(good,{'pdf':'accepted','xlsx':'partial'})
                    again=asyncio.run(ex.deliver(('966500000001','c1'),token,data,assets))
                    self.assertEqual(again,{'pdf':'already','xlsx':'already'})
                    self.assertEqual(z.send_document.call_args.args[1],assets['pdf'])
                    self.assertEqual(z.send_spreadsheet.call_args.args[1],assets['xlsx'])
                    z.send_document.assert_awaited_once()
                    z.send_spreadsheet.assert_awaited_once()
        finally:
            with psycopg.connect(url,autocommit=True) as c:
                c.execute(sql.SQL('DROP SCHEMA {} CASCADE').format(sql.Identifier(schema)))
