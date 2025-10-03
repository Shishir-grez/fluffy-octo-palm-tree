import sqlite3
import os
from . import config

DB_FILE_NAME = "files.db"
DB_PATH = os.path.join(config.CONFIG_DIR, DB_FILE_NAME)

def get_db_connection():
    """Establishes a connection to the SQLite database."""
    # Ensure the directory exists before connecting
    os.makedirs(config.CONFIG_DIR, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    """Initializes the database schema, creating tables if they don't exist."""
    conn = get_db_connection()
    cursor = conn.cursor()

    # Create 'files' table for completed uploads
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS files (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            filename TEXT NOT NULL UNIQUE,
            size INTEGER NOT NULL,
            checksum TEXT NOT NULL,
            upload_date TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')

    # Add 'is_encrypted' column to the 'files' table if it doesn't already exist.
    try:
        cursor.execute('ALTER TABLE files ADD COLUMN is_encrypted BOOLEAN NOT NULL DEFAULT 0')
    except sqlite3.OperationalError:
        # This error occurs if the column already exists, which is fine.
        pass

    # Create 'uploads_in_progress' table for partial uploads
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS uploads_in_progress (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            filename TEXT NOT NULL,
            total_size INTEGER NOT NULL,
            chunk_size INTEGER NOT NULL,
            upload_started_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')

    # Create 'uploaded_chunks' table to track individual chunks
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS uploaded_chunks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            upload_id INTEGER NOT NULL,
            chunk_number INTEGER NOT NULL,
            checksum TEXT NOT NULL,
            FOREIGN KEY (upload_id) REFERENCES uploads_in_progress (id) ON DELETE CASCADE
        )
    ''')

    # Create 'tags' table
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS tags (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE
        )
    ''')

    # Create 'file_tags' join table
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS file_tags (
            file_id INTEGER NOT NULL,
            tag_id INTEGER NOT NULL,
            FOREIGN KEY (file_id) REFERENCES files (id) ON DELETE CASCADE,
            FOREIGN KEY (tag_id) REFERENCES tags (id) ON DELETE CASCADE,
            PRIMARY KEY (file_id, tag_id)
        )
    ''')

    conn.commit()
    conn.close()