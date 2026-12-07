import os
os.environ.setdefault('DATABASE_URL', 'postgresql://x@localhost/x')
from app import whatsapp_agent as a


def test_chinese_fallbacks():
    assert a.human_fallback('你好，我们是深圳的货代') == a.HUMAN_FALLBACK_ZH
    assert a.attachment_ack({'conversation_text': '请查收提单'}) == a.ATTACHMENT_ACK_ZH
    assert a.human_fallback('السلام عليكم') == a.HUMAN_FALLBACK_AR
