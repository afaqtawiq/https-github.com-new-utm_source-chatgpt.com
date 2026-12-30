"""30 Dec 2026 (هند، طلبات 22–24): Mawaqid's Word file was never collected, the same group was asked seven times, a group
lookup failed once before a retry worked, and FASAH sign-in waits failed silently."""
import importlib.util
import os
import pathlib

os.environ.setdefault('DATABASE_URL', 'postgresql://x:x@127.0.0.1:1/x')

DOCX = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
REQUEST = ('اجمعي فواتير 300277163600003، statement.pdf، 03MDF.VL2026 SCANNED DOCUMENTS.pdf، الشحنة رقم 4.docx، '
           'تصديق خطاب الغرفة التجارية 4.pdf')


def _runner():
    path = pathlib.Path(__file__).resolve().parents[1] / 'desktop-runner' / 'afaq_runner.py'
    spec = importlib.util.spec_from_file_location('afaq_runner_t', path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_word_files_travel_end_to_end():
    from app import agent_runner, group_files
    assert DOCX in agent_runner.FILE_TYPES and DOCX in group_files.KINDS
    runner = _runner()
    assert runner.MIME['.docx'] == DOCX


def test_runner_verifies_a_real_docx(tmp_path):
    import zipfile
    runner = _runner()
    good = tmp_path / 'الشحنة رقم 4.docx'
    with zipfile.ZipFile(good, 'w') as z:
        z.writestr('[Content_Types].xml', '<Types/>')
        z.writestr('word/document.xml', '<w:document/>')
    bad = tmp_path / 'broken.docx'
    bad.write_bytes(b'not a zip')
    assert runner.verify(good) is True and runner.verify(bad) is False


def test_requested_files_not_collected_are_named():
    from app import group_files
    names = group_files.FILE_NAME.findall(REQUEST)
    assert 'الشحنة رقم 4.docx' in names and '03MDF.VL2026 SCANNED DOCUMENTS.pdf' in names
    absent = group_files.missing(REQUEST, ['statement.pdf', '03MDF.VL2026 SCANNED DOCUMENTS.pdf', 'wa-8A24874F8654E059.jpg'])
    assert absent == ['الشحنة رقم 4.docx', 'تصديق خطاب الغرفة التجارية 4.pdf']
    assert group_files.missing('اقرأ الملف statement.pdf', ['statement.pdf']) == []


def test_a_running_collection_is_not_started_again(monkeypatch):
    from app import agent_runner, group_files
    monkeypatch.setattr(group_files, 'pending', lambda group, minutes=20: 10414)
    monkeypatch.setattr(agent_runner, 'create_task', lambda *a, **k: (_ for _ in ()).throw(AssertionError('new task')))
    msg = group_files.start('ميناء جدة مكتب آفاق طويق للتخليص مواقيد', REQUEST)
    assert '#10414' in msg and 'لا داعي' in msg


def test_group_lookup_retries_once_before_failing():
    runner = _runner()
    calls = []

    class Page:
        class keyboard:
            @staticmethod
            def press(k):
                calls.append(k)

        def locator(self, sel):
            class L:
                def count(self):
                    return 1
            return L()

    t = runner.Task.__new__(runner.Task)
    t.wait = lambda page, s: None
    t.step = lambda *a, **k: calls.append(a[0])
    tries = iter(['', 'ميناء جدة مكتب آفاق طويق للتخليص مواقيد'])
    t.wa_open_chat = lambda page, v: next(tries, '')
    t.wa_type_search = lambda page, v: None
    assert t.wa_retry_open(Page(), ['ميناء جدة مكتب آفاق طويق للتخليص مواقيد']) == 'ميناء جدة مكتب آفاق طويق للتخليص مواقيد'
    assert 'Escape' in calls


def test_fasah_sign_in_alerts_the_office_at_once(monkeypatch):
    from app import agent_runner
    sent = []
    monkeypatch.setattr(agent_runner, '_FASAH_LOGIN_ALERT', [0.0])
    monkeypatch.setattr(agent_runner.threading if hasattr(agent_runner, 'threading') else __import__('threading'),
                        'Thread', lambda target, daemon=True: type('T', (), {'start': lambda self: sent.append(1)})())
    text = agent_runner.fasah_login_alert({'id': 10371, 'params_json': '{}'}, now=10_000)
    assert text and '#10371' in text and sent == [1]
    assert agent_runner.fasah_login_alert({'id': 10372, 'params_json': '{}'}, now=10_100) is None  # one per 15 minutes
    assert agent_runner.fasah_login_alert({'id': 10373, 'params_json': '{"auto": true}'}, now=99_999) is None
    assert 'كلمة' not in text  # nothing asks for a password or code
