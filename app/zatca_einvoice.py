"""ZATCA e-invoicing phase 2 (الربط والتكامل) for Afaq Tuwaiq's own invoices.

Owner, 29 Dec 2026: «لازم نربط فاتورتنا بالضريبة» — مواقيد asked for a tax invoice and our PDF (phase-1 QR only) is not
reported to ZATCA. This module turns one of our invoices into a ZATCA UBL 2.1 XML, signs it (XAdES, ECDSA secp256k1),
and talks to the Fatoora API:

  sandbox  (developer-portal)  → no account needed, fixed OTP, for building and self-tests;
  simulation                   → OTP from the Fatoora simulation portal;
  production (core)            → OTP the OWNER generates on fatoora.zatca.gov.sa (valid one hour). The agent never
                                 logs in to Fatoora and never sees a password.

Standard (B2B, 388 «0100000») invoices are CLEARED by ZATCA before they are given to the customer; simplified (B2C,
«0200000») ones are REPORTED within 24 hours. The private key, certificates, invoice counter (ICV) and previous invoice
hash (PIH) of each environment are kept in the zatca_units table. ZATCA_ENV selects the environment (default sandbox).
Nothing here sends anything to a customer.
"""
import base64
import datetime as dt
import hashlib
import json
import os
import re
import uuid as uuidlib
from decimal import ROUND_HALF_UP, Decimal

from lxml import etree

BASES = {
    'sandbox': 'https://gw-fatoora.zatca.gov.sa/e-invoicing/developer-portal',
    'simulation': 'https://gw-fatoora.zatca.gov.sa/e-invoicing/simulation',
    'production': 'https://gw-fatoora.zatca.gov.sa/e-invoicing/core',
}
TEMPLATE_NAME = {'sandbox': 'TSTZATCA-Code-Signing', 'simulation': 'PREZATCA-Code-Signing', 'production': 'ZATCA-Code-Signing'}
SANDBOX_OTP = '123345'  # the developer portal's published OTP
FIRST_PIH = base64.b64encode(hashlib.sha256(b'0').hexdigest().encode()).decode()  # «NWZlY2Vi…» for the first invoice
RIYADH = dt.timezone(dt.timedelta(hours=3))

NS = {
    'inv': 'urn:oasis:names:specification:ubl:schema:xsd:Invoice-2',
    'cac': 'urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2',
    'cbc': 'urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2',
    'ext': 'urn:oasis:names:specification:ubl:schema:xsd:CommonExtensionComponents-2',
}

# Seller as registered with ZATCA. The national address and commercial registration come from the company profile /
# environment (ZATCA_SELLER_JSON); the VAT number is the approved one (job_files.COMPANY_VAT).
SELLER_DEFAULT = {
    'name': 'مؤسسة آفاق طويق للتخليص الجمركي',
    'vat': '300277163600003',
    # Owner's documents sent 29 Dec 2026 (office docs 374-376): السجل التجاري الرقم الموحد، إثبات العنوان الوطني 1060488955.
    'crn': '7003232456',
    'street': 'خديجة بنت خويلد', 'building': '5371', 'district': 'طويق', 'city': 'الرياض', 'postal': '13791',
    'additional': '8528', 'country': 'SA',
}


def env():
    e = os.getenv('ZATCA_ENV', 'sandbox').strip().lower()
    return e if e in BASES else 'sandbox'


def seller():
    s = dict(SELLER_DEFAULT)
    try:
        s.update({k: str(v) for k, v in json.loads(os.getenv('ZATCA_SELLER_JSON') or '{}').items() if v})
    except ValueError:
        pass
    return s


def missing_seller_fields(s=None):
    s = s or seller()
    out = []
    if not re.fullmatch(r'3\d{13}3', s.get('vat', '')):
        out.append('الرقم الضريبي (15 خانة يبدأ وينتهي بـ 3)')
    if not re.fullmatch(r'\d{10}', s.get('crn', '')):
        out.append('رقم السجل التجاري (10 خانات)')
    if not re.fullmatch(r'\d{4}', s.get('building', '')):
        out.append('رقم المبنى في العنوان الوطني (4 أرقام)')
    if not re.fullmatch(r'\d{5}', s.get('postal', '')):
        out.append('الرمز البريدي (5 أرقام)')
    for k, label in (('street', 'اسم الشارع'), ('district', 'الحي'), ('city', 'المدينة')):
        if len(s.get(k, '').strip()) < 2:
            out.append(label)
    return out


# ---------------------------------------------------------------- money

def D(v):
    return Decimal(str(v or 0)).quantize(Decimal('0.01'), ROUND_HALF_UP)


def money(v):
    return f'{D(v):.2f}'


