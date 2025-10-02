from abc import ABC, abstractmethod

class Storage(ABC):
    @abstractmethod
    def save(self, filename, data):
        pass

    @abstractmethod
    def load(self, filename):
        pass

    @abstractmethod
    def delete(self, filename):
        pass