import click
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

def _process_file_data(log, filepath, secret_key, limit_str, encrypt):
    """
    Helper function to prepare file data for upload.
    Returns a tuple (data_or_stream, is_stream).
    If encrypt is True, it returns (encrypted_bytes, False).
    If encrypt is False, it returns (throttled_stream, True).
    """
    try:
        limit_bps = throttler.parse_speed_limit(limit_str)
    except ValueError as e:
        log.error(e)
        return None, False

    f = open(filepath, 'rb')
    throttled_stream = throttler.ThrottledReader(f, limit_bps)
    if limit_bps > 0:
        log.info(f"Reading file with a speed limit of {limit_str}...")

    if encrypt:
        # Encryption currently requires reading the whole file into memory.
        log.info(f"Encrypting file '{os.path.basename(filepath)}'...")
        original_data = throttled_stream.read()
        f.close()
        encryption_key = encryption.derive_key(secret_key)
        return encryption.encrypt(original_data, encryption_key), False
    else:
        # Return the stream directly. The caller is responsible for closing the file (via the stream).
        # We need to make sure the file isn't closed prematurely.
        # But wait, ThrottledReader wraps f. If we return ThrottledReader, we should rely on caller to close it?
        # Or we rely on garbage collection? Better be explicit.
        # Ideally ThrottledReader should support context manager or close().
        # ThrottledReader doesn't implement close(), but it proxies attrs. So f.close() works.
        return throttled_stream, True

class HashingStreamReader:
    """Wrapper to calculate checksum while reading stream."""
    def __init__(self, stream):
        self._stream = stream
        self._hasher = hashlib.sha256()
        self._size = 0

    def read(self, size=-1):
        data = self._stream.read(size)
        if data:
            self._hasher.update(data)
            self._size += len(data)
        return data

    def get_checksum(self):
        return self._hasher.hexdigest()

    def get_size(self):
        return self._size

    def close(self):
        if hasattr(self._stream, 'close'):
            self._stream.close()

def _list_files_logic(log, user_id, username, path):
    """Core logic to list files for a given user and path."""
    log.debug(f"Listing contents of path: '{path}' for user {user_id}")
    conn = database.get_db_connection()

    try:
        if path and not path.endswith('/'):
            path += '/'

        all_files_in_path_query = "SELECT filename FROM files WHERE filename LIKE ? AND user_id = ?"
        params = (f"{path}%", user_id)
        all_files_in_path = conn.execute(all_files_in_path_query, params).fetchall()

        if not all_files_in_path and path:
            log.error(f"Directory '{path}' not found or is empty for user '{username}'.")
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
                 click.echo(f"No files have been uploaded for user '{username}'.")
            return

        for child in sorted(list(direct_children)):
            child_full_path = path + child
            is_dir_query = conn.execute("SELECT 1 FROM files WHERE filename LIKE ? AND user_id = ? LIMIT 1", (f"{child_full_path}/%", user_id)).fetchone()

            if is_dir_query:
                click.echo(f"drwxr-xr-x {'':<10} {child}/")
            else:
                file_info_query = """
                    SELECT v.size, v.is_encrypted FROM file_versions v
                    JOIN files f ON f.id = v.file_id
                    WHERE f.filename = ? AND f.user_id = ? ORDER BY v.version_number DESC LIMIT 1
                """
                file_info = conn.execute(file_info_query, (child_full_path, user_id)).fetchone()
                if file_info:
                    encrypted_icon = "🔒" if file_info['is_encrypted'] else " "
                    click.echo(f"-rw-r--r-- {file_info['size']:>10}B {encrypted_icon} {child}")
    finally:
        if conn:
            conn.close()


# --- Shareable Links Logic ---

