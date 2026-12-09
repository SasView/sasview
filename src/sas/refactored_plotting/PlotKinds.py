"""The kinds of plot the plotting code can draw. This module imports nothing from the rest of the plotting code, so
anything can import it."""

from enum import Enum

from sasdata.data import SasData
from sasdata.exceptions import InterpretationError


class PlotKind(Enum):
    LINE = 1
    IMAGE = 2


class PlotError(ValueError):
    """The data can't be plotted. The message is written to be shown to the user."""


def plot_kind(data: SasData) -> PlotKind:
    """The kind of plot that shows this data."""
    try:
        abscissae = data.abscissae
    except InterpretationError as err:
        raise PlotError(f"{data.name}: {err}") from err
    if abscissae is None or data.ordinate is None:
        raise PlotError(f"{data.name}: this type of data can't be plotted.")
    match abscissae.dimensionality:
        case 1:
            return PlotKind.LINE
        case 2:
            return PlotKind.IMAGE
        case dimensionality:
            raise PlotError(f"{data.name}: {dimensionality}-dimensional data can't be plotted.")
