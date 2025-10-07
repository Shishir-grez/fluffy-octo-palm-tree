import click
import getpass
import os
import hashlib
import sqlite3
import logging
import io
from tqdm import tqdm
from . import config
from . import database
from . import logger
from . import throttler
from . import logic
from .shell import FileServiceShell

@click.group()
@click.pass_context
def cli(ctx):
    """A simple file uploading service."""
    ctx.ensure_object(dict)
    ctx.obj['logger'] = logger.setup_logging()

@cli.command()
@click.option('--log-level', type=click.Choice(['DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL'], case_sensitive=False), help='Set the logging level.')
@click.option('--default-limit', help='Set a default speed limit for all transfers (e.g., "1.5MB/s"). Use "0" to remove the limit.')
@click.pass_context
def configure(ctx, log_level, default_limit):
    """Configures global settings for the service and initializes the database."""
    log = ctx.obj['logger']
    cfg = config.get_config()

    if log_level:
        if 'logging' not in cfg:
            cfg['logging'] = {}
        cfg['logging']['level'] = log_level
        log.info(f"Log level set to {log_level}.")

    if default_limit is not None:
        try:
            if default_limit == "0":
                limit_bytes = 0
            else:
                limit_bytes = throttler.parse_speed_limit(default_limit)

            if 'transfer' not in cfg:
                cfg['transfer'] = {}
            cfg['transfer']['default_limit'] = default_limit
            log.info(f"Default speed limit set to {default_limit}.")
        except ValueError as e:
            log.error(f"Invalid speed limit format: {e}")
            return

    config.save_config(cfg)
    database.init_db()
    log.info("Database initialized.")

def authenticate_user(username, secret_key):
    """
    Authenticates a user and returns their user_id if successful.
    Returns None otherwise.
    """
    if not username or not secret_key:
        return None

    conn = database.get_db_connection()
    user_record = conn.execute('SELECT id, secret_key_hash FROM users WHERE username = ?', (username,)).fetchone()
    conn.close()

    if not user_record:
        return None

    hashed_key_to_check = config.hash_key(secret_key)
    if hashed_key_to_check == user_record['secret_key_hash']:
        return user_record['id']

    return None

@cli.command()
@click.argument('path', type=click.Path(exists=True))
@click.option('--username', required=True, help='Your username.')
@click.option('--secret-key', required=True, help='Your secret key.')
@click.option('--encrypt', is_flag=True, default=False, help='Encrypt the file before uploading.')
@click.option('--tags', help='A comma-separated list of tags to add to the file.')
@click.option('--limit', help='Set a speed limit for this transfer (e.g., "1.5MB/s"). Overrides the default.')
@click.option('--remote-name', help='The remote name for the uploaded file.')
@click.pass_context
def upload(ctx, path, username, secret_key, encrypt, tags, limit, remote_name):
    """Uploads a file or an entire directory recursively."""
    log = ctx.obj['logger']
    user_id = authenticate_user(username, secret_key)
    if not user_id:
        log.error("Authentication failed. Please check your username and secret key.")
        return

    if os.path.isdir(path):
        if remote_name:
            log.error("--remote-name cannot be used with directory uploads.")
            return
        log.info(f"Starting directory upload for '{path}'...")
        files_to_upload = []
        for root, _, files in os.walk(path):
            for name in files:
                files_to_upload.append(os.path.join(root, name))

        if not files_to_upload:
            log.warning(f"Directory '{path}' is empty. Nothing to upload.")
            return

        with tqdm(total=len(files_to_upload), unit='file', desc="Uploading Directory") as pbar:
            for local_filepath in files_to_upload:
                # Correctly construct the remote path relative to the uploaded directory
                relative_path = os.path.relpath(local_filepath, path)
                remote_path = os.path.normpath(os.path.join(os.path.basename(path), relative_path)).replace(os.sep, '/')
                pbar.set_description(f"Uploading {os.path.basename(remote_path)}")
                logic._perform_upload(log, local_filepath, remote_path, secret_key, encrypt, tags, limit, user_id)
                pbar.update(1)
        log.info(f"Directory upload complete for '{path}'.")
    else:
        remote_filename = remote_name or os.path.basename(path)
        logic._perform_upload(log, path, remote_filename, secret_key, encrypt, tags, limit, user_id)

