"""Owner (3 Dec 2026): EC Cargo's chatbot answered our follow-up and the agent replied «Sorry, I didn't receive any content»."""
import os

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


def test_negotiation_rules_in_prompt():
    from app.whatsapp_natural import SYSTEM
    assert 'البيع والتفاوض' in SYSTEM and '300 للحاوية' in SYSTEM and '150 (من 2 إلى 5)' in SYSTEM
    assert 'أجور النقل داخل السعودية ثابتة بلا خصم' in SYSTEM


def test_land_carriers_get_import_on_record_pitch(monkeypatch):
    monkeypatch.setenv('DATABASE_URL', os.environ.get('DATABASE_URL') or 'postgresql://unused@localhost/unused')  # import only
    from app.prospect_followups import step_line
    assert 'سجلنا التجاري' in step_line(1, 'uae_carrier') and 'ريال' not in step_line(1, 'uae_carrier') and 'ريال' not in step_line(1, 'general')
    assert '\n' not in step_line(1, 'uae_carrier') + step_line(2, 'uae_carrier')  # template variable: one line
    assert 'سجلنا' not in step_line(1, 'ceramics')
