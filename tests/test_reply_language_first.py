import uuid

from app import reply_language as rl


def test_first_hi_sets_english_but_does_not_switch_arabic_chat():
    new = {'conversation_id': 'c-' + uuid.uuid4().hex, 'payload': {'lang': 'en', 'question': 'Hi'}}
    assert rl.customer_language(new) == 'en'
    old = {'conversation_id': 'c-' + uuid.uuid4().hex, 'payload': {'lang': 'ar', 'question': 'السلام عليكم ابغى تخليص'}}
    assert rl.customer_language(old) == 'ar'
    old['payload'] = {'lang': 'en', 'question': 'ok'}
    assert rl.customer_language(old) == 'ar'
