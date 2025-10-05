import os
import shutil
import hashlib
import sqlite3
from click.testing import CliRunner
from fileservice.cli import cli
from fileservice.config import CONFIG_DIR
from fileservice.database import DB_PATH, init_db
from fileservice.local_storage import UPLOADS_DIR, CHUNKS_DIR

# Test constants
TEST_SECRET_KEY = "test-secret"
TEST_FILE_NAME = "test_file.txt"
TEST_FILE_CONTENT = b"This is a test file for resumable transfers." * 1024 * 10 # 480KB
TEST_FILE_SIZE = len(TEST_FILE_CONTENT)
TEST_FILE_CHECKSUM = hashlib.sha256(TEST_FILE_CONTENT).hexdigest()
DOWNLOAD_PATH = "downloaded_test_file.txt"

class TestResumableTransfers:
    def setup_method(self):
        """Set up the test environment."""
        os.makedirs(CONFIG_DIR, exist_ok=True)
        init_db()
        self.runner = CliRunner()
        # Configure a secret key
        self.runner.invoke(cli, ['configure', '--key', TEST_SECRET_KEY], input=f"{TEST_SECRET_KEY}\n{TEST_SECRET_KEY}\n")
        # Create a test file
        with open(TEST_FILE_NAME, "wb") as f:
            f.write(TEST_FILE_CONTENT)

    def teardown_method(self):
        """Clean up the test environment."""
        # Use shutil.rmtree to remove directories and their contents
        if os.path.exists(CONFIG_DIR):
            shutil.rmtree(CONFIG_DIR)
        if os.path.exists(UPLOADS_DIR):
            shutil.rmtree(UPLOADS_DIR)
        if os.path.exists(TEST_FILE_NAME):
            os.remove(TEST_FILE_NAME)
        if os.path.exists(DOWNLOAD_PATH):
            os.remove(DOWNLOAD_PATH)
        # The CHUNKS_DIR is inside UPLOADS_DIR, so it's removed by the rmtree above.
        # However, if UPLOADS_DIR was not created for some reason, we check separately.
        if os.path.exists(CHUNKS_DIR):
             shutil.rmtree(CHUNKS_DIR)

    def test_full_chunked_upload_and_download(self):
        """Test a complete chunked upload followed by a full download."""
        # 1. Upload the file using the chunked method
        result = self.runner.invoke(cli, [
            'upload', TEST_FILE_NAME,
            '--secret-key', TEST_SECRET_KEY
        ])
        assert result.exit_code == 0
        assert f"Upload complete for {TEST_FILE_NAME}" in result.output

        # Verify database records
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        cursor.execute("SELECT checksum, size FROM file_versions")
        version_record = cursor.fetchone()
        conn.close()
        assert version_record is not None
        assert version_record[0] == TEST_FILE_CHECKSUM
        assert version_record[1] == TEST_FILE_SIZE

        # 2. Download the file
        result = self.runner.invoke(cli, [
            'download', TEST_FILE_NAME,
            '--output', DOWNLOAD_PATH
        ])
        assert result.exit_code == 0
        assert f"downloaded successfully to '{DOWNLOAD_PATH}'" in result.output

        # Verify downloaded file content
        with open(DOWNLOAD_PATH, "rb") as f:
            downloaded_content = f.read()
        assert downloaded_content == TEST_FILE_CONTENT
        assert hashlib.sha256(downloaded_content).hexdigest() == TEST_FILE_CHECKSUM

    def test_resume_interrupted_upload(self):
        """Test resuming an upload that was previously interrupted."""
        from fileservice.cli import DEFAULT_CHUNK_SIZE
        from fileservice.local_storage import LocalStorage

        # Manually create an interrupted upload state
        storage = LocalStorage()
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()

        num_chunks = (TEST_FILE_SIZE + DEFAULT_CHUNK_SIZE - 1) // DEFAULT_CHUNK_SIZE

        # Start a new upload record
        cursor.execute(
            "INSERT INTO uploads_in_progress (remote_path, total_size, chunk_size, num_chunks) VALUES (?, ?, ?, ?)",
            (TEST_FILE_NAME, TEST_FILE_SIZE, DEFAULT_CHUNK_SIZE, num_chunks)
        )
        upload_id = cursor.lastrowid
        conn.commit()

        # "Upload" the first chunk by saving it physically and recording it in the DB
        first_chunk_data = TEST_FILE_CONTENT[:DEFAULT_CHUNK_SIZE]
        storage.save_chunk(upload_id, 0, first_chunk_data)
        cursor.execute(
            "INSERT INTO uploaded_chunks (upload_id, chunk_number, checksum) VALUES (?, ?, ?)",
            (upload_id, 0, hashlib.sha256(first_chunk_data).hexdigest())
        )
        conn.commit()
        conn.close()

        # Now, run the upload command, which should resume
        result = self.runner.invoke(cli, [
            'upload', TEST_FILE_NAME,
            '--secret-key', TEST_SECRET_KEY
        ])

        assert result.exit_code == 0, f"CLI command failed with exit code {result.exit_code}: {result.output}"
        assert f"Resuming upload for '{TEST_FILE_NAME}'" in result.output
        assert f"Upload complete for {TEST_FILE_NAME}" in result.output

        # Verify the file is correctly assembled
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        cursor.execute("SELECT checksum FROM file_versions WHERE file_id = (SELECT id FROM files WHERE filename = ?)", (TEST_FILE_NAME,))
        final_checksum = cursor.fetchone()[0]
        conn.close()
        assert final_checksum == TEST_FILE_CHECKSUM

    def test_resume_interrupted_download(self):
        """Test resuming a download that was previously interrupted."""
        # First, upload the file normally
        self.runner.invoke(cli, ['upload', TEST_FILE_NAME, '--secret-key', TEST_SECRET_KEY])

        # Create a partial download
        partial_size = len(TEST_FILE_CONTENT) // 2
        with open(DOWNLOAD_PATH, "wb") as f:
            f.write(TEST_FILE_CONTENT[:partial_size])

        # Resume the download
        result = self.runner.invoke(cli, [
            'download', TEST_FILE_NAME,
            '--output', DOWNLOAD_PATH,
            '--resume'
        ])
        assert result.exit_code == 0
        assert f"Resuming download for '{DOWNLOAD_PATH}'" in result.stdout
        assert f"downloaded successfully to '{DOWNLOAD_PATH}'" in result.output

        # Verify the final file is complete and correct
        with open(DOWNLOAD_PATH, "rb") as f:
            content = f.read()
        assert len(content) == len(TEST_FILE_CONTENT)
        assert hashlib.sha256(content).hexdigest() == TEST_FILE_CHECKSUM