import click
import getpass
import os
import hashlib
import logging
import io
from tqdm import tqdm
from . import config
from . import database
from . import logger
from . import encryption
from . import throttler
from .local_storage import LocalStorage

@click.group()
@click.pass_context
def cli(ctx):
    """A simple file uploading service."""
    ctx.ensure_object(dict)
    ctx.obj['logger'] = logger.setup_logging()

@cli.command()
@click.option('--key', help='The secret key to configure. If not provided, you will be prompted.')
@click.option('--log-level', type=click.Choice(['DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL'], case_sensitive=False), help='Set the logging level.')
@click.option('--default-limit', help='Set a default speed limit for all transfers (e.g., "1.5MB/s"). Use "0" to remove the limit.')
@click.pass_context
def configure(ctx, key, log_level, default_limit):
    """Configures the secret key and other settings for the service."""
    log = ctx.obj['logger']
    cfg = config.get_config()

    if key:
        secret_key = key
    else:
        secret_key = getpass.getpass("Please enter your secret key (leave blank to skip): ")
        if secret_key:
            secret_key_confirm = getpass.getpass("Confirm your secret key: ")
            if secret_key != secret_key_confirm:
                log.error("Secret keys do not match.")
                return

    if secret_key:
        hashed_key = config.hash_key(secret_key)
        if 'owner' not in cfg:
            cfg['owner'] = {}
        cfg['owner']['secret_key_hash'] = hashed_key
        log.info("Secret key configured successfully.")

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

def is_owner(secret_key):
    """Checks if the provided secret key matches the configured one."""
    if not secret_key:
        return False
    cfg = config.get_config()
    if 'owner' not in cfg or 'secret_key_hash' not in cfg['owner']:
        return False
    hashed_key = config.hash_key(secret_key)
    return hashed_key == cfg['owner']['secret_key_hash']

def _process_file_data(log, filepath, secret_key, limit_str, encrypt):
    """Helper function to read, throttle, and encrypt file data."""
    try:
        limit_bps = throttler.parse_speed_limit(limit_str)
    except ValueError as e:
        log.error(e)
        return None

    with open(filepath, 'rb') as f:
        throttled_stream = throttler.ThrottledReader(f, limit_bps)
        if limit_bps > 0:
            log.info(f"Reading file with a speed limit of {limit_str}...")
        original_data = throttled_stream.read()

    if encrypt:
        log.info(f"Encrypting file '{os.path.basename(filepath)}'...")
        encryption_key = encryption.derive_key(secret_key)
        return encryption.encrypt(original_data, encryption_key)
    return original_data

def _perform_upload(ctx, local_path, remote_filename, secret_key, encrypt, tags, limit):
    """Helper function to perform the upload of a single file."""
    log = ctx.obj['logger']
    storage = LocalStorage()
    conn = database.get_db_connection()
    cursor = conn.cursor()

    try:
        existing_file = cursor.execute('SELECT * FROM files WHERE filename = ?', (remote_filename,)).fetchone()
        if existing_file:
            log.warning(f"File '{remote_filename}' already exists. Use 'update' to create a new version.")
            return

        cfg = config.get_config()
        limit_str = limit or cfg.get('transfer', 'default_limit', fallback=None)

        file_data_to_upload = _process_file_data(log, local_path, secret_key, limit_str, encrypt)
        if file_data_to_upload is None: return

        storage_path = storage.save(file_data_to_upload)
        final_checksum = hashlib.sha256(file_data_to_upload).hexdigest()
        total_size = len(file_data_to_upload)

        cursor.execute('INSERT INTO files (filename) VALUES (?)', (remote_filename,))
        file_id = cursor.lastrowid

        cursor.execute(
            'INSERT INTO file_versions (file_id, version_number, storage_path, size, checksum, is_encrypted) VALUES (?, ?, ?, ?, ?, ?)',
            (file_id, 1, storage_path, total_size, final_checksum, encrypt)
        )

        if tags:
            tag_list = [tag.strip() for tag in tags.split(',') if tag.strip()]
            if tag_list:
                for tag_name in tag_list:
                    cursor.execute('INSERT OR IGNORE INTO tags (name) VALUES (?)', (tag_name,))
                    tag_id = cursor.execute('SELECT id FROM tags WHERE name = ?', (tag_name,)).fetchone()['id']
                    cursor.execute('INSERT OR IGNORE INTO file_tags (file_id, tag_id) VALUES (?, ?)', (file_id, tag_id))

        conn.commit()
        log.info(f"File '{remote_filename}' (Version 1) uploaded successfully.")
        click.echo(f"Upload complete for {remote_filename} (Version 1).")

    except Exception as e:
        log.error(f"An error occurred during upload of '{local_path}': {e}")
        conn.rollback()
    finally:
        conn.close()

