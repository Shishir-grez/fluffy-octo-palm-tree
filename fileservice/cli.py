import click
import getpass
import os
import hashlib
import logging
import io
import math
import tempfile
from tqdm import tqdm
from . import config
from . import database
from . import logger
from . import encryption
from . import throttler
from .local_storage import LocalStorage

DEFAULT_CHUNK_SIZE = 4 * 1024 * 1024 # 4MB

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

def _perform_chunked_upload(ctx, local_path, remote_filename, secret_key, encrypt, tags, limit, file_id=None, version_number=None):
    """
    Performs a chunked file upload, allowing for resumption.
    Handles file data, which may be pre-encrypted.
    """
    log = ctx.obj['logger']
    storage = LocalStorage()
    conn = database.get_db_connection()
    cursor = conn.cursor()
    upload_id = None

    try:
        total_size = os.path.getsize(local_path)
        if total_size == 0:
            log.warning(f"File '{local_path}' is empty. Skipping upload.")
            return

        num_chunks = math.ceil(total_size / DEFAULT_CHUNK_SIZE)

        cursor.execute("SELECT * FROM uploads_in_progress WHERE remote_path = ?", (remote_filename,))
        in_progress_upload = cursor.fetchone()

        uploaded_chunk_numbers = set()
        if in_progress_upload:
            if in_progress_upload['total_size'] != total_size:
                log.warning(f"File size of '{remote_filename}' has changed since last attempt. Restarting upload.")
                storage.cleanup_incomplete_upload(in_progress_upload['id'])
                cursor.execute("DELETE FROM uploads_in_progress WHERE id = ?", (in_progress_upload['id'],))
                conn.commit()
                in_progress_upload = None # Restart
            else:
                click.echo(f"Resuming upload for '{remote_filename}'.")
                log.info(f"Resuming upload for '{remote_filename}'.")
                upload_id = in_progress_upload['id']
                cursor.execute("SELECT chunk_number FROM uploaded_chunks WHERE upload_id = ?", (upload_id,))
                for row in cursor.fetchall():
                    uploaded_chunk_numbers.add(row['chunk_number'])

        if not in_progress_upload:
            log.info(f"Starting new chunked upload for '{remote_filename}'.")
            cursor.execute(
                "INSERT INTO uploads_in_progress (file_id, remote_path, version_id, total_size, chunk_size, num_chunks) VALUES (?, ?, ?, ?, ?, ?)",
                (file_id, remote_filename, version_number, total_size, DEFAULT_CHUNK_SIZE, num_chunks)
            )
            upload_id = cursor.lastrowid
            conn.commit()

        cfg = config.get_config()
        limit_str = limit or cfg.get('transfer', 'default_limit', fallback=None)
        try:
            limit_bps = throttler.parse_speed_limit(limit_str)
        except ValueError as e:
            log.error(e)
            return

        with open(local_path, 'rb') as f:
            with tqdm(total=total_size, unit='B', unit_scale=True, desc=f"Uploading {os.path.basename(remote_filename)}", initial=len(uploaded_chunk_numbers) * DEFAULT_CHUNK_SIZE) as pbar:
                for i in range(num_chunks):
                    if i in uploaded_chunk_numbers:
                        continue

                    f.seek(i * DEFAULT_CHUNK_SIZE)
                    chunk_data = f.read(DEFAULT_CHUNK_SIZE)
                    if not chunk_data: break

                    throttled_stream = throttler.ThrottledReader(io.BytesIO(chunk_data), limit_bps)
                    chunk_to_save = throttled_stream.read()

                    chunk_checksum = hashlib.sha256(chunk_to_save).hexdigest()
                    storage.save_chunk(upload_id, i, chunk_to_save)

                    cursor.execute(
                        "INSERT INTO uploaded_chunks (upload_id, chunk_number, checksum) VALUES (?, ?, ?)",
                        (upload_id, i, chunk_checksum)
                    )
                    conn.commit()
                    pbar.update(len(chunk_data))

        log.info(f"Assembling {num_chunks} chunks for '{remote_filename}'...")
        storage_path = storage.assemble_chunks(upload_id, num_chunks)

        # Verify final file by loading it back
        final_data_for_checksum = storage.load(storage_path)
        final_checksum = hashlib.sha256(final_data_for_checksum).hexdigest()
        final_size = len(final_data_for_checksum)
        del final_data_for_checksum

        if file_id is None:
            cursor.execute('INSERT OR IGNORE INTO files (filename) VALUES (?)', (remote_filename,))
            file_id = cursor.execute('SELECT id FROM files WHERE filename = ?', (remote_filename,)).fetchone()['id']

        if version_number is None:
            latest_version_record = cursor.execute('SELECT MAX(version_number) as max_version FROM file_versions WHERE file_id = ?', (file_id,)).fetchone()
            version_number = (latest_version_record['max_version'] or 0) + 1

        cursor.execute(
            'INSERT INTO file_versions (file_id, version_number, storage_path, size, checksum, is_encrypted) VALUES (?, ?, ?, ?, ?, ?)',
            (file_id, version_number, storage_path, final_size, final_checksum, encrypt)
        )

        if tags:
            tag_list = [tag.strip() for tag in tags.split(',') if tag.strip()]
            if tag_list:
                for tag_name in tag_list:
                    cursor.execute('INSERT OR IGNORE INTO tags (name) VALUES (?)', (tag_name,))
                    tag_id = cursor.execute('SELECT id FROM tags WHERE name = ?', (tag_name,)).fetchone()['id']
                    cursor.execute('INSERT OR IGNORE INTO file_tags (file_id, tag_id) VALUES (?, ?)', (file_id, tag_id))

        cursor.execute("DELETE FROM uploads_in_progress WHERE id = ?", (upload_id,))
        conn.commit()
        log.info(f"File '{remote_filename}' (Version {version_number}) uploaded successfully.")
        click.echo(f"Upload complete for {remote_filename} (Version {version_number}).")

    except Exception as e:
        log.error(f"An error occurred during chunked upload of '{local_path}': {e}", exc_info=True)
        if upload_id:
             log.info(f"Upload for '{remote_filename}' was not completed. It can be resumed later.")
        conn.rollback()
    finally:
        if conn:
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

    def _process_and_upload(local_filepath, remote_path):
        """Helper to process a single file for upload, handling encryption and existence checks."""
        conn = database.get_db_connection()
        try:
            existing_file = conn.execute('SELECT id FROM files WHERE filename = ?', (remote_path,)).fetchone()
            if existing_file:
                log.warning(f"File '{remote_path}' already exists. Use 'update' to create a new version.")
                return
        finally:
            conn.close()

        path_to_upload = local_filepath
        temp_file_handle = None
        try:
            if encrypt:
                log.info(f"Encrypting '{os.path.basename(local_filepath)}' to a temporary file before upload...")
                with open(local_filepath, 'rb') as f_in:
                    original_data = f_in.read()

                encryption_key = encryption.derive_key(secret_key)
                encrypted_data = encryption.encrypt(original_data, encryption_key)

                temp_file_handle = tempfile.NamedTemporaryFile(delete=False)
                path_to_upload = temp_file_handle.name
                temp_file_handle.write(encrypted_data)
                temp_file_handle.close()
                log.debug(f"Temporary encrypted file created at '{path_to_upload}'")

            _perform_chunked_upload(ctx, path_to_upload, remote_path, secret_key, encrypt, tags, limit)

        finally:
            if temp_file_handle:
                log.debug(f"Cleaning up temporary file '{temp_file_handle.name}'")
                os.unlink(temp_file_handle.name)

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
                _process_and_upload(local_filepath, remote_path)
                pbar.update(1)
        log.info(f"Directory upload complete for '{path}'.")
    else:
        remote_filename = os.path.basename(path)
        _process_and_upload(path, remote_filename)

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

    conn = database.get_db_connection()
    try:
        dir_check_query = "SELECT 1 FROM files WHERE filename LIKE ? LIMIT 1"
        is_dir = conn.execute(dir_check_query, (f"{filename}/%",)).fetchone()
        if is_dir:
            log.error(f"The path '{filename}' corresponds to a directory. The 'update' command can only be used on individual files.")
            return

        file_record = conn.execute('SELECT id FROM files WHERE filename = ?', (filename,)).fetchone()
        if not file_record:
            log.error(f"File '{filename}' not found. Use 'upload' to create it first.")
            return
        file_id = file_record['id']

        latest_version_record = conn.execute('SELECT MAX(version_number) as max_version FROM file_versions WHERE file_id = ?', (file_id,)).fetchone()
        new_version_number = (latest_version_record['max_version'] or 0) + 1

        path_to_upload = new_filepath
        temp_file_handle = None
        try:
            if encrypt:
                log.info(f"Encrypting '{os.path.basename(new_filepath)}' to a temporary file before update...")
                with open(new_filepath, 'rb') as f_in:
                    original_data = f_in.read()

                encryption_key = encryption.derive_key(secret_key)
                encrypted_data = encryption.encrypt(original_data, encryption_key)

                temp_file_handle = tempfile.NamedTemporaryFile(delete=False)
                path_to_upload = temp_file_handle.name
                temp_file_handle.write(encrypted_data)
                temp_file_handle.close()
                log.debug(f"Temporary encrypted file for update created at '{path_to_upload}'")

            _perform_chunked_upload(ctx, path_to_upload, filename, secret_key, encrypt, None, limit, file_id=file_id, version_number=new_version_number)

        finally:
            if temp_file_handle:
                log.debug(f"Cleaning up temporary file '{temp_file_handle.name}'")
                os.unlink(temp_file_handle.name)
    finally:
        if conn:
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

