import json
import os
import pytest

pytestmark = pytest.mark.skipif(not os.getenv('DATABASE_URL') or 'x@localhost' in os.getenv('DATABASE_URL', ''), reason='needs postgres')


def test_saved_once_given_only_to_its_running_task(monkeypatch):
    monkeypatch.setenv('TOKEN_ENCRYPTION_KEY', 'test-key-123')
    from app import portal_accounts as pa
    from app.storage import db
    pa.save('odex', 'office@example.com', 's3cret!', 'owner')
    with db() as c:
        raw = c.execute("SELECT username_enc,password_enc FROM portal_accounts WHERE portal='odex'").fetchone()
        assert 's3cret' not in raw['password_enc'] and 'office@' not in raw['username_enc']
        c.execute("DELETE FROM portal_account_uses WHERE task_id IN (-1,-2)")
        task = {'id': -1, 'kind': 'odex_invoices', 'status': 'running'}
        dev = {'id': 7}
        assert pa.for_task(c, 'odex', task, dev) == {'username': 'office@example.com', 'password': 's3cret!'}
        assert pa.for_task(c, 'odex', dict(task, status='done'), dev) is None
        assert pa.for_task(c, 'odex', dict(task, kind='read_page'), dev) is None
        for _ in range(pa.MAX_PER_TASK):
            pa.for_task(c, 'odex', dict(task, id=-2), dev)
        assert pa.for_task(c, 'odex', dict(task, id=-2), dev) is None


def test_new_invoice_told_once_and_payment_noticed(monkeypatch):
    from app import portal_accounts as pa, agent_runner
    from app.storage import db, utcnow
    told = []
    monkeypatch.setattr(agent_runner, 'notify', lambda t: told.append(t))
    row = {'number': 'T-2545115514', 'bill': 'HLCUSGN2610BNFB3', 'type': 'Detention Invoice', 'currency': 'SAR', 'amount': '120.00',
           'paid': '', 'date': '30/12/2026', 'customer': 'MAWAQID', 'sadad': '447651728640', 'confirmed': ''}

    def put(rows):
        with db() as c:
            c.execute("DELETE FROM runner_files WHERE task_id=-5")
            c.execute("INSERT INTO runner_files(task_id,name,mime,size,data,verified,sha256,created_at) VALUES(-5,'o.json','application/json',1,%s,TRUE,'x',%s)",
                      (json.dumps(rows).encode(), utcnow()))
    with db() as c:
        c.execute("DELETE FROM portal_invoices WHERE number='T-2545115514'") if c.execute("SELECT to_regclass('portal_invoices') t").fetchone()['t'] else None
    put([row])
    pa.odex_after(-5)
    assert told and '447651728640' in told[-1] and 'HLCUSGN2610BNFB3' in told[-1]
    n = len(told)
    pa.odex_after(-5)
    assert len(told) == n  # not repeated
    put([dict(row, confirmed='31/12/2026 09:10')])
    pa.odex_after(-5)
    assert 'انعكس السداد' in told[-1]
