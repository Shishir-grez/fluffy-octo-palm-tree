import click
import getpass
import os
import hashlib
import logging
from tqdm import tqdm
from . import config
from . import database
from . import logger
from . import encryption
from . import throttler
from .local_storage import LocalStorage, UPLOADS_DIR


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
            # Validate the format before saving, allow "0" to mean no limit.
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


import io

@cli.command()
@click.argument('filepath', type=click.Path(exists=True))
@click.option('--secret-key', help='The secret key for owner operations.')
@click.option('--chunk-size', default=1024 * 1024, help='Chunk size in bytes for uploading large files (default: 1MB).')
@click.option('--encrypt', is_flag=True, default=False, help='Encrypt the file before uploading.')
@click.option('--tags', help='A comma-separated list of tags to add to the file.')
@click.option('--limit', help='Set a speed limit for this transfer (e.g., "1.5MB/s"). Overrides the default.')
@click.pass_context
def upload(ctx, filepath, secret_key, chunk_size, encrypt, tags, limit):
    """
    Uploads a file with support for resumable, chunked transfers.
    """
    log = ctx.obj['logger']
    if not is_owner(secret_key):
        log.error("Invalid or missing secret key. You do not have permission to upload.")
        return

    filename = os.path.basename(filepath)
    storage = LocalStorage()
    conn = database.get_db_connection()
    cursor = conn.cursor()

    existing_file = cursor.execute('SELECT * FROM files WHERE filename = ?', (filename,)).fetchone()
    if existing_file:
        log.warning(f"File '{filename}' already exists and is fully uploaded. Use 'update' to replace it.")
        conn.close()
        return

    cfg = config.get_config()
    limit_str = limit or cfg.get('transfer', 'default_limit', fallback=None)

    try:
        limit_bps = throttler.parse_speed_limit(limit_str)
    except ValueError as e:
        log.error(e)
        return

    with open(filepath, 'rb') as f:
        throttled_stream = throttler.ThrottledReader(f, limit_bps)
        if limit_bps > 0:
            log.info(f"Reading file with a speed limit of {limit_str}...")
        else:
            log.info("Reading file...")
        original_data = throttled_stream.read()
        log.info("Finished reading file.")

    file_data_to_upload = None
    if encrypt:
        log.info(f"Encrypting file '{filename}'...")
        encryption_key = encryption.derive_key(secret_key)
        file_data_to_upload = encryption.encrypt(original_data, encryption_key)
        log.info("Encryption complete.")
    else:
        file_data_to_upload = original_data

    total_size = len(file_data_to_upload)
    upload_session = cursor.execute('SELECT * FROM uploads_in_progress WHERE filename = ?', (filename,)).fetchone()

    upload_id = None
    existing_chunks = set()

    if upload_session:
        log.info(f"Resuming previous upload for '{filename}'.")
        upload_id = upload_session['id']

        if upload_session['total_size'] != total_size or upload_session['chunk_size'] != chunk_size:
            log.warning("File size or chunk size has changed. Starting a new upload session.")
            storage.cleanup_incomplete_upload(upload_id)
            cursor.execute('DELETE FROM uploaded_chunks WHERE upload_id = ?', (upload_id,))
            cursor.execute('DELETE FROM uploads_in_progress WHERE id = ?', (upload_id,))
            conn.commit()
            upload_session = None
        else:
            chunk_records = cursor.execute('SELECT chunk_number FROM uploaded_chunks WHERE upload_id = ?', (upload_id,)).fetchall()
            existing_chunks = {record['chunk_number'] for record in chunk_records}
            log.debug(f"Found {len(existing_chunks)} existing chunks.")

    if not upload_session:
        log.info(f"Starting new upload for '{filename}'.")
        cursor.execute(
            'INSERT INTO uploads_in_progress (filename, total_size, chunk_size) VALUES (?, ?, ?)',
            (filename, total_size, chunk_size)
        )
        conn.commit()
        upload_id = cursor.lastrowid
        log.debug(f"Created new upload session with ID: {upload_id}")

    num_chunks = (total_size + chunk_size - 1) // chunk_size

    try:
        with tqdm(total=num_chunks, initial=len(existing_chunks), unit='chunk', desc=f"Uploading {filename}") as pbar:
            for i in range(num_chunks):
                if i in existing_chunks:
                    continue

                chunk_data = file_data_to_upload[i * chunk_size : (i + 1) * chunk_size]
                if not chunk_data:
                    break

                chunk_checksum = hashlib.sha256(chunk_data).hexdigest()
                storage.save_chunk(upload_id, i, chunk_data)

                cursor.execute(
                    'INSERT INTO uploaded_chunks (upload_id, chunk_number, checksum) VALUES (?, ?, ?)',
                    (upload_id, i, chunk_checksum)
                )
                conn.commit()
                pbar.update(1)

        log.info("All chunks uploaded. Assembling final file...")

        final_chunk_count = cursor.execute('SELECT COUNT(*) FROM uploaded_chunks WHERE upload_id = ?', (upload_id,)).fetchone()[0]
        if final_chunk_count != num_chunks:
            log.error(f"Mismatch in chunk count. Expected {num_chunks}, found {final_chunk_count}. Aborting.")
            raise Exception("Chunk count mismatch.")

        storage.assemble_chunks(upload_id, num_chunks, filename)
        log.info("File assembled successfully.")

        final_checksum = hashlib.sha256(file_data_to_upload).hexdigest()

        cursor.execute(
            'INSERT INTO files (filename, size, checksum, is_encrypted) VALUES (?, ?, ?, ?)',
            (filename, total_size, final_checksum, encrypt)
        )
        file_id = cursor.lastrowid

        # Handle tags
        if tags:
            tag_list = [tag.strip() for tag in tags.split(',') if tag.strip()]
            if tag_list:
                log.info(f"Adding tags: {tag_list}")
                for tag_name in tag_list:
                    cursor.execute('INSERT OR IGNORE INTO tags (name) VALUES (?)', (tag_name,))
                    tag_id = cursor.execute('SELECT id FROM tags WHERE name = ?', (tag_name,)).fetchone()['id']
                    cursor.execute('INSERT OR IGNORE INTO file_tags (file_id, tag_id) VALUES (?, ?)', (file_id, tag_id))

        cursor.execute('DELETE FROM uploaded_chunks WHERE upload_id = ?', (upload_id,))
        cursor.execute('DELETE FROM uploads_in_progress WHERE id = ?', (upload_id,))
        conn.commit()

        log.info(f"File '{filename}' finalized and ready for download.")
        click.echo(f"Upload complete for {filename}.")
        click.echo(f"  Final Size: {total_size} bytes (Encrypted: {encrypt})")
        click.echo(f"  Final SHA-256 Checksum: {final_checksum}")

    except Exception as e:
        log.error(f"An error occurred during upload: {e}")
        conn.rollback()
    finally:
        conn.close()


