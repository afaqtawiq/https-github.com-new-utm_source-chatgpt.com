"""Owner (3 Dec 2026): EC Cargo's chatbot answered our follow-up and the agent replied «Sorry, I didn't receive any content»."""
from app.whatsapp_agent import no_reply_reason


def test_bot_card_and_empty_get_no_reply():
    ec = ('Hi Anonymous 👋 Welcome to EC Cargo! SEA CARGO STANDARD MINIMUM 20KG - 9 AED (PER KG) '
          'Our customer care representative will contact you shortly. Call us now: 800 1618')
    assert no_reply_reason(ec, []) == 'auto'
    assert no_reply_reason('', []) == 'empty'
    assert no_reply_reason('شكرا لتواصلك، سيتم الرد عليك قريبا', []) == 'auto'


def test_real_customers_still_answered():
    assert no_reply_reason('السلام عليكم كم سعر التخليص لحاوية 40 في جدة؟', []) == ''
    assert no_reply_reason('Thank you for your message, we need a quote for 2 containers', []) == ''
    assert no_reply_reason('', [{'type': 'audio'}]) == ''
