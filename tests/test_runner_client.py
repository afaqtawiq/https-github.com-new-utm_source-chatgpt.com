import importlib.util, pathlib
import pytest
pytest.importorskip('requests')
_spec = importlib.util.spec_from_file_location('afaq_runner', pathlib.Path(__file__).resolve().parents[1] / 'desktop-runner' / 'afaq_runner.py')
rn = importlib.util.module_from_spec(_spec); _spec.loader.exec_module(rn)


class Vault:
    def __init__(self): self.data = {}
    def get_password(self, s, u): return self.data.get((s, u))
    def set_password(self, s, u, p): self.data[(s, u)] = p
    def delete_password(self, s, u): self.data.pop((s, u))


def test_allowlist_rules():
    d = ['fasah.zatca.gov.sa', 'zatca.gov.sa']
    assert rn.allowed('https://fasah.zatca.gov.sa/ar/broker/2.0/', d)
    assert not rn.allowed('http://fasah.zatca.gov.sa/', d)
    assert not rn.allowed('https://zatca.gov.sa.evil.com/', d)
    assert not rn.allowed('http://127.0.0.1:8000/', d)
    assert rn.allowed('http://127.0.0.1:8000/', ['127.0.0.1'], loopback=True)
    assert not rn.allowed('http://localhost:8000/', ['127.0.0.1'], loopback=True)


def test_verify_types(tmp_path):
    good = tmp_path / 'a.pdf'; good.write_bytes(b'%PDF-1.4\nx\n%%EOF\n'); assert rn.verify(good)
    bad = tmp_path / 'b.pdf'; bad.write_bytes(b'%PDF-1.4 broken'); assert not rn.verify(bad)
    empty = tmp_path / 'c.csv'; empty.write_bytes(b''); assert not rn.verify(empty)
    csvf = tmp_path / 'd.csv'; csvf.write_text('a,b\n1,2\n', encoding='utf-8'); assert rn.verify(csvf)
    unknown = tmp_path / 'e.exe'; unknown.write_bytes(b'MZ'); assert not rn.verify(unknown)


def test_token_lives_in_vault_not_files(tmp_path, monkeypatch):
    vault = Vault(); vault.set_password(rn.SERVICE, 'device-token', 'afaq-runner-x')
    assert rn.load_token(vault) == 'afaq-runner-x'
    rn.reset_token(vault)
    assert vault.get_password(rn.SERVICE, 'device-token') is None
    source = (pathlib.Path(rn.__file__)).read_text(encoding='utf-8')
    assert "'token'" not in source.split('def load_server')[1].split('def load_token')[0]


def test_secret_fields_and_sensitive_words():
    assert rn.SECRET_FIELD.search('كلمة المرور') and rn.SECRET_FIELD.search('OTP code') and rn.SECRET_FIELD.search('رقم البطاقة')
    assert not rn.SECRET_FIELD.search('اسم العميل')


def test_api_retries_slow_system_but_never_repeats_claim(monkeypatch):
    calls = []

    class Ok:
        def raise_for_status(self): pass
        def json(self): return {'ok': True}

    def fake(method, url, json=None, headers=None, timeout=None):
        calls.append((method, url, timeout))
        if len(calls) < 3 and not url.endswith('/claim'):
            raise rn.requests.Timeout('slow')
        if url.endswith('/claim'):
            raise rn.requests.Timeout('slow')
        return Ok()
    monkeypatch.setattr(rn.requests, 'request', fake)
    monkeypatch.setattr(rn.time, 'sleep', lambda s: None)
    api = rn.Api('https://x.example', 't')
    assert api.post('/api/runner/tasks/1/step', {'text': 'a'}) == {'ok': True} and len(calls) == 3 and calls[0][2] == 90
    with pytest.raises(rn.requests.Timeout):
        api.post('/api/runner/claim')
    assert len(calls) == 4


