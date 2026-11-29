"""Encrypted one-time finance bundle on isolated PostgreSQL with synthetic data: a new customer card, draft claims
with their original PDF, no touching of another party's records, single run, immutable files."""
import base64
import hashlib
import os
import secrets
import sys
from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote, urlencode, urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def pdf(tag):
    return b'%PDF-1.4\n% synthetic ' + tag.encode() + b'\n%%EOF\n'


def bundle():
    docs = []
    for ref, ship, amount in (('900005', 1, '3268.10'), ('900003', 2, '10098.12')):
        content = pdf(ref)
        docs.append({'customs_ref': ref, 'date': '2026-11-27', 'amount': amount, 'source_ref': f'Payment Request — Shipment {ship} | Customs declaration {ref}',
                     'source_locator': f'file-{ref}.pdf', 'amount_raw': 'SAR ' + amount, 'notes': 'exporter only: Fixture Exporter LLC',
                     'filename': f'Payment-Request-{ref}.pdf', 'label': f'Shipment {ship}', 'sha256': hashlib.sha256(content).hexdigest(),
                     'pdf_b64': base64.b64encode(content).decode()})
    return {'key': 'fixture_seed_v1', 'party': {'name': 'Fixture Cargo LLC', 'identity_ref': 'customer:fixture-cargo',
                                                 'match': ['fixture cargo'], 'forbid': ['عمران']}, 'documents': docs}


def run():
    import uuid
    from app import finance_files, finance_schema, finance_seed, finance_service as ledger
    from app.storage import db, utcnow
    finance_schema.init_storage()
    with db() as c:
        actor = c.execute("INSERT INTO users(email,name,password_hash,role,created_at) VALUES('seed@fixture.invalid','seed','x','admin',%s) RETURNING id",
                          (utcnow(),)).fetchone()['id']
    owner = ledger.create_party(dict(name='آفاق تجريبي', kind='owner', identity_ref='OWN-1', confirmed='1'), actor)
    omran = ledger.create_party(dict(name='عمران (إقبال) Fixture Cargo', kind='counterparty', identity_ref='billing:عمران', confirmed='1'), actor)
    prior = ledger.create_document({'kind': 'claim', 'currency': 'SAR', 'amount': '800', 'document_date': '2026-11-27', 'amount_basis': 'gross',
                                    'source_role': 'detail', 'owner_id': str(owner), 'counterparty_id': str(omran), 'source_ref': 'x',
                                    'source_locator': 'y', 'economic_ref': 'IMPORT:900003:CLAIM:SAR', 'customs_ref': '900003',
                                    'idempotency_key': str(uuid.uuid4())}, actor)

    key = os.urandom(32)
    blob = finance_seed.encrypt(bundle(), key)
    assert b'Fixture Cargo' not in blob and b'10098.12' not in blob          # nothing readable in the repository file
    b = finance_seed.decrypt(blob, key)
    r = finance_seed.apply(b, actor)
    assert r['party_created'] and r['party_name'] == 'Fixture Cargo LLC' and r['party_id'] != omran, r   # the عمران party is never matched
    assert [x['id'] for x in r['other_parties_same_declaration']] == [prior]
    kept = r['kept_under_party']
    assert [(k['declaration'], k['amount_minor'], k['status'], k['file']) for k in kept] == [
        ('900005', 326810, 'draft', 'Payment-Request-900005.pdf'), ('900003', 1009812, 'draft', 'Payment-Request-900003.pdf')], kept
    assert sum(k['amount_minor'] for k in kept) == 1336622
    with db() as c:
        assert c.execute('SELECT status,counterparty_id FROM finance_documents WHERE id=%s', (prior,)).fetchone() == {'status': 'draft', 'counterparty_id': omran}
        assert c.execute('SELECT COUNT(*) n FROM finance_documents').fetchone()['n'] == 3   # two claims, no combined third
        assert 'Payment-Request-900005.pdf' in finance_files.section(c, kept[0]['doc'])
    assert finance_seed.apply(b, actor) == {'already_applied': True}
    with db() as c:
        assert c.execute('SELECT COUNT(*) n FROM finance_document_files').fetchone()['n'] == 2
    try:
        with db() as c:
            c.execute("UPDATE finance_document_files SET filename='x.pdf'")
        raise AssertionError('files must be immutable')
    except Exception as exc:
        assert 'immutable' in str(exc)
    # The owner then asks to void the wrong عمران draft: a mismatched expectation touches nothing.
    bad = finance_seed.apply_voids({'key': 'fixture_void_bad', 'voids': [{'id': prior, 'reason': 'x',
        'expect': {'kind': 'claim', 'customs_ref': '900005', 'party_contains': 'عمران'}}]}, actor)
    assert bad['voids'][0]['result'] == 'skipped_mismatch'
    good = finance_seed.apply_voids({'key': 'fixture_void', 'voids': [{'id': prior, 'reason': 'owner: not عمران',
        'expect': {'kind': 'claim', 'customs_ref': '900003', 'party_contains': 'عمران'}}]}, actor)
    assert good['voids'][0]['after'] == 'void' and finance_seed.apply_voids({'key': 'fixture_void', 'voids': []}, actor) == {'already_applied': True}
    with db() as c:
        assert c.execute("SELECT COUNT(*) n FROM finance_documents WHERE status='void'").fetchone()['n'] == 1
    # A second run in another process finds the customer by name and adds nothing.
    with db() as c:
        assert finance_seed.find_party(c, b['party']) == (r['party_id'], False)


def main():
    import psycopg
    from psycopg import sql
    url = os.environ.get('AFAAQ_TEST_DATABASE_URL', '')
    t = urlsplit(url)
    if t.scheme not in ('postgres', 'postgresql') or t.hostname not in ('localhost', '127.0.0.1') or t.path != '/afaaq_test' or t.query:
        raise RuntimeError('Requires local disposable afaaq_test')
    schema = 'finance_seed_' + secrets.token_hex(5)
    with psycopg.connect(url, autocommit=True) as c:
        c.execute(sql.SQL('CREATE SCHEMA {}').format(sql.Identifier(schema)))
    try:
        env = {'DATABASE_URL': url + '?' + urlencode({'options': '-c search_path=' + schema}, quote_via=quote),
               'DISCOVERY_AUTO_ENABLED': '0', 'ENABLE_EXTERNAL_ACTIONS': '0', 'ANTHROPIC_API_KEY': '',
               'TOKEN_ENCRYPTION_KEY': secrets.token_urlsafe(32), 'ADMIN_EMAIL': 'bootstrap@fixture.invalid',
               'ADMIN_PASSWORD': secrets.token_urlsafe(32), 'BROWSER_COOKIE_SECURE': '0', 'FINANCE_SEED_KEY': ''}
        with patch.dict(os.environ, env):
            import app.main  # noqa: F401
            run()
    finally:
        with psycopg.connect(url, autocommit=True) as c:
            c.execute(sql.SQL('DROP SCHEMA {} CASCADE').format(sql.Identifier(schema)))
    print('PASS: finance seed — encrypted bundle, new customer card (never the عمران party), draft claims with original PDFs, one run, immutable files.')


if __name__ == '__main__':
    main()
