from app.driver_voice import manager_words


def test_echo_removed_and_arabic():
    lang, words = manager_words('🎙 سمعت: فيصل وين شحنة مواقيد\n\nفيصل: البوليصتين ما اتربطوا بعد، الوصول 23/12.')
    assert lang == 'ar' and 'سمعت' not in words and 'البوليصتين' in words


def test_links_and_emoji_dropped():
    lang, words = manager_words('✅ تم. الرابط https://example.com/x')
    assert 'http' not in words and '✅' not in words
