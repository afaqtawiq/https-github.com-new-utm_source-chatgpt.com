"""Owner (3 Dec 2026): every desk sees everything that happened to a shipment."""
import json

from app import shipment_activity as sa
from app.storage import db, utcnow


def test_refs_find_bl_container_declaration():
    r = sa.refs('Payment Confirmation - B/L HLCUSGN2610BKGW9 - Container: TGBU 5736561 - بيان 459414')
    assert 'HLCUSGN2610BKGW9' in r and 'TGBU5736561' in r and '459414' in r


def test_record_lands_in_the_named_file_and_card_shows_it():
    from app import shipment_files
    shipment_files.init()
    with db() as c:
        c.execute("DELETE FROM shipment_files WHERE bill_no IN ('HLCUTEST2610ABC9','OTHERBL12345')")
        for bill, box in (('HLCUTEST2610ABC9', 'TGBU5736561'), ('OTHERBL12345', 'MSCU1234565')):
            c.execute('''INSERT INTO shipment_files(bill_no,customer,containers,created_at,updated_at)
                VALUES(%s,'مواقيد',%s,%s,%s)''', (bill, json.dumps([box]), utcnow(), utcnow()))
    assert sa.mail_out('saudiarabia@service.hlag.com', 'Payment Confirmation - B/L HLCUTEST2610ABC9', 'receipt', 1) == ['HLCUTEST2610ABC9']
    assert sa.group_message('ميناء جدة', 'الحاوية TGBU 5736561 نزلت', False, 'رامي') == ['HLCUTEST2610ABC9']
    assert sa.mail_out('x@y.com', 'nothing here', 'hello') == []
    row = shipment_files.find('HLCUTEST2610ABC9')[0]
    card = shipment_files.card(row)
    assert 'آخر الحركات' in card and 'saudiarabia@service.hlag.com' in card and 'رامي' in card
    other = shipment_files.find('OTHERBL12345')[0]
    assert 'saudiarabia' not in shipment_files.card(other)