@cli.command()
@click.argument('filename')
@click.option('--output', help="The path to save the downloaded file.")
@click.option('--secret-key', help='The secret key for decryption if the file is encrypted.')
@click.option('--limit', help='Set a speed limit for this transfer (e.g., "1.5MB/s"). Overrides the default.')
@click.pass_context
def download(ctx, filename, output, secret_key, limit):
    """Downloads a file."""
    log = ctx.obj['logger']
    conn = database.get_db_connection()

    file_meta = conn.execute('SELECT * FROM files WHERE filename = ?', (filename,)).fetchone()

    if not file_meta:
        in_progress = conn.execute('SELECT * FROM uploads_in_progress WHERE filename = ?', (filename,)).fetchone()
        conn.close()
        if in_progress:
            log.error(f"File '{filename}' is currently being uploaded and is not yet available for download.")
        else:
            log.error(f"File '{filename}' not found.")
        return

    conn.close()

    storage = LocalStorage()
    file_data = storage.load(filename)
    log.debug(f"Loaded file '{filename}' from storage.")

    if not file_data:
        log.error(f"Error: File '{filename}' metadata found, but file is missing from storage.")
        return

    downloaded_checksum = hashlib.sha256(file_data).hexdigest()
    if downloaded_checksum != file_meta['checksum']:
        log.error("Error: Checksum mismatch. The downloaded file may be corrupt.")
        return

    log.info("Checksum verified.")

    decrypted_data = None
    if file_meta['is_encrypted']:
        log.info(f"File '{filename}' is encrypted. Attempting to decrypt...")
        if not secret_key:
            log.error("This file is encrypted. Please provide the --secret-key to decrypt it.")
            return

        try:
            encryption_key = encryption.derive_key(secret_key)
            decrypted_data = encryption.decrypt(file_data, encryption_key)
            log.info("Decryption successful.")
        except ValueError as e:
            log.error(f"Decryption failed: {e}")
            return
    else:
        decrypted_data = file_data

    cfg = config.get_config()
    limit_str = limit or cfg.get('transfer', 'default_limit', fallback=None)

    try:
        limit_bps = throttler.parse_speed_limit(limit_str)
    except ValueError as e:
        log.error(e)
        return

    save_path = output if output else filename
    with open(save_path, 'wb') as f:
        data_stream = io.BytesIO(decrypted_data)
        throttled_stream = throttler.ThrottledReader(data_stream, limit_bps)

        if limit_bps > 0:
            log.info(f"Downloading file with a speed limit of {limit_str}...")
        else:
            log.info("Downloading file...")

        with tqdm(total=len(decrypted_data), unit='B', unit_scale=True, desc=f"Downloading {filename}") as pbar:
            while True:
                chunk = throttled_stream.read(4096)
                if not chunk:
                    break
                f.write(chunk)
                pbar.update(len(chunk))

    log.info(f"File '{filename}' downloaded successfully to '{save_path}'.")


