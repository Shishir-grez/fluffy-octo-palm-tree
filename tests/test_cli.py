import unittest
import os
import subprocess
import shutil
import sqlite3
import time
from fileservice import config
from fileservice import logger
from fileservice import database
from fileservice.local_storage import LocalStorage

class TestFileServiceCLI(unittest.TestCase):

    def _clean_environment(self):
        """Wipes the test environment to ensure a clean slate."""
        # Test files created during tests
        test_files = [
            'test_upload.txt', 'test_update.txt', 'tagging_test_file.txt',
            'throttling_test.bin', 'downloaded_throttled.bin',
            'downloaded_test.txt', 'downloaded_updated.txt',
            'resumable_test.txt', 'secret_file.txt', 'decrypted_secret.txt',
            'version1.txt', 'version2.txt', 'downloaded_v1.txt', 'downloaded_v2.txt'
        ]
        for f in test_files:
            if os.path.exists(f):
                os.remove(f)

        # Test directories
        test_dirs = ['test_dir_upload', 'test_dir_download']
        for d in test_dirs:
            if os.path.exists(d):
                shutil.rmtree(d)

        # Clean up config directory and its contents (config, log file, db)
        if os.path.exists(config.CONFIG_DIR):
            shutil.rmtree(config.CONFIG_DIR)

        # Clean up uploads directory
        uploads_dir = 'uploads'
        if os.path.exists(uploads_dir):
            shutil.rmtree(uploads_dir)

    def run_cli_command(self, command, input_text=None):
        """Helper function to run CLI commands."""
        return subprocess.run(
            ['python3', '-m', 'fileservice.cli'] + command,
            capture_output=True,
            text=True,
            input=input_text
        )

    def setUp(self):
        """Set up the test environment."""
        self._clean_environment()
        self.secret_key = "test-key"
        self.run_cli_command(['configure', '--key', self.secret_key, '--log-level', 'DEBUG'])
        self.test_file_path = 'test_upload.txt'
        self.test_file_content = "This is a test for uploading."
        with open(self.test_file_path, 'w') as f:
            f.write(self.test_file_content)

    def tearDown(self):
        """Clean up after all tests are done."""
        self._clean_environment()

    def test_upload_and_list(self):
        """Test uploading a file and then listing it."""
        result = self.run_cli_command(['upload', self.test_file_path, '--secret-key', self.secret_key])
        self.assertIn("Upload complete", result.stdout)
        result = self.run_cli_command(['list'])
        self.assertIn('test_upload.txt', result.stdout)

    def test_download(self):
        """Test downloading a file."""
        self.run_cli_command(['upload', self.test_file_path, '--secret-key', self.secret_key])
        downloaded_file_path = 'downloaded_test.txt'
        result = self.run_cli_command(['download', 'test_upload.txt', '--output', downloaded_file_path])
        self.assertIn("downloaded successfully", result.stderr)
        with open(downloaded_file_path, 'r') as f:
            self.assertEqual(f.read(), self.test_file_content)

    def test_delete(self):
        """Test deleting a file."""
        self.run_cli_command(['upload', self.test_file_path, '--secret-key', self.secret_key])
        result = self.run_cli_command(['delete', 'test_upload.txt', '--secret-key', self.secret_key], input_text='y\n')
        self.assertIn("Successfully deleted", result.stdout)
        result = self.run_cli_command(['list'])
        self.assertIn("No files have been uploaded yet", result.stdout)

    def test_update(self):
        """Test updating a file."""
        self.run_cli_command(['upload', self.test_file_path, '--secret-key', self.secret_key])
        update_file_path = 'test_update.txt'
        update_content = "This is the updated content."
        with open(update_file_path, 'w') as f:
            f.write(update_content)
        self.run_cli_command(['update', 'test_upload.txt', update_file_path, '--secret-key', self.secret_key])
        downloaded_file_path = 'downloaded_updated.txt'
        self.run_cli_command(['download', 'test_upload.txt', '--output', downloaded_file_path])
        with open(downloaded_file_path, 'r') as f:
            self.assertEqual(f.read(), update_content)

    def test_versioning_workflow(self):
        """Test the full file versioning workflow."""
        v1_path = 'version1.txt'
        v1_content = "This is version 1 of the file."
        with open(v1_path, 'w') as f: f.write(v1_content)
        v2_path = 'version2.txt'
        v2_content = "This is the second, updated version."
        with open(v2_path, 'w') as f: f.write(v2_content)
        self.run_cli_command(['upload', v1_path, '--secret-key', self.secret_key])
        self.run_cli_command(['update', 'version1.txt', v2_path, '--secret-key', self.secret_key])
        result = self.run_cli_command(['versions', 'version1.txt'])
        self.assertIn("2          ", result.stdout)
        self.assertIn("1          ", result.stdout)
        dl_v2_path = 'downloaded_v2.txt'
        self.run_cli_command(['download', 'version1.txt', '--output', dl_v2_path])
        with open(dl_v2_path, 'r') as f: self.assertEqual(f.read(), v2_content)
        dl_v1_path = 'downloaded_v1.txt'
        self.run_cli_command(['download', 'version1.txt', '--version', '1', '--output', dl_v1_path])
        with open(dl_v1_path, 'r') as f: self.assertEqual(f.read(), v1_content)

    def test_directory_workflow(self):
        """Test the full workflow for uploading and downloading a directory."""
        # 1. Create a local directory structure
        upload_dir = 'test_dir_upload'
        sub_dir = os.path.join(upload_dir, 'subdir')
        os.makedirs(sub_dir)
        file1_path = os.path.join(upload_dir, 'file1.txt')
        file2_path = os.path.join(sub_dir, 'file2.txt')
        with open(file1_path, 'w') as f: f.write('file1 content')
        with open(file2_path, 'w') as f: f.write('file2 content')

        # 2. Upload the directory
        self.run_cli_command(['upload', upload_dir, '--secret-key', self.secret_key])

        # 3. List and verify structure
        result = self.run_cli_command(['list'])
        self.assertIn('test_dir_upload/', result.stdout)
        result = self.run_cli_command(['list', 'test_dir_upload'])
        self.assertIn('subdir/', result.stdout)
        self.assertIn('file1.txt', result.stdout)
        result = self.run_cli_command(['list', 'test_dir_upload/subdir'])
        self.assertIn('file2.txt', result.stdout)

        # 4. Download the directory
        download_dir = 'test_dir_download'
        self.run_cli_command(['download', 'test_dir_upload', '--output', download_dir])

        # 5. Verify downloaded structure and content
        self.assertTrue(os.path.isdir(download_dir))
        dl_file1_path = os.path.join(download_dir, 'test_dir_upload/file1.txt')
        dl_file2_path = os.path.join(download_dir, 'test_dir_upload/subdir/file2.txt')
        self.assertTrue(os.path.exists(dl_file1_path))
        self.assertTrue(os.path.exists(dl_file2_path))
        with open(dl_file1_path, 'r') as f: self.assertEqual(f.read(), 'file1 content')
        with open(dl_file2_path, 'r') as f: self.assertEqual(f.read(), 'file2 content')

        # 6. Delete the directory
        self.run_cli_command(['delete', 'test_dir_upload', '--secret-key', self.secret_key], input_text='y\n')

        # 7. Verify deletion
        result = self.run_cli_command(['list'])
        self.assertNotIn('test_dir_upload/', result.stdout)

if __name__ == '__main__':
    unittest.main()