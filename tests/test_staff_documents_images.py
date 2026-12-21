import io


def test_tall_screenshot_is_cut_not_shrunk():
    """Owner 21 Dec 2026: «سلطان لا يستطيع قراءة ملف الصور»."""
    from PIL import Image
    from app import staff_documents as sd
    tall = io.BytesIO()
    Image.new('RGB', (1080, 6000), 'white').save(tall, 'PNG')
    blocks = sd._image_block(tall.getvalue(), 'image/png')
    assert len(blocks) >= 4 and all(b['type'] == 'image' for b in blocks)
    small = io.BytesIO()
    Image.new('RGB', (800, 600)).save(small, 'PNG')
    assert len(sd._image_block(small.getvalue(), 'image/png')) == 1
