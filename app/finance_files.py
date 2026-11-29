"""Original evidence files (PDF) kept with a finance document, under its counterparty card.

Rows are immutable: a file is never replaced or edited, and the same bytes are kept once per document.
"""
import hashlib
import html

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, Response

from app.storage import db, utcnow

router = APIRouter()
MAX_BYTES = 10 * 1024 * 1024


def init_storage():
    with db() as c:
        c.execute('SELECT pg_advisory_xact_lock(73002131)')
        c.execute('''CREATE TABLE IF NOT EXISTS finance_document_files(
            id BIGSERIAL PRIMARY KEY, document_id BIGINT NOT NULL REFERENCES finance_documents(id),
            filename TEXT NOT NULL CHECK(length(trim(filename)) BETWEEN 1 AND 200),
            label TEXT NOT NULL DEFAULT '', media_type TEXT NOT NULL CHECK(media_type='application/pdf'),
            sha256 TEXT NOT NULL CHECK(length(sha256)=64), byte_count INTEGER NOT NULL CHECK(byte_count BETWEEN 1 AND 10485760),
            content BYTEA NOT NULL CHECK(octet_length(content)=byte_count),
            created_by BIGINT NOT NULL REFERENCES users(id), created_at TIMESTAMPTZ NOT NULL,
            UNIQUE(document_id, sha256))''')
        c.execute('''CREATE OR REPLACE FUNCTION finance_files_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN RAISE EXCEPTION 'Finance evidence files are immutable'; END $$''')
        c.execute('DROP TRIGGER IF EXISTS finance_files_immutable ON finance_document_files')
        c.execute('''CREATE TRIGGER finance_files_immutable BEFORE UPDATE OR DELETE ON finance_document_files
            FOR EACH ROW EXECUTE FUNCTION finance_files_immutable()''')


def attach(c, doc_id, filename, content, actor, label=''):
    """Keep one PDF with a document. Returns the file id (the existing one when the same bytes are already kept)."""
    if not isinstance(content, (bytes, bytearray)) or not content.startswith(b'%PDF-'):
        raise ValueError('الملف ليس PDF')
    if len(content) > MAX_BYTES:
        raise ValueError('الملف أكبر من 10 ميجابايت')
    digest = hashlib.sha256(content).hexdigest()
    row = c.execute('''INSERT INTO finance_document_files(document_id,filename,label,media_type,sha256,byte_count,content,created_by,created_at)
        VALUES(%s,%s,%s,'application/pdf',%s,%s,%s,%s,%s) ON CONFLICT(document_id,sha256) DO NOTHING RETURNING id''',
                    (doc_id, str(filename)[:200], str(label)[:300], digest, len(content), bytes(content), actor, utcnow())).fetchone()
    if row:
        return row['id']
    return c.execute('SELECT id FROM finance_document_files WHERE document_id=%s AND sha256=%s', (doc_id, digest)).fetchone()['id']


def for_document(c, doc_id):
    return c.execute('''SELECT id,document_id,filename,label,sha256,byte_count,created_at FROM finance_document_files
        WHERE document_id=%s ORDER BY id''', (doc_id,)).fetchall()


def for_party(c, party_id):
    return c.execute('''SELECT f.id,f.document_id,f.filename,f.label,f.sha256,f.byte_count,f.created_at,
            d.kind,d.status,d.customs_ref,d.document_date,d.amount_minor,d.currency
        FROM finance_document_files f JOIN finance_documents d ON d.id=f.document_id
        WHERE d.counterparty_id=%s ORDER BY d.document_date NULLS LAST, d.id, f.id''', (party_id,)).fetchall()


def section(c, doc_id):
    rows = for_document(c, doc_id)
    if not rows:
        return ''
    items = ''.join('<li><a href="/finance/documents/%d/files/%d">📄 %s</a> <small>%s · %s KB</small></li>'
                    % (doc_id, r['id'], html.escape(r['filename']), html.escape(r['label'] or ''), max(1, r['byte_count'] // 1024))
                    for r in rows)
    return '<section class="card"><h2>الملف الأصلي المرفق</h2><ul>' + items + '</ul></section>'


@router.get('/finance/documents/{doc_id}/files/{file_id}')
def download(doc_id: int, file_id: int, request: Request):
    from app.finance_workspace import auth
    auth(request)
    with db() as c:
        row = c.execute('SELECT filename,content FROM finance_document_files WHERE id=%s AND document_id=%s',
                        (file_id, doc_id)).fetchone()
    if not row:
        raise HTTPException(404, 'الملف غير موجود')
    name = ''.join(ch for ch in row['filename'] if ch.isascii() and (ch.isalnum() or ch in '-_.')) or 'document.pdf'
    return Response(bytes(row['content']), media_type='application/pdf',
                    headers={'Content-Disposition': 'inline; filename="%s"' % name, 'Cache-Control': 'no-store',
                             'X-Content-Type-Options': 'nosniff'})


@router.get('/finance/parties/{party_id}/files', response_class=HTMLResponse)
def party_files(party_id: int, request: Request):
    from app.finance_core import display_minor
    from app.finance_workspace import auth
    auth(request)
    with db() as c:
        party = c.execute("SELECT id,name FROM finance_party_display WHERE id=%s", (party_id,)).fetchone()
        if not party:
            raise HTTPException(404, 'الجهة غير موجودة')
        rows = for_party(c, party_id)
    body = ''.join('<tr><td><a href="/finance/documents/%d">#%d</a></td><td>%s</td><td>%s</td><td>%s</td><td>%s</td>'
                   '<td><a href="/finance/documents/%d/files/%d">%s</a></td></tr>'
                   % (r['document_id'], r['document_id'], html.escape(r['customs_ref'] or '-'), r['document_date'] or '-',
                      html.escape(display_minor(r['amount_minor'], r['currency']) if r['amount_minor'] else '-'),
                      html.escape(r['status']), r['document_id'], r['id'], html.escape(r['filename'])) for r in rows)
    page = ('<!doctype html><html lang="ar" dir="rtl"><head><meta charset="utf-8"><title>ملفات %s</title></head><body>'
            '<p><a href="/finance">← المالية</a></p><h1>بطاقة العميل #%d: %s</h1>'
            '<table border="1" cellpadding="6"><tr><th>القيد</th><th>البيان</th><th>التاريخ</th><th>المبلغ</th><th>الحالة</th><th>الملف</th></tr>%s</table>'
            '</body></html>') % (html.escape(party['name']), party['id'], html.escape(party['name']), body or '<tr><td colspan="6">لا ملفات</td></tr>')
    return HTMLResponse(page, headers={'Cache-Control': 'no-store'})
