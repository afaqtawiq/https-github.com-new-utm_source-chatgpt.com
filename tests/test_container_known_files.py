import os
import pytest

pytestmark = pytest.mark.skipif(not os.getenv('DATABASE_URL'), reason='needs postgres')


def test_mawaqid_dammam_container_found_and_closed_from_job_file():
    from app import container_returns, job_files
    from app.storage import db, utcnow
    container_returns.init(); job_files.init()
    with db() as c:
        c.execute("DELETE FROM container_return_events WHERE container_id IN (SELECT id FROM container_returns WHERE container='HAMU2158242')")
        c.execute("DELETE FROM container_returns WHERE container='HAMU2158242'")
        job = c.execute("INSERT INTO job_files(customer, opened_at) VALUES('مؤسسة مواقيد التجارية', %s) RETURNING id", (utcnow(),)).fetchone()
        c.execute("INSERT INTO job_items(job_id,label,amount,kind,ref,created_at) VALUES(%s,%s,'7000.00','service','HAMU2158242',%s)",
                  (job['id'], 'نقل الحاوية HAMU2158242 من ميناء جدة الإسلامي إلى الدمام', utcnow()))
    text = container_returns.status_text('مواقيد')
    assert 'HAMU2158242' in text and 'الدمام' in text
    out = container_returns.update({'container': 'HAMU2158242', 'event': 'returned', 'note': 'أكد المالك محمد إرجاع الفارغ'}, 'محمد')
    assert 'HAMU2158242' in out
    with db() as c:
        row = c.execute("SELECT * FROM container_returns WHERE container='HAMU2158242'").fetchone()
    assert row['status'] == 'returned' and 'مواقيد' in row['customer']
