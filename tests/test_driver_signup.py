from app.driver_signup import TEXT, asks_signup


def test_registration_questions():
    for q in ('كيف طريقة التسجيل', 'ابي اسجل', 'افاق طويق لانقل كاصب صطحه تسجيل', 'how to register?', 'رجسٹریشن کیسے کریں'):
        assert asks_signup(q), q


def test_not_customs_or_unrelated():
    for q in ('كيف اسجل منتج في سابر', 'تسجيل البيان في فسح', 'السلام عليكم', 'كم سعر النقل للرياض'):
        assert not asks_signup(q), q


def test_three_languages_and_link():
    assert 'أنا سائق' in TEXT and 'I am a driver' in TEXT and 'ڈرائیور' in TEXT
    assert TEXT.count('/market/') == 3 and 'ريال' not in TEXT
