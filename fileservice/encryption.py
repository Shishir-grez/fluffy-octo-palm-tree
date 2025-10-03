import os
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.backends import default_backend

# This salt should be constant for the application to ensure the same key is derived every time.
# In a real-world, multi-user system, you might store a unique salt per user.
SALT = b'your-static-salt-for-fileservice'
KEY_LENGTH = 32  # For AES-256
ITERATIONS = 100_000

def derive_key(secret_key: str) -> bytes:
    """Derives a 32-byte key from the user's secret key using PBKDF2."""
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=KEY_LENGTH,
        salt=SALT,
        iterations=ITERATIONS,
        backend=default_backend()
    )
    return kdf.derive(secret_key.encode())

def encrypt(data: bytes, key: bytes) -> bytes:
    """Encrypts data using AES-GCM and returns the ciphertext including the nonce."""
    aesgcm = AESGCM(key)
    nonce = os.urandom(12)  # GCM standard nonce size
    ciphertext = aesgcm.encrypt(nonce, data, None)
    return nonce + ciphertext

def decrypt(encrypted_data: bytes, key: bytes) -> bytes:
    """Decrypts data using AES-GCM, verifying its integrity."""
    if len(encrypted_data) < 12:
        raise ValueError("Invalid encrypted data: too short to contain a nonce.")

    nonce = encrypted_data[:12]
    ciphertext = encrypted_data[12:]

    aesgcm = AESGCM(key)
    try:
        plaintext = aesgcm.decrypt(nonce, ciphertext, None)
        return plaintext
    except Exception as e:
        # This can happen if the key is wrong or the data is tampered with.
        raise ValueError("Decryption failed. The data may be corrupt or the key is incorrect.") from e