def _perform_download(ctx, filename, output_path, secret_key, limit, version, resume):
    """Helper function to download a single file, with resume support."""
    log = ctx.obj['logger']
    conn = database.get_db_connection()
    storage = LocalStorage()
    file_stream = None
    output_file = None

    try:
        file_record = conn.execute('SELECT id FROM files WHERE filename = ?', (filename,)).fetchone()
        if not file_record:
            log.error(f"File '{filename}' not found.")
            return False
        file_id = file_record['id']

        version_sql = 'SELECT * FROM file_versions WHERE file_id = ?'
        params = [file_id]
        if version:
            version_sql += ' AND version_number = ?'
            params.append(version)
        else:
            version_sql += ' ORDER BY version_number DESC LIMIT 1'

        version_record = conn.execute(version_sql, params).fetchone()
        if not version_record:
            v_str = f"Version {version}" if version else "Any version"
            log.error(f"{v_str} for file '{filename}' not found.")
            return False

        # --- Decryption and Stream Handling ---
        # The current encryption is all-or-nothing, so we must decrypt to a temp file first
        # to allow for resumable downloads of the decrypted content.
        storage_stream = storage.open_for_reading(version_record['storage_path'])
        if not storage_stream:
            log.error(f"Error: File data for '{filename}' (v{version_record['version_number']}) is missing from storage.")
            return False

        data_to_read_from = storage_stream
        temp_decrypted_path = None
        if version_record['is_encrypted']:
            if not secret_key:
                log.error(f"File '{filename}' is encrypted. Please provide --secret-key.")
                return False
            try:
                log.debug("File is encrypted, decrypting to a temporary location for transfer.")
                encrypted_data = storage_stream.read()
                encryption_key = encryption.derive_key(secret_key)
                decrypted_data = encryption.decrypt(encrypted_data, encryption_key)

                with tempfile.NamedTemporaryFile(delete=False) as temp_f:
                    temp_decrypted_path = temp_f.name
                    temp_f.write(decrypted_data)

                data_to_read_from = open(temp_decrypted_path, 'rb')
                log.debug(f"Temporary decrypted file is at {temp_decrypted_path}")

            except ValueError as e:
                log.error(f"Decryption failed for '{filename}': {e}")
                return False
            finally:
                storage_stream.close()

        # --- Resume Logic ---
        start_byte = 0
        file_mode = 'wb'
        if resume:
            if os.path.exists(output_path):
                start_byte = os.path.getsize(output_path)
                file_mode = 'ab'
                click.echo(f"Resuming download for '{output_path}' from byte {start_byte}.")
                log.info(f"Resuming download for '{output_path}' from byte {start_byte}.")

        data_to_read_from.seek(start_byte)

        cfg = config.get_config()
        limit_str = limit or cfg.get('transfer', 'default_limit', fallback=None)
        limit_bps = throttler.parse_speed_limit(limit_str)

        output_dir = os.path.dirname(output_path)
        if output_dir: os.makedirs(output_dir, exist_ok=True)

        total_size = version_record['size']
        throttled_stream = throttler.ThrottledReader(data_to_read_from, limit_bps)

        with open(output_path, file_mode) as f, tqdm(
            total=total_size, unit='B', unit_scale=True,
            desc=f"Downloading {filename} v{version_record['version_number']}",
            initial=start_byte
        ) as pbar:
            while True:
                chunk = throttled_stream.read(4096)
                if not chunk:
                    break
                f.write(chunk)
                pbar.update(len(chunk))

        # --- Verification ---
        final_size = os.path.getsize(output_path)
        if final_size != total_size:
            log.error(f"Download incomplete for '{output_path}'. Expected {total_size} bytes, got {final_size}.")
            return False

        log.debug("Verifying checksum of downloaded file...")
        hasher = hashlib.sha256()
        with open(output_path, 'rb') as f:
            while chunk := f.read(8192):
                hasher.update(chunk)
        downloaded_checksum = hasher.hexdigest()

        if downloaded_checksum != version_record['checksum']:
             log.error(f"Error: Checksum mismatch for '{filename}' (v{version_record['version_number']}). File may be corrupt.")
             return False

        click.echo(f"File '{filename}' (v{version_record['version_number']}) downloaded successfully to '{output_path}'.")
        log.info(f"File '{filename}' (v{version_record['version_number']}) downloaded successfully to '{output_path}'.")
        return True

    except Exception as e:
        log.error(f"An error occurred during download: {e}", exc_info=True)
        return False
    finally:
        if conn: conn.close()
        if file_stream: file_stream.close()
        if temp_decrypted_path:
            log.debug(f"Cleaning up temporary decrypted file: {temp_decrypted_path}")
            os.unlink(temp_decrypted_path)

