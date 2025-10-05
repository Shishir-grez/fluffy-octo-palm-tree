import os
import shutil
from click.testing import CliRunner
from fileservice.cli import cli
from fileservice import config
from fileservice.database import init_db

class TestFileServiceCLI:

    def setup_method(self):
        """Set up the test environment for pytest."""
        self._clean_environment()
        self.runner = CliRunner()
        self.username = "testuser"
        self.secret_key = "test-key"

        # Initialize the database and then add a user
        self.runner.invoke(cli, ['configure'])
        result = self.runner.invoke(cli, ['user', 'add', '--username', self.username, '--secret-key', self.secret_key])
        assert result.exit_code == 0
        assert f"User '{self.username}' created successfully" in result.output

        self.test_file_path = 'test_upload.txt'
        self.test_file_content = "This is a test for uploading."
        with open(self.test_file_path, 'w') as f:
            f.write(self.test_file_content)

    def teardown_method(self):
        """Clean up after all tests are done."""
        self._clean_environment()

    def _clean_environment(self):
        """Wipes the test environment to ensure a clean slate."""
        test_files = [
            'test_upload.txt', 'test_update.txt', 'tagging_test_file.txt',
            'downloaded_test.txt', 'downloaded_updated.txt',
            'version1.txt', 'version2.txt', 'downloaded_v1.txt', 'downloaded_v2.txt'
        ]
        for f in test_files:
            if os.path.exists(f):
                os.remove(f)

        test_dirs = ['test_dir_upload', 'test_dir_download']
        for d in test_dirs:
            if os.path.exists(d):
                shutil.rmtree(d)

        if os.path.exists(config.CONFIG_DIR):
            shutil.rmtree(config.CONFIG_DIR)

        uploads_dir = 'uploads'
        if os.path.exists(uploads_dir):
            shutil.rmtree(uploads_dir)

    def test_upload_and_list(self):
        """Test uploading a file and then listing it."""
        result = self.runner.invoke(cli, [
            'upload', self.test_file_path,
            '--username', self.username, '--secret-key', self.secret_key
        ])
        assert "Upload complete" in result.output

        result = self.runner.invoke(cli, [
            'list',
            '--username', self.username, '--secret-key', self.secret_key
        ])
        assert 'test_upload.txt' in result.output

    def test_download(self):
        """Test downloading a file."""
        self.runner.invoke(cli, [
            'upload', self.test_file_path,
            '--username', self.username, '--secret-key', self.secret_key
        ])

        downloaded_file_path = 'downloaded_test.txt'
        result = self.runner.invoke(cli, [
            'download', 'test_upload.txt', '--output', downloaded_file_path,
            '--username', self.username, '--secret-key', self.secret_key
        ])
        assert "downloaded successfully" in result.output
        with open(downloaded_file_path, 'r') as f:
            assert f.read() == self.test_file_content

    def test_delete(self):
        """Test deleting a file."""
        self.runner.invoke(cli, [
            'upload', self.test_file_path,
            '--username', self.username, '--secret-key', self.secret_key
        ])

        result = self.runner.invoke(cli, [
            'delete', 'test_upload.txt',
            '--username', self.username, '--secret-key', self.secret_key
        ], input='y\n')
        assert "Successfully deleted" in result.output

        result = self.runner.invoke(cli, [
            'list',
            '--username', self.username, '--secret-key', self.secret_key
        ])
        assert f"No files have been uploaded for user '{self.username}'" in result.output

    def test_update(self):
        """Test updating a file."""
        self.runner.invoke(cli, [
            'upload', self.test_file_path,
            '--username', self.username, '--secret-key', self.secret_key
        ])

        update_file_path = 'test_update.txt'
        update_content = "This is the updated content."
        with open(update_file_path, 'w') as f:
            f.write(update_content)

        self.runner.invoke(cli, [
            'update', 'test_upload.txt', update_file_path,
            '--username', self.username, '--secret-key', self.secret_key
        ])

        downloaded_file_path = 'downloaded_updated.txt'
        self.runner.invoke(cli, [
            'download', 'test_upload.txt', '--output', downloaded_file_path,
            '--username', self.username, '--secret-key', self.secret_key
        ])
        with open(downloaded_file_path, 'r') as f:
            assert f.read() == update_content

    def test_versioning_workflow(self):
        """Test the full file versioning workflow."""
        v1_path = 'version1.txt'
        v1_content = "This is version 1 of the file."
        with open(v1_path, 'w') as f: f.write(v1_content)

        v2_path = 'version2.txt'
        v2_content = "This is the second, updated version."
        with open(v2_path, 'w') as f: f.write(v2_content)

        self.runner.invoke(cli, ['upload', v1_path, '--username', self.username, '--secret-key', self.secret_key])
        self.runner.invoke(cli, ['update', 'version1.txt', v2_path, '--username', self.username, '--secret-key', self.secret_key])

        result = self.runner.invoke(cli, ['versions', 'version1.txt', '--username', self.username, '--secret-key', self.secret_key])
        assert "2          " in result.output
        assert "1          " in result.output

        dl_v2_path = 'downloaded_v2.txt'
        self.runner.invoke(cli, ['download', 'version1.txt', '--output', dl_v2_path, '--username', self.username, '--secret-key', self.secret_key])
        with open(dl_v2_path, 'r') as f: assert f.read() == v2_content

        dl_v1_path = 'downloaded_v1.txt'
        self.runner.invoke(cli, ['download', 'version1.txt', '--version', '1', '--output', dl_v1_path, '--username', self.username, '--secret-key', self.secret_key])
        with open(dl_v1_path, 'r') as f: assert f.read() == v1_content

    def test_directory_workflow(self):
        """Test the full workflow for uploading and downloading a directory."""
        upload_dir = 'test_dir_upload'
        sub_dir = os.path.join(upload_dir, 'subdir')
        os.makedirs(sub_dir)
        file1_path = os.path.join(upload_dir, 'file1.txt')
        file2_path = os.path.join(sub_dir, 'file2.txt')
        with open(file1_path, 'w') as f: f.write('file1 content')
        with open(file2_path, 'w') as f: f.write('file2 content')

        self.runner.invoke(cli, ['upload', upload_dir, '--username', self.username, '--secret-key', self.secret_key])

        result = self.runner.invoke(cli, ['list', '--username', self.username, '--secret-key', self.secret_key])
        assert 'test_dir_upload/' in result.output

        result = self.runner.invoke(cli, ['list', 'test_dir_upload', '--username', self.username, '--secret-key', self.secret_key])
        assert 'subdir/' in result.output
        assert 'file1.txt' in result.output

        result = self.runner.invoke(cli, ['list', 'test_dir_upload/subdir', '--username', self.username, '--secret-key', self.secret_key])
        assert 'file2.txt' in result.output

        download_dir = 'test_dir_download'
        self.runner.invoke(cli, ['download', 'test_dir_upload', '--output', download_dir, '--username', self.username, '--secret-key', self.secret_key])

        assert os.path.isdir(download_dir)
        dl_file1_path = os.path.join(download_dir, 'test_dir_upload/file1.txt')
        dl_file2_path = os.path.join(download_dir, 'test_dir_upload/subdir/file2.txt')
        assert os.path.exists(dl_file1_path)
        assert os.path.exists(dl_file2_path)
        with open(dl_file1_path, 'r') as f: assert f.read() == 'file1 content'
        with open(dl_file2_path, 'r') as f: assert f.read() == 'file2 content'

        self.runner.invoke(cli, ['delete', 'test_dir_upload', '--username', self.username, '--secret-key', self.secret_key], input='y\n')

        result = self.runner.invoke(cli, ['list', '--username', self.username, '--secret-key', self.secret_key])
        assert 'test_dir_upload/' not in result.output