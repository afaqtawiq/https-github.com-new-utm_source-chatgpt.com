"""Request #29 (31 Dec 2026): WhatsApp Web drops on the work computer are logged and alerted with their cause."""
import datetime as dt
from contextlib import contextmanager
from unittest.mock import patch

from app import wa_session as ws

NOW = dt.datetime(2026, 12, 31, 9, 0, tzinfo=dt.timezone.utc)


def test_classify_picks_the_deepest_known_cause():
    assert ws.classify(False, 'failed', 'واتساب ويب غير مسجّل الدخول') == 'runner_offline'
    assert ws.classify(True, 'failed', 'توقفت المهمة: واتساب ويب غير مسجّل الدخول على جهاز العمل: امسح رمز QR') == 'logged_out'
    assert ws.classify(True, 'failed', 'توقفت المهمة: BrowserContext.route: Target page, context or browser has been closed') == 'browser_closed'
    assert ws.classify(True, 'failed', 'ما لقيت قروب «سكرتارية آفاق طويق»') == 'group_missing'
    assert ws.classify(True, 'stopped', 'Locator.click: Timeout 8000ms') == 'task_failing'
    assert ws.classify(True, 'done', '', 45) == 'group_unverified'
    assert ws.classify(True, None, '', None) == 'group_unverified'
    assert ws.classify(True, 'done', '', 5) == 'ok'
    assert ws.classify(True, None, '', None, secretary_enabled=False) == 'ok'


class Row(dict):
    pass


class FakeConn:
    """Just the wa_session_events table, in memory."""
    def __init__(self):
        self.rows = []

    def execute(self, sql, params=()):
        s = ' '.join(sql.split())
        self.result = []
        if s.startswith('INSERT INTO wa_session_events'):
            state, detail, at = params
            self.rows.append(Row(id=len(self.rows) + 1, state=state, detail=detail, at=at, alerted=False))
        elif s.startswith('SELECT * FROM wa_session_events ORDER BY id DESC'):
            self.result = self.rows[-1:]
        elif s.startswith('UPDATE wa_session_events SET alerted=TRUE'):
            next(r for r in self.rows if r['id'] == params[0])['alerted'] = True
        elif s.startswith('SELECT COUNT(*) n FROM wa_session_events'):
            self.result = [Row(n=sum(1 for r in self.rows if r['state'] != params[0] and r['at'] > params[1]))]
        elif s.startswith('SELECT state,detail,at FROM wa_session_events ORDER BY id DESC'):
            self.result = self.rows[-1:]
        return self

    def fetchone(self):
        return self.result[0] if self.result else None

    def fetchall(self):
        return self.result


def run(conn, now, ev):
    @contextmanager
    def db():
        yield conn
    with patch.object(ws, 'db', db), patch.object(ws, 'evidence', return_value=ev):
        return ws.check(now)


LOGGED_OUT = (True, 'failed', 'واتساب ويب غير مسجّل الدخول على جهاز العمل', 3, True)
HEALTHY = (True, 'done', '', 3, True)


def test_drop_is_logged_at_once_alerted_once_after_grace_and_recovery_reported():
    c = FakeConn()
    assert run(c, NOW, HEALTHY) == ''
    assert run(c, NOW + dt.timedelta(minutes=5), LOGGED_OUT) == ''          # logged, still within the grace
    assert [r['state'] for r in c.rows] == ['ok', 'logged_out']
    alert = run(c, NOW + dt.timedelta(minutes=16), LOGGED_OUT)
    assert 'انقطع واتساب ويب' in alert and 'رمز QR' in alert and '31/12 12:05' in alert
    assert run(c, NOW + dt.timedelta(minutes=21), LOGGED_OUT) == ''         # never twice for one drop
    back = run(c, NOW + dt.timedelta(minutes=40), HEALTHY)
    assert 'عاد اتصال' in back and '35 دقيقة' in back
    assert [r['state'] for r in c.rows] == ['ok', 'logged_out', 'ok']


def test_short_blip_is_logged_but_never_alerted_and_repeats_are_counted():
    c = FakeConn()
    run(c, NOW, HEALTHY)
    run(c, NOW + dt.timedelta(minutes=1), LOGGED_OUT)
    assert run(c, NOW + dt.timedelta(minutes=4), HEALTHY) == ''              # recovered before any alert: no recovery note
    run(c, NOW + dt.timedelta(minutes=30), (False, None, '', 50, True))
    alert = run(c, NOW + dt.timedelta(minutes=45), (False, None, '', 65, True))
    assert 'جهاز العمل غير متصل' in alert and 'تكرر الانقطاع 2 مرات' in alert


def test_reason_feeds_the_outage_warning():
    c = FakeConn()
    assert ws.reason(c) == ''
    run(c, NOW, (True, 'failed', 'Target page, context or browser has been closed', 3, True))
    assert 'نافذة كروم' in ws.reason(c)
    run(c, NOW + dt.timedelta(minutes=5), HEALTHY)
    assert ws.reason(c) == ''
