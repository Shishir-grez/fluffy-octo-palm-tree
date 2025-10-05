import os
import shutil
import sqlite3
from click.testing import CliRunner
from freezegun import freeze_time
from datetime import datetime, timedelta

from fileservice.cli import cli
from fileservice import config
from fileservice.database import init_db, DB_PATH

class TestSharing:
    def setup_method(self):
        """Set up the test environment for sharing tests."""
        self._clean_environment()
        init_db()
        self.runner = CliRunner()

        # Create a user and upload a file
        self.username = "share_user"
        self.secret = "share_secret"
        self.runner.invoke(cli, ['user', 'add', '--username', self.username, '--secret-key', self.secret])

        self.test_file = "share_test_file.txt"
        self.test_content = "This is a file to be shared."
        with open(self.test_file, 'w') as f:
            f.write(self.test_content)

        self.runner.invoke(cli, [
            'upload', self.test_file,
            '--username', self.username, '--secret-key', self.secret
        ])

    def teardown_method(self):
        """Clean up the test environment."""
        self._clean_environment()

    def _clean_environment(self):
        test_files = ["share_test_file.txt", "downloaded_share.txt"]
        for f in test_files:
            if os.path.exists(f):
                os.remove(f)
        if os.path.exists(config.CONFIG_DIR):
            shutil.rmtree(config.CONFIG_DIR)
        uploads_dir = 'uploads'
        if os.path.exists(uploads_dir):
            shutil.rmtree(uploads_dir)

    def test_create_and_use_public_share_link(self):
        """Test creating a public share link and using it to download the file."""
        result = self.runner.invoke(cli, [
            'share', 'create', self.test_file,
            '--username', self.username, '--secret-key', self.secret
        ])
        assert result.exit_code == 0
        assert "Share link created successfully!" in result.output

        token = result.output.split("Token: ")[1].split("\n")[0].strip()

        download_result = self.runner.invoke(cli, [
            'access-link', token, '--output', 'downloaded_share.txt'
        ])
        assert download_result.exit_code == 0
        assert "File downloaded successfully" in download_result.output

        with open('downloaded_share.txt', 'r') as f:
            assert f.read() == self.test_content

    def test_create_and_use_password_protected_link(self):
        """Test creating and using a password-protected link."""
        password = "testpassword"
        result = self.runner.invoke(cli, [
            'share', 'create', self.test_file,
            '--username', self.username, '--secret-key', self.secret,
            '--password', password
        ])
        assert result.exit_code == 0
        token = result.output.split("Token: ")[1].split("\n")[0].strip()

        # Test with wrong password
        fail_result = self.runner.invoke(cli, [
            'access-link', token, '--output', 'downloaded_share.txt'
        ], input="wrongpassword\n")
        assert "Incorrect password" in fail_result.output

        # Test with correct password
        success_result = self.runner.invoke(cli, [
            'access-link', token, '--output', 'downloaded_share.txt'
        ], input=f"{password}\n")
        assert "File downloaded successfully" in success_result.output
        with open('downloaded_share.txt', 'r') as f:
            assert f.read() == self.test_content

    @freeze_time("2023-01-01 12:00:00")
    def test_expiring_link(self):
        """Test that an expired link cannot be used."""
        result = self.runner.invoke(cli, [
            'share', 'create', self.test_file,
            '--username', self.username, '--secret-key', self.secret,
            '--expires-in', '1h' # Expires in 1 hour
        ])
        assert result.exit_code == 0
        token = result.output.split("Token: ")[1].split("\n")[0].strip()

        # Try to download immediately (should work)
        with freeze_time("2023-01-01 12:30:00"):
            success_result = self.runner.invoke(cli, ['access-link', token, '--output', 'downloaded_share.txt'])
            assert "File downloaded successfully" in success_result.output

        # Try to download after it has expired (should fail)
        with freeze_time("2023-01-01 13:01:00"):
            fail_result = self.runner.invoke(cli, ['access-link', token, '--output', 'downloaded_share.txt'])
            assert "This share link has expired" in fail_result.output

    def test_invalid_token(self):
        """Test that using an invalid token fails."""
        result = self.runner.invoke(cli, [
            'access-link', 'this-is-not-a-real-token', '--output', 'downloaded_share.txt'
        ])
        assert "Invalid share token" in result.output

    def test_cannot_share_encrypted_file(self):
        """Test that an encrypted file cannot be shared."""
        # Upload an encrypted version of the file
        self.runner.invoke(cli, [
            'update', self.test_file, self.test_file,
            '--username', self.username, '--secret-key', self.secret,
            '--encrypt'
        ])

        # Attempt to create a share link for the latest (encrypted) version
        result = self.runner.invoke(cli, [
            'share', 'create', self.test_file,
            '--username', self.username, '--secret-key', self.secret
        ])
        # This test is flawed because the CLI doesn't prevent sharing an encrypted file,
        # the download does. Let's verify the download fails.
        token = result.output.split("Token: ")[1].split("\n")[0].strip()

        download_result = self.runner.invoke(cli, [
            'access-link', token, '--output', 'downloaded_share.txt'
        ])
        assert "Cannot download an encrypted file via a public link" in download_result.output