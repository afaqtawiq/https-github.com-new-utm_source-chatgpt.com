import imaplib
from email.message import EmailMessage
from unittest import mock


from app import mail_sent_copy as sm


def test_sent_folder_prefers_special_use_flag():
    listing = [b'(\\HasNoChildren) "." "INBOX"', b'(\\HasNoChildren \\Sent) "." "Sent Mail"', b'(\\HasNoChildren) "." "Sent"']
    assert sm.sent_folder(listing) == 'Sent Mail'


def test_sent_folder_falls_back_to_usual_names():
    assert sm.sent_folder([b'(\\HasNoChildren) "/" "INBOX"', b'(\\HasNoChildren) "/" "Sent Items"']) == 'Sent Items'
    assert sm.sent_folder([b'(\\HasNoChildren) "/" "INBOX"']) is None


def test_save_to_sent_appends_seen_copy():
    msg = EmailMessage(); msg['From'] = 'a@x'; msg['To'] = 'b@y'; msg['Subject'] = 's'; msg.set_content('hi')
    cli = mock.MagicMock()
    cli.list.return_value = ('OK', [b'(\\HasNoChildren \\Sent) "." "Sent"'])
    cli.append.return_value = ('OK', [b''])
    with mock.patch.object(imaplib, 'IMAP4_SSL', return_value=cli):
        assert sm.save_to_sent("h", "a@x", "pw", msg) is True
    folder, flags = cli.append.call_args[0][:2]
    assert folder == '"Sent"' and flags == '(\\Seen)'
    cli.logout.assert_called_once()


def test_save_to_sent_never_raises():
    msg = EmailMessage(); msg.set_content('x')
    with mock.patch.object(imaplib, 'IMAP4_SSL', side_effect=OSError('down')):
        assert sm.save_to_sent("h", "a@x", "pw", msg) is False


def test_sent_folder_spacemail_unquoted_names():
    listing = [b'(\\HasNoChildren) "." INBOX', b'(\\HasNoChildren \\Junk) "." INBOX.Spam', b'(\\HasNoChildren \\Sent) "." INBOX.Sent']
    assert sm.sent_folder(listing) == 'INBOX.Sent'