def _create_share_link_logic(log, user_id, username, filename, password, expires_str):
    """Core logic to create a new shareable link for a file."""
    import secrets
    import datetime

    conn = database.get_db_connection()
    try:
        cursor = conn.cursor()
        file_record = cursor.execute(
            "SELECT id FROM files WHERE filename = ? AND user_id = ?",
            (filename, user_id)
        ).fetchone()

        if not file_record:
            log.error(f"File '{filename}' not found for user '{username}'.")
            return

        latest_version = cursor.execute(
            "SELECT id FROM file_versions WHERE file_id = ? ORDER BY version_number DESC LIMIT 1",
            (file_record['id'],)
        ).fetchone()

        if not latest_version:
            log.error(f"No versions found for file '{filename}' to share.")
            return

        file_version_id = latest_version['id']
        token = secrets.token_urlsafe(32)
        password_hash = hashlib.sha256(password.encode()).hexdigest() if password else None
        expires_at = None
        if expires_str:
            try:
                # Expects a format like "7d", "24h", "60m"
                value = int(expires_str[:-1])
                unit = expires_str[-1].lower()
                if unit == 'd':
                    delta = datetime.timedelta(days=value)
                elif unit == 'h':
                    delta = datetime.timedelta(hours=value)
                elif unit == 'm':
                    delta = datetime.timedelta(minutes=value)
                else:
                    raise ValueError("Invalid time unit. Use 'd' for days, 'h' for hours, 'm' for minutes.")
                expires_at = datetime.datetime.now() + delta
            except (ValueError, TypeError) as e:
                log.error(f"Invalid expiration format '{expires_str}': {e}")
                return

        cursor.execute(
            "INSERT INTO shares (token, file_version_id, password_hash, expires_at) VALUES (?, ?, ?, ?)",
            (token, file_version_id, password_hash, expires_at)
        )
        conn.commit()

        # This URL is a placeholder; the actual server isn't running yet.
        # The port will need to be configurable.
        share_url = f"http://localhost:8080/share/{token}"
        log.info(f"Created share link for '{filename}': {share_url}")
        click.echo(f"Successfully created share link for '{filename}':")
        click.echo(share_url)
        if password:
            click.echo("This link is password protected.")
        if expires_at:
            click.echo(f"This link will expire on {expires_at.strftime('%Y-%m-%d %H:%M:%S')}.")

    except Exception as e:
        log.error(f"Failed to create share link: {e}")
        conn.rollback()
    finally:
        if conn:
            conn.close()

def _list_shares_logic(log, user_id, username):
    """Core logic to list all active share links for a user."""
    conn = database.get_db_connection()
    try:
        query = """
            SELECT s.token, f.filename, s.created_at, s.expires_at, s.password_hash
            FROM shares s
            JOIN file_versions fv ON s.file_version_id = fv.id
            JOIN files f ON fv.file_id = f.id
            WHERE f.user_id = ?
            ORDER BY s.created_at DESC
        """
        shares = conn.execute(query, (user_id,)).fetchall()

        if not shares:
            click.echo(f"No active share links found for user '{username}'.")
            return

        click.echo(f"--- Active Share Links for {username} ---")
        click.echo(f"{'Token':<35} {'Filename':<30} {'Expires':<20} {'Password Protected'}")
        click.echo("-" * 105)
        for share in shares:
            expires_str = share['expires_at'] if share['expires_at'] else "Never"
            password_str = "Yes" if share['password_hash'] else "No"
            click.echo(f"{share['token']:<35} {share['filename']:<30} {expires_str:<20} {password_str}")

    except Exception as e:
        log.error(f"Failed to list share links: {e}")
    finally:
        if conn:
            conn.close()

def _revoke_share_link_logic(log, user_id, username, token):
    """Core logic to revoke (delete) a shareable link."""
    conn = database.get_db_connection()
    try:
        # First, verify the share belongs to the user trying to revoke it.
        share_check_query = """
            SELECT s.id FROM shares s
            JOIN file_versions fv ON s.file_version_id = fv.id
            JOIN files f ON fv.file_id = f.id
            WHERE s.token = ? AND f.user_id = ?
        """
        share_to_revoke = conn.execute(share_check_query, (token, user_id)).fetchone()

        if not share_to_revoke:
            log.error(f"Share link with token '{token}' not found or you don't have permission to revoke it.")
            return

        conn.execute("DELETE FROM shares WHERE id = ?", (share_to_revoke['id'],))
        conn.commit()

        log.info(f"Successfully revoked share link with token '{token}'.")
        click.echo(f"Share link with token '{token}' has been revoked.")

    except Exception as e:
        log.error(f"Failed to revoke share link: {e}")
        conn.rollback()
    finally:
        if conn:
            conn.close()

