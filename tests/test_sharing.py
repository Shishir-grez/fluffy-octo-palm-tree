import unittest
import os
import subprocess
import time
import requests
import re
from fileservice.cli import cli
from click.testing import CliRunner

class TestFileSharing(unittest.TestCase):

    def setUp(self):
        """Set up the test environment."""
        self.runner = CliRunner()
        self.username = "share_user"
        self.secret_key = "share_key"
        self.test_file = "share_test_file.txt"
        self.test_content = "This is a file to test sharing."
        self.server_process = None
        self.server_port = 8081 # Use a different port to avoid conflicts

        # Clean up from previous runs
        if os.path.exists(self.test_file):
            os.remove(self.test_file)
        # We use CliRunner which isolates the filesystem, but let's be safe
        # and ensure the config dir is clean for our test user.
        # Note: A more robust setup would use a temporary directory for the config.
        self.runner.invoke(cli, ['configure'], catch_exceptions=False)

        # Create a test user
        self.runner.invoke(
            cli,
            ['user', 'add', '--username', self.username, '--secret-key', self.secret_key],
            catch_exceptions=False
        )

        # Create and upload a test file
        with open(self.test_file, "w") as f:
            f.write(self.test_content)
        self.runner.invoke(
            cli,
            [
                'upload', self.test_file,
                '--username', self.username,
                '--secret-key', self.secret_key
            ],
            catch_exceptions=False
        )

    def tearDown(self):
        """Clean up after tests."""
        if self.server_process:
            print("Terminating server process...")
            self.server_process.terminate()
            self.server_process.wait(timeout=5)
        if os.path.exists(self.test_file):
            os.remove(self.test_file)
        # A proper teardown would also clean the user and files from the DB.
        # For this test, we rely on setUp's fresh `configure` call.

    def _start_server(self):
        """Starts the Flask server in a background process."""
        # Use subprocess.Popen to run the server in the background
        # We need to find the path to the CLI entrypoint to run it
        self.server_process = subprocess.Popen(
            ['python3', '-m', 'fileservice.cli', 'serve', '--port', str(self.server_port)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True
        )
        # Give the server a moment to start
        time.sleep(2)
        # Check if the process is running
        self.assertIsNone(self.server_process.poll(), "Server process failed to start.")
        print(f"Server started on port {self.server_port} with PID {self.server_process.pid}")

    def test_sharing_workflow(self):
        """Test the full workflow: create, list, download, and revoke."""
        # 1. Create a share link
        result = self.runner.invoke(
            cli,
            [
                'share', 'create', self.test_file,
                '--username', self.username,
                '--secret-key', self.secret_key
            ],
            catch_exceptions=False
        )
        self.assertIn("Successfully created share link", result.output)

        # Extract the token from the URL
        match = re.search(r'http://localhost:\d+/share/(\S+)', result.output)
        self.assertIsNotNone(match, "Could not find share URL in output.")
        token = match.group(1)

        # 2. List the share link
        result = self.runner.invoke(
            cli,
            ['share', 'list', '--username', self.username, '--secret-key', self.secret_key],
            catch_exceptions=False
        )
        self.assertIn(token, result.output)
        self.assertIn(self.test_file, result.output)

        # 3. Start the server and test the download
        self._start_server()
        share_url = f"http://localhost:{self.server_port}/share/{token}"
        print(f"Attempting to download from {share_url}")
        response = requests.get(share_url, timeout=10)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.text, self.test_content)
        print("Download successful.")

        # 4. Revoke the share link
        result = self.runner.invoke(
            cli,
            ['share', 'revoke', token, '--username', self.username, '--secret-key', self.secret_key],
            catch_exceptions=False
        )
        self.assertIn("has been revoked", result.output)

        # 5. Verify the link is no longer accessible
        response_after_revoke = requests.get(share_url, timeout=10)
        self.assertEqual(response_after_revoke.status_code, 404)
        print("Verified link is no longer accessible.")

    def test_password_protected_share(self):
        """Test creating and accessing a password-protected share."""
        password = "testpassword123"

        # 1. Create a password-protected share link
        result = self.runner.invoke(
            cli,
            [
                'share', 'create', self.test_file,
                '--password', password,
                '--username', self.username,
                '--secret-key', self.secret_key
            ],
            catch_exceptions=False
        )
        self.assertIn("This link is password protected", result.output)
        match = re.search(r'http://localhost:\d+/share/(\S+)', result.output)
        token = match.group(1)

        # 2. Start the server
        self._start_server()
        share_url = f"http://localhost:{self.server_port}/share/{token}"

        # 3. Accessing without password should show a form
        response = requests.get(share_url, timeout=10)
        self.assertEqual(response.status_code, 200)
        self.assertIn('<form method="post">', response.text)

        # 4. Accessing with incorrect password should fail
        response = requests.post(share_url, data={'password': 'wrongpassword'}, timeout=10)
        self.assertEqual(response.status_code, 401)
        self.assertIn('Incorrect password', response.text)

        # 5. Accessing with correct password should succeed
        response = requests.post(share_url, data={'password': password}, timeout=10)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.text, self.test_content)
        print("Password protected download successful.")

if __name__ == '__main__':
    unittest.main()