@cli.command()
@click.argument('path', type=click.Path(exists=True))
@click.option('--secret-key', required=True, help='The secret key for owner operations.')
@click.option('--encrypt', is_flag=True, default=False, help='Encrypt the file before uploading.')
@click.option('--tags', help='A comma-separated list of tags to add to the file.')
@click.option('--limit', help='Set a speed limit for this transfer (e.g., "1.5MB/s"). Overrides the default.')
@click.pass_context
def upload(ctx, path, secret_key, encrypt, tags, limit):
    """Uploads a file or an entire directory recursively."""
    log = ctx.obj['logger']
    if not is_owner(secret_key):
        log.error("Invalid or missing secret key. You do not have permission to upload.")
        return

    if os.path.isdir(path):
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
                remote_path = os.path.normpath(local_filepath).replace(os.sep, '/')
                pbar.set_description(f"Uploading {os.path.basename(remote_path)}")
                _perform_upload(ctx, local_filepath, remote_path, secret_key, encrypt, tags, limit)
                pbar.update(1)
        log.info(f"Directory upload complete for '{path}'.")
    else:
        remote_filename = os.path.basename(path)
        _perform_upload(ctx, path, remote_filename, secret_key, encrypt, tags, limit)

@cli.command()
@click.argument('filename')
@click.argument('new_filepath', type=click.Path(exists=True))
@click.option('--secret-key', required=True, help='The secret key for owner operations.')
@click.option('--encrypt', is_flag=True, default=False, help='Encrypt the new version of the file.')
@click.option('--limit', help='Set a speed limit for this transfer (e.g., "1.5MB/s"). Overrides the default.')
@click.pass_context
def update(ctx, filename, new_filepath, secret_key, encrypt, limit):
    """Upload a new version of an existing file."""
    log = ctx.obj['logger']
    if not is_owner(secret_key):
        log.error("Invalid or missing secret key. You do not have permission to update.")
        return

    storage = LocalStorage()
    conn = database.get_db_connection()
    cursor = conn.cursor()

    dir_check_query = "SELECT 1 FROM files WHERE filename LIKE ? LIMIT 1"
    is_dir = conn.execute(dir_check_query, (f"{filename}/%",)).fetchone()
    if is_dir:
        log.error(f"The path '{filename}' corresponds to a directory. The 'update' command can only be used on individual files.")
        conn.close()
        return

    file_record = cursor.execute('SELECT id FROM files WHERE filename = ?', (filename,)).fetchone()
    if not file_record:
        log.error(f"File '{filename}' not found. Use 'upload' to create it first.")
        conn.close()
        return
    file_id = file_record['id']

    latest_version_record = cursor.execute('SELECT MAX(version_number) as max_version FROM file_versions WHERE file_id = ?', (file_id,)).fetchone()
    new_version_number = (latest_version_record['max_version'] or 0) + 1

    cfg = config.get_config()
    limit_str = limit or cfg.get('transfer', 'default_limit', fallback=None)

    try:
        file_data_to_upload = _process_file_data(log, new_filepath, secret_key, limit_str, encrypt)
        if file_data_to_upload is None: raise Exception("File processing failed.")

        storage_path = storage.save(file_data_to_upload)
        final_checksum = hashlib.sha256(file_data_to_upload).hexdigest()
        total_size = len(file_data_to_upload)

        cursor.execute(
            'INSERT INTO file_versions (file_id, version_number, storage_path, size, checksum, is_encrypted) VALUES (?, ?, ?, ?, ?, ?)',
            (file_id, new_version_number, storage_path, total_size, final_checksum, encrypt)
        )
        conn.commit()
        log.info(f"Successfully uploaded version {new_version_number} of '{filename}'.")
        click.echo(f"Upload complete for {filename} (Version {new_version_number}).")

    except Exception as e:
        log.error(f"An error occurred during update: {e}")
        conn.rollback()
    finally:
        conn.close()

