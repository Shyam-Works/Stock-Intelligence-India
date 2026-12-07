import io
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from src.cloud_runner import Cloud, CloudError, pack, restore, status_row


class CloudRunnerTests(unittest.TestCase):
    def test_state_roundtrip_excludes_credentials(self):
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            a, b = Path(a), Path(b)
            (a / 'data').mkdir()
            (a / 'data/universe.json').write_text('{"stocks": []}')
            (a / '.env').write_text('SECRET=not-exported')
            blob = pack(a)
            self.assertEqual(restore(blob, b), 1)
            self.assertEqual((b / 'data/universe.json').read_text(), '{"stocks": []}')
            self.assertFalse((b / '.env').exists())

    def test_archive_rejects_unexpected_paths(self):
        with tempfile.TemporaryDirectory() as a:
            out = io.BytesIO()
            with zipfile.ZipFile(out, 'w') as z:
                z.writestr('data/universe.json', '{}')
                z.writestr('../.env', 'x')
            with self.assertRaises(CloudError):
                restore(out.getvalue(), Path(a))
            self.assertFalse((Path(a) / 'data').exists())

    def test_row_only_uses_known_schema_fields(self):
        row = status_row('abc', {'status': 'RUNNING', 'stages': [{'name': 'universe'}], 'other': 'x'})
        self.assertEqual(row['completed_stages'], 1)
        self.assertNotIn('other', row)

    @patch.dict('os.environ', {'SUPABASE_URL': 'https://abc.supabase.co', 'SUPABASE_SECRET_KEY': 'sb_secret_test'})
    def test_modern_key_header(self):
        cloud = Cloud()
        self.assertEqual(cloud.session.headers['apikey'], 'sb_secret_test')
        self.assertNotIn('Authorization', cloud.session.headers)

    @patch.dict('os.environ', {'SUPABASE_URL': 'https://supabase.com/dashboard/project/abc', 'SUPABASE_SECRET_KEY': 'sb_secret_test'})
    def test_dashboard_url_rejected(self):
        with self.assertRaises(CloudError):
            Cloud()
