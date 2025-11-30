from abc import ABC, abstractmethod

class Storage(ABC):
    @abstractmethod
    def save(self, data):
        """Saves bytes data to a file."""
        pass

    @abstractmethod
    def save_from_stream(self, stream):
        """Saves data from a file-like object to a file."""
        pass

    @abstractmethod
    def load(self, filename):
        """Loads all data from a file as bytes."""
        pass

    @abstractmethod
    def load_stream(self, filename):
        """Returns a file-like object for reading the file."""
        pass

    @abstractmethod
    def delete(self, filename):
        """Deletes the file."""
        pass
