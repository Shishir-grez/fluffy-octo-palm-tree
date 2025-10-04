# Python File Service CLI

This is a command-line interface (CLI) for a simple file uploading and sharing service, built with Python and `click`.

## Features

- **Secure Owner Operations**: Upload, update, and delete operations are protected by a secret key.
- **Public Downloads**: Anyone can list and download files.
- **File Integrity**: All files are stored with a SHA-256 checksum to ensure integrity upon download.
- **Extendable Storage**: The service is built with a storage abstraction, making it easy to add cloud storage backends like AWS S3 in the future.
- **Directory Transfers**: Upload and download entire directories recursively, preserving the original file structure.
- **File Versioning**: Instead of overwriting files, the `update` command creates a new version, allowing you to access a file's full history.
- **End-to-End Encryption**: Optional client-side encryption using AES-GCM ensures that files can be stored securely.
- **File Tagging and Searching**: Add tags to files on upload or afterwards, and search for files based on a combination of tags.
- **Bandwidth Throttling**: Control upload and download speeds with a global or per-transfer limit.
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

Alternatively, for non-interactive setup, you can provide the key as an argument. You can also set the logging level and a default transfer speed limit during configuration.

```bash
python3 -m fileservice.cli configure --key "your-super-secret-key" --log-level DEBUG --default-limit "1.5MB/s"
```

This command configures your secret key, sets the logging level, and applies a default speed limit to all transfers. Logs are stored in `~/.fileservice/app.log`.

## Usage

### Owner Commands

These commands require the `--secret-key` option.

- **Upload a file or directory:**
  The `upload` command can handle both single files and entire directories. When you upload a directory, it will be uploaded recursively, preserving the full path structure.
  ```bash
  # Upload a single file
  python3 -m fileservice.cli upload <path/to/your/file.txt> --secret-key "your-key" --encrypt --tags "work,draft"

  # Upload an entire directory
  python3 -m fileservice.cli upload <path/to/your/project/> --secret-key "your-key" --tags "project,important"
  ```

- **Update a file (creates a new version):**
  This command creates a new version of an existing file, preserving the old version.
  ```bash
  python3 -m fileservice.cli update <filename-on-service> <path/to/new/file.txt> --secret-key "your-key" --encrypt
  ```

- **Delete a file or directory:**
  This command deletes a file or an entire directory and all its versions. It will ask for confirmation before proceeding.
  ```bash
  python3 -m fileservice.cli delete path/on/service/ --secret-key "your-key"
  ```

- **Manage Tags:**
  You can add or remove tags from an existing file.
  ```bash
  # Add tags
  python3 -m fileservice.cli tag add path/on/service/file.txt --tags "urgent,review" --secret-key "your-key"

  # Remove tags
  python3 -m fileservice.cli tag remove path/on/service/file.txt --tags "draft" --secret-key "your-key"
  ```

### Public Commands

These commands can be run by any user.

- **List files and directories:**
  The `list` command works like `ls`, allowing you to browse the remote file structure.
  ```bash
  # List top-level items
  python3 -m fileservice.cli list

  # List contents of a specific directory
  python3 -m fileservice.cli list my-project/
  ```

- **Download a file or directory:**
  The `download` command can handle both single files and entire directories. When you download a directory, the original structure will be re-created locally.
  ```bash
  # Download a single file (latest version)
  python3 -m fileservice.cli download path/on/service/file.txt --output path/to/save/file

  # Download an entire directory
  python3 -m fileservice.cli download path/on/service/ --output local_directory_name
  ```

- **Search for files by tags:**
  Find files that have *all* of the specified tags.
  ```bash
  python3 -m fileservice.cli search --tag "work" --tag "urgent"
  ```

- **Get detailed file information:**
  View all metadata for the latest version of a single file, including its full list of tags and the total number of versions.
  ```bash
  python3 -m fileservice.cli info <filename-on-service>
  ```

- **List all versions of a file:**
  See the full history of a file, including version number, size, checksum, and creation date for each version.
  ```bash
  python3 -m fileservice.cli versions <filename-on-service>
  ```

## Development

The application is structured as a Python package. The main CLI logic is in `fileservice/cli.py`. Storage backends can be added by extending the `Storage` class in `fileservice/storage.py`.