def _perform_upload(log, local_path, remote_filename, secret_key, encrypt, tags, limit, user_id):
    """Helper function to perform the upload of a single file."""
    storage = LocalStorage()
    conn = database.get_db_connection()
    cursor = conn.cursor()

    try:
        existing_file = cursor.execute('SELECT * FROM files WHERE filename = ? AND user_id = ?', (remote_filename, user_id)).fetchone()
        if existing_file:
            log.warning(f"File '{remote_filename}' already exists. Use 'update' to create a new version.")
            return

        cfg = config.get_config()
        limit_str = limit or cfg.get('transfer', 'default_limit', fallback=None)

        file_data, is_stream = _process_file_data(log, local_path, secret_key, limit_str, encrypt)
        if file_data is None: return

        if is_stream:
            # Unencrypted: Stream upload
            hashing_stream = HashingStreamReader(file_data)
            try:
                storage_path = storage.save_from_stream(hashing_stream)
                final_checksum = hashing_stream.get_checksum()
                total_size = hashing_stream.get_size()
            finally:
                hashing_stream.close()
        else:
            # Encrypted: Bytes upload
            storage_path = storage.save(file_data)
            final_checksum = hashlib.sha256(file_data).hexdigest()
            total_size = len(file_data)

        cursor.execute('INSERT INTO files (filename, user_id) VALUES (?, ?)', (remote_filename, user_id))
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

def _update_logic(log, user_id, username, filename, new_filepath, secret_key, encrypt, limit):
    """Core logic to upload a new version of an existing file."""
    storage = LocalStorage()
    conn = database.get_db_connection()
    try:
        cursor = conn.cursor()

        dir_check_query = "SELECT 1 FROM files WHERE filename LIKE ? AND user_id = ? LIMIT 1"
        is_dir = conn.execute(dir_check_query, (f"{filename}/%", user_id)).fetchone()
        if is_dir:
            log.error(f"The path '{filename}' corresponds to a directory. The 'update' command can only be used on individual files.")
            return

        file_record = cursor.execute('SELECT id FROM files WHERE filename = ? AND user_id = ?', (filename, user_id)).fetchone()
        if not file_record:
            log.error(f"File '{filename}' not found for user '{username}'. Use 'upload' to create it first.")
            return
        file_id = file_record['id']

        latest_version_record = cursor.execute('SELECT MAX(version_number) as max_version FROM file_versions WHERE file_id = ?', (file_id,)).fetchone()
        new_version_number = (latest_version_record['max_version'] or 0) + 1

        cfg = config.get_config()
        limit_str = limit or cfg.get('transfer', 'default_limit', fallback=None)

        file_data, is_stream = _process_file_data(log, new_filepath, secret_key, limit_str, encrypt)
        if file_data is None: raise Exception("File processing failed.")

        if is_stream:
            # Unencrypted: Stream upload
            hashing_stream = HashingStreamReader(file_data)
            try:
                storage_path = storage.save_from_stream(hashing_stream)
                final_checksum = hashing_stream.get_checksum()
                total_size = hashing_stream.get_size()
            finally:
                hashing_stream.close()
        else:
            # Encrypted: Bytes upload
            storage_path = storage.save(file_data)
            final_checksum = hashlib.sha256(file_data).hexdigest()
            total_size = len(file_data)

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
        if conn:
            conn.close()

def _delete_logic(log, user_id, username, remote_path):
    """Core logic for deleting files, without confirmation."""
    conn = database.get_db_connection()
    cursor = conn.cursor()
    storage = LocalStorage()

    try:
        search_path = remote_path.rstrip('/')
        dir_search_pattern = f"{search_path}/%"

        files_to_delete = conn.execute(
            "SELECT id, filename FROM files WHERE (filename = ? OR filename LIKE ?) AND user_id = ?",
            (search_path, dir_search_pattern, user_id)
        ).fetchall()

        if not files_to_delete:
            click.echo(f"No file or directory found at path '{remote_path}' for user '{username}'.")
            log.error(f"No file or directory found at path '{remote_path}' for user '{username}'.")
            return

        log.warning(f"You are about to delete {len(files_to_delete)} file(s) and all their versions from '{remote_path}'.")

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
        if conn:
            conn.close()