@cli.command()
@click.argument('remote_path')
@click.option('--secret-key', required=True, help='The secret key for owner operations.')
@click.confirmation_option(prompt='Are you sure you want to delete the file(s)?')
@click.pass_context
def delete(ctx, remote_path, secret_key):
    """Deletes a file or an entire directory and all its versions."""
    log = ctx.obj['logger']
    if not is_owner(secret_key):
        log.error("Invalid or missing secret key. You do not have permission to delete.")
        return

    conn = database.get_db_connection()
    cursor = conn.cursor()
    storage = LocalStorage()

    search_path = remote_path.rstrip('/')
    dir_search_pattern = f"{search_path}/%"

    files_to_delete = conn.execute("SELECT id, filename FROM files WHERE filename = ? OR filename LIKE ?", (search_path, dir_search_pattern)).fetchall()

    if not files_to_delete:
        log.error(f"No file or directory found at path '{remote_path}'.")
        conn.close()
        return

    log.warning(f"You are about to delete {len(files_to_delete)} file(s) and all their versions from '{remote_path}'.")

    try:
        for file_record in files_to_delete:
            file_id = file_record['id']
            filename = file_record['filename']

            versions_to_delete = cursor.execute('SELECT storage_path FROM file_versions WHERE file_id = ?', (file_id,)).fetchall()
            for version in versions_to_delete:
                storage_path = version['storage_path']
                if storage.delete(storage_path):
                    log.debug(f"Deleted file from storage at '{storage_path}'.")
                else:
                    log.warning(f"Could not find file in storage at '{storage_path}', but removing DB record anyway.")

            cursor.execute('DELETE FROM files WHERE id = ?', (file_id,))
            log.info(f"Successfully deleted all database records for '{filename}'.")

        conn.commit()
        log.info(f"Successfully deleted '{remote_path}' and all its contents.")
        click.echo(f"Successfully deleted '{remote_path}'.")

    except Exception as e:
        log.error(f"An error occurred during deletion: {e}")
        conn.rollback()
    finally:
        conn.close()

