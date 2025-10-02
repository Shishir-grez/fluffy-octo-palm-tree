import configparser
import os
import hashlib

CONFIG_DIR = os.path.expanduser("~/.fileservice")
CONFIG_FILE = os.path.join(CONFIG_DIR, "config")

def get_config():
    """Reads the configuration file."""
    config = configparser.ConfigParser()
    if os.path.exists(CONFIG_FILE):
        config.read(CONFIG_FILE)
    return config

def save_config(config):
    """Saves the configuration to the file."""
    os.makedirs(CONFIG_DIR, exist_ok=True)
    with open(CONFIG_FILE, 'w') as configfile:
        config.write(configfile)

def hash_key(key):
    """Hashes the secret key for storage."""
    return hashlib.sha256(key.encode()).hexdigest()