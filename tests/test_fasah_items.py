"""Owner (16 Dec 2026): Faisal enters FASAH items from the SABER shipment certificate."""
import os

from app import agent_runner, fasah_items

CERT = '/mnt/user-data/uploads/51a6a5e3-Shipment_Certificate_No__AE-26-2676240_for_inv-TTC10829.pdf'


def test_items_from_the_saber_certificate():
    if not os.path.exists(CERT):
        return
    items, notes = fasah_items.build(open(CERT, 'rb').read(), 'ألعاب أطفال', 5462, 1362)
    assert len(items) == 88
    assert round(sum(x['v'] for x in items), 2) == 335679.0 and sum(x['q'] for x in items) == 11902
    assert abs(sum(x['g'] for x in items) - 5462) < 0.01 and sum(x['c'] for x in items) == 1362
    bear = next(x for x in items if x['model'].replace(' ', '') == 'ZHSPS001_BEAR')
    assert bear['h'] == '950300200000' and bear['i'] == 18 and bear['q'] == 100
    assert {x['o'] for x in items} == {'CHINA', 'POLAND'}


def test_runner_task_is_validated():
    tid, err = agent_runner.create_task('fasah_items', {'items': [{'o': 'CHINA', 'h': '950300200000', 'd': 'ألعاب أطفال',
                                                                   'g': 13.7, 'c': 1, 'v': 1211, 'q': 100, 'i': 18}],
                                                        'saber': 'AE-26-2676240', 'storage': 'https://evil.example/x'})
    assert tid, err
    with agent_runner.db() as c:
        row = c.execute('SELECT params_json FROM runner_tasks WHERE id=%s', (tid,)).fetchone()
        c.execute('DELETE FROM runner_tasks WHERE id=%s', (tid,))
    assert '"storage": ""' in row['params_json']
    assert agent_runner.create_task('fasah_items', {'items': [], 'saber': 'X'})[0] is None


def test_certificate_found_without_name_or_type():
    if not os.path.exists(CERT):
        return
    from app import staff_documents
    staff_documents.init()
    with staff_documents.db() as c:
        c.execute("INSERT INTO staff_documents(sender,filename,mime,data,created_at) VALUES('966500000099','','',%s,NOW())",
                  (open(CERT, 'rb').read(),))
    name, data = fasah_items.find_certificate()
    assert data.startswith(b'%PDF')
    with staff_documents.db() as c:
        c.execute("DELETE FROM staff_documents WHERE sender='966500000099'")