def _perform_download(ctx, filename, output_path, secret_key, limit, version):
    """Helper function to download a single file."""
    log = ctx.obj['logger']
    conn = database.get_db_connection()

    file_record = conn.execute('SELECT id FROM files WHERE filename = ?', (filename,)).fetchone()
    if not file_record:
        log.error(f"File '{filename}' not found.")
        conn.close()
        return False
    file_id = file_record['id']

    version_record = None
    if version:
        version_record = conn.execute('SELECT * FROM file_versions WHERE file_id = ? AND version_number = ?', (file_id, version)).fetchone()
        if not version_record:
            log.error(f"Version {version} for file '{filename}' not found.")
            conn.close()
            return False
    else:
        version_record = conn.execute('SELECT * FROM file_versions WHERE file_id = ? ORDER BY version_number DESC LIMIT 1', (file_id,)).fetchone()
        if not version_record:
            log.error(f"No versions found for file '{filename}'.")
            conn.close()
            return False

    storage = LocalStorage()
    file_data = storage.load(version_record['storage_path'])
    if not file_data:
        log.error(f"Error: File version data for '{filename}' (Version {version_record['version_number']}) is missing from storage.")
        conn.close()
        return False

    downloaded_checksum = hashlib.sha256(file_data).hexdigest()
    if downloaded_checksum != version_record['checksum']:
        log.error(f"Error: Checksum mismatch for '{filename}' (Version {version_record['version_number']}). The downloaded file may be corrupt.")
        conn.close()
        return False

    decrypted_data = None
    if version_record['is_encrypted']:
        if not secret_key:
            log.error(f"File '{filename}' is encrypted. Please provide the --secret-key to decrypt it.")
            conn.close()
            return False
        try:
            encryption_key = encryption.derive_key(secret_key)
            decrypted_data = encryption.decrypt(file_data, encryption_key)
        except ValueError as e:
            log.error(f"Decryption failed for '{filename}': {e}")
            conn.close()
            return False
    else:
        decrypted_data = file_data

    cfg = config.get_config()
    limit_str = limit or cfg.get('transfer', 'default_limit', fallback=None)
    try:
        limit_bps = throttler.parse_speed_limit(limit_str)
    except ValueError as e:
        log.error(e)
        conn.close()
        return False

    output_dir = os.path.dirname(output_path)
    if output_dir:
        os.makedirs(output_dir, exist_ok=True)

    with open(output_path, 'wb') as f:
        data_stream = io.BytesIO(decrypted_data)
        throttled_stream = throttler.ThrottledReader(data_stream, limit_bps)
        with tqdm(total=len(decrypted_data), unit='B', unit_scale=True, desc=f"Downloading {filename} v{version_record['version_number']}") as pbar:
            while True:
                chunk = throttled_stream.read(4096)
                if not chunk:
                    break
                f.write(chunk)
                pbar.update(len(chunk))

    log.info(f"File '{filename}' (Version {version_record['version_number']}) downloaded successfully to '{output_path}'.")
    conn.close()
    return True

@cli.command()
@click.argument('remote_path')
@click.option('--output', help="The local path to save the downloaded file/directory.")
@click.option('--secret-key', help='The secret key for decryption if the file is encrypted.')
@click.option('--limit', help='Set a speed limit for this transfer (e.g., "1.5MB/s"). Overrides the default.')
@click.option('--version', type=int, help='The version number to download. Only applies to single file downloads.')
@click.pass_context
def download(ctx, remote_path, output, secret_key, limit, version):
    """Downloads a file or an entire directory."""
    log = ctx.obj['logger']
    conn = database.get_db_connection()

    search_path = remote_path.rstrip('/')
    dir_search_pattern = f"{search_path}/%"

    files_in_dir = conn.execute("SELECT filename FROM files WHERE filename = ? OR filename LIKE ?", (search_path, dir_search_pattern)).fetchall()

    if not files_in_dir:
        log.error(f"No file or directory found at path '{remote_path}'.")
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
                _perform_download(ctx, filename, local_save_path, secret_key, limit, None)
                pbar.update(1)
        log.info(f"Directory download complete for '{search_path}'.")
    else:
        output_path = output if output else os.path.basename(search_path)
        _perform_download(ctx, search_path, output_path, secret_key, limit, version)

    conn.close()

@cli.command(name='list')
@click.argument('path', default='', required=False)
@click.pass_context
def list_files(ctx, path):
    """Lists files and directories, similar to 'ls'."""
    log = ctx.obj['logger']
    log.debug(f"Listing contents of path: '{path}'")
    conn = database.get_db_connection()

    if path and not path.endswith('/'):
        path += '/'

    all_files_in_path_query = "SELECT filename FROM files WHERE filename LIKE ?"
    params = (f"{path}%",)
    all_files_in_path = conn.execute(all_files_in_path_query, params).fetchall()

    if not all_files_in_path and path:
        log.error(f"Directory '{path}' not found or is empty.")
        conn.close()
        return

    direct_children = set()
    for row in all_files_in_path:
        relative_path = row['filename'][len(path):]
        if relative_path:
            direct_children.add(relative_path.split('/', 1)[0])

    if not direct_children:
        if path:
             click.echo(f"Directory '{path}' is empty.")
        else:
             click.echo("No files have been uploaded yet.")
        conn.close()
        return

    for child in sorted(list(direct_children)):
        child_full_path = path + child
        is_dir_query = conn.execute("SELECT 1 FROM files WHERE filename LIKE ? LIMIT 1", (f"{child_full_path}/%",)).fetchone()

        if is_dir_query:
            click.echo(f"drwxr-xr-x {'':<10} {child}/")
        else:
            file_info_query = """
                SELECT v.size, v.is_encrypted FROM file_versions v
                JOIN files f ON f.id = v.file_id
                WHERE f.filename = ? ORDER BY v.version_number DESC LIMIT 1
            """
            file_info = conn.execute(file_info_query, (child_full_path,)).fetchone()
            if file_info:
                encrypted_icon = "🔒" if file_info['is_encrypted'] else " "
                click.echo(f"-rw-r--r-- {file_info['size']:>10}B {encrypted_icon} {child}")

    conn.close()

