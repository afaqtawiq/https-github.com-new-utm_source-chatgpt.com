import os
os.environ.setdefault('DATABASE_URL', 'postgresql://x@localhost/x')
from app import line_mail


def test_line_senders():
    assert line_mail.is_line('Hapag-Lloyd <saudiarabia@service.hlag.com>')
    assert line_mail.line_name('x@service.hlag.com') == 'Hapag-Lloyd'
    assert not line_mail.is_line('client@gmail.com')


def test_text_names_subject_and_strips_quotes(monkeypatch):
    from app import shipment_activity
    monkeypatch.setattr(shipment_activity, 'files_for', lambda t: [{'bill_no': 'HLCUSGN2610BKGW9'}])
    t = line_mail.text_for('a@hlag.com', 'D/O HLCUSGN2610BKGW9', 'Please send the customs declaration.\nFrom: us\nold text')
    assert 'HLCUSGN2610BKGW9' in t and 'customs declaration' in t and 'old text' not in t


def test_auto_acks_are_skipped():
    assert not line_mail.alert('do-not-reply@hlag.com', 'D/O request', 'Dear info, We received your request, thank you!')
