"""FASAH authorization screenshots, with invented companies and numbers."""
import io
import os

import pytest

from app import client_documents as cd

KNOWN = ['شركة قناديل ساطعة للتجارة', 'شركة نسيم الربيع للتجارة', 'مؤسسة آفاق طويق للتخليص الجمركي']
SCREEN = '''الرخصة ومعلومات التفويض
تفويض المخلص الشركة الوسيطة
1000001 2000002 - شركة قناديل ساطعة للتجارة شركة شخص واحد
اسم المستورد تعريف المعاين
2000002 - شركة قناديل ‎didlo‏ للتجارة شركة شخص واحد 2HOUR'''


def test_screen_is_read_from_its_own_fields():
    facts = cd.fasah_authorization([SCREEN, SCREEN.replace('تفويض المخلص', 'تقويض المخلص')], KNOWN)
    assert facts['company'] == KNOWN[0] and facts['number'] == '1000001' and facts['kind'] == 'fasah_authorization'
    assert facts['expiry'] is None


@pytest.mark.parametrize('texts,companies', [
    ([SCREEN], KNOWN),                                                           # one reading is not enough
    ([SCREEN] * 2, KNOWN[1:]),                                                       # importer unknown to the archive
    ([SCREEN + ' نسيم الربيع'] * 2, KNOWN),                                          # two companies on the screen
    ([SCREEN, SCREEN.replace('1000001', '1000007')], KNOWN),                     # the readings disagree on the number
    ([SCREEN.replace('1000001 ', '')] * 2, KNOWN),                                   # only the importer's account is visible
    (['خطاب تفويض من شركة قناديل ساطعة للتجارة رقم 1000001'] * 2, KNOWN),            # a letter, not the screen
])
def test_anything_uncertain_goes_to_the_ordinary_reader(texts, companies):
    assert cd.fasah_authorization(texts, companies) is None


def test_single_person_company_is_the_same_company():
    assert cd._legal_name('شركة قناديل ساطعة للتجارة شركة شخص واحد') == KNOWN[0]
    assert cd._legal_name('شركة شخص واحد') == 'شركة شخص واحد'


def test_reason_is_told(monkeypatch):
    held = []
    monkeypatch.setattr(cd, '_selection', lambda *a: {'id': 5})
    monkeypatch.setattr(cd, 'stage', lambda row: 'x')
    monkeypatch.setattr(cd, '_hold', lambda row, reason: held.append(reason) or reason)

    def fail(text):
        def inner(row):
            raise ValueError(text)
        return inner
    monkeypatch.setattr(cd, 'inspect_document', fail('missing company'))
    assert 'اسم الشركة' in cd.save('office:1')
    monkeypatch.setattr(cd, 'inspect_document', fail('secret provider text'))
    assert cd.save('office:1') == 'تعذر قراءة المستند أو التحقق من البيانات'


def test_screenshot_is_archived_without_the_model(monkeypatch):
    """The whole path: a small screenshot of a known company is saved verified under it."""
    url = os.getenv('SALMA_TEST_DATABASE_URL')
    if not url:
        pytest.skip('isolated SALMA_TEST_DATABASE_URL required')
    from PIL import Image
    from app import staff_documents as sd, storage
    monkeypatch.setattr(storage, 'DATABASE_URL', url)
    monkeypatch.setattr(sd, '_ask_model', lambda *a, **k: pytest.fail('the model is not needed'))
    monkeypatch.setattr(cd, '_source_text', lambda row: SCREEN)
    out = io.BytesIO()
    Image.new('RGB', (860, 214), 'white').save(out, 'PNG')
    cd.init(); sd.init()
    with storage.db() as c:
        c.execute('DELETE FROM client_documents WHERE company_key=%s', (cd.key_of(KNOWN[0]),))
        c.execute("""INSERT INTO client_documents(company,company_key,doc_type,title,filename,mime,data,sha256,created_at)
            VALUES(%s,%s,'vat_certificate','x','x','x','x','fasah-screen-test',NOW())""", (KNOWN[0], cd.key_of(KNOWN[0])))
    doc = sd.save('office:77', 'لقطة.png', 'image/png', out.getvalue(), preserve=True)
    reply = cd.save('office:77', source_id=doc)
    assert 'حفظت «تفويض فسح» لـ' + KNOWN[0] in reply and '1000001' in reply, reply
    assert cd.find(KNOWN[0], 'تفويض فسح')['verified']
