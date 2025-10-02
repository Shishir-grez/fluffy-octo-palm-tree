import logging
import os
from . import config

LOG_FILE_NAME = "app.log"

def setup_logging():
    """Sets up the application logger."""
    cfg = config.get_config()
    log_level_str = cfg.get('logging', 'level', fallback='INFO').upper()
    log_level = getattr(logging, log_level_str, logging.INFO)

    log_file_path = os.path.join(config.CONFIG_DIR, LOG_FILE_NAME)

    # Make sure the directory exists
    os.makedirs(config.CONFIG_DIR, exist_ok=True)

    # Configure root logger
    logging.basicConfig(
        level=log_level,
        format='%(asctime)s - %(levelname)s - %(name)s - %(message)s',
        handlers=[
            logging.FileHandler(log_file_path),
            logging.StreamHandler() # Also log to console
        ]
    )

    # Get a logger for the application
    logger = logging.getLogger('fileservice')
    return logger