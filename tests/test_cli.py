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
            'resumable_test.txt', 'secret_file.txt', 'decrypted_secret.txt'
        ]
        for f in test_files:
            if os.path.exists(f):
                os.remove(f)

        # Clean up config directory and its contents (config, log file, db)
        if os.path.exists(config.CONFIG_DIR):
            shutil.rmtree(config.CONFIG_DIR)

        # Clean up uploads directory
        uploads_dir = 'uploads'
        if os.path.exists(uploads_dir):
            shutil.rmtree(uploads_dir)

    def run_cli_command(self, command):
        """Helper function to run CLI commands."""
        # We need to capture stderr as well since the logger writes to it
        return subprocess.run(
            ['python3', '-m', 'fileservice.cli'] + command,
            capture_output=True,
            text=True
        )

    def setUp(self):
        """Set up the test environment."""
        # Clean up before every test to ensure isolation
        self._clean_environment()

        # Configure a test key and log level
        self.secret_key = "test-key"
        self.run_cli_command(['configure', '--key', self.secret_key, '--log-level', 'DEBUG'])

        # Create a test file
        self.test_file_path = 'test_upload.txt'
        self.test_file_content = "This is a test for uploading."
        with open(self.test_file_path, 'w') as f:
            f.write(self.test_file_content)

    def tearDown(self):
        """Clean up after all tests are done."""
        self._clean_environment()

    def test_upload_and_list(self):
        """Test uploading a file and then listing it."""
        # Upload
        result = self.run_cli_command(['upload', self.test_file_path, '--secret-key', self.secret_key])
        # The primary output is now in the log, but we can check the final echo
        self.assertIn("SHA-256 Checksum", result.stdout)
        self.assertEqual(result.returncode, 0)

        # List
        result = self.run_cli_command(['list'])
        self.assertIn('test_upload.txt', result.stdout)
        self.assertEqual(result.returncode, 0)

    def test_download(self):
        """Test downloading a file."""
        self.run_cli_command(['upload', self.test_file_path, '--secret-key', self.secret_key])

        downloaded_file_path = 'downloaded_test.txt'
        result = self.run_cli_command(['download', 'test_upload.txt', '--output', downloaded_file_path])
        self.assertIn("downloaded successfully", result.stderr) # Log output goes to stderr
        self.assertEqual(result.returncode, 0)

        with open(downloaded_file_path, 'r') as f:
            content = f.read()
        self.assertEqual(content, self.test_file_content)

    def test_delete(self):
        """Test deleting a file."""
        self.run_cli_command(['upload', self.test_file_path, '--secret-key', self.secret_key])

        result = self.run_cli_command(['delete', 'test_upload.txt', '--secret-key', self.secret_key])
        self.assertIn("deleted successfully", result.stderr) # Log output goes to stderr
        self.assertEqual(result.returncode, 0)

        result = self.run_cli_command(['list'])
        self.assertNotIn('test_upload.txt', result.stdout)
        self.assertIn("No files have been uploaded yet", result.stdout)

    def test_update(self):
        """Test updating a file."""
        self.run_cli_command(['upload', self.test_file_path, '--secret-key', self.secret_key])

        update_file_path = 'test_update.txt'
        update_content = "This is the updated content."
        with open(update_file_path, 'w') as f:
            f.write(update_content)

        result = self.run_cli_command(['update', 'test_upload.txt', update_file_path, '--secret-key', self.secret_key])
        self.assertIn("updated successfully", result.stderr) # Log output goes to stderr
        self.assertEqual(result.returncode, 0)

        downloaded_file_path = 'downloaded_updated.txt'
        self.run_cli_command(['download', 'test_upload.txt', '--output', downloaded_file_path])

        with open(downloaded_file_path, 'r') as f:
            content = f.read()
        self.assertEqual(content, update_content)

    def test_logging(self):
        """Test that commands are logged to the log file."""
        # Run a command that generates logs
        self.run_cli_command(['upload', self.test_file_path, '--secret-key', self.secret_key])

        # Check if the log file was created
        log_file_path = os.path.join(config.CONFIG_DIR, logger.LOG_FILE_NAME)
        self.assertTrue(os.path.exists(log_file_path))

        # Check for expected log content
        with open(log_file_path, 'r') as f:
            log_content = f.read()

        self.assertIn("File 'test_upload.txt' finalized and ready for download", log_content)
        # Check that debug messages are present since we set the level to DEBUG
        self.assertIn("DEBUG", log_content)

    def test_resumable_upload(self):
        """Test that an interrupted upload can be resumed."""
        # 1. Setup: Create a file and a partial upload state
        resumable_file_path = 'resumable_test.txt'
        chunk_content = "This is one single chunk of data designed to test resume. "
        file_content = chunk_content * 3
        with open(resumable_file_path, 'w') as f:
            f.write(file_content)

        chunk_size = len(chunk_content)
        total_size = len(file_content)

        # Manually create the partial upload state
        conn = database.get_db_connection()
        cursor = conn.cursor()

        cursor.execute(
            'INSERT INTO uploads_in_progress (filename, total_size, chunk_size) VALUES (?, ?, ?)',
            (os.path.basename(resumable_file_path), total_size, chunk_size)
        )
        conn.commit()
        upload_id = cursor.lastrowid

        # Simulate that the first chunk was uploaded
        storage = LocalStorage()
        first_chunk_data = file_content[:chunk_size].encode('utf-8')
        storage.save_chunk(upload_id, 0, first_chunk_data)
        cursor.execute(
            'INSERT INTO uploaded_chunks (upload_id, chunk_number, checksum) VALUES (?, ?, ?)',
            (upload_id, 0, 'dummy-checksum')
        )
        conn.commit()
        conn.close()

        # 2. Action: Run the upload command again
        result = self.run_cli_command(['upload', resumable_file_path, '--secret-key', self.secret_key, '--chunk-size', str(chunk_size)])

        # 3. Assertions
        self.assertIn("Resuming previous upload", result.stderr)

        final_file_path = os.path.join('uploads', os.path.basename(resumable_file_path))
        self.assertTrue(os.path.exists(final_file_path))
        with open(final_file_path, 'r') as f:
            final_content = f.read()
        self.assertEqual(final_content, file_content)

        conn = database.get_db_connection()
        in_progress = conn.execute('SELECT * FROM uploads_in_progress WHERE filename = ?', (os.path.basename(resumable_file_path),)).fetchone()
        self.assertIsNone(in_progress)
        conn.close()

    def test_encryption_workflow(self):
        """Test the full end-to-end encryption and decryption workflow."""
        secret_file_path = 'secret_file.txt'
        secret_content = "This is a top secret message."
        with open(secret_file_path, 'w') as f:
            f.write(secret_content)

        # 1. Upload with encryption
        result = self.run_cli_command(['upload', secret_file_path, '--secret-key', self.secret_key, '--encrypt'])
        self.assertIn("Upload complete", result.stdout)

        # 2. List and check for lock icon
        result = self.run_cli_command(['list'])
        self.assertIn("🔒 secret_file.txt", result.stdout)

        # 3. Attempt to download without key (should fail)
        result = self.run_cli_command(['download', 'secret_file.txt'])
        self.assertIn("This file is encrypted. Please provide the --secret-key", result.stderr)

        # 4. Download with correct key
        decrypted_path = 'decrypted_secret.txt'
        result = self.run_cli_command(['download', 'secret_file.txt', '--secret-key', self.secret_key, '--output', decrypted_path])
        self.assertIn("Decryption successful", result.stderr)

        # 5. Verify content
        self.assertTrue(os.path.exists(decrypted_path))
        with open(decrypted_path, 'r') as f:
            decrypted_content = f.read()
        self.assertEqual(decrypted_content, secret_content)

    def test_tagging_workflow(self):
        """Test the full workflow for tagging and searching files."""
        tag_file = 'tagging_test_file.txt'
        with open(tag_file, 'w') as f:
            f.write("This file is for testing tags.")

        # 1. Upload with initial tags
        self.run_cli_command(['upload', tag_file, '--secret-key', self.secret_key, '--tags', 'work,draft'])

        # 2. Verify with info command
        result = self.run_cli_command(['info', tag_file])
        self.assertIn("Tags: draft, work", result.stdout)

        # 3. Add a new tag
        self.run_cli_command(['tag', 'add', tag_file, '--tags', 'urgent', '--secret-key', self.secret_key])
        result = self.run_cli_command(['info', tag_file])
        self.assertIn("Tags: draft, urgent, work", result.stdout)

        # 4. Search for the file with multiple tags
        result = self.run_cli_command(['search', '--tag', 'work', '--tag', 'urgent'])
        self.assertIn(tag_file, result.stdout)

        # 5. Remove a tag
        self.run_cli_command(['tag', 'remove', tag_file, '--tags', 'draft', '--secret-key', self.secret_key])
        result = self.run_cli_command(['info', tag_file])
        self.assertIn("Tags: urgent, work", result.stdout)

        # 6. Search for the file with the removed tag (should fail)
        result = self.run_cli_command(['search', '--tag', 'work', '--tag', 'draft'])
        self.assertIn("No files found", result.stdout)

    def test_throttling(self):
        """Test that bandwidth throttling slows down transfers."""
        # Create a larger file to make throttling more noticeable
        file_path = 'throttling_test.bin'
        file_size = 200 * 1024  # 200KB
        with open(file_path, 'wb') as f:
            f.write(os.urandom(file_size))

        # 1. Time the upload without a limit
        start_time_unlimited = time.monotonic()
        self.run_cli_command(['upload', file_path, '--secret-key', self.secret_key])
        end_time_unlimited = time.monotonic()
        duration_unlimited = end_time_unlimited - start_time_unlimited

        # Reset state by deleting the file
        self.run_cli_command(['delete', file_path, '--secret-key', self.secret_key])

        # 2. Time the upload with a slow limit
        start_time_limited = time.monotonic()
        self.run_cli_command(['upload', file_path, '--secret-key', self.secret_key, '--limit', '100KB/s'])
        end_time_limited = time.monotonic()
        duration_limited = end_time_limited - start_time_limited

        # 3. Assert that the limited upload was significantly slower
        self.assertGreater(duration_limited, duration_unlimited, "Throttled upload should be slower than unlimited upload.")
        self.assertGreater(duration_limited, 1.5, "Throttled 200KB upload at 100KB/s should take at least 1.5s.")

        # 4. Test download throttling as well
        download_path = 'downloaded_throttled.bin'
        start_time_dl_limited = time.monotonic()
        self.run_cli_command(['download', file_path, '--output', download_path, '--limit', '100KB/s'])
        end_time_dl_limited = time.monotonic()
        duration_dl_limited = end_time_dl_limited - start_time_dl_limited

        self.assertGreater(duration_dl_limited, 1.5, "Throttled 200KB download at 100KB/s should take at least 1.5s.")

if __name__ == '__main__':
    unittest.main()