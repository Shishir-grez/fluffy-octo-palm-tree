from flask import Flask, send_file, request, abort, Response
import os
import io
import hashlib
import datetime
from . import database
from . import logger
from .local_storage import LocalStorage

app = Flask(__name__)
log = logger.setup_logging()
storage = LocalStorage()

def run_server(port=8080):
    """Starts the Flask web server."""
    log.info(f"Starting public share server on http://localhost:{port}")
    app.run(host='0.0.0.0', port=port)

@app.route('/share/<string:token>', methods=['GET', 'POST'])
def handle_share(token):
    """
    Handles the downloading of a shared file.
    It validates the token, checks for expiration and password protection.
    """
    log.debug(f"Received request for share token: {token}")
    conn = database.get_db_connection()

    # Clean up expired shares first
    conn.execute("DELETE FROM shares WHERE expires_at IS NOT NULL AND expires_at < CURRENT_TIMESTAMP")
    conn.commit()

    share_record = conn.execute("SELECT * FROM shares WHERE token = ?", (token,)).fetchone()

    if not share_record:
        log.warning(f"Invalid or expired share token received: {token}")
        conn.close()
        return "Not Found: The requested link is invalid or has expired.", 404

    # --- Password Protection ---
    if share_record['password_hash']:
        if request.method == 'GET':
            # Render a simple password entry form
            return '''
                <form method="post">
                    <label for="password">Password:</label>
                    <input type="password" id="password" name="password" required>
                    <button type="submit">Submit</button>
                </form>
            ''', 200

        elif request.method == 'POST':
            password = request.form.get('password')
            if not password:
                return "Password is required.", 400

            submitted_hash = hashlib.sha256(password.encode()).hexdigest()
            if submitted_hash != share_record['password_hash']:
                log.warning(f"Incorrect password attempt for token: {token}")
                # Re-render form with an error message
                return '''
                    <p style="color:red;">Incorrect password. Please try again.</p>
                    <form method="post">
                        <label for="password">Password:</label>
                        <input type="password" id="password" name="password" required>
                        <button type="submit">Submit</button>
                    </form>
                ''', 401

    # --- Fetch and Serve the File ---
    file_version_id = share_record['file_version_id']
    version_record = conn.execute("SELECT * FROM file_versions WHERE id = ?", (file_version_id,)).fetchone()

    if not version_record:
        log.error(f"CRITICAL: Share token {token} points to a non-existent file version ID {file_version_id}.")
        conn.close()
        return "Internal Server Error: File record is missing.", 500

    conn.close()

    try:
        file_data = storage.load(version_record['storage_path'])
        if not file_data:
             log.error(f"CRITICAL: File data for storage path '{version_record['storage_path']}' is missing.")
             return "Internal Server Error: File data is missing.", 500

        # Note: This does not handle decryption. Shared files are sent as-is.
        # This is a potential future enhancement.

        # Get filename for the download
        file_header_record = database.get_db_connection().execute(
            "SELECT f.filename FROM files f JOIN file_versions fv ON f.id = fv.file_id WHERE fv.id = ?",
            (file_version_id,)
        ).fetchone()
        filename = os.path.basename(file_header_record['filename']) if file_header_record else 'downloaded_file'

        log.info(f"Serving file '{filename}' for token {token}")
        return send_file(
            io.BytesIO(file_data),
            as_attachment=True,
            download_name=filename
        )
    except Exception as e:
        log.error(f"Error serving file for token {token}: {e}")
        return "Internal Server Error.", 500