def _perform_download(log, filename, output_path, secret_key, limit, version, user_id):
    """Helper function to download a single file."""
    conn = database.get_db_connection()

    file_record = conn.execute('SELECT id FROM files WHERE filename = ? AND user_id = ?', (filename, user_id)).fetchone()
    if not file_record:
        log.error(f"File '{filename}' not found for this user.")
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

    # Checksum verification (still need to read whole file or stream it?)
    # If we stream, we should probably verify checksum as we go or at the end.
    # But if we stream directly to output, and checksum fails at the end, we left a corrupt file.
    # Typically, you download to temp file, verify, then move.
    # For now, let's keep it simple: stream and verify on the fly?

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

    try:
        if version_record['is_encrypted']:
             # Encrypted: Load all, decrypt, write (Throttle handled inside download loop if we implemented it,
             # but here current logic loads all).
             # To improve this, we would need to fix encryption to support streams.
             # For now, we stick to memory for encrypted files as per plan.
             file_data = storage.load(version_record['storage_path'])
             if not file_data:
                log.error(f"Error: File version data for '{filename}' is missing.")
                conn.close()
                return False

             downloaded_checksum = hashlib.sha256(file_data).hexdigest()
             if downloaded_checksum != version_record['checksum']:
                 log.error(f"Error: Checksum mismatch. The file may be corrupt.")
                 conn.close()
                 return False

             if not secret_key:
                 log.error(f"File '{filename}' is encrypted. Please provide --secret-key.")
                 conn.close()
                 return False

             try:
                 encryption_key = encryption.derive_key(secret_key)
                 decrypted_data = encryption.decrypt(file_data, encryption_key)
             except ValueError as e:
                 log.error(f"Decryption failed: {e}")
                 conn.close()
                 return False

             with open(output_path, 'wb') as f:
                 data_stream = io.BytesIO(decrypted_data)
                 throttled_stream = throttler.ThrottledReader(data_stream, limit_bps)
                 with tqdm(total=len(decrypted_data), unit='B', unit_scale=True, desc=f"Downloading {filename} v{version_record['version_number']}") as pbar:
                    while True:
                        chunk = throttled_stream.read(4096)
                        if not chunk: break
                        f.write(chunk)
                        pbar.update(len(chunk))

        else:
             # Unencrypted: Stream from storage
             file_stream = storage.load_stream(version_record['storage_path'])
             if not file_stream:
                 log.error(f"Error: File version data for '{filename}' is missing.")
                 conn.close()
                 return False

             try:
                 throttled_stream = throttler.ThrottledReader(file_stream, limit_bps)
                 hasher = hashlib.sha256()

                 # We can't know the exact size if we just have a stream (unless we trust DB size)
                 total_size = version_record['size']

                 with open(output_path, 'wb') as f, tqdm(total=total_size, unit='B', unit_scale=True, desc=f"Downloading {filename} v{version_record['version_number']}") as pbar:
                     while True:
                         chunk = throttled_stream.read(4096)
                         if not chunk:
                             break
                         hasher.update(chunk)
                         f.write(chunk)
                         pbar.update(len(chunk))

                 if hasher.hexdigest() != version_record['checksum']:
                     log.error("Error: Checksum mismatch. The downloaded file may be corrupt.")
                     # Should we delete the potentially corrupt file? Yes.
                     os.remove(output_path)
                     conn.close()
                     return False

             finally:
                 file_stream.close()

    except Exception as e:
        log.error(f"Error downloading file: {e}")
        conn.close()
        if os.path.exists(output_path):
            os.remove(output_path)
        return False

    click.echo(f"File '{filename}' (Version {version_record['version_number']}) downloaded successfully to '{output_path}'.")
    log.info(f"File '{filename}' (Version {version_record['version_number']}) downloaded successfully to '{output_path}'.")
    conn.close()
    return True

def _manage_tags(log, user_id, username, filename, tags_str, action):
    """Helper function to add or remove tags."""
    conn = database.get_db_connection()
    cursor = conn.cursor()

    file_record = cursor.execute('SELECT id FROM files WHERE filename = ? AND user_id = ?', (filename, user_id)).fetchone()
    if not file_record:
        log.error(f"File '{filename}' not found for user '{username}'.")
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

