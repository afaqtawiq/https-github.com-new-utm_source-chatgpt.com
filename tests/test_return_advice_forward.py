import os
os.environ.setdefault('DATABASE_URL', 'postgresql://x@localhost/x')
from app import line_mail

HAPAG = ('Case number: 181487010 Dear customer, The free time has been successfully extended. Please return your containers '
         'in the below terminal Dear INQLHA depot, Kindly accept the below LOCATION LINK BL No: Container No. Size & Type. '
         'Free Time. HLCUSGN2610BNFB3 TEMU8961695 45G1 2026-Dec-31 Best Regards')


class FakeDB:
    def __init__(self, row, first=True):
        self.row, self.first, self.events = row, first, []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, args=()):
        self.last = sql
        return self

    def fetchone(self):
        if 'container_returns WHERE container' in self.last:
            return self.row
        if 'line_mail_alerts' in self.last:
            return {'key': 'k'} if self.first else None
        return None


def _patch(monkeypatch, row, first=True):
    from app import container_returns, manager_actions
    fake = FakeDB(row, first)
    sent = []
    monkeypatch.setattr(line_mail, 'db', lambda: fake)
    monkeypatch.setattr(line_mail, 'init', lambda c: None)
    monkeypatch.setattr(container_returns, 'init', lambda: None)
    monkeypatch.setattr(container_returns, 'event', lambda *a: None)
    monkeypatch.setattr(manager_actions, 'deliver', lambda n, t: sent.append((n, t)))
    return sent


def test_return_advice_goes_to_driver(monkeypatch):
    sent = _patch(monkeypatch, {'id': 1, 'driver_phone': '966537445032'})
    out = line_mail.forward_return_advice('saudiarabia@service.hlag.com', 'RE: Empty Return - TEMU8961695', HAPAG)
    assert len(sent) == 1 and sent[0][0] == '966537445032'
    assert 'TEMU8961695' in sent[0][1] and 'انقله' in sent[0][1] and '21.2534101' in sent[0][1] and '2026-Dec-31' in sent[0][1]
    assert out and 'أُرسل' in out[0]


def test_second_copy_not_resent(monkeypatch):
    sent = _patch(monkeypatch, {'id': 1, 'driver_phone': '966537445032'}, first=False)
    assert line_mail.forward_return_advice('x@hlag.com', 'RE: TEMU8961695', HAPAG) == [] and not sent


def test_no_driver_phone_asks_owner(monkeypatch):
    sent = _patch(monkeypatch, None)
    out = line_mail.forward_return_advice('x@hlag.com', 'RE: TEMU8961695', HAPAG)
    assert not sent and 'رقم السائق' in out[0]


def test_other_line_mail_is_not_forwarded(monkeypatch):
    sent = _patch(monkeypatch, {'id': 1, 'driver_phone': '966537445032'})
    assert line_mail.forward_return_advice('x@hlag.com', 'D/O TEMU8961695', 'Please send the customs declaration.') == []
    assert not sent


def test_spam_folder_and_trusted_senders():
    from app import spacemail

    class Client:
        def list(self):
            return 'OK', [b'(\\HasNoChildren) "." "INBOX"', b'(\\HasNoChildren \\Junk) "." "Spam"', b'(\\Trash) "." "Trash"']
    assert spacemail.spam_folder(Client()) == 'Spam'
    assert spacemail.TRUSTED_SPAM.search('Hapag-Lloyd <saudiarabia@service.hlag.com>')
    assert spacemail.TRUSTED_SPAM.search('do-not-reply@fasah.sa')
    assert not spacemail.TRUSTED_SPAM.search('saul@bestdgital.com')
    assert not spacemail.TRUSTED_SPAM.search('x@hlag.com.evil.io')