def lines_and_totals(items):
    """items: [{'name', 'amount' (excl. VAT), 'vat': True/False, 'qty': 1}] → lines with tax + totals by category.

    Our disbursements (duties, port, line and storage fees paid on the customer's behalf) carry no VAT of ours: they go
    as category O (out of scope, VATEX-SA-OOS). Services (clearance, transport) are standard rated 15% (category S)."""
    lines, cats = [], {}
    for i, it in enumerate(items, 1):
        qty = Decimal(str(it.get('qty') or 1))
        net = D(it['amount'])
        cat = 'S' if it.get('vat', True) else 'O'
        rate = Decimal('15') if cat == 'S' else Decimal('0')
        tax = D(net * rate / 100)
        lines.append({'id': i, 'name': str(it['name'])[:250], 'qty': qty, 'net': net, 'price': D(net / qty),
                      'cat': cat, 'rate': rate, 'tax': tax})
        c = cats.setdefault(cat, {'taxable': Decimal('0'), 'rate': rate})
        c['taxable'] += net
    for c in cats.values():
        c['tax'] = D(c['taxable'] * c['rate'] / 100)
    net = sum((l['net'] for l in lines), Decimal('0'))
    tax = sum((c['tax'] for c in cats.values()), Decimal('0'))
    return lines, cats, {'net': D(net), 'tax': D(tax), 'total': D(net + tax)}


# ---------------------------------------------------------------- XML