def _search_logic(log, user_id, username, tags):
    """Core logic to search for files by tags."""
    if not tags:
        log.warning("No tags provided for search.")
        return

    log.info(f"Searching for files with all of the following tags: {tags} for user '{username}'")
    conn = database.get_db_connection()
    try:
        query = """
            SELECT f.filename, v.size, v.checksum, v.created_at, v.is_encrypted
            FROM files f
            JOIN file_versions v ON f.id = v.file_id
            WHERE v.id = (SELECT id FROM file_versions WHERE file_id = f.id ORDER BY version_number DESC LIMIT 1)
            AND f.user_id = ?
            AND f.id IN (
                SELECT file_id
                FROM file_tags
                JOIN tags ON tags.id = file_tags.tag_id
                WHERE tags.name IN ({})
                GROUP BY file_id
                HAVING COUNT(DISTINCT tags.id) = ?
            )
        """.format(','.join('?' for _ in tags))

        params = [user_id] + list(tags) + [len(tags)]

        results = conn.execute(query, params).fetchall()

        if not results:
            click.echo("No files found matching all specified tags.")
            return

        log.info(f"Found {len(results)} matching file(s).")
        click.echo(f"{'Filename':<30} {'Size (bytes)':<15} {'Encrypted':<10} {'SHA-256 Checksum':<70} {'Latest Version Date'}")
        click.echo("-" * 135)
        for file in results:
            encrypted_icon = "🔒" if file['is_encrypted'] else ""
            click.echo(f"{file['filename']:<30} {file['size']:<15} {encrypted_icon:<10} {file['checksum']:<70} {file['created_at']}")
    finally:
        if conn:
            conn.close()

def _info_logic(log, user_id, username, filename):
    """Core logic to display detailed information about a single file."""
    conn = database.get_db_connection()
    try:
        file_record = conn.execute('SELECT * FROM files WHERE filename = ? AND user_id = ?', (filename, user_id)).fetchone()

        if not file_record:
            log.error(f"File '{filename}' not found for user '{username}'.")
            return
        file_id = file_record['id']

        latest_version = conn.execute('SELECT * FROM file_versions WHERE file_id = ? ORDER BY version_number DESC LIMIT 1', (file_id,)).fetchone()
        version_count = conn.execute('SELECT COUNT(*) as count FROM file_versions WHERE file_id = ?', (file_id,)).fetchone()['count']

        tags_query = """
            SELECT t.name FROM tags t JOIN file_tags ft ON t.id = ft.tag_id WHERE ft.file_id = ? ORDER BY t.name
        """
        tags = conn.execute(tags_query, (file_id,)).fetchall()

        click.echo(f"--- Information for {filename} ---")
        click.echo(f"  Latest Version: {latest_version['version_number']} (of {version_count} total)")
        click.echo(f"  Size: {latest_version['size']} bytes")
        click.echo(f"  SHA-256 Checksum: {latest_version['checksum']}")
        click.echo(f"  Last Modified: {latest_version['created_at']}")
        click.echo(f"  Encrypted: {'Yes' if latest_version['is_encrypted'] else 'No'}")

        tag_names = [tag['name'] for tag in tags] if tags else ["None"]
        click.echo(f"  Tags: {', '.join(tag_names)}")
    finally:
        if conn:
            conn.close()

def _versions_logic(log, user_id, username, filename):
    """Core logic to list all available versions of a file."""
    conn = database.get_db_connection()
    try:
        file_record = conn.execute('SELECT id FROM files WHERE filename = ? AND user_id = ?', (filename, user_id)).fetchone()
        if not file_record:
            log.error(f"File '{filename}' not found for user '{username}'.")
            return

        versions_query = """
            SELECT version_number, size, checksum, created_at, is_encrypted
            FROM file_versions
            WHERE file_id = ?
            ORDER BY version_number DESC
        """
        versions = conn.execute(versions_query, (file_record['id'],)).fetchall()

        if not versions:
            click.echo(f"No versions found for '{filename}'.")
            return

        click.echo(f"--- Versions for {filename} ---")
        click.echo(f"{'Version':<10} {'Size (bytes)':<15} {'Encrypted':<10} {'Checksum':<70} {'Creation Date'}")
        click.echo("-" * 120)
        for v in versions:
            encrypted_icon = "🔒" if v['is_encrypted'] else ""
            click.echo(f"{v['version_number']:<10} {v['size']:<15} {encrypted_icon:<10} {v['checksum']:<70} {v['created_at']}")
    finally:
        if conn:
            conn.close()
