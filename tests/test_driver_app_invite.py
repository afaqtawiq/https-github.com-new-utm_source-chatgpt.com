import os
os.environ.setdefault('DATABASE_URL', 'postgresql://x@localhost/x')
from app import driver_app_invite as d
from app import zernio_whatsapp as z


def test_template_matches_the_exact_text():
    spec = {'components': [{'type': 'BODY', 'text': d.TEXT}]}
    assert z.template_parameters(spec, d.TEXT) == []
    assert 'app.afaqtawiqs.net/market/' in d.TEXT
