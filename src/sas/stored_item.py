from abc import ABC, abstractmethod
from enum import Enum, auto


class ItemCategory(Enum):
    """The kind of a stored item, by which the data explorer can filter items."""
    DATA = auto()
    TREND = auto()
    PERSPECTIVE = auto()
    THEORY = auto()
    PLOT = auto()


class StoredItem(ABC):
    """An object that can be stored in the data manager."""

    @property
    @abstractmethod
    def display_name(self) -> str:
        """The name the item is shown with."""
        assert False, "Subclasses must implement display_name"

    @property
    @abstractmethod
    def category(self) -> ItemCategory:
        """The kind of item, by which items can be filtered."""
        assert False, "Subclasses must implement category"
