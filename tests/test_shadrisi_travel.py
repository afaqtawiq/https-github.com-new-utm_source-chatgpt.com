from unittest import mock

import httpx

from app import shadrisi_travel as st

FEED = {'asOf': '2026-12-23T04:30:00Z',
        'kpis': {'openBookings': 2, 'confirmed': 1, 'revenueMonth': 5400, 'profitMonth': 600.5, 'receivables': 1200,
                 'supplierPayable': 4800, 'newInquiries': 1, 'departing14': 1},
        'counts': {'bookings': 3, 'customers': 2, 'packages': 0, 'suppliers': 1},
        'alerts': ['حجز SHD-2026-0002 يسافر 2026-12-30 وعليه متبقٍ 1200 ر.س.'],
        'bookings': [{'ref': 'SHD-2026-0002', 'type': 'تذاكر طيران', 'status': 'مؤكد', 'customer': 'سامي',
                      'departDate': '2026-12-30', 'price': 3000, 'paid': 1800, 'remaining': 1200}],
        'familyVisits': [{'date': '1448/06/13', 'profit': 30}], 'reports': {'pending': 26, 'lastStatus': 'window_closed'}}


def test_not_linked_gives_no_numbers(monkeypatch):
    monkeypatch.delenv(st.ENV, raising=False)
    assert st.report() == st.NOT_LINKED


def test_summary_lists_real_feed_numbers():
    t = st.summary_text(FEED)
    assert 'حجوزات مفتوحة (استفسار/عرض سعر): 2' in t and 'ربح الشهر: 600.50' in t
    assert 'SHD-2026-0002' in t and 'المتبقي 1,200' in t and 'العالقة دون إرسال: 26' in t


def test_empty_agency_is_stated():
    assert 'لا توجد حجوزات ولا عملاء' in st.summary_text({'kpis': {}, 'counts': {}})


def test_http_error_is_honest():
    cli = mock.Mock(); cli.get.side_effect = httpx.ConnectError('x')
    feed, err = st.fetch('https://x.test/feed', client=cli)
    assert feed is None and 'تعذر' in err
    cli.get.side_effect = None; cli.get.return_value = mock.Mock(status_code=404)
    assert 'HTTP 404' in st.fetch('https://x.test/feed', client=cli)[1]