def test_fasah_session_survives_a_browser_restart(tmp_path, monkeypatch):
    """Owner (24 Nov 2026): signing in to FASAH 3+ times a day. A relaunch/self-update keeps the FASAH session."""
    monkeypatch.setattr(rn, 'SESSION_FILE', tmp_path / 'fasah-session.json')

    class Page:
        def __init__(self, url): self.url, self.calls = url, []
        def is_closed(self): return False
        def evaluate(self, js): self.calls.append(js); return '{"token":"abc"}'
        def goto(self, url, **kw): self.url = url
        class mouse:
            @staticmethod
            def move(*a): pass
        class keyboard:
            @staticmethod
            def press(*a): pass

    class Ctx:
        def __init__(self, pages): self.pages, self.added, self.scripts = pages, [], []
        def cookies(self): return [{'name': 's', 'value': 'v', 'domain': 'fasah.zatca.gov.sa'}, {'name': 'x', 'domain': 'other.com'}]
        def add_cookies(self, c): self.added += c
        def add_init_script(self, js): self.scripts.append(js)
        def new_page(self): p = Page('about:blank'); self.pages.append(p); return p

    old = Ctx([Page('https://fasah.zatca.gov.sa/home')])
    rn.save_fasah_session(old)
    new = Ctx([Page('about:blank')])
    assert rn.restore_fasah_session(new) is True
    assert [c['domain'] for c in new.added] == ['fasah.zatca.gov.sa'] and 'token' in new.scripts[0]
    assert new.pages[0].url == 'https://fasah.zatca.gov.sa/home' and not (tmp_path / 'fasah-session.json').exists()
    assert rn.restore_fasah_session(Ctx([])) is False  # nothing saved -> normal sign-in

    page = Page('https://fasah.zatca.gov.sa/home')
    rn._last_refresh[0] = 0
    rn.keep_fasah_alive(Ctx([page]))
    assert any('fetch(location.href' in js for js in page.calls)  # a real request extends the server session


def test_group_post_is_recognised_as_whatsapp_web_shows_it():
    """15 Dec 2026 statement: emoji images and rendered formatting are supported, not arbitrary new rows."""
    lines = ['📒 كشف حسابات الشدريسي — 2026-12', 'رصيد الجنيه: المباع 10 = *الباقي* 5', '⚠️ 3 قيد ناقص رقم (السعر غير مكتوب)']
    posted = rn.Task.wa_posted
    body = '\n'.join(lines).replace('*الباقي*', 'الباقي').replace('⚠️', '⚠')
    old = {'id': 'a', 'outgoing': True, 'text': body}
    assert posted(lines, {'a'}, [old, {'id': 'b', 'outgoing': True, 'text': body}])
    assert not posted(lines, {'a'}, [old])
    assert not posted(lines, {'a'}, [old, {'id': 'b', 'outgoing': False, 'text': body}])
    assert not posted(lines, {'a'}, [old, {'id': 'c', 'outgoing': True, 'text': lines[0]}])
    assert posted(['👍'], set(), [{'id': 'b', 'outgoing': True, 'text': '👍'}])
    assert not posted(['👍'], set(), [{'id': 'b', 'outgoing': True, 'text': ''}])


class _Closed:
    """A browser context that was closed while the task was running."""
    pages = []
    def route(self, *a): pass
    def on(self, *a): pass
    def unroute(self, *a): raise RuntimeError('BrowserContext.unroute: Target page, context or browser has been closed')


def test_network_drop_while_finishing_does_not_end_the_runner(tmp_path, monkeypatch):
    # 17 Dec 2026, task 2058: the browser closed, then the finish call was lost and the work computer went silent.
    monkeypatch.setattr(rn, 'DOWNLOADS', tmp_path)
    sent = []

    class Api:
        base = 'https://x'
        def post(self, path, payload=None):
            sent.append((path, payload))
            if path.endswith('/finish'):
                raise rn.requests.ConnectionError('network down')
            return {}
        def get(self, path): return {}

    def gone(self): raise ValueError('السبب الأصلي')
    monkeypatch.setattr(rn.Task, 'do_wa_group_read', gone)
    got = {'task': {'id': 2058, 'kind': 'wa_group_read', 'params': {}}}
    assert rn.run_one(Api(), got, _Closed()) == 'failed'
    assert sent[-1][1]['result']['error'] == 'السبب الأصلي'  # not hidden by the unroute error


