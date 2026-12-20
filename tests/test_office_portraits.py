"""Offline tests for fictional office portraits; no real employee data or network."""
import base64
import datetime as dt
import io
import os
import unittest
from unittest.mock import Mock, patch

from fastapi import HTTPException
from PIL import Image

from app import virtual_office as vo


class FakeConnection:
    def __init__(self, row=None):
        self.row = row

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def execute(self, *_):
        return self

    def fetchone(self):
        return self.row


class OfficePortraitTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {f'STAFF_PHOTO_{key.upper()}': '' for key in vo.DEPARTMENTS})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.db = patch('app.storage.db', return_value=FakeConnection())
        self.mock_db = self.db.start()
        self.addCleanup(self.db.stop)

    def test_every_current_manager_has_a_distinct_valid_default(self):
        versions = set()
        for key in vo.DEPARTMENTS:
            if key == 'agriculture':
                self.assertIsNone(vo.photo(key))  # new desk uses its 3D avatar unless an owner uploads a portrait
                continue
            with self.subTest(key=key):
                mime, data, version = vo.photo(key)
                self.assertEqual(mime, 'image/jpeg')
                with Image.open(io.BytesIO(data)) as im:
                    self.assertEqual((im.format, im.size), ('JPEG', (320, 320)))
                    im.verify()
                self.assertTrue(version.startswith('generated-'))
                self.assertEqual(vo.photo_version(key), version)
                versions.add(version)
        self.assertEqual(len(versions), len(vo.DEPARTMENTS) - 1)

    def test_uploaded_photo_has_priority_over_environment_and_default(self):
        key = 'transport'
        uploaded = (vo.PORTRAITS / 'clearance.jpg').read_bytes()
        configured = (vo.PORTRAITS / 'finance.jpg').read_bytes()
        self.mock_db.return_value = FakeConnection({'mime': 'image/jpeg', 'data': uploaded,
                                                    'updated_at': dt.datetime(2026, 12, 15, tzinfo=dt.timezone.utc)})
        with patch.dict(os.environ, {'STAFF_PHOTO_TRANSPORT': base64.b64encode(configured).decode()}):
            mime, data, version = vo.photo(key)
        self.assertEqual((mime, data), ('image/jpeg', uploaded))
        self.assertFalse(version.startswith('generated-'))

    def test_environment_photo_has_priority_over_generated(self):
        configured = (vo.PORTRAITS / 'finance.jpg').read_bytes()
        with patch.dict(os.environ, {'STAFF_PHOTO_TRANSPORT': base64.b64encode(configured).decode()}):
            mime, data, version = vo.photo('transport')
        self.assertEqual((mime, data), ('image/jpeg', configured))
        self.assertTrue(version.startswith('env'))

    def test_faisal_reset_ignores_old_private_and_server_portraits(self):
        old = (vo.PORTRAITS / 'transport.jpg').read_bytes()
        expected = (vo.PORTRAITS / 'clearance.jpg').read_bytes()
        old_photo = {'mime': 'image/jpeg', 'data': old,
                     'updated_at': vo._PHOTO_DEFAULT_RESET_AT['clearance'] - dt.timedelta(seconds=1)}
        with patch.dict(os.environ, {'STAFF_PHOTO_CLEARANCE': base64.b64encode(old).decode()}):
            self.mock_db.return_value = FakeConnection(old_photo)
            mime, data, version = vo.photo('clearance')
            self.assertEqual((mime, data), ('image/jpeg', expected))
            self.assertTrue(version.startswith('generated-'))
            self.mock_db.return_value = FakeConnection()
            self.assertEqual(vo.photo('clearance')[1], expected)

    def test_faisal_can_upload_a_new_photo_after_reset(self):
        uploaded = (vo.PORTRAITS / 'transport.jpg').read_bytes()
        self.mock_db.return_value = FakeConnection({'mime': 'image/jpeg', 'data': uploaded,
            'updated_at': vo._PHOTO_DEFAULT_RESET_AT['clearance'] + dt.timedelta(seconds=1)})
        self.assertEqual(vo.photo('clearance')[1], uploaded)
        self.assertFalse(vo.photo_version('clearance').startswith('generated-'))

    def test_photo_is_served_only_by_private_authenticated_endpoint(self):
        request = Mock()
        with patch.object(vo, '_admin', return_value={}) as admin:
            response = vo.office_photo('finance', request)
            admin.assert_called_once_with(request)
        self.assertEqual(response.media_type, 'image/jpeg')
        self.assertIn('private', response.headers['cache-control'])
        self.assertEqual(response.body, (vo.PORTRAITS / 'finance.jpg').read_bytes())
        with patch.object(vo, '_admin', side_effect=HTTPException(403)):
            with self.assertRaises(HTTPException) as err:
                vo.office_photo('finance', request)
            self.assertEqual(err.exception.status_code, 403)
        with self.assertRaises(HTTPException) as err:
            vo.office_asset('portraits/finance.jpg')
        self.assertEqual(err.exception.status_code, 404)

    def test_public_decor_textures_are_valid_and_portraits_stay_private(self):
        for name in ('walnut', 'limestone', 'carpet', 'plaster'):
            path = f'decor/{name}-v1.jpg'
            response = vo.office_asset(path)
            self.assertEqual(response.media_type, 'image/jpeg')
            self.assertIn('public', response.headers['cache-control'])
            with Image.open(vo.ASSETS / path) as image:
                self.assertEqual(image.size, (512, 512))
                image.verify()
        for path in ('decor/../portraits/clearance.jpg', 'portraits/clearance.jpg', 'decor/README.md'):
            with self.assertRaises(HTTPException) as err:
                vo.office_asset(path)
            self.assertEqual(err.exception.status_code, 404)

    def test_unknown_department_and_missing_asset_are_safe(self):
        self.assertIsNone(vo.photo('../finance'))
        with patch.object(vo, 'PORTRAITS', vo.PORTRAITS / 'not-a-directory'):
            self.assertIsNone(vo.photo('clearance'))
            self.assertEqual(vo.photo_version('clearance'), '')

    def test_cards_use_versioned_portraits_and_label_synthetic_source(self):
        with patch.object(vo, '_admin', return_value={}), patch.object(vo, 'snapshot', return_value=[]):
            markup = vo.office(Mock()).body.decode()
        for key, dept in vo.DEPARTMENTS.items():
            if key == 'agriculture':
                self.assertNotIn('/office/api/photo/' + key, markup)
            else:
                self.assertIn('/office/api/photo/' + key + '?v=generated-', markup)
            self.assertIn(dept['person'], markup)
        self.assertIn('صورة تمثيلية مولّدة', markup)
        self.assertNotIn('/office/assets/portraits', markup)


if __name__ == '__main__':
    unittest.main()
