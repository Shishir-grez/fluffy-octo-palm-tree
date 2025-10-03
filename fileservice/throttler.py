import time
import re

def parse_speed_limit(limit_str: str) -> int:
    """Parses a speed limit string (e.g., '1.5MB/s') into bytes per second."""
    if not limit_str:
        return 0

    match = re.match(r'(\d+(\.\d+)?)\s*([KMGT]?B)/S', limit_str.upper())
    if not match:
        raise ValueError(f"Invalid speed limit format: '{limit_str}'. Use format like '100KB/s' or '2MB/s'.")

    value = float(match.group(1))
    unit = match.group(3)

    if unit == 'B':
        return int(value)
    elif unit == 'KB':
        return int(value * 1024)
    elif unit == 'MB':
        return int(value * 1024 * 1024)
    elif unit == 'GB':
        return int(value * 1024 * 1024 * 1024)
    else:
        # This case should not be reached due to the regex, but is here for safety.
        raise ValueError(f"Unknown unit: {unit}")

class ThrottledReader:
    """
    A file-like object wrapper that slows down reading to a specified speed limit.
    """
    def __init__(self, readable_stream, limit_bytes_per_sec: int):
        self._stream = readable_stream
        self._limit = limit_bytes_per_sec
        self._last_read_time = time.monotonic()
        self._bytes_read_in_period = 0

        if self._limit <= 0:
            # If no limit, make read a simple pass-through
            self.read = self._stream.read

    def read(self, size=-1):
        """
        Reads data from the stream, sleeping if necessary to maintain the speed limit.
        """
        data = self._stream.read(size)
        if not data:
            return data

        self._bytes_read_in_period += len(data)

        # Calculate how long it *should* have taken to read this data
        expected_duration = self._bytes_read_in_period / self._limit

        # Calculate how long it *actually* took
        actual_duration = time.monotonic() - self._last_read_time

        # If we were too fast, sleep for the difference
        sleep_duration = expected_duration - actual_duration
        if sleep_duration > 0:
            time.sleep(sleep_duration)

        # Reset the measurement period if it's been a while, to avoid bursting
        if time.monotonic() - self._last_read_time > 1.0:
            self._last_read_time = time.monotonic()
            self._bytes_read_in_period = 0

        return data

    def __getattr__(self, attr):
        """Proxy other attributes (like 'seek', 'tell') to the underlying stream."""
        return getattr(self._stream, attr)