from app import sales_alerts
from app.whatsapp_natural import ESCALATION, IMPORT_ON_BEHALF_AR, SYSTEM, take_escalation


def test_escalation_line_is_removed_and_kept():
    ESCALATION.set(None)
    out = take_escalation('نرفع طلبك للإدارة ونرد خلال ساعة.\n[[للإدارة: يطلب التخليص 250 لحاوية واحدة]]')
    assert '[[' not in out and 'للإدارة:' not in out
    assert '250' in ESCALATION.get()


def test_notices():
    hot = sales_alerts.notice('971506842113', {'intent': 'transport_quote', 'wants': 'نقل دبي الخرج'}, None, 'العرض')
    assert hot.startswith('🔥') and '+971506842113' in hot
    assert sales_alerts.notice('9665', {'intent': 'greeting', 'wants': 'سلام'}, None, 'x') is None
    assert sales_alerts.notice('9665', None, 'يطلب 250', 'x').startswith('💬')


def test_price_authority_in_prompt():
    assert 'الخمرة' in SYSTEM and '850' in SYSTEM and 'الأدنى 300' in SYSTEM
    assert '1450' in IMPORT_ON_BEHALF_AR and '350' in IMPORT_ON_BEHALF_AR
