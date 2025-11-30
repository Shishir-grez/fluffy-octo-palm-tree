import os
import shutil
import logging
import uuid
from .storage import Storage

UPLOADS_DIR = "uploads"
CHUNKS_DIR = os.path.join(UPLOADS_DIR, "chunks")

log = logging.getLogger(__name__)

class LocalStorage(Storage):
    def __init__(self):
        os.makedirs(UPLOADS_DIR, exist_ok=True)
        os.makedirs(CHUNKS_DIR, exist_ok=True)
        log.debug(f"Initialized LocalStorage. Uploads dir: '{os.path.abspath(UPLOADS_DIR)}', Chunks dir: '{os.path.abspath(CHUNKS_DIR)}'")

    def get_chunk_dir(self, upload_id):
        """Returns the path to the directory for a specific upload's chunks."""
        return os.path.join(CHUNKS_DIR, str(upload_id))

    def save_chunk(self, upload_id, chunk_number, data):
        """Saves a single chunk of data."""
        chunk_dir = self.get_chunk_dir(upload_id)
        os.makedirs(chunk_dir, exist_ok=True)
        chunk_path = os.path.join(chunk_dir, f"chunk_{chunk_number}")
        log.debug(f"Saving chunk {chunk_number} for upload {upload_id} to '{os.path.abspath(chunk_path)}'")
        with open(chunk_path, 'wb') as f:
            f.write(data)
        return chunk_path

    def assemble_chunks(self, upload_id, num_chunks):
        """Assembles all chunks into a final file with a unique storage path."""
        chunk_dir = self.get_chunk_dir(upload_id)

        # Generate a unique path for the final file to avoid collisions
        storage_filename = str(uuid.uuid4())
        final_filepath = os.path.join(UPLOADS_DIR, storage_filename)

        log.debug(f"Assembling chunks for upload {upload_id}. Chunk dir: '{os.path.abspath(chunk_dir)}', Final storage file: '{os.path.abspath(final_filepath)}'")

        with open(final_filepath, 'wb') as final_file:
            for i in range(num_chunks):
                chunk_path = os.path.join(chunk_dir, f"chunk_{i}")
                if not os.path.exists(chunk_path):
                    log.error(f"Missing chunk {i} for upload {upload_id} at path '{os.path.abspath(chunk_path)}'")
                    raise FileNotFoundError(f"Missing chunk {i} for upload {upload_id}")
                with open(chunk_path, 'rb') as chunk_file:
                    final_file.write(chunk_file.read())

        log.info(f"Successfully assembled {num_chunks} chunks into '{os.path.abspath(final_filepath)}'.")

        # Clean up the temporary chunk directory
        log.debug(f"Cleaning up temporary chunk directory: '{os.path.abspath(chunk_dir)}'")
        shutil.rmtree(chunk_dir)
        log.debug(f"Successfully removed '{os.path.abspath(chunk_dir)}'.")

        return storage_filename # Return the unique name, not the full path

    def cleanup_incomplete_upload(self, upload_id):
        """Removes the temporary directory for an incomplete upload."""
        chunk_dir = self.get_chunk_dir(upload_id)
        log.debug(f"Cleaning up incomplete upload {upload_id}. Removing directory '{os.path.abspath(chunk_dir)}'")
        if os.path.exists(chunk_dir):
            shutil.rmtree(chunk_dir)

    def save(self, data):
        """Saves data to a file with a unique name in the uploads directory."""
        storage_filename = str(uuid.uuid4())
        filepath = os.path.join(UPLOADS_DIR, storage_filename)
        with open(filepath, 'wb') as f:
            f.write(data)
        return storage_filename

    def save_from_stream(self, stream):
        """Saves data from a file-like object to a file with a unique name."""
        storage_filename = str(uuid.uuid4())
        filepath = os.path.join(UPLOADS_DIR, storage_filename)
        with open(filepath, 'wb') as f:
            shutil.copyfileobj(stream, f)
        return storage_filename

    def load(self, storage_path: str):
        """Loads data from a file in the uploads directory given its unique storage path."""
        filepath = os.path.join(UPLOADS_DIR, storage_path)
        if not os.path.exists(filepath):
            return None
        with open(filepath, 'rb') as f:
            return f.read()

    def load_stream(self, storage_path: str):
        """Returns a file-like object for reading the file given its unique storage path."""
        filepath = os.path.join(UPLOADS_DIR, storage_path)
        if not os.path.exists(filepath):
            return None
        return open(filepath, 'rb')

    def delete(self, storage_path: str):
        """Deletes a file from the uploads directory given its unique storage path."""
        filepath = os.path.join(UPLOADS_DIR, storage_path)
        if os.path.exists(filepath):
            os.remove(filepath)
            return True
        return False