def test_list_markers_are_written_so_whatsapp_does_not_auto_list():
    """25 Dec 2026: «1. » and «- » became WhatsApp lists and the secretary post never matched the box."""
    import importlib.util, pathlib
    spec = importlib.util.spec_from_file_location('afaq_runner_t', pathlib.Path('desktop-runner/afaq_runner.py'))
    rn = importlib.util.module_from_spec(spec); spec.loader.exec_module(rn)
    lines = rn.Task.wa_plain_lines('عنوان\n1. أول\n- بند\n  2. ثاني\nسعر 1.5 ريال')
    assert lines == ['عنوان', '1) أول', '– بند', '  2) ثاني', 'سعر 1.5 ريال']
    before = {'old'}
    rows = [{'id': 'old', 'incoming': False, 'outgoing': False, 'text': 'x'},
            {'id': 'n1', 'incoming': True, 'outgoing': False, 'text': 'عنوان 1) أول'},
            {'id': 'n2', 'incoming': False, 'outgoing': False, 'text': 'عنوان\n1) أول\n– بند\n  2) ثاني\nسعر 1.5 ريال'}]
    assert rn.Task.wa_posted(lines, before, rows)
    assert not rn.Task.wa_posted(lines, before, rows[:2])


def test_group_read_skips_the_other_spelling_of_a_group_already_read(tmp_path):
    """26 Dec 2026 logs: ~450 «ما لقيت قروب» a day — the server asks for «سكرتارية آفاق طويق» and «سكرتارية افاق طويق»
    (and «Abid»/«A bid»); the found spelling was read and the other was searched and reported missing every few minutes."""
    from unittest.mock import MagicMock
    key = rn.Task.wa_group_key
    assert key('سكرتارية آفاق طويق') == key('سكرتارية افاق طويق')
    assert key('افاق طويق الادارة والمحاسبة') == key('آفاق طويق الإدارة والمحاسبة')
    assert key('Abid') == key('A bid')
    assert key('سكرتارية آفاق طويق') != key('افاق طويق الادارة والمحاسبة')

    def run(groups, real):
        task = object.__new__(rn.Task)
        task.params = {'groups': groups}
        task.dir = tmp_path
        task.steps, task.opened = [], []
        task.step = lambda text, ok=True, page=None: task.steps.append((text, ok))
        task.poll = task.wait = lambda *a, **k: None
        task.wa_type_search = lambda page, v: None
        task.wa_secretary_rows = lambda page, name, msgs: (msgs, False)
        task.upload = lambda path: path
        def open_chat(page, v):
            task.opened.append(v)
            return v if v in real else ''
        task.wa_open_chat = open_chat
        page = MagicMock(url='https://web.whatsapp.com/')
        page.locator.return_value.count.return_value = 1
        page.locator.return_value.first.count.return_value = 0
        page.evaluate.return_value = [{'id': 'm1', 'text': 'x'}]
        task.context = MagicMock(pages=[page])
        task.do_wa_group_read()
        return task

    t = run(['سكرتارية آفاق طويق', 'سكرتارية افاق طويق'], {'سكرتارية آفاق طويق'})
    assert [ok for _, ok in t.steps] == [True]
    assert 'سكرتارية افاق طويق' not in t.opened  # never searched once the group was read
    t = run(['افاق طويق الادارة والمحاسبة', 'آفاق طويق الإدارة والمحاسبة'], {'آفاق طويق الإدارة والمحاسبة'})
    assert [ok for _, ok in t.steps] == [True]  # first spelling missing is not reported: the second one is found
    t = run(['سكرتارية آفاق طويق', 'مجموعة غير موجودة'], {'سكرتارية آفاق طويق'})
    assert t.steps[-1] == ('ما لقيت قروب «مجموعة غير موجودة» في واتساب ويب', False)  # a really missing group is still reported
