from app import virtual_office as vo


def test_is_video_detects_mp4_and_mov_only():
    assert vo.is_video(b'\x00\x00\x00\x20ftypisom' + b'\x00' * 20)
    assert vo.is_video(b'\x00\x00\x00\x14ftypqt  ' + b'\x00' * 20)
    assert not vo.is_video(b'%PDF-1.7' + b'\x00' * 20)
    assert not vo.is_video(b'\x89PNG\r\n\x1a\n' + b'\x00' * 20)


def test_prepare_video_opens_publish_code(monkeypatch):
    from app import transport_desk, video_publish
    saved = {}

    def fake_save(data, mime, text, actor, ai_generated=False):
        saved['args'] = (len(data), mime, text, actor)
        return 77
    monkeypatch.setattr(video_publish, 'save', fake_save)
    monkeypatch.setattr(transport_desk, 'init', lambda: None)
    monkeypatch.setattr(transport_desk, 'manager_chat', lambda c: ('966500000000', 'conv-1'))
    monkeypatch.setattr(transport_desk, 'pending', lambda c, s, cid, action, minutes: 'AB12' if action == {'tool': 'publish_video', 'video_id': 77} else None)

    class Row(dict):
        pass

    class Conn:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def execute(self, sql, params=None):
            class R:
                def fetchone(self):
                    return {'caption': 'نص المنشور'}
            return R()
    import app.storage
    monkeypatch.setattr(app.storage, 'db', lambda: Conn())
    out = vo.prepare_video(b'\x00\x00\x00\x20ftypisom' + b'\x00' * 50, 'نص', 'المدير')
    assert 'نفذ AB12' in out and '#77' in out and 'نص المنشور' in out
    assert saved['args'][1:] == ('video/mp4', 'نص', 'المدير')
