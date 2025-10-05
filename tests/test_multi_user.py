import os
import shutil
from click.testing import CliRunner
from fileservice.cli import cli
from fileservice import config
from fileservice.database import init_db

class TestMultiUser:
    def setup_method(self):
        """Set up the test environment for multi-user tests."""
        self.file_path_user1 = "user1_file.txt"
        self._clean_environment()
        init_db()
        self.runner = CliRunner()

        # Create two distinct users
        self.user1 = {"username": "userone", "secret": "keyone"}
        self.user2 = {"username": "usertwo", "secret": "keytwo"}

        self.runner.invoke(cli, ['user', 'add', '--username', self.user1['username'], '--secret-key', self.user1['secret']])
        self.runner.invoke(cli, ['user', 'add', '--username', self.user2['username'], '--secret-key', self.user2['secret']])

        # Create a test file for user1
        with open(self.file_path_user1, 'w') as f:
            f.write("This file belongs to userone")

        # Upload the file for user1
        self.runner.invoke(cli, [
            'upload', self.file_path_user1,
            '--username', self.user1['username'], '--secret-key', self.user1['secret']
        ])

    def teardown_method(self):
        """Clean up the test environment."""
        self._clean_environment()

    def _clean_environment(self):
        if os.path.exists(self.file_path_user1):
            os.remove(self.file_path_user1)
        if os.path.exists(config.CONFIG_DIR):
            shutil.rmtree(config.CONFIG_DIR)
        uploads_dir = 'uploads'
        if os.path.exists(uploads_dir):
            shutil.rmtree(uploads_dir)

    def test_user_isolation_on_download(self):
        """User2 should not be able to download a file owned by User1."""
        result = self.runner.invoke(cli, [
            'download', self.file_path_user1, '--output', 'should_fail.txt',
            '--username', self.user2['username'], '--secret-key', self.user2['secret']
        ])
        assert result.exit_code == 0
        assert f"No file or directory found at path '{self.file_path_user1}' for user '{self.user2['username']}'" in result.output

    def test_user_isolation_on_delete(self):
        """User2 should not be able to delete a file owned by User1."""
        result = self.runner.invoke(cli, [
            'delete', self.file_path_user1,
            '--username', self.user2['username'], '--secret-key', self.user2['secret']
        ], input='y\n')
        assert result.exit_code == 0
        assert f"No file or directory found at path '{self.file_path_user1}' for user '{self.user2['username']}'" in result.output

        # Verify User1 can still see the file
        list_result = self.runner.invoke(cli, [
            'list', '--username', self.user1['username'], '--secret-key', self.user1['secret']
        ])
        assert self.file_path_user1 in list_result.output

    def test_users_can_have_same_filename(self):
        """Test that two users can upload a file with the same name without conflict."""
        # Create a file for user2 with the same name as user1's file
        file_path_user2 = "user1_file.txt" # Same filename, different content
        with open(file_path_user2, 'w') as f:
            f.write("This is a different file owned by usertwo")

        # Upload the file for user2
        result = self.runner.invoke(cli, [
            'upload', file_path_user2,
            '--username', self.user2['username'], '--secret-key', self.user2['secret']
        ])
        assert result.exit_code == 0
        assert "Upload complete" in result.output

        # Verify User1's file content is unchanged
        dl_path_user1 = "downloaded_user1.txt"
        self.runner.invoke(cli, [
            'download', file_path_user2, '--output', dl_path_user1,
            '--username', self.user1['username'], '--secret-key', self.user1['secret']
        ])
        with open(dl_path_user1, 'r') as f:
            assert "This file belongs to userone" in f.read()

        # Verify User2's file content is correct
        dl_path_user2 = "downloaded_user2.txt"
        self.runner.invoke(cli, [
            'download', file_path_user2, '--output', dl_path_user2,
            '--username', self.user2['username'], '--secret-key', self.user2['secret']
        ])
        with open(dl_path_user2, 'r') as f:
            assert "This is a different file owned by usertwo" in f.read()

        os.remove(dl_path_user1)
        os.remove(dl_path_user2)

    def test_add_duplicate_user_fails(self):
        """Test that adding a user with an existing username fails."""
        result = self.runner.invoke(cli, [
            'user', 'add', '--username', self.user1['username'], '--secret-key', 'newkey'
        ])
        assert result.exit_code == 0
        assert f"User '{self.user1['username']}' already exists" in result.output