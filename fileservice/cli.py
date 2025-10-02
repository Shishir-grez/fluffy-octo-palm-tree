import click
import getpass
import os
import hashlib
import logging
from tqdm import tqdm
from . import config
from . import database
from . import logger
from .local_storage import LocalStorage, UPLOADS_DIR


@click.group()
@click.pass_context
def cli(ctx):
    """A simple file uploading service."""
    ctx.ensure_object(dict)
    ctx.obj['logger'] = logger.setup_logging()


@cli.command()
@click.option('--key', help='The secret key to configure. If not provided, you will be prompted.')
@click.option('--log-level', type=click.Choice(['DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL'], case_sensitive=False), default='INFO', help='Set the logging level.')
@click.pass_context
def configure(ctx, key, log_level):
    """Configures the secret key and other settings for the service."""
    log = ctx.obj['logger']
    cfg = config.get_config()

    # Configure secret key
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

    # Configure logging
    if 'logging' not in cfg:
        cfg['logging'] = {}
    cfg['logging']['level'] = log_level
    log.info(f"Log level set to {log_level}.")

    config.save_config(cfg)

    # Initialize the database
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


@cli.command()
@click.argument('filepath', type=click.Path(exists=True))
@click.option('--secret-key', help='The secret key for owner operations.')
@click.option('--chunk-size', default=1024 * 1024, help='Chunk size in bytes for uploading large files (default: 1MB).')
@click.pass_context
def upload(ctx, filepath, secret_key, chunk_size):
    """
    Uploads a file with support for resumable, chunked transfers.
    """
    log = ctx.obj['logger']
    if not is_owner(secret_key):
        log.error("Invalid or missing secret key. You do not have permission to upload.")
        return

    filename = os.path.basename(filepath)
    total_size = os.path.getsize(filepath)
    storage = LocalStorage()
    conn = database.get_db_connection()
    cursor = conn.cursor()

    # 1. Check if the file is already fully uploaded
    existing_file = cursor.execute('SELECT * FROM files WHERE filename = ?', (filename,)).fetchone()
    if existing_file:
        log.warning(f"File '{filename}' already exists and is fully uploaded. Use 'update' to replace it.")
        conn.close()
        return

    # 2. Check for an incomplete upload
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

    # 3. Calculate chunks and upload missing ones
    num_chunks = (total_size + chunk_size - 1) // chunk_size

    try:
        with open(filepath, 'rb') as f:
            with tqdm(total=num_chunks, initial=len(existing_chunks), unit='chunk', desc=f"Uploading {filename}") as pbar:
                for i in range(num_chunks):
                    if i in existing_chunks:
                        continue

                    f.seek(i * chunk_size)
                    chunk_data = f.read(chunk_size)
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

        final_checksum = hashlib.sha256()
        with open(os.path.join(UPLOADS_DIR, filename), 'rb') as final_f:
            while True:
                data = final_f.read(65536)
                if not data:
                    break
                final_checksum.update(data)
        final_checksum_hex = final_checksum.hexdigest()

        cursor.execute(
            'INSERT INTO files (filename, size, checksum) VALUES (?, ?, ?)',
            (filename, total_size, final_checksum_hex)
        )

        cursor.execute('DELETE FROM uploaded_chunks WHERE upload_id = ?', (upload_id,))
        cursor.execute('DELETE FROM uploads_in_progress WHERE id = ?', (upload_id,))
        conn.commit()

        log.info(f"File '{filename}' finalized and ready for download.")
        click.echo(f"Upload complete for {filename}.")
        click.echo(f"  Final Size: {total_size} bytes")
        click.echo(f"  Final SHA-256 Checksum: {final_checksum_hex}")

    except Exception as e:
        log.error(f"An error occurred during upload: {e}")
        conn.rollback()
    finally:
        conn.close()


@cli.command()
@click.argument('filename')
@click.option('--output', help="The path to save the downloaded file.")
@click.pass_context
def download(ctx, filename, output):
    """Downloads a file."""
    log = ctx.obj['logger']
    conn = database.get_db_connection()

    # Check for a completed file first
    file_meta = conn.execute('SELECT * FROM files WHERE filename = ?', (filename,)).fetchone()

    if not file_meta:
        # If not found, check if it's currently being uploaded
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

    save_path = output if output else filename
    with open(save_path, 'wb') as f:
        f.write(file_data)

    log.info(f"File '{filename}' downloaded successfully to '{save_path}'.")
    log.info(f"Checksum verified: {downloaded_checksum}")


@cli.command(name='list')
@click.pass_context
def list_files(ctx):
    """Lists all available files."""
    log = ctx.obj['logger']
    log.debug("Fetching file list from database.")
    conn = database.get_db_connection()
    files = conn.execute('SELECT filename, size, checksum, upload_date FROM files').fetchall()
    conn.close()

    if not files:
        click.echo("No files have been uploaded yet.")
        return

    log.info(f"Found {len(files)} file(s).")
    click.echo(f"{'Filename':<30} {'Size (bytes)':<15} {'SHA-256 Checksum':<70} {'Upload Date'}")
    click.echo("-" * 130)
    for file in files:
        click.echo(f"{file['filename']:<30} {file['size']:<15} {file['checksum']:<70} {file['upload_date']}")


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
@click.pass_context
def update(ctx, filename, new_file_path, secret_key):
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
        new_file_data = f.read()

    new_file_size = os.path.getsize(new_file_path)
    new_checksum = hashlib.sha256(new_file_data).hexdigest()

    storage = LocalStorage()
    storage.save(filename, new_file_data)
    log.debug(f"Replaced file '{filename}' in storage with content from '{new_file_path}'.")

    conn.execute(
        'UPDATE files SET size = ?, checksum = ?, upload_date = CURRENT_TIMESTAMP WHERE filename = ?',
        (new_file_size, new_checksum, filename)
    )
    conn.commit()
    conn.close()
    log.debug(f"Updated metadata for '{filename}' in database.")

    log.info(f"File '{filename}' updated successfully with '{os.path.basename(new_file_path)}'.")
    click.echo(f"  New Size: {new_file_size} bytes")
    click.echo(f"  New SHA-256 Checksum: {new_checksum}")


if __name__ == '__main__':
    cli()