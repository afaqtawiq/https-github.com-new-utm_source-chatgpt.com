"""30 Dec 2026: a start never waits for a lock to «add» what is already there, and a frozen WhatsApp tab is replaced."""
import http.server
import importlib.util
import json
import pathlib
import threading

import pytest


@pytest.fixture
def db():
    try:
        from app.storage import db as connect
        with connect() as c:
            c.execute('DROP TABLE IF EXISTS lock_probe')
            c.execute('CREATE TABLE lock_probe(id INT)')
            c.execute("ALTER TABLE lock_probe ADD COLUMN IF NOT EXISTS source TEXT NOT NULL DEFAULT ''")
            c.execute('CREATE INDEX IF NOT EXISTS lock_probe_source ON lock_probe(source)')
    except Exception as exc:
        pytest.skip(f'database unavailable: {type(exc).__name__}')
    yield connect
    with connect() as c:
        c.execute('DROP TABLE lock_probe')


def test_existing_columns_and_indexes_need_no_lock(db):
    with db() as reader:
        reader.execute('INSERT INTO lock_probe(id) VALUES(1)')  # an open transaction in the running copy
        with db() as c:
            c.execute("SET lock_timeout='500ms'")
            c.execute("ALTER TABLE lock_probe ADD COLUMN IF NOT EXISTS source TEXT NOT NULL DEFAULT ''")
            c.execute('CREATE INDEX IF NOT EXISTS lock_probe_source ON lock_probe(source)')
            assert c.execute('SELECT 1 AS ok').fetchone()['ok'] == 1


def test_missing_ones_are_still_added(db):
    with db() as c:
        c.execute('ALTER TABLE lock_probe ADD COLUMN IF NOT EXISTS hints TEXT')
        c.execute('ALTER TABLE lock_probe ADD COLUMN IF NOT EXISTS source TEXT, ADD COLUMN IF NOT EXISTS extra INT')
        c.execute('CREATE INDEX IF NOT EXISTS lock_probe_hints ON lock_probe(hints)')
        c.execute("INSERT INTO lock_probe(hints, extra) VALUES('x', 2)")
        assert c.execute("SELECT to_regclass('lock_probe_hints') AS i").fetchone()['i']


def test_only_the_whatsapp_tab_is_closed(monkeypatch):
    closed = []

    class Chrome(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path.startswith('/json/close/'):
                closed.append(self.path.rsplit('/', 1)[1])
            tabs = [{'id': 'W', 'type': 'page', 'url': 'https://web.whatsapp.com/'},
                    {'id': 'F', 'type': 'page', 'url': 'https://fasah.zatca.gov.sa/?x=web.whatsapp.com'},
                    {'id': 'S', 'type': 'service_worker', 'url': 'https://web.whatsapp.com/sw.js'}]
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps(tabs).encode())

        def log_message(self, *a):
            pass
    server = http.server.HTTPServer(('127.0.0.1', 0), Chrome)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    path = pathlib.Path(__file__).resolve().parents[1] / 'desktop-runner/afaq_runner.py'
    spec = importlib.util.spec_from_file_location('runner_under_test', path)
    runner = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runner)
    monkeypatch.setattr(runner, 'CDP_PORT', server.server_port)
    assert runner.close_frozen_whatsapp() == 1 and closed == ['W']
    server.shutdown()
    server.server_close()
    assert runner.close_frozen_whatsapp() == 0  # Chrome is gone: the restart goes on
