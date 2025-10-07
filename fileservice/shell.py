import cmd
import posixpath
import logging
import os
from . import database
from . import logic

class FileServiceShell(cmd.Cmd):
    intro = 'Welcome to the FileService interactive shell. Type help or ? to list commands.\n'

    def __init__(self, username, secret_key, user_id):
        super().__init__()
        self.username = username
        self.secret_key = secret_key
        self.user_id = user_id
        self.current_remote_path = ''
        self.prompt = f'({self.username}:/) '
        self.log = logging.getLogger(__name__)

    def _resolve_path(self, target_path):
        """Resolves a path against the current remote path."""
        if not target_path:
            return self.current_remote_path

        if target_path.startswith('/'):
             joined_path = posixpath.join('/', target_path)
        else:
            joined_path = posixpath.join('/', self.current_remote_path, target_path)

        normalized_path = posixpath.normpath(joined_path)
        return normalized_path.lstrip('/')

    def do_ls(self, arg):
        """Lists files in the current remote directory or a specified path."""
        effective_path = self._resolve_path(arg.strip())
        logic._list_files_logic(self.log, self.user_id, self.username, effective_path)

    def do_upload(self, arg):
        """
        Uploads a file to the remote server.
        Usage: upload <local_path> [remote_path]
        """
        args = arg.split()
        if not args:
            print("Usage: upload <local_path> [remote_path]")
            return

        local_path = args[0]
        if not os.path.exists(local_path):
            print(f"Error: Local file not found at '{local_path}'")
            return

        remote_path_arg = args[1] if len(args) > 1 else os.path.basename(local_path)
        remote_path = self._resolve_path(remote_path_arg)

        logic._perform_upload(
            self.log, local_path, remote_path,
            self.secret_key, False, None, None, self.user_id
        )

    def do_download(self, arg):
        """
        Downloads a file from the remote server.
        Usage: download <remote_path> [local_path]
        """
        args = arg.split()
        if not args:
            print("Usage: download <remote_path> [local_path]")
            return

        remote_path_arg = args[0]
        remote_path = self._resolve_path(remote_path_arg)
        local_path = args[1] if len(args) > 1 else os.path.basename(remote_path)

        logic._perform_download(
            self.log, remote_path, local_path,
            self.secret_key, None, None, self.user_id
        )

    def do_pwd(self, arg):
        """Prints the current remote working directory."""
        print(f'/{self.current_remote_path}')

    def do_cd(self, arg):
        """Changes the current remote directory."""
        new_normalized_path = self._resolve_path(arg.strip())

        if not new_normalized_path: # Target is root
            self.current_remote_path = ''
            self.prompt = f'({self.username}:/) '
            return

        conn = database.get_db_connection()
        try:
            # If it's a directory, there must be at least one file with that prefix.
            dir_prefix = new_normalized_path + '/'
            is_dir_query = "SELECT 1 FROM files WHERE filename LIKE ? AND user_id = ? LIMIT 1"
            if conn.execute(is_dir_query, (dir_prefix, self.user_id)).fetchone():
                self.current_remote_path = new_normalized_path
                self.prompt = f'({self.username}:/{self.current_remote_path}) '
                return

            # If it's not a directory, check if it's a file.
            is_file_query = "SELECT 1 FROM files WHERE filename = ? AND user_id = ?"
            if conn.execute(is_file_query, (new_normalized_path, self.user_id)).fetchone():
                print(f"cd: not a directory: {new_normalized_path}")
                return

            print(f"cd: no such file or directory: {new_normalized_path}")
        finally:
            if conn:
                conn.close()

    def do_info(self, arg):
        """
        Displays detailed information about a single file.
        Usage: info <remote_path>
        """
        target_path = arg.strip()
        if not target_path:
            print("Usage: info <remote_path>")
            return

        remote_path = self._resolve_path(target_path)
        logic._info_logic(self.log, self.user_id, self.username, remote_path)

    def do_versions(self, arg):
        """
        Lists all available versions of a file.
        Usage: versions <remote_path>
        """
        target_path = arg.strip()
        if not target_path:
            print("Usage: versions <remote_path>")
            return

        remote_path = self._resolve_path(target_path)
        logic._versions_logic(self.log, self.user_id, self.username, remote_path)

    def do_rm(self, arg):
        """
        Removes a file or directory from the remote server.
        Usage: rm <remote_path>
        """
        target_path = arg.strip()
        if not target_path:
            print("Usage: rm <remote_path>")
            return

        remote_path = self._resolve_path(target_path)

        try:
            confirm = input(f"Are you sure you want to delete '{remote_path}'? [y/N] ")
            if confirm.lower() == 'y':
                logic._delete_logic(self.log, self.user_id, self.username, remote_path)
            else:
                print("Deletion cancelled.")
        except Exception as e:
            self.log.error(f"An error occurred during deletion: {e}")

    def do_update(self, arg):
        """
        Updates a remote file with a new local file.
        Usage: update <remote_filename> <local_filepath>
        """
        args = arg.split()
        if len(args) != 2:
            print("Usage: update <remote_filename> <local_filepath>")
            return

        remote_filename_arg, local_filepath = args
        remote_filename = self._resolve_path(remote_filename_arg)

        if not os.path.exists(local_filepath):
            print(f"Error: Local file not found at '{local_filepath}'")
            return

        logic._update_logic(
            self.log, self.user_id, self.username, remote_filename,
            local_filepath, self.secret_key, False, None
        )

    def do_tag(self, arg):
        """
        Adds or removes tags from a file.
        Usage: tag <add|remove> <remote_filename> <tag1,tag2,...>
        """
        args = arg.split()
        if len(args) < 3:
            print("Usage: tag <add|remove> <remote_filename> <tag1,tag2,...>")
            return

        action = args[0].lower()
        if action not in ['add', 'remove']:
            print("Invalid action. Use 'add' or 'remove'.")
            return

        remote_filename_arg = args[1]
        remote_filename = self._resolve_path(remote_filename_arg)
        tags_str = args[2]

        logic._manage_tags(
            self.log, self.user_id, self.username,
            remote_filename, tags_str, action
        )

    def do_search(self, arg):
        """
        Searches for files by tags.
        Usage: search <tag1> <tag2> ...
        """
        tags = arg.split()
        if not tags:
            print("Usage: search <tag1> <tag2> ...")
            return
        logic._search_logic(self.log, self.user_id, self.username, tags)

    def do_exit(self, arg):
        """Exits the interactive shell."""
        print("Exiting FileService shell.")
        return True

    def do_quit(self, arg):
        """Exits the interactive shell."""
        return self.do_exit(arg)