@cli.command(name='list')
@click.pass_context
def list_files(ctx):
    """Lists all available files."""
    log = ctx.obj['logger']
    log.debug("Fetching file list from database.")
    conn = database.get_db_connection()
    files = conn.execute('SELECT filename, size, checksum, upload_date, is_encrypted FROM files').fetchall()
    conn.close()

    if not files:
        click.echo("No files have been uploaded yet.")
        return

    log.info(f"Found {len(files)} file(s).")
    click.echo(f"{'Filename':<30} {'Size (bytes)':<15} {'SHA-256 Checksum':<70} {'Upload Date'}")
    click.echo("-" * 130)
    for file in files:
        display_name = f"🔒 {file['filename']}" if file['is_encrypted'] else file['filename']
        click.echo(f"{display_name:<30} {file['size']:<15} {file['checksum']:<70} {file['upload_date']}")


@cli.command()
@click.argument('filename')
@click.option('--secret-key', help='The secret key for owner operations.')
@click.pass_context
def delete(ctx, filename, secret_key):
    """Deletes a file."""
    log = ctx.obj['logger']
    if not is_owner(secret_key):
        log.error("Invalid or missing secret key. You do not have permission to delete.")
        return

    conn = database.get_db_connection()
    file_meta = conn.execute('SELECT * FROM files WHERE filename = ?', (filename,)).fetchone()

    if not file_meta:
        log.error(f"File '{filename}' not found.")
        conn.close()
        return

    storage = LocalStorage()
    if storage.delete(filename):
        log.debug(f"Deleted file '{filename}' from storage.")
        conn.execute('DELETE FROM files WHERE filename = ?', (filename,))
        conn.commit()
        log.info(f"File '{filename}' deleted successfully.")
    else:
        log.warning(f"Error: File '{filename}' not found in storage, but existed in metadata. DB record removed.")
        conn.execute('DELETE FROM files WHERE filename = ?', (filename,))
        conn.commit()

    conn.close()


