"""Objects stored in the data manager alongside the loaded data, such as fits and plots."""
from abc import ABC
from dataclasses import dataclass, field
from functools import partial

from sasdata.data import SasData, SasMeasurement

from sas.data_references import DataReference, OwnedReference, ReferenceField, ReferenceList
from sas.refactored_plotting.PlotModifiers import PlotModifier


class FitModelParameters(ABC):
    pass


@dataclass(eq=False)  # Identity based equality and hashing: two fits with the same values are still different objects.
class TrackedFit:
    """The result of fitting a model to data (or a theory, without data). Fill in its curve with `register_owned` once
    the fit is stored."""
    model_parameters: FitModelParameters
    curve: OwnedReference[SasMeasurement] | None = ReferenceField(required=True)  # The fit can't do without its curve.
    data: DataReference[SasData] | None = ReferenceField()

    @property
    def formatName(self) -> str:
        if self.data:
            return f"Fit of {self.data.get().name}"
        else:
            # TODO: Could potentially return a more elaborate name of what the theory object is about.
            return "Theory"


@dataclass(eq=False)
class TrackedPlot:
    """Description of a plot: what is plotted and how."""
    data: DataReference[SasMeasurement] | None = ReferenceField()
    fit: DataReference[TrackedFit] | None = ReferenceField()
    modifiers: ReferenceList[PlotModifier] = field(default_factory=partial(ReferenceList, required=False))

    @property
    def formatName(self) -> str:
        if self.data:
            return f"Plot of {self.data.get().name}"
        else:
            return "Empty Plot"
