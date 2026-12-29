"""ZATCA phase 2: the invoice hash ignores the signature, and the signature verifies with the unit's key."""


def test_sign_roundtrip():
    import base64, datetime as dt, hashlib, uuid
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID
    from app import zatca_einvoice as z
    from lxml import etree
    k=z.new_key(); csr=z.csr(k,'sandbox','AFQ-123456789abc',{**z.seller(),'vat':'399999999900003'})
    r=x509.load_pem_x509_csr(csr.encode()); print('csr ok', r.is_signature_valid, [e.oid.dotted_string for e in r.extensions])
    key=z._key(k)
    name=x509.Name([x509.NameAttribute(NameOID.COMMON_NAME,'TSZEINVOICE-SubCA-1'),x509.NameAttribute(NameOID.DOMAIN_COMPONENT,'extgazt')])
    cert=x509.CertificateBuilder().subject_name(r.subject).issuer_name(name).public_key(key.public_key()).serial_number(123456).not_valid_before(dt.datetime(2026,1,1)).not_valid_after(dt.datetime(2030,1,1)).sign(key,hashes.SHA256())
    tok=base64.b64encode(base64.b64encode(cert.public_bytes(serialization.Encoding.DER))).decode()
    doc={'number':'AFT-00008','uuid':str(uuid.uuid4()),'issued':dt.datetime.now(z.RIYADH),'kind':'standard','type':388,'buyer':z.SAMPLE_BUYER,'items':z.SAMPLE_ITEMS,'icv':1,'pih':z.FIRST_PIH}
    x=z.build_xml(doc,{**z.seller(),'vat':'399999999900003','crn':'1010101010','street':'s','building':'1234','district':'d','postal':'12345'})
    s,h,qr=z.sign(x,k,tok)
    assert z.invoice_hash(s)==h, 'hash changes after signing'
    root=etree.fromstring(s.encode())
    sig=root.findtext('.//{http://www.w3.org/2000/09/xmldsig#}SignatureValue')
    key.public_key().verify(base64.b64decode(sig), base64.b64decode(h), ec.ECDSA(hashes.SHA256()))
    print('sign ok', h[:20], len(qr), z.lines_and_totals(z.SAMPLE_ITEMS)[2])


def test_office_customer_data_and_items():
    from app import zatca_office as zo
    zo.init()
    assert 'لم أحفظ' in zo.save_customer('عميل اختبار', {'vat': '123'})
    msg = zo.save_customer('شركة عميل اختبار', {'name': 'شركة عميل اختبار', 'vat': '399999999800003', 'street': 'طريق',
                                                 'building': '1234', 'district': 'حي', 'city': 'الرياض', 'postal': '12211'})
    assert 'مكتملة' in msg
    assert zo.customer('عميل اختبار')['vat'] == '399999999800003'
    items = zo.items_of([{'label': 'رسوم', 'amount': '100', 'kind': 'disbursement'}, {'label': 'تخليص', 'amount': '300', 'kind': 'service'}])
    assert [i['vat'] for i in items] == [False, True]
    assert not zo.live()  # nothing goes to ZATCA without a production unit
