"""Objects stored in the data manager, such as loaded data, fits and plots."""
from abc import ABC
from dataclasses import dataclass, field
from functools import partial
from typing import TYPE_CHECKING

from sasdata.data import SasData
from sasdata.trend import NamedTrend

from sas.data_references import OwnedReference, Reference, ReferenceField, ReferenceList
from sas.refactored_plotting.PlotModifiers import PlotModifier
from sas.stored_item import ItemCategory, StoredItem

if TYPE_CHECKING:
    from sas.data_manager import NewDataManager


class FitModelParameters(ABC):
    pass


@dataclass(eq=False)  # Identity based equality and hashing: two items holding equal data are still different objects.
class SasDataItem(StoredItem):
    """Stores a `SasData`, such as a loaded measurement or a fitted curve."""
    sas_data: SasData

    @property
    def display_name(self) -> str:
        return self.sas_data.name

    @property
    def category(self) -> ItemCategory:
        return ItemCategory.DATA


@dataclass(eq=False)
class TrendItem(StoredItem):
    """Stores a trend, borrowing the items that hold its data. Stored with `register_trend`."""
    trend: NamedTrend
    data: ReferenceList[SasDataItem] = field(default_factory=ReferenceList)

    @property
    def display_name(self) -> str:
        return self.trend.name

    @property
    def category(self) -> ItemCategory:
        return ItemCategory.TREND


def register_trend(manager: "NewDataManager", trend: NamedTrend, data: list[SasDataItem]) -> OwnedReference[TrendItem]:
    """Store trend as a top-level item, borrowing the items of data that hold the trend's data. The trend may have left
    out some of the data it was made from."""
    used = [datum for datum in data if any(datum.sas_data is kept for kept in trend.data)]
    assert len(used) == len(trend.data), "data must include the item holding each of the trend's data."
    item = TrendItem(trend)
    ref = manager.register_item(None, item)
    for datum in used:
        item.data.append(manager.get_reference(item, datum))
    return ref


def default_trend_name(manager: "NewDataManager") -> str:
    """The name a new trend gets unless the user picks another."""
    return f"Trend #{len(manager.items_of_type(TrendItem)) + 1}"


@dataclass(eq=False)
class FitItem(StoredItem):
    """The result of fitting a model to data (or a theory, without data)."""
    model_parameters: FitModelParameters
    curve: Reference[SasDataItem] | None = ReferenceField()
    data: Reference[SasDataItem] | None = ReferenceField()

    @property
    def display_name(self) -> str:
        if self.data:
            return f"Fit of {self.data.get().display_name}"
        else:
            # TODO: Could potentially return a more elaborate name of what the theory object is about.
            return "Theory"

    @property
    def category(self) -> ItemCategory:
        return ItemCategory.DATA  # TODO: Theories aren't told apart yet; classify them once they are.


@dataclass(eq=False)
class PlotItem(StoredItem):
    """Description of a plot: what is plotted and how."""
    data: Reference[SasDataItem] | None = ReferenceField()
    fit: Reference[FitItem] | None = ReferenceField()
    modifiers: ReferenceList[PlotModifier] = field(default_factory=partial(ReferenceList, required=False))

    @property
    def display_name(self) -> str:
        if self.data:
            return f"Plot of {self.data.get().display_name}"
        else:
            return "Empty Plot"

    @property
    def category(self) -> ItemCategory:
        return ItemCategory.PLOT
