"""23 Dec 2026 (طلبات هند #2–#4): every PDF/Excel in a WhatsApp group failed with «تعذر تنزيل ملف …: AttributeError».
Playwright refuses a built-in method (list.append) as an event handler, so wa_fetch_document raised before any click."""
import importlib.util
import pathlib
import re

import pytest

pytest.importorskip('requests')
_path = pathlib.Path(__file__).resolve().parents[1] / 'desktop-runner' / 'afaq_runner.py'
_spec = importlib.util.spec_from_file_location('afaq_runner_dl', _path)
rn = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rn)

PDF = b'%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n'


def test_no_builtin_method_is_registered_as_a_playwright_handler():
    source = _path.read_text(encoding='utf-8')
    assert not re.search(r"\.(on|once|remove_listener)\([^)]*\.append\)", source)


class _Api:
    def get(self, path):
        return {}

    def post(self, path, payload=None):
        return {}


def test_document_message_downloads_through_wa_fetch_document(tmp_path, monkeypatch):
    sync_api = pytest.importorskip('playwright.sync_api')
    monkeypatch.setattr(rn, 'DOWNLOADS', tmp_path)
    try:
        pw = sync_api.sync_playwright().start()
        browser = pw.chromium.launch()
    except Exception as exc:  # no browser on this machine
        pytest.skip(str(exc))
    try:
        context = browser.new_context(accept_downloads=True)
        page = context.new_page()
        page.set_content('''<div id="main"><div data-id="m1"><span class="selectable-text">INV-1.pdf</span>
            <span data-icon="document-pdf" id="doc">INV-1.pdf</span></div></div>
            <script>document.querySelector('[data-id="m1"]').onclick = () => {
              const a = document.createElement('a');
              a.href = URL.createObjectURL(new Blob([%r], {type: 'application/pdf'}));
              a.download = 'INV-1.pdf'; document.body.appendChild(a); a.click(); };</script>''' % PDF.decode())
        task = rn.Task(_Api(), {'id': 1, 'kind': 'wa_group_read', 'params': {}}, ['web.whatsapp.com'], context)
        row = page.locator('#main [data-id="m1"]').first
        data = task.wa_fetch_document(page, row, 'INV-1.pdf')
        assert data and data.startswith(b'%PDF')
    finally:
        browser.close()
        pw.stop()