@cli.group()
@click.pass_context
def tag(ctx):
    """Add or remove tags from an existing file."""
    pass

def _manage_tags(log, filename, secret_key, tags_str, action):
    """Helper function to add or remove tags."""
    if not is_owner(secret_key):
        log.error("Invalid or missing secret key. You do not have permission to manage tags.")
        return

    conn = database.get_db_connection()
    cursor = conn.cursor()

    file_record = cursor.execute('SELECT id FROM files WHERE filename = ?', (filename,)).fetchone()
    if not file_record:
        log.error(f"File '{filename}' not found.")
        conn.close()
        return

    file_id = file_record['id']
    tag_list = [tag.strip() for tag in tags_str.split(',') if tag.strip()]

    if not tag_list:
        log.warning("No tags provided.")
        conn.close()
        return

    if action == 'add':
        log.info(f"Adding tags {tag_list} to '{filename}'.")
        for tag_name in tag_list:
            cursor.execute('INSERT OR IGNORE INTO tags (name) VALUES (?)', (tag_name,))
            tag_id = cursor.execute('SELECT id FROM tags WHERE name = ?', (tag_name,)).fetchone()['id']
            cursor.execute('INSERT OR IGNORE INTO file_tags (file_id, tag_id) VALUES (?, ?)', (file_id, tag_id))
        log.info("Tags added successfully.")

    elif action == 'remove':
        log.info(f"Removing tags {tag_list} from '{filename}'.")
        for tag_name in tag_list:
            tag_record = cursor.execute('SELECT id FROM tags WHERE name = ?', (tag_name,)).fetchone()
            if tag_record:
                tag_id = tag_record['id']
                cursor.execute('DELETE FROM file_tags WHERE file_id = ? AND tag_id = ?', (file_id, tag_id))
        log.info("Tags removed successfully.")

    conn.commit()
    conn.close()

@tag.command(name='add')
@click.argument('filename')
@click.option('--tags', required=True, help='A comma-separated list of tags to add.')
@click.option('--secret-key', required=True, help='The secret key for owner operations.')
@click.pass_context
def add_tags(ctx, filename, tags, secret_key):
    """Add tags to a file."""
    _manage_tags(ctx.obj['logger'], filename, secret_key, tags, 'add')

@tag.command(name='remove')
@click.argument('filename')
@click.option('--tags', required=True, help='A comma-separated list of tags to remove.')
@click.option('--secret-key', required=True, help='The secret key for owner operations.')
@click.pass_context
def remove_tags(ctx, filename, tags, secret_key):
    """Remove tags from a file."""
    _manage_tags(ctx.obj['logger'], filename, secret_key, tags, 'remove')

