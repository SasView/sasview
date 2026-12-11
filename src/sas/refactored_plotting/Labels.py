"""Text for plot axes, made from the name and unit."""

import logging

from matplotlib.mathtext import MathTextParser

from sasdata.quantities.quantity import Quantity
from sasdata.quantities.units import NamedUnit

logger = logging.getLogger(__name__)

# Axis names, as written in the axis labels by the data loaders of the current (non-refactored) SasView.
_axis_names = {
    "I": "Intensity",
    "Qx": "Q_{x}",
    "Qy": "Q_{y}",
}
_mathtext_parser = MathTextParser("path")


def _is_valid_math_text(text: str) -> bool:
    """Whether matplotlib can draw the text as a math expression.

    The text itself isn't changed: parsing it is only a check, so that an invalid label (e.g. with a character such
    as '{' or '\\' coming from the data) doesn't stop the plot from being drawn.
    """
    try:
        _mathtext_parser.parse(text)
    except ValueError:
        return False
    return True


def _has_symbol(quantity: Quantity) -> bool:
    """Whether the unit of a quantity has a symbol to show. Units made by arithmetic on other units have none, and
    dimensionless quantities have 'none'."""
    return isinstance(quantity.units, NamedUnit) and quantity.units.ascii_symbol != "none"


def name_and_unit(quantity: Quantity) -> tuple[str, str]:
    """The short name and the unit symbol of a quantity, as plain (unicode) text, e.g. ('Q', 'Å⁻¹'). The unit is
    empty if there is no symbol to show.

    Names stored as paths (e.g. '/sasentry01/sasdata01/I' from HDF5 files) are shortened to their last part.
    """
    name = quantity.name.rstrip("/").split("/")[-1]
    return name, quantity.units.symbol if _has_symbol(quantity) else ""


def axis_label(quantity: Quantity) -> str:
    """Axis label from the name and unit of a quantity, written as in the current SasView plots but with a space
    before the unit, e.g. '$\\rm{Q}\\ (\\AA^{-1})$'.

    If the label can't be written as a matplotlib math expression, it is returned as plain text, e.g. 'Q (Å⁻¹)'.
    """
    name, unit = name_and_unit(quantity)
    if not name:
        # The loaders name every quantity they make, so this is a problem upstream, but not a reason not to plot.
        logger.warning(f"A quantity in {unit or 'no unit'} has no name, so its axis label has no name either.")
    if not name and not unit:
        return ""

    label = rf"\rm{{{_axis_names.get(name, name)}}}" if name else ""
    if unit:
        latex_unit = quantity.units.latex_symbol
        # A plain space is ignored in a math expression, so use an explicit one
        label += rf"\ ({latex_unit})" if label else f"({latex_unit})"
    label = f"${label}$"
    if not _is_valid_math_text(label):
        # Fall back to plain text
        return f"{name} ({unit})" if name and unit else name or unit
    return label
