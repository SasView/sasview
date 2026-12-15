"""The kinds of plot the plotting code can draw."""

from enum import Enum

from sasdata.data import SasMeasurement
from sasdata.exceptions import InterpretationError


class PlotKind(Enum):
    LINE = 1
    IMAGE = 2


class PlotError(ValueError):
    """The data can't be plotted. The message is written to be shown to the user."""


def plot_kind(data: SasMeasurement) -> PlotKind:
    """The kind of plot that shows this data."""
    try:
        dimensionality = data.abscissae.dimensionality
    except InterpretationError as err:
        # The type of data has no axes, or the axes don't fit the values. Either is found only when they are read.
        raise PlotError(f"{data.name}: {err}") from err
    match dimensionality:
        case 1:
            return PlotKind.LINE
        case 2:
            return PlotKind.IMAGE
        case _:
            raise PlotError(f"{data.name}: {dimensionality}-dimensional data can't be plotted.")
