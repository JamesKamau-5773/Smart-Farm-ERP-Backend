"""Uploads go to Cloudinary in production; local disk is refused there. /uploads misses use the
standard envelope, and `flask uploads report` counts where stored references point."""
import io
import os

from app import db
from app.models.livestock import Cow
from app.models.user import Role
from tests.base import BaseTestCase

PNG = b'\x89PNG\r\n\x1a\n' + b'\x00' * 64


class ProductionStorageTestCase(BaseTestCase):

    def _upload_photo(self, headers, cow):
        return self.client.post(
            f'/api/animals/{cow.id}/photo',
            data={'photo': (io.BytesIO(PNG), 'cow.png', 'image/png')},
            content_type='multipart/form-data',
            headers=headers,
        )

    def test_production_without_cloudinary_refuses_uploads(self):
        headers = self.get_auth_headers(Role.FARMER)
        cow = self.create_cow()
        self.app.config.update(APP_ENV='production', MEDIA_STORAGE='local', CLOUDINARY_URL=None)
        before = sorted(os.walk(self.app.config['UPLOAD_ROOT']))

        response = self._upload_photo(headers, cow)

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.get_json()['code'], 'STORAGE_NOT_CONFIGURED')
        self.assertEqual(sorted(os.walk(self.app.config['UPLOAD_ROOT'])), before)
        self.assertIsNone(db.session.get(Cow, cow.id).photo_url)

    def test_development_still_saves_locally(self):
        headers = self.get_auth_headers(Role.FARMER)
        cow = self.create_cow()
        response = self._upload_photo(headers, cow)
        self.assertEqual(response.status_code, 200, response.get_json())
        self.assertTrue(db.session.get(Cow, cow.id).photo_url.startswith('/uploads/animal_photos/'))


class UploadsEnvelopeTestCase(BaseTestCase):

    def test_missing_file_is_the_standard_not_available_envelope(self):
        headers = self.get_auth_headers(Role.FARMER)
        response = self.client.get(f'/uploads/animal_photos/tenant_{self.tenant.id}/gone.png', headers=headers)
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.get_json()['code'], 'FILE_NOT_AVAILABLE')
        self.assertEqual(response.get_json()['error'], 'Resource not found.')  # the text 404s always had

    def test_other_tenants_file_looks_the_same_as_a_missing_one(self):
        headers = self.get_auth_headers(Role.FARMER)
        response = self.client.get('/uploads/animal_photos/tenant_999/cow.png', headers=headers)
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.get_json()['code'], 'FILE_NOT_AVAILABLE')


class UploadsReportTestCase(BaseTestCase):

    def test_report_counts_by_location_and_changes_nothing(self):
        self.create_cow(tag_number='A', photo_url='/uploads/animal_photos/tenant_1/a.png')
        self.create_cow(tag_number='B', photo_url='https://res.cloudinary.com/demo/image/upload/v1/maziwa/b.jpg')
        self.create_cow(tag_number='C', photo_url='https://example.com/c.jpg')
        self.create_cow(tag_number='D')
        before = [(cow.id, cow.photo_url) for cow in Cow.query.order_by(Cow.id)]

        result = self.app.test_cli_runner().invoke(args=['uploads', 'report'])

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn('cows.photo_url', result.output)
        row = next(line for line in result.output.splitlines() if line.startswith('cows.photo_url'))
        self.assertEqual(row.split()[1:], ['1', '1', '1'])
        self.assertEqual([(cow.id, cow.photo_url) for cow in Cow.query.order_by(Cow.id)], before)
