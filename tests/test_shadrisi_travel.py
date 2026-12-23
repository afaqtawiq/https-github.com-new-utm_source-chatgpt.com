"""وكالة الشدريسي داخل وكيل آفاق (قرار المالك 23 ديسمبر 2026)."""
import datetime as dt

import importlib.util
import sys
from pathlib import Path
from unittest.mock import patch

import pytest


@pytest.fixture(scope='module')
def st():
    # Another suite (test_whatsapp_admin) leaves a stub app.storage in sys.modules after collection;
    # load the real storage and this module privately so these tests always hit the test database.
    root = Path(__file__).resolve().parents[1] / 'app'
    real = importlib.util.module_from_spec(importlib.util.spec_from_file_location('app.storage', root / 'storage.py'))
    with patch.dict(sys.modules, {'app.storage': real}):
        real.__spec__.loader.exec_module(real)
        spec = importlib.util.spec_from_file_location('_shadrisi_travel_under_test', root / 'shadrisi_travel.py')
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    return mod


@pytest.fixture(autouse=True)
def clean(st):
    st.init()
    with st.db() as c:
        c.execute('DELETE FROM travel_payments'); c.execute('DELETE FROM travel_bookings')
        c.execute('DELETE FROM travel_customers'); c.execute('DELETE FROM travel_suppliers')
    yield


def test_booking_payment_and_report(st):
    soon = (st._today() + dt.timedelta(days=7)).isoformat()
    r = st.add_booking({'customer': 'سامي', 'phone': '+249 912 345 678', 'service': 'تذكرة طيران', 'destination': 'الخرطوم',
                        'depart_date': soon, 'price': '3,000', 'cost': '2700', 'paid': '1000', 'supplier': 'فلاي ناس'}, 'أمجد')
    ref = f'SHD-{st._today().year}-0001'
    assert ref in r and 'المتبقي 2,000' in r and 'الربح 300' in r
    assert 'المتبقي 0' in st.add_payment({'ref': '1', 'amount': '2000', 'method': 'تحويل'}, 'أمجد')
    rep = st.report()
    assert 'ربح الشهر: 300' in rep and 'مستحقات على العملاء: 0' in rep and 'مسافرون خلال 14 يومًا: 1' in rep and ref in rep


def test_overpayment_refused_and_unknown_ref(st):
    st.add_booking({'customer': 'أمل', 'service': 'عمرة', 'price': '5000', 'cost': '4500'}, 'أمجد')
    assert 'لم تُسجّل' in st.add_payment({'ref': '1', 'amount': '6000'}, 'أمجد')
    assert 'لا يوجد حجز' in st.add_payment({'ref': 'SHD-2026-0099', 'amount': '10'}, 'أمجد')


def test_alerts_unconfirmed_departure_and_passport(st):
    soon = (st._today() + dt.timedelta(days=3)).isoformat()
    st.add_booking({'customer': 'فهد', 'service': 'visa', 'depart_date': soon}, 'أمجد')
    st.set_customer({'customer': 'فهد', 'passport_expiry': (st._today() + dt.timedelta(days=60)).isoformat()}, 'أمجد')
    a = st.overview()['alerts']
    assert any('لم يُؤكَّد' in x for x in a) and any('جواز فهد' in x for x in a)


def test_update_status_and_bad_input(st):
    st.add_booking({'customer': 'آية', 'service': 'فندق', 'price': '900'}, 'أمجد')
    assert 'الحالة ملغى' in st.update_booking({'ref': '1', 'status': 'الغاء'}, 'أمجد')
    assert 'ملغى' in st.add_payment({'ref': '1', 'amount': '100'}, 'أمجد')
    assert 'نوع الخدمة غير معروف' in st.add_booking({'customer': 'x', 'service': 'غواصة'}, 'أمجد')
    assert 'التاريخ' in st.add_booking({'customer': 'x', 'service': 'طيران', 'depart_date': 'قريب'}, 'أمجد')


def test_empty_agency_report(st):
    assert 'لا توجد حجوزات مسجلة بعد' in st.report()
