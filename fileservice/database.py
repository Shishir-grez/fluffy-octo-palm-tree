import sqlite3
import os
from . import config

DB_FILE_NAME = "files.db"
DB_PATH = os.path.join(config.CONFIG_DIR, DB_FILE_NAME)

def get_db_connection():
    """Establishes a connection to the SQLite database and enables foreign keys."""
    # Ensure the directory exists before connecting
    os.makedirs(config.CONFIG_DIR, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    """
    Initializes the database schema. This is a destructive operation
    and will reset the database if tables already exist.
    """
    conn = get_db_connection()
    cursor = conn.cursor()

    # Drop tables in reverse order of dependency to avoid foreign key constraint errors
    cursor.execute('DROP TABLE IF EXISTS file_tags')
    cursor.execute('DROP TABLE IF EXISTS tags')
    cursor.execute('DROP TABLE IF EXISTS uploaded_chunks')
    cursor.execute('DROP TABLE IF EXISTS uploads_in_progress')
    cursor.execute('DROP TABLE IF EXISTS shares')
    cursor.execute('DROP TABLE IF EXISTS file_versions')
    cursor.execute('DROP TABLE IF EXISTS files')
    cursor.execute('DROP TABLE IF EXISTS users')

    # Create 'users' table for multi-user support
    cursor.execute('''
        CREATE TABLE users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL UNIQUE,
            secret_key_hash TEXT NOT NULL
        )
    ''')

    # Create 'files' table to act as a header for a file's identity
    cursor.execute('''
        CREATE TABLE files (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            filename TEXT NOT NULL,
            user_id INTEGER NOT NULL,
            FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE,
            UNIQUE (user_id, filename)
        )
    ''')

    # Create 'file_versions' table to store metadata for each version
    cursor.execute('''
        CREATE TABLE file_versions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            file_id INTEGER NOT NULL,
            version_number INTEGER NOT NULL,
            storage_path TEXT NOT NULL UNIQUE,
            size INTEGER NOT NULL,
            checksum TEXT NOT NULL,
            is_encrypted BOOLEAN NOT NULL DEFAULT 0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (file_id) REFERENCES files (id) ON DELETE CASCADE,
            UNIQUE (file_id, version_number)
        )
    ''')

    # Create 'shares' table for managing shareable links
    cursor.execute('''
        CREATE TABLE shares (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            token TEXT NOT NULL UNIQUE,
            file_version_id INTEGER NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            expires_at TIMESTAMP,
            password_hash TEXT,
            FOREIGN KEY (file_version_id) REFERENCES file_versions (id) ON DELETE CASCADE
        )
    ''')
    # Add an index on the token for faster lookups
    cursor.execute('CREATE INDEX IF NOT EXISTS idx_shares_token ON shares (token)')

    # Create 'uploads_in_progress' table (no changes needed)
    cursor.execute('''
        CREATE TABLE uploads_in_progress (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            filename TEXT NOT NULL,
            total_size INTEGER NOT NULL,
            chunk_size INTEGER NOT NULL,
            upload_started_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')

    # Create 'uploaded_chunks' table (no changes needed)
    cursor.execute('''
        CREATE TABLE uploaded_chunks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            upload_id INTEGER NOT NULL,
            chunk_number INTEGER NOT NULL,
            checksum TEXT NOT NULL,
            FOREIGN KEY (upload_id) REFERENCES uploads_in_progress (id) ON DELETE CASCADE
        )
    ''')

    # Create 'tags' table (no changes needed)
    cursor.execute('''
        CREATE TABLE tags (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE
        )
    ''')

    # Create 'file_tags' join table (no changes needed)
    cursor.execute('''
        CREATE TABLE file_tags (
            file_id INTEGER NOT NULL,
            tag_id INTEGER NOT NULL,
            FOREIGN KEY (file_id) REFERENCES files (id) ON DELETE CASCADE,
            FOREIGN KEY (tag_id) REFERENCES tags (id) ON DELETE CASCADE,
            PRIMARY KEY (file_id, tag_id)
        )
    ''')

    conn.commit()
    conn.close()