def _esc(v):
    return (str(v or '').replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;').replace('"', '&quot;'))


def _address(p):
    return (f"<cac:PostalAddress><cbc:StreetName>{_esc(p.get('street'))}</cbc:StreetName>"
            f"<cbc:BuildingNumber>{_esc(p.get('building'))}</cbc:BuildingNumber>"
            + (f"<cbc:PlotIdentification>{_esc(p['additional'])}</cbc:PlotIdentification>" if p.get('additional') else '') +
            f"<cbc:CitySubdivisionName>{_esc(p.get('district'))}</cbc:CitySubdivisionName>"
            f"<cbc:CityName>{_esc(p.get('city'))}</cbc:CityName><cbc:PostalZone>{_esc(p.get('postal'))}</cbc:PostalZone>"
            f"<cac:Country><cbc:IdentificationCode>{_esc(p.get('country') or 'SA')}</cbc:IdentificationCode></cac:Country>"
            "</cac:PostalAddress>")


def _party(p, supplier):
    ident = ''
    if supplier and p.get('crn'):
        ident = f"<cac:PartyIdentification><cbc:ID schemeID=\"CRN\">{_esc(p['crn'])}</cbc:ID></cac:PartyIdentification>"
    elif not supplier and p.get('crn'):
        ident = f"<cac:PartyIdentification><cbc:ID schemeID=\"CRN\">{_esc(p['crn'])}</cbc:ID></cac:PartyIdentification>"
    tax = ''
    if p.get('vat'):
        tax = (f"<cac:PartyTaxScheme><cbc:CompanyID>{_esc(p['vat'])}</cbc:CompanyID>"
               "<cac:TaxScheme><cbc:ID>VAT</cbc:ID></cac:TaxScheme></cac:PartyTaxScheme>")
    return (f"<cac:Party>{ident}{_address(p)}{tax}<cac:PartyLegalEntity><cbc:RegistrationName>{_esc(p.get('name'))}"
            "</cbc:RegistrationName></cac:PartyLegalEntity></cac:Party>")


def build_xml(doc, sel=None):
    """doc: {'number', 'uuid', 'issued' (aware datetime), 'kind': 'standard'|'simplified', 'type': 388|381|383,
    'buyer': {...}, 'items': [...], 'icv': int, 'pih': str, 'billing_ref': str, 'reason': str, 'delivery': date,
    'payment': '10'|'30'|'42'}. Returns the unsigned invoice XML (str) with empty signature/QR placeholders."""
    sel = sel or seller()
    issued = doc['issued'].astimezone(RIYADH)
    kind = '0100000' if doc.get('kind', 'standard') == 'standard' else '0200000'
    typ = int(doc.get('type') or 388)
    lines, cats, tot = lines_and_totals(doc['items'])
    billing = ''
    if typ in (381, 383):
        billing = (f"<cac:BillingReference><cac:InvoiceDocumentReference><cbc:ID>{_esc(doc.get('billing_ref'))}</cbc:ID>"
                   "</cac:InvoiceDocumentReference></cac:BillingReference>")
    pay = f"<cac:PaymentMeans><cbc:PaymentMeansCode>{_esc(doc.get('payment') or '30')}</cbc:PaymentMeansCode>"
    if typ in (381, 383):
        pay += f"<cbc:InstructionNote>{_esc(doc.get('reason') or 'تعديل قيمة الفاتورة')}</cbc:InstructionNote>"
    pay += '</cac:PaymentMeans>'
    subtotals = ''
    for cat, c in sorted(cats.items()):
        exempt = ''
        if cat == 'O':
            exempt = ('<cbc:TaxExemptionReasonCode>VATEX-SA-OOS</cbc:TaxExemptionReasonCode>'
                      '<cbc:TaxExemptionReason>رسوم حكومية ومصاريف مدفوعة نيابة عن العميل</cbc:TaxExemptionReason>')
        pct = f"<cbc:Percent>{c['rate']:.2f}</cbc:Percent>"  # also 0.00 for O (BR-CO-17)
        subtotals += (f"<cac:TaxSubtotal><cbc:TaxableAmount currencyID=\"SAR\">{money(c['taxable'])}</cbc:TaxableAmount>"
                      f"<cbc:TaxAmount currencyID=\"SAR\">{money(c['tax'])}</cbc:TaxAmount><cac:TaxCategory>"
                      f"<cbc:ID schemeID=\"UN/ECE 5305\" schemeAgencyID=\"6\">{cat}</cbc:ID>{pct}{exempt}"
                      "<cac:TaxScheme><cbc:ID schemeID=\"UN/ECE 5153\" schemeAgencyID=\"6\">VAT</cbc:ID></cac:TaxScheme>"
                      "</cac:TaxCategory></cac:TaxSubtotal>")
    inv_lines = ''
    for l in lines:
        pct = f"<cbc:Percent>{l['rate']:.2f}</cbc:Percent>"
        inv_lines += (f"<cac:InvoiceLine><cbc:ID>{l['id']}</cbc:ID><cbc:InvoicedQuantity unitCode=\"PCE\">{l['qty']:.6f}"
                      f"</cbc:InvoicedQuantity><cbc:LineExtensionAmount currencyID=\"SAR\">{money(l['net'])}</cbc:LineExtensionAmount>"
                      f"<cac:TaxTotal><cbc:TaxAmount currencyID=\"SAR\">{money(l['tax'])}</cbc:TaxAmount>"
                      f"<cbc:RoundingAmount currencyID=\"SAR\">{money(l['net'] + l['tax'])}</cbc:RoundingAmount></cac:TaxTotal>"
                      f"<cac:Item><cbc:Name>{_esc(l['name'])}</cbc:Name><cac:ClassifiedTaxCategory><cbc:ID>{l['cat']}</cbc:ID>{pct}"
                      "<cac:TaxScheme><cbc:ID>VAT</cbc:ID></cac:TaxScheme></cac:ClassifiedTaxCategory></cac:Item>"
                      f"<cac:Price><cbc:PriceAmount currencyID=\"SAR\">{money(l['price'])}</cbc:PriceAmount></cac:Price>"
                      "</cac:InvoiceLine>")
    delivery = doc.get('delivery') or issued.date()
    xml = ('<?xml version="1.0" encoding="UTF-8"?>\n'
           '<Invoice xmlns="urn:oasis:names:specification:ubl:schema:xsd:Invoice-2" '
           'xmlns:cac="urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2" '
           'xmlns:cbc="urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2" '
           'xmlns:ext="urn:oasis:names:specification:ubl:schema:xsd:CommonExtensionComponents-2">'
           '<ext:UBLExtensions/>'
           '<cbc:ProfileID>reporting:1.0</cbc:ProfileID>'
           f"<cbc:ID>{_esc(doc['number'])}</cbc:ID><cbc:UUID>{doc['uuid']}</cbc:UUID>"
           f"<cbc:IssueDate>{issued:%Y-%m-%d}</cbc:IssueDate><cbc:IssueTime>{issued:%H:%M:%S}</cbc:IssueTime>"
           f"<cbc:InvoiceTypeCode name=\"{kind}\">{typ}</cbc:InvoiceTypeCode>"
           '<cbc:DocumentCurrencyCode>SAR</cbc:DocumentCurrencyCode><cbc:TaxCurrencyCode>SAR</cbc:TaxCurrencyCode>'
           f"{billing}"
           f"<cac:AdditionalDocumentReference><cbc:ID>ICV</cbc:ID><cbc:UUID>{int(doc['icv'])}</cbc:UUID></cac:AdditionalDocumentReference>"
           "<cac:AdditionalDocumentReference><cbc:ID>PIH</cbc:ID><cac:Attachment>"
           f"<cbc:EmbeddedDocumentBinaryObject mimeCode=\"text/plain\">{doc['pih']}</cbc:EmbeddedDocumentBinaryObject>"
           "</cac:Attachment></cac:AdditionalDocumentReference>"
           "<cac:AdditionalDocumentReference><cbc:ID>QR</cbc:ID><cac:Attachment>"
           "<cbc:EmbeddedDocumentBinaryObject mimeCode=\"text/plain\">QR_PLACEHOLDER</cbc:EmbeddedDocumentBinaryObject>"
           "</cac:Attachment></cac:AdditionalDocumentReference>"
           "<cac:Signature><cbc:ID>urn:oasis:names:specification:ubl:signature:Invoice</cbc:ID>"
           "<cbc:SignatureMethod>urn:oasis:names:specification:ubl:dsig:enveloped:xades</cbc:SignatureMethod></cac:Signature>"
           f"<cac:AccountingSupplierParty>{_party(sel, True)}</cac:AccountingSupplierParty>"
           f"<cac:AccountingCustomerParty>{_party(doc.get('buyer') or {}, False)}</cac:AccountingCustomerParty>"
           f"<cac:Delivery><cbc:ActualDeliveryDate>{delivery:%Y-%m-%d}</cbc:ActualDeliveryDate></cac:Delivery>"
           f"{pay}"
           f"<cac:TaxTotal><cbc:TaxAmount currencyID=\"SAR\">{money(tot['tax'])}</cbc:TaxAmount>{subtotals}</cac:TaxTotal>"
           f"<cac:TaxTotal><cbc:TaxAmount currencyID=\"SAR\">{money(tot['tax'])}</cbc:TaxAmount></cac:TaxTotal>"
           "<cac:LegalMonetaryTotal>"
           f"<cbc:LineExtensionAmount currencyID=\"SAR\">{money(tot['net'])}</cbc:LineExtensionAmount>"
           f"<cbc:TaxExclusiveAmount currencyID=\"SAR\">{money(tot['net'])}</cbc:TaxExclusiveAmount>"
           f"<cbc:TaxInclusiveAmount currencyID=\"SAR\">{money(tot['total'])}</cbc:TaxInclusiveAmount>"
           '<cbc:AllowanceTotalAmount currencyID="SAR">0.00</cbc:AllowanceTotalAmount>'
           '<cbc:PrepaidAmount currencyID="SAR">0.00</cbc:PrepaidAmount>'
           f"<cbc:PayableAmount currencyID=\"SAR\">{money(tot['total'])}</cbc:PayableAmount>"
           "</cac:LegalMonetaryTotal>"
           f"{inv_lines}</Invoice>")
    return xml


# ---------------------------------------------------------------- hashing and signing

_STRIP = etree.XSLT(etree.XML(
    '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform" '
    'xmlns:ext="urn:oasis:names:specification:ubl:schema:xsd:CommonExtensionComponents-2" '
    'xmlns:cac="urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2" '
    'xmlns:cbc="urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2">'
    '<xsl:output method="xml" omit-xml-declaration="yes" encoding="UTF-8"/>'
    '<xsl:template match="node() | @*"><xsl:copy><xsl:apply-templates select="node() | @*"/></xsl:copy></xsl:template>'
    '<xsl:template match="//*[local-name()=\'Invoice\']//*[local-name()=\'UBLExtensions\']"/>'
    '<xsl:template match="//*[local-name()=\'Invoice\']/cac:Signature"/>'
    '<xsl:template match="//*[local-name()=\'AdditionalDocumentReference\'][cbc:ID[normalize-space(text())=\'QR\']]"/>'
    '</xsl:stylesheet>'))


def canonical(xml):
    root = etree.fromstring(xml.encode() if isinstance(xml, str) else xml)
    stripped = _STRIP(root)
    return etree.tostring(stripped.getroot(), method='c14n')


def invoice_hash(xml):
    """base64(SHA-256(C14N(invoice without UBLExtensions, cac:Signature and the QR reference)))."""
    return base64.b64encode(hashlib.sha256(canonical(xml)).digest()).decode()


def new_key():
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    key = ec.generate_private_key(ec.SECP256K1())
    return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
                             serialization.NoEncryption()).decode()