@cli.command()
@click.argument('filename')
@click.argument('new_filepath', type=click.Path(exists=True))
@click.option('--username', required=True, help='Your username.')
@click.option('--secret-key', required=True, help='Your secret key.')
@click.option('--encrypt', is_flag=True, default=False, help='Encrypt the new version of the file.')
@click.option('--limit', help='Set a speed limit for this transfer (e.g., "1.5MB/s"). Overrides the default.')
@click.pass_context
def update(ctx, filename, new_filepath, username, secret_key, encrypt, limit):
    """Upload a new version of an existing file."""
    log = ctx.obj['logger']
    user_id = authenticate_user(username, secret_key)
    if not user_id:
        log.error("Authentication failed. Please check your username and secret key.")
        return
    logic._update_logic(log, user_id, username, filename, new_filepath, secret_key, encrypt, limit)

@cli.command()
@click.argument('remote_path')
@click.option('--username', required=True, help='Your username.')
@click.option('--secret-key', required=True, help='Your secret key.')
@click.confirmation_option(prompt='Are you sure you want to delete the file(s)?')
@click.pass_context
def delete(ctx, remote_path, username, secret_key):
    """Deletes a file or an entire directory and all its versions."""
    log = ctx.obj['logger']
    user_id = authenticate_user(username, secret_key)
    if not user_id:
        log.error("Authentication failed. You do not have permission to delete.")
        return
    logic._delete_logic(log, user_id, username, remote_path)

@cli.command()
@click.argument('remote_path')
@click.option('--output', help="The local path to save the downloaded file/directory.")
@click.option('--username', required=True, help='Your username.')
@click.option('--secret-key', required=True, help='Your secret key for authentication and decryption.')
@click.option('--limit', help='Set a speed limit for this transfer (e.g., "1.5MB/s"). Overrides the default.')
@click.option('--version', type=int, help='The version number to download. Only applies to single file downloads.')
@click.pass_context
def download(ctx, remote_path, output, username, secret_key, limit, version):
    """Downloads a file or an entire directory."""
    log = ctx.obj['logger']
    user_id = authenticate_user(username, secret_key)
    if not user_id:
        log.error("Authentication failed. Please check your username and secret key.")
        return

    conn = database.get_db_connection()

    search_path = remote_path.rstrip('/')
    dir_search_pattern = f"{search_path}/%"

    files_in_dir = conn.execute(
        "SELECT filename FROM files WHERE (filename = ? OR filename LIKE ?) AND user_id = ?",
        (search_path, dir_search_pattern, user_id)
    ).fetchall()

    if not files_in_dir:
        click.echo(f"No file or directory found at path '{remote_path}' for user '{username}'.")
        log.error(f"No file or directory found at path '{remote_path}' for user '{username}'.")
        conn.close()
        return

    is_directory = len(files_in_dir) > 1 or (len(files_in_dir) == 1 and files_in_dir[0]['filename'] != search_path)

    if is_directory:
        if version:
            log.warning("--version flag is ignored when downloading a directory.")

        output_base = output if output else os.path.basename(search_path)
        log.info(f"Starting directory download for '{search_path}' to local path '{output_base}'...")

        with tqdm(total=len(files_in_dir), unit='file', desc="Downloading Directory") as pbar:
            for file_record in files_in_dir:
                filename = file_record['filename']
                pbar.set_description(f"Downloading {filename}")
                local_save_path = os.path.join(output_base, filename)
                logic._perform_download(log, filename, local_save_path, secret_key, limit, None, user_id)
                pbar.update(1)
        log.info(f"Directory download complete for '{search_path}'.")
    else:
        output_path = output if output else os.path.basename(search_path)
        logic._perform_download(log, search_path, output_path, secret_key, limit, version, user_id)

    conn.close()