@cli.command()
@click.option('--tag', 'tags', multiple=True, help='Tag to search for. Can be specified multiple times.')
@click.pass_context
def search(ctx, tags):
    """Searches for files by tags (strict AND search)."""
    log = ctx.obj['logger']
    if not tags:
        log.warning("No tags provided for search.")
        return

    log.info(f"Searching for files with all of the following tags: {tags}")
    conn = database.get_db_connection()

    query = """
        SELECT f.filename, v.size, v.checksum, v.created_at, v.is_encrypted
        FROM files f
        JOIN file_versions v ON f.id = v.file_id
        WHERE v.id = (SELECT id FROM file_versions WHERE file_id = f.id ORDER BY version_number DESC LIMIT 1)
        AND f.id IN (
            SELECT file_id
            FROM file_tags
            JOIN tags ON tags.id = file_tags.tag_id
            WHERE tags.name IN ({})
            GROUP BY file_id
            HAVING COUNT(DISTINCT tags.id) = ?
        )
    """.format(','.join('?' for _ in tags))

    params = list(tags) + [len(tags)]

    results = conn.execute(query, params).fetchall()
    conn.close()

    if not results:
        click.echo("No files found matching all specified tags.")
        return

    log.info(f"Found {len(results)} matching file(s).")
    click.echo(f"{'Filename':<30} {'Size (bytes)':<15} {'Encrypted':<10} {'SHA-256 Checksum':<70} {'Latest Version Date'}")
    click.echo("-" * 135)
    for file in results:
        encrypted_icon = "🔒" if file['is_encrypted'] else ""
        click.echo(f"{file['filename']:<30} {file['size']:<15} {encrypted_icon:<10} {file['checksum']:<70} {file['created_at']}")

@cli.command()
@click.argument('filename')
@click.pass_context
def info(ctx, filename):
    """Displays detailed information about a single file."""
    log = ctx.obj['logger']
    conn = database.get_db_connection()

    file_record = conn.execute('SELECT * FROM files WHERE filename = ?', (filename,)).fetchone()

    if not file_record:
        log.error(f"File '{filename}' not found.")
        conn.close()
        return
    file_id = file_record['id']

    latest_version = conn.execute('SELECT * FROM file_versions WHERE file_id = ? ORDER BY version_number DESC LIMIT 1', (file_id,)).fetchone()
    version_count = conn.execute('SELECT COUNT(*) as count FROM file_versions WHERE file_id = ?', (file_id,)).fetchone()['count']

    tags_query = """
        SELECT t.name FROM tags t JOIN file_tags ft ON t.id = ft.tag_id WHERE ft.file_id = ? ORDER BY t.name
    """
    tags = conn.execute(tags_query, (file_id,)).fetchall()
    conn.close()

    click.echo(f"--- Information for {filename} ---")
    click.echo(f"  Latest Version: {latest_version['version_number']} (of {version_count} total)")
    click.echo(f"  Size: {latest_version['size']} bytes")
    click.echo(f"  SHA-256 Checksum: {latest_version['checksum']}")
    click.echo(f"  Last Modified: {latest_version['created_at']}")
    click.echo(f"  Encrypted: {'Yes' if latest_version['is_encrypted'] else 'No'}")

    tag_names = [tag['name'] for tag in tags] if tags else ["None"]
    click.echo(f"  Tags: {', '.join(tag_names)}")

@cli.command()
@click.argument('filename')
@click.pass_context
def versions(ctx, filename):
    """Lists all available versions of a file."""
    log = ctx.obj['logger']
    conn = database.get_db_connection()

    file_record = conn.execute('SELECT id FROM files WHERE filename = ?', (filename,)).fetchone()
    if not file_record:
        log.error(f"File '{filename}' not found.")
        conn.close()
        return

    versions_query = """
        SELECT version_number, size, checksum, created_at, is_encrypted
        FROM file_versions
        WHERE file_id = ?
        ORDER BY version_number DESC
    """
    versions = conn.execute(versions_query, (file_record['id'],)).fetchall()
    conn.close()

    if not versions:
        click.echo(f"No versions found for '{filename}'.")
        return

    click.echo(f"--- Versions for {filename} ---")
    click.echo(f"{'Version':<10} {'Size (bytes)':<15} {'Encrypted':<10} {'Checksum':<70} {'Creation Date'}")
    click.echo("-" * 120)
    for v in versions:
        encrypted_icon = "🔒" if v['is_encrypted'] else ""
        click.echo(f"{v['version_number']:<10} {v['size']:<15} {encrypted_icon:<10} {v['checksum']:<70} {v['created_at']}")

if __name__ == '__main__':
    cli()