def _key(pem):
    from cryptography.hazmat.primitives import serialization
    return serialization.load_pem_private_key(pem.encode(), password=None)


def csr(key_pem, environment, unit_serial, sel=None, invoice_types='1100', branch='Riyadh', industry='Customs Clearance'):
    """CSR as ZATCA asks: secp256k1, certificate template name extension, SAN directory name with the solution serial,
    VAT number (UID), invoice types (title: 1100 = standard + simplified), address and industry."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes
    from cryptography.x509.oid import NameOID, ObjectIdentifier
    sel = sel or seller()
    key = _key(key_pem)
    subject = x509.Name([x509.NameAttribute(NameOID.COUNTRY_NAME, 'SA'),
                         x509.NameAttribute(NameOID.ORGANIZATIONAL_UNIT_NAME, branch),
                         x509.NameAttribute(NameOID.ORGANIZATION_NAME, 'Afaq Tuwaiq Customs Clearance'),
                         x509.NameAttribute(NameOID.COMMON_NAME, 'AFAQ-TWIQ-EGS-' + unit_serial[-6:])])
    template = ObjectIdentifier('1.3.6.1.4.1.311.20.2')
    # DER: UTF8String? ZATCA samples use PrintableString-compatible ASN.1 «certificateTemplateName ASN1:PRINTABLESTRING».
    name = TEMPLATE_NAME[environment].encode()
    der = bytes([0x13, len(name)]) + name
    dirname = x509.Name([x509.NameAttribute(NameOID.SURNAME, f'1-AfaqOffice|2-agent|3-{unit_serial}'),
                         x509.NameAttribute(NameOID.USER_ID, sel['vat']),
                         x509.NameAttribute(NameOID.TITLE, invoice_types),
                         x509.NameAttribute(ObjectIdentifier('2.5.4.26'), (sel.get('street') or 'Riyadh')[:60] or 'Riyadh'),
                         x509.NameAttribute(NameOID.BUSINESS_CATEGORY, industry)])
    builder = (x509.CertificateSigningRequestBuilder().subject_name(subject)
               .add_extension(x509.UnrecognizedExtension(template, der), critical=False)
               .add_extension(x509.SubjectAlternativeName([x509.DirectoryName(dirname)]), critical=False))
    from cryptography.hazmat.primitives import serialization
    return builder.sign(key, hashes.SHA256()).public_bytes(serialization.Encoding.PEM).decode()


def _cert(token_b64):
    """ZATCA returns binarySecurityToken = base64 of the base64 DER certificate."""
    from cryptography import x509
    inner = base64.b64decode(token_b64).decode()
    return inner, x509.load_der_x509_certificate(base64.b64decode(inner))


SIGNED_PROPS = ('<xades:SignedProperties xmlns:xades="http://uri.etsi.org/01903/v1.3.2#" Id="xadesSignedProperties">'
                '<xades:SignedSignatureProperties>'
                '<xades:SigningTime>{time}</xades:SigningTime>'
                '<xades:SigningCertificate>'
                '<xades:Cert>'
                '<xades:CertDigest>'
                '<ds:DigestMethod xmlns:ds="http://www.w3.org/2000/09/xmldsig#" Algorithm="http://www.w3.org/2001/04/xmlenc#sha256"/>'
                '<ds:DigestValue xmlns:ds="http://www.w3.org/2000/09/xmldsig#">{cert_digest}</ds:DigestValue>'
                '</xades:CertDigest>'
                '<xades:IssuerSerial>'
                '<ds:X509IssuerName xmlns:ds="http://www.w3.org/2000/09/xmldsig#">{issuer}</ds:X509IssuerName>'
                '<ds:X509SerialNumber xmlns:ds="http://www.w3.org/2000/09/xmldsig#">{serial}</ds:X509SerialNumber>'
                '</xades:IssuerSerial>'
                '</xades:Cert>'
                '</xades:SigningCertificate>'
                '</xades:SignedSignatureProperties>'
                '</xades:SignedProperties>')


def _issuer_name(cert):
    parts = [f'{a.rfc4514_attribute_name}={a.value}' for a in reversed(list(cert.issuer))]
    return ', '.join(parts)


def tlv(fields):
    out = b''
    for tag, value in enumerate(fields, 1):
        raw = value if isinstance(value, bytes) else str(value).encode('utf-8')
        out += bytes([tag, len(raw)]) + raw
    return base64.b64encode(out).decode()


def sign(xml, key_pem, token_b64, when=None):
    """Sign the invoice. Returns (signed xml str, invoice hash, qr base64)."""
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    when = (when or dt.datetime.now(dt.timezone.utc)).astimezone(dt.timezone.utc)
    cert_b64, cert = _cert(token_b64)
    key = _key(key_pem)
    h = invoice_hash(xml)
    signature = base64.b64encode(key.sign(base64.b64decode(h), ec.ECDSA(hashes.SHA256()))).decode()
    cert_digest = base64.b64encode(hashlib.sha256(cert_b64.encode()).hexdigest().encode()).decode()
    props = SIGNED_PROPS.format(time=when.strftime('%Y-%m-%dT%H:%M:%S'), cert_digest=cert_digest,
                                issuer=_esc(_issuer_name(cert)), serial=cert.serial_number)
    props_digest = base64.b64encode(hashlib.sha256(props.encode()).hexdigest().encode()).decode()
    ubl_ext = (
        '<ext:UBLExtensions><ext:UBLExtension>'
        '<ext:ExtensionURI>urn:oasis:names:specification:ubl:dsig:enveloped:xades</ext:ExtensionURI>'
        '<ext:ExtensionContent>'
        '<sig:UBLDocumentSignatures xmlns:sig="urn:oasis:names:specification:ubl:schema:xsd:CommonSignatureComponents-2" '
        'xmlns:sac="urn:oasis:names:specification:ubl:schema:xsd:SignatureAggregateComponents-2" '
        'xmlns:sbc="urn:oasis:names:specification:ubl:schema:xsd:SignatureBasicComponents-2">'
        '<sac:SignatureInformation>'
        '<cbc:ID>urn:oasis:names:specification:ubl:signature:1</cbc:ID>'
        '<sbc:ReferencedSignatureID>urn:oasis:names:specification:ubl:signature:Invoice</sbc:ReferencedSignatureID>'
        '<ds:Signature xmlns:ds="http://www.w3.org/2000/09/xmldsig#" Id="signature">'
        '<ds:SignedInfo>'
        '<ds:CanonicalizationMethod Algorithm="http://www.w3.org/2006/12/xml-c14n11"/>'
        '<ds:SignatureMethod Algorithm="http://www.w3.org/2001/04/xmldsig-more#ecdsa-sha256"/>'
        '<ds:Reference Id="invoiceSignedData" URI="">'
        '<ds:Transforms>'
        '<ds:Transform Algorithm="http://www.w3.org/TR/1999/REC-xpath-19991116"><ds:XPath>not(//ancestor-or-self::ext:UBLExtensions)</ds:XPath></ds:Transform>'
        '<ds:Transform Algorithm="http://www.w3.org/TR/1999/REC-xpath-19991116"><ds:XPath>not(//ancestor-or-self::cac:Signature)</ds:XPath></ds:Transform>'
        '<ds:Transform Algorithm="http://www.w3.org/TR/1999/REC-xpath-19991116"><ds:XPath>not(//ancestor-or-self::cac:AdditionalDocumentReference[cbc:ID=\'QR\'])</ds:XPath></ds:Transform>'
        '<ds:Transform Algorithm="http://www.w3.org/2006/12/xml-c14n11"/>'
        '</ds:Transforms>'
        '<ds:DigestMethod Algorithm="http://www.w3.org/2001/04/xmlenc#sha256"/>'
        f'<ds:DigestValue>{h}</ds:DigestValue>'
        '</ds:Reference>'
        '<ds:Reference Type="http://www.w3.org/2000/09/xmldsig#SignatureProperties" URI="#xadesSignedProperties">'
        '<ds:DigestMethod Algorithm="http://www.w3.org/2001/04/xmlenc#sha256"/>'
        f'<ds:DigestValue>{props_digest}</ds:DigestValue>'
        '</ds:Reference>'
        '</ds:SignedInfo>'
        f'<ds:SignatureValue>{signature}</ds:SignatureValue>'
        f'<ds:KeyInfo><ds:X509Data><ds:X509Certificate>{cert_b64}</ds:X509Certificate></ds:X509Data></ds:KeyInfo>'
        '<ds:Object><xades:QualifyingProperties xmlns:xades="http://uri.etsi.org/01903/v1.3.2#" Target="signature">'
        f'{props}'
        '</xades:QualifyingProperties></ds:Object>'
        '</ds:Signature>'
        '</sac:SignatureInformation>'
        '</sig:UBLDocumentSignatures>'
        '</ext:ExtensionContent>'
        '</ext:UBLExtension></ext:UBLExtensions>')
    root = etree.fromstring(xml.encode())
    sel_name = root.findtext('cac:AccountingSupplierParty/cac:Party/cac:PartyLegalEntity/cbc:RegistrationName', namespaces=NS)
    sel_vat = root.findtext('cac:AccountingSupplierParty/cac:Party/cac:PartyTaxScheme/cbc:CompanyID', namespaces=NS)
    date = root.findtext('cbc:IssueDate', namespaces=NS)
    time = root.findtext('cbc:IssueTime', namespaces=NS)
    total = root.findtext('cac:LegalMonetaryTotal/cbc:TaxInclusiveAmount', namespaces=NS)
    vat = root.findtext('cac:TaxTotal/cbc:TaxAmount', namespaces=NS)
    pub = cert.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    fields = [sel_name, sel_vat, f'{date}T{time}', total, vat, h, signature, pub]
    kind = root.find('cbc:InvoiceTypeCode', namespaces=NS).get('name', '')
    if kind.startswith('02'):
        fields.append(cert.signature)  # tag 9 (simplified only): ZATCA's signature on our certificate
    qr = tlv(fields)
    signed = xml.replace('<ext:UBLExtensions/>', ubl_ext, 1).replace('QR_PLACEHOLDER', qr, 1)
    return signed, h, qr


# ---------------------------------------------------------------- API

def _client():
    import httpx
    return httpx.Client(timeout=60)


def _headers(extra=None):
    h = {'Accept': 'application/json', 'Accept-Language': 'en', 'Accept-Version': 'V2', 'Content-Type': 'application/json'}
    h.update(extra or {})
    return h


def _auth(token, secret):
    return 'Basic ' + base64.b64encode(f'{token}:{secret}'.encode()).decode()


def compliance_csid(environment, csr_pem, otp):
    with _client() as c:
        r = c.post(BASES[environment] + '/compliance', headers=_headers({'OTP': str(otp)}),
                   json={'csr': base64.b64encode(csr_pem.encode()).decode()})
    return r.status_code, _json(r)


def compliance_check(environment, token, secret, xml, h, uid):
    with _client() as c:
        r = c.post(BASES[environment] + '/compliance/invoices', headers=_headers({'Authorization': _auth(token, secret)}),
                   json={'invoiceHash': h, 'uuid': uid, 'invoice': base64.b64encode(xml.encode()).decode()})
    return r.status_code, _json(r)


def production_csid(environment, token, secret, request_id):
    with _client() as c:
        r = c.post(BASES[environment] + '/production/csids', headers=_headers({'Authorization': _auth(token, secret)}),
                   json={'compliance_request_id': str(request_id)})
    return r.status_code, _json(r)


def clear(environment, token, secret, xml, h, uid):
    with _client() as c:
        r = c.post(BASES[environment] + '/invoices/clearance/single',
                   headers=_headers({'Authorization': _auth(token, secret), 'Clearance-Status': '1'}),
                   json={'invoiceHash': h, 'uuid': uid, 'invoice': base64.b64encode(xml.encode()).decode()})
    return r.status_code, _json(r)


def report(environment, token, secret, xml, h, uid):
    with _client() as c:
        r = c.post(BASES[environment] + '/invoices/reporting/single',
                   headers=_headers({'Authorization': _auth(token, secret), 'Clearance-Status': '0'}),
                   json={'invoiceHash': h, 'uuid': uid, 'invoice': base64.b64encode(xml.encode()).decode()})
    return r.status_code, _json(r)


def _json(r):
    try:
        return r.json()
    except ValueError:
        return {'raw': r.text[:2000]}


def messages(resp):
    """ZATCA validation results → short Arabic-ready list of «error/warning code: message»."""
    v = (resp or {}).get('validationResults') or {}
    out = []
    for level in ('errorMessages', 'warningMessages'):
        for m in v.get(level) or []:
            out.append(f"{'خطأ' if level.startswith('error') else 'تنبيه'} {m.get('code')}: {m.get('message')}")
    return out


# ---------------------------------------------------------------- storage of the solution unit (EGS)

def init():
    from app.storage import db
    with db() as c:
        c.execute('''CREATE TABLE IF NOT EXISTS zatca_units(environment TEXT PRIMARY KEY, serial TEXT NOT NULL,
            private_key TEXT NOT NULL, csr TEXT NOT NULL, compliance_token TEXT, compliance_secret TEXT, request_id TEXT,
            production_token TEXT, production_secret TEXT, icv BIGINT NOT NULL DEFAULT 0, pih TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'new', updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW())''')
        c.execute('''CREATE TABLE IF NOT EXISTS zatca_invoices(id BIGSERIAL PRIMARY KEY, environment TEXT NOT NULL,
            number TEXT NOT NULL, uuid TEXT NOT NULL, icv BIGINT NOT NULL, kind TEXT NOT NULL, invoice_hash TEXT NOT NULL,
            status TEXT NOT NULL, response_json TEXT, xml TEXT, cleared_xml TEXT, created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            UNIQUE(environment, number))''')


def unit(environment=None):
    from app.storage import db
    init()
    environment = environment or env()
    with db() as c:
        return c.execute('SELECT * FROM zatca_units WHERE environment=%s', (environment,)).fetchone()


def onboard(otp=None, environment=None):
    """Create the solution unit for the environment (new key + CSR) and ask ZATCA for the compliance CSID.
    Sandbox needs no OTP; simulation/production need the OTP the owner generated on the Fatoora portal (one hour)."""
    from app.storage import db
    init()
    environment = environment or env()
    if environment == 'sandbox':
        otp = otp or SANDBOX_OTP
    if not re.fullmatch(r'\d{6}', str(otp or '')):
        return 'اكتب رمز OTP (6 أرقام) اللي طلّعته من بوابة فاتورة — صالح ساعة واحدة.'
    missing = missing_seller_fields()
    if missing and environment != 'sandbox':
        return 'ناقص من بيانات المنشأة قبل الربط: ' + '، '.join(missing)
    sel = seller()
    if environment == 'sandbox':  # the developer portal accepts a sample identity
        sel = {**sel, 'vat': sel['vat'] if re.fullmatch(r'3\d{13}3', sel['vat']) else '399999999900003'}
    serial = 'AFQ-' + uuidlib.uuid4().hex[:12]
    key = new_key()
    request = csr(key, environment, serial, sel)
    code, resp = compliance_csid(environment, request, otp)
    if code != 200 or not resp.get('binarySecurityToken'):
        return f'رفضت الهيئة طلب شهادة الامتثال ({code}): ' + json.dumps(resp, ensure_ascii=False)[:600]
    with db() as c:
        c.execute('''INSERT INTO zatca_units(environment,serial,private_key,csr,compliance_token,compliance_secret,request_id,pih,status,updated_at)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s,'compliance',NOW()) ON CONFLICT(environment) DO UPDATE SET serial=EXCLUDED.serial,
            private_key=EXCLUDED.private_key, csr=EXCLUDED.csr, compliance_token=EXCLUDED.compliance_token,
            compliance_secret=EXCLUDED.compliance_secret, request_id=EXCLUDED.request_id, production_token=NULL,
            production_secret=NULL, status='compliance', updated_at=NOW()''',
                  (environment, serial, key, request, resp['binarySecurityToken'], resp.get('secret'),
                   str(resp.get('requestID') or ''), FIRST_PIH))
    return f'✅ شهادة الامتثال صدرت ({environment}). الخطوة التالية: فحوصات الامتثال (compliance_checks).'


SAMPLE_BUYER = {'name': 'شركة عميل تجريبي', 'vat': '399999999800003', 'street': 'طريق الملك فهد', 'building': '1234',
                'district': 'العليا', 'city': 'الرياض', 'postal': '12211', 'country': 'SA'}
SAMPLE_ITEMS = [{'name': 'رسوم جمركية مدفوعة نيابة عن العميل', 'amount': '1000.00', 'vat': False},
                {'name': 'خدمة تخليص جمركي', 'amount': '300.00', 'vat': True},
                {'name': 'نقل حاوية من ميناء جدة الإسلامي إلى الرياض', 'amount': '5300.00', 'vat': True}]


def compliance_checks(environment=None, kinds=('standard', 'simplified')):
    """Send ZATCA the six sample documents (invoice, credit note, debit note × standard/simplified) the onboarding needs,
    then ask for the production CSID. Returns a report."""
    from app.storage import db
    environment = environment or env()
    u = unit(environment)
    if not u or not u['compliance_token']:
        return 'ما في شهادة امتثال بعد — شغّل onboard أول.'
    report_lines, pih, ok = [], FIRST_PIH, True
    sel = seller()
    if environment == 'sandbox' and not re.fullmatch(r'3\d{13}3', sel['vat']):
        sel = {**sel, 'vat': '399999999900003'}
    n = 0
    for kind in kinds:
        for typ in (388, 381, 383):
            n += 1
            uid = str(uuidlib.uuid4())
            doc = {'number': f'CMP-{n}', 'uuid': uid, 'issued': dt.datetime.now(RIYADH), 'kind': kind, 'type': typ,
                   'buyer': SAMPLE_BUYER if kind == 'standard' else {'name': 'عميل نقدي'}, 'items': SAMPLE_ITEMS,
                   'icv': n, 'pih': pih, 'billing_ref': 'CMP-1', 'reason': 'تعديل قيمة الخدمة', 'payment': '10'}
            xml = build_xml(doc, sel)
            signed, h, _ = sign(xml, u['private_key'], u['compliance_token'])
            code, resp = compliance_check(environment, u['compliance_token'], u['compliance_secret'], signed, h, uid)
            status = resp.get('clearanceStatus') or resp.get('reportingStatus') or str(code)
            good = code in (200, 202) and status in ('CLEARED', 'REPORTED')
            ok = ok and good
            report_lines.append(f"{'✅' if good else '❌'} {kind} {typ}: {status}" +
                                ('' if good else ' — ' + '؛ '.join(messages(resp))[:500]))
            pih = h
    if ok:
        code, resp = production_csid(environment, u['compliance_token'], u['compliance_secret'], u['request_id'])
        if code == 200 and resp.get('binarySecurityToken'):
            with db() as c:
                c.execute('''UPDATE zatca_units SET production_token=%s, production_secret=%s, status='production', updated_at=NOW()
                    WHERE environment=%s''', (resp['binarySecurityToken'], resp.get('secret'), environment))
            report_lines.append('✅ شهادة الإنتاج (PCSID) صدرت — الوحدة جاهزة لاعتماد الفواتير.')
        else:
            report_lines.append(f'❌ شهادة الإنتاج ({code}): ' + json.dumps(resp, ensure_ascii=False)[:400])
    return '\n'.join(report_lines)


def submit(number, buyer, items, kind='standard', typ=388, billing_ref='', reason='', issued=None, environment=None):
    """Issue one real invoice to ZATCA: standard → clearance (ZATCA's stamped XML comes back), simplified → reporting.
    Returns (ok, message, row)."""
    from app.storage import db
    environment = environment or env()
    u = unit(environment)
    if not u or not u['production_token']:
        return False, 'الوحدة غير مربوطة بعد بشهادة إنتاج في ' + environment, None
    if kind == 'standard':
        miss = [k for k in ('name', 'vat', 'street', 'building', 'city', 'postal') if not str((buyer or {}).get(k) or '').strip()]
        if miss:
            return False, 'بيانات العميل ناقصة للفاتورة الضريبية: ' + '، '.join(miss), None
    with db() as c:
        row = c.execute('UPDATE zatca_units SET icv=icv+1 WHERE environment=%s RETURNING icv, pih', (environment,)).fetchone()
    uid = str(uuidlib.uuid4())
    doc = {'number': number, 'uuid': uid, 'issued': issued or dt.datetime.now(RIYADH), 'kind': kind, 'type': typ,
           'buyer': buyer, 'items': items, 'icv': row['icv'], 'pih': row['pih'], 'billing_ref': billing_ref, 'reason': reason}
    xml = build_xml(doc)
    signed, h, qr = sign(xml, u['private_key'], u['production_token'])
    call = clear if kind == 'standard' else report
    code, resp = call(environment, u['production_token'], u['production_secret'], signed, h, uid)
    status = resp.get('clearanceStatus') or resp.get('reportingStatus') or str(code)
    good = status in ('CLEARED', 'REPORTED')
    cleared = base64.b64decode(resp['clearedInvoice']).decode() if resp.get('clearedInvoice') else None
    with db() as c:
        c.execute('''INSERT INTO zatca_invoices(environment,number,uuid,icv,kind,invoice_hash,status,response_json,xml,cleared_xml)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(environment,number) DO UPDATE SET status=EXCLUDED.status,
            response_json=EXCLUDED.response_json, cleared_xml=EXCLUDED.cleared_xml''',
                  (environment, number, uid, row['icv'], kind, h, status, json.dumps(resp, ensure_ascii=False)[:20000],
                   signed, cleared))
        if good:  # the chain moves on only with an accepted invoice
            c.execute('UPDATE zatca_units SET pih=%s WHERE environment=%s', (h, environment))
    msg = f"{'✅' if good else '❌'} الفاتورة {number}: {status}" + ('' if good else ' — ' + '؛ '.join(messages(resp))[:600])
    return good, msg, {'qr': qr, 'hash': h, 'uuid': uid, 'cleared_xml': cleared}