@cli.command(name='list')
@click.argument('path', default='', required=False)
@click.option('--username', required=True, help='Your username.')
@click.option('--secret-key', required=True, help='Your secret key.')
@click.pass_context
def list_files(ctx, path, username, secret_key):
    """Lists files and directories, similar to 'ls'."""
    log = ctx.obj['logger']
    user_id = authenticate_user(username, secret_key)
    if not user_id:
        log.error("Authentication failed. Please check your username and secret key.")
        return

    logic._list_files_logic(log, user_id, username, path)

@cli.group()
@click.pass_context
def tag(ctx):
    """Add or remove tags from an existing file."""
    pass

@tag.command(name='add')
@click.argument('filename')
@click.option('--tags', required=True, help='A comma-separated list of tags to add.')
@click.option('--username', required=True, help='Your username.')
@click.option('--secret-key', required=True, help='Your secret key.')
@click.pass_context
def add_tags(ctx, filename, tags, username, secret_key):
    """Add tags to a file."""
    log = ctx.obj['logger']
    user_id = authenticate_user(username, secret_key)
    if not user_id:
        log.error("Authentication failed. You do not have permission to manage tags.")
        return
    logic._manage_tags(log, user_id, username, filename, tags, 'add')

@tag.command(name='remove')
@click.argument('filename')
@click.option('--tags', required=True, help='A comma-separated list of tags to remove.')
@click.option('--username', required=True, help='Your username.')
@click.option('--secret-key', required=True, help='Your secret key.')
@click.pass_context
def remove_tags(ctx, filename, tags, username, secret_key):
    """Remove tags from a file."""
    log = ctx.obj['logger']
    user_id = authenticate_user(username, secret_key)
    if not user_id:
        log.error("Authentication failed. You do not have permission to manage tags.")
        return
    logic._manage_tags(log, user_id, username, filename, tags, 'remove')

@cli.command()
@click.option('--tag', 'tags', multiple=True, help='Tag to search for. Can be specified multiple times.')
@click.option('--username', required=True, help='Your username.')
@click.option('--secret-key', required=True, help='Your secret key.')
@click.pass_context
def search(ctx, tags, username, secret_key):
    """Searches for files by tags (strict AND search)."""
    log = ctx.obj['logger']
    user_id = authenticate_user(username, secret_key)
    if not user_id:
        log.error("Authentication failed. Please check your username and secret key.")
        return
    logic._search_logic(log, user_id, username, tags)

@cli.command()
@click.argument('filename')
@click.option('--username', required=True, help='Your username.')
@click.option('--secret-key', required=True, help='Your secret key.')
@click.pass_context
def info(ctx, filename, username, secret_key):
    """Displays detailed information about a single file."""
    log = ctx.obj['logger']
    user_id = authenticate_user(username, secret_key)
    if not user_id:
        log.error("Authentication failed. Please check your username and secret key.")
        return
    logic._info_logic(log, user_id, username, filename)

@cli.command()
@click.argument('filename')
@click.option('--username', required=True, help='Your username.')
@click.option('--secret-key', required=True, help='Your secret key.')
@click.pass_context
def versions(ctx, filename, username, secret_key):
    """Lists all available versions of a file."""
    log = ctx.obj['logger']
    user_id = authenticate_user(username, secret_key)
    if not user_id:
        log.error("Authentication failed. Please check your username and secret key.")
        return
    logic._versions_logic(log, user_id, username, filename)

@cli.group()
@click.pass_context
def share(ctx):
    """Creates and manages shareable links for files."""
    pass