@cli.command()
@click.argument('remote_path')
@click.option('--output', help="The local path to save the downloaded file/directory.")
@click.option('--secret-key', help='The secret key for decryption if the file is encrypted.')
@click.option('--limit', help='Set a speed limit for this transfer (e.g., "1.5MB/s"). Overrides the default.')
@click.option('--version', type=int, help='The version number to download. Only applies to single file downloads.')
@click.option('--resume', is_flag=True, default=False, help='Resume an incomplete download.')
@click.pass_context
def download(ctx, remote_path, output, secret_key, limit, version, resume):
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
        if resume:
            log.info("Resume is enabled for all files in the directory.")

        output_base = output if output else os.path.basename(search_path)
        log.info(f"Starting directory download for '{search_path}' to local path '{output_base}'...")

        with tqdm(total=len(files_in_dir), unit='file', desc="Downloading Directory") as pbar:
            for file_record in files_in_dir:
                filename = file_record['filename']
                pbar.set_description(f"Downloading {filename}")
                local_save_path = os.path.join(output_base, filename)
                _perform_download(ctx, filename, local_save_path, secret_key, limit, None, resume)
                pbar.update(1)
        log.info(f"Directory download complete for '{search_path}'.")
    else:
        output_path = output if output else os.path.basename(search_path)
        _perform_download(ctx, search_path, output_path, secret_key, limit, version, resume)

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