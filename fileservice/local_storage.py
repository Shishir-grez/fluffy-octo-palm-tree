import os
import shutil
import logging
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

    def assemble_chunks(self, upload_id, num_chunks, final_filename):
        """Assembles all chunks into a final file."""
        chunk_dir = self.get_chunk_dir(upload_id)
        final_filepath = os.path.join(UPLOADS_DIR, final_filename)
        log.debug(f"Assembling chunks for upload {upload_id}. Chunk dir: '{os.path.abspath(chunk_dir)}', Final file: '{os.path.abspath(final_filepath)}'")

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
        return final_filepath

    def cleanup_incomplete_upload(self, upload_id):
        """Removes the temporary directory for an incomplete upload."""
        chunk_dir = self.get_chunk_dir(upload_id)
        log.debug(f"Cleaning up incomplete upload {upload_id}. Removing directory '{os.path.abspath(chunk_dir)}'")
        if os.path.exists(chunk_dir):
            shutil.rmtree(chunk_dir)

    def save(self, filename, data):
        """Saves data to a file in the uploads directory."""
        filepath = os.path.join(UPLOADS_DIR, filename)
        with open(filepath, 'wb') as f:
            f.write(data)
        return filepath

    def load(self, filename):
        """Loads data from a file in the uploads directory."""
        filepath = os.path.join(UPLOADS_DIR, filename)
        if not os.path.exists(filepath):
            return None
        with open(filepath, 'rb') as f:
            return f.read()

    def delete(self, filename):
        """Deletes a file from the uploads directory."""
        filepath = os.path.join(UPLOADS_DIR, filename)
        if os.path.exists(filepath):
            os.remove(filepath)
            return True
        return False