@cli.command()
@click.argument('filename')
@click.argument('new_file_path', type=click.Path(exists=True))
@click.option('--secret-key', help='The secret key for owner operations.')
@click.option('--encrypt', is_flag=True, help='Encrypt the updated file.')
@click.pass_context
def update(ctx, filename, new_file_path, secret_key, encrypt):
    """Updates a file with a new one."""
    log = ctx.obj['logger']
    if not is_owner(secret_key):
        log.error("Invalid or missing secret key. You do not have permission to update.")
        return

    conn = database.get_db_connection()
    file_meta = conn.execute('SELECT * FROM files WHERE filename = ?', (filename,)).fetchone()

    if not file_meta:
        log.error(f"File '{filename}' not found. Cannot update.")
        conn.close()
        return

    with open(new_file_path, 'rb') as f:
        original_data = f.read()

    file_data_to_upload = None
    if encrypt:
        log.info(f"Encrypting new version of '{filename}'...")
        encryption_key = encryption.derive_key(secret_key)
        file_data_to_upload = encryption.encrypt(original_data, encryption_key)
    else:
        file_data_to_upload = original_data

    new_size = len(file_data_to_upload)
    new_checksum = hashlib.sha256(file_data_to_upload).hexdigest()

    storage = LocalStorage()
    storage.save(filename, file_data_to_upload)
    log.debug(f"Replaced file '{filename}' in storage with content from '{new_file_path}'.")

    conn.execute(
        'UPDATE files SET size = ?, checksum = ?, upload_date = CURRENT_TIMESTAMP, is_encrypted = ? WHERE filename = ?',
        (new_size, new_checksum, encrypt, filename)
    )
    conn.commit()
    conn.close()
    log.debug(f"Updated metadata for '{filename}' in database.")

    log.info(f"File '{filename}' updated successfully with '{os.path.basename(new_file_path)}'.")
    click.echo(f"  New Size: {new_size} bytes (Encrypted: {encrypt})")
    click.echo(f"  New SHA-256 Checksum: {new_checksum}")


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

    # This query finds files that are associated with ALL of the provided tags.
    query = """
        SELECT f.filename, f.size, f.checksum, f.upload_date, f.is_encrypted
        FROM files f
        JOIN file_tags ft ON f.id = ft.file_id
        JOIN tags t ON ft.tag_id = t.id
        WHERE t.name IN ({})
        GROUP BY f.id
        HAVING COUNT(DISTINCT t.id) = ?
    """.format(','.join('?' for _ in tags))

    params = list(tags) + [len(tags)]

    results = conn.execute(query, params).fetchall()
    conn.close()

    if not results:
        click.echo("No files found matching all specified tags.")
        return

    log.info(f"Found {len(results)} matching file(s).")
    click.echo(f"{'Filename':<30} {'Size (bytes)':<15} {'SHA-256 Checksum':<70} {'Upload Date'}")
    click.echo("-" * 130)
    for file in results:
        display_name = f"🔒 {file['filename']}" if file['is_encrypted'] else file['filename']
        click.echo(f"{display_name:<30} {file['size']:<15} {file['checksum']:<70} {file['upload_date']}")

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

    tags_query = """
        SELECT t.name
        FROM tags t
        JOIN file_tags ft ON t.id = ft.tag_id
        WHERE ft.file_id = ?
        ORDER BY t.name
    """
    tags = conn.execute(tags_query, (file_record['id'],)).fetchall()
    conn.close()

    click.echo(f"--- Information for {filename} ---")
    click.echo(f"  Size: {file_record['size']} bytes")
    click.echo(f"  SHA-256 Checksum: {file_record['checksum']}")
    click.echo(f"  Upload Date: {file_record['upload_date']}")
    click.echo(f"  Encrypted: {'Yes' if file_record['is_encrypted'] else 'No'}")

    tag_names = [tag['name'] for tag in tags] if tags else ["None"]
    click.echo(f"  Tags: {', '.join(tag_names)}")


if __name__ == '__main__':
    cli()