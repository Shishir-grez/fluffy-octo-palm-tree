# Python File Service CLI

This is a command-line interface (CLI) for a simple file uploading and sharing service, built with Python and `click`.

## Features

- **Secure Owner Operations**: Upload, update, and delete operations are protected by a secret key.
- **Public Downloads**: Anyone can list and download files.
- **File Integrity**: All files are stored with a SHA-256 checksum to ensure integrity upon download.
- **Extendable Storage**: The service is built with a storage abstraction, making it easy to add cloud storage backends like AWS S3 in the future.
- **Resumable Uploads**: Large files are uploaded in chunks. If an upload is interrupted, it can be automatically resumed.
- **Structured Logging**: All operations are logged to a file (`~/.fileservice/app.log`), with a configurable log level for easier debugging.

## Installation

1.  **Clone the repository:**
    ```bash
    git clone <repository-url>
    cd python-file-service
    ```

2.  **Install dependencies:**
    It is recommended to use a virtual environment.
    ```bash
    python3 -m venv venv
    source venv/bin/activate
    pip install -r requirements.txt
    ```

## Configuration

Before using the service, the owner must configure a secret key. This key is required for all administrative actions (upload, update, delete).

Run the `configure` command:
```bash
python3 -m fileservice.cli configure
```
You will be prompted to enter and confirm your secret key. This will be stored securely in a configuration file in your home directory (`~/.fileservice/config`).

Alternatively, for non-interactive setup, you can provide the key as an argument. You can also set the logging level during configuration.

```bash
python3 -m fileservice.cli configure --key "your-super-secret-key" --log-level DEBUG
```

This command configures your secret key and sets the application's logging level to `DEBUG` for more detailed output. Logs are stored in `~/.fileservice/app.log`.

## Usage

### Owner Commands

These commands require the `--secret-key` option.

- **Upload a file:**
  The `upload` command automatically handles large files by splitting them into chunks. If the upload is interrupted, simply run the same command again to resume it. You can also customize the chunk size.
  ```bash
  python3 -m fileservice.cli upload <path/to/your/file.txt> --secret-key "your-key" --chunk-size 2097152
  ```

- **Update a file:**
  ```bash
  python3 -m fileservice.cli update <filename-on-service> <path/to/new/file.txt> --secret-key "your-key"
  ```

- **Delete a file:**
  ```bash
  python3 -m fileservice.cli delete <filename-on-service> --secret-key "your-key"
  ```

### Public Commands

These commands can be run by any user.

- **List all available files:**
  ```bash
  python3 -m fileservice.cli list
  ```

- **Download a file:**
  ```bash
  python3 -m fileservice.cli download <filename-on-service>
  ```
  You can also specify an output path:
  ```bash
  python3 -m fileservice.cli download <filename-on-service> --output <path/to/save/file>
  ```

## Development

The application is structured as a Python package. The main CLI logic is in `fileservice/cli.py`. Storage backends can be added by extending the `Storage` class in `fileservice/storage.py`.