@share.command(name='create')
@click.argument('filename')
@click.option('--password', help='Protect the share link with a password.')
@click.option('--expires', help='Set an expiration time (e.g., "7d", "24h", "60m").')
@click.option('--username', required=True, help='Your username.')
@click.option('--secret-key', required=True, help='Your secret key.')
@click.pass_context
def create_share(ctx, filename, password, expires, username, secret_key):
    """Creates a new shareable link for the latest version of a file."""
    log = ctx.obj['logger']
    user_id = authenticate_user(username, secret_key)
    if not user_id:
        log.error("Authentication failed. You do not have permission to create shares.")
        return
    logic._create_share_link_logic(log, user_id, username, filename, password, expires)

@share.command(name='list')
@click.option('--username', required=True, help='Your username.')
@click.option('--secret-key', required=True, help='Your secret key.')
@click.pass_context
def list_shares(ctx, username, secret_key):
    """Lists all your active shareable links."""
    log = ctx.obj['logger']
    user_id = authenticate_user(username, secret_key)
    if not user_id:
        log.error("Authentication failed.")
        return
    logic._list_shares_logic(log, user_id, username)

@share.command(name='revoke')
@click.argument('token')
@click.option('--username', required=True, help='Your username.')
@click.option('--secret-key', required=True, help='Your secret key.')
@click.pass_context
def revoke_share(ctx, token, username, secret_key):
    """Revokes (deletes) an existing shareable link by its token."""
    log = ctx.obj['logger']
    user_id = authenticate_user(username, secret_key)
    if not user_id:
        log.error("Authentication failed. You do not have permission to revoke shares.")
        return
    logic._revoke_share_link_logic(log, user_id, username, token)

@cli.group()
@click.pass_context
def user(ctx):
    """Manages users in the fileservice."""
    pass

@user.command(name='add')
@click.option('--username', required=True, help='The username for the new user.')
@click.option('--secret-key', required=True, help='The secret key for the new user.')
@click.pass_context
def add_user(ctx, username, secret_key):
    """Adds a new user to the system."""
    log = ctx.obj['logger']

    if not username or not secret_key:
        log.error("Username and secret key cannot be empty.")
        return

    hashed_key = config.hash_key(secret_key)
    conn = database.get_db_connection()
    try:
        cursor = conn.cursor()
        cursor.execute(
            "INSERT INTO users (username, secret_key_hash) VALUES (?, ?)",
            (username, hashed_key)
        )
        conn.commit()
        log.info(f"User '{username}' created successfully.")
        click.echo(f"User '{username}' created successfully.")
    except sqlite3.IntegrityError:
        click.echo(f"User '{username}' already exists.")
        log.error(f"User '{username}' already exists.")
        conn.rollback()
    except Exception as e:
        log.error(f"An error occurred while creating the user: {e}")
        conn.rollback()
    finally:
        if conn:
            conn.close()

@cli.command()
@click.option('--username', required=True, help='Your username.')
@click.option('--secret-key', required=True, help='Your secret key.')
@click.pass_context
def interactive(ctx, username, secret_key):
    """Starts an interactive shell session."""
    log = ctx.obj['logger']
    user_id = authenticate_user(username, secret_key)
    if not user_id:
        log.error("Authentication failed. Please check your username and secret key.")
        return

    log.info(f"User '{username}' authenticated successfully. Starting interactive shell.")
    try:
        shell = FileServiceShell(username, secret_key, user_id)
        shell.cmdloop()
    except KeyboardInterrupt:
        print("\nExiting FileService shell.")
    except Exception as e:
        log.error(f"An unexpected error occurred in the shell: {e}", exc_info=True)

@cli.command()
@click.option('--port', default=8080, type=int, help='The port to run the server on.')
@click.pass_context
def serve(ctx, port):
    """Starts the public web server to handle shareable links."""
    log = ctx.obj['logger']
    try:
        from . import server
        server.run_server(port=port)
    except ImportError as e:
        log.error(f"Failed to import server dependencies. Make sure you have Flask installed (`pip install Flask`). Error: {e}")
    except Exception as e:
        log.error(f"Failed to start the server: {e}")

if __name__ == '__main__':
    cli()