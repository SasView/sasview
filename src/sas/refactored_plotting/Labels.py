"""Text for plot axes, made from the name and unit of a quantity."""

from matplotlib.mathtext import MathTextParser

from sasdata.quantities.quantity import Quantity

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


def unit_label(symbol: str) -> str:
    """Format a unit symbol from sasdata (e.g. 'Ang^-1') as in the current SasView plots (e.g. 'A^{-1}')."""
    if symbol in ("", "none"):
        return ""
    parts = []
    for part in symbol.split():
        base, _, exponent = part.partition("^")
        if base == "Ang":
            base = "A"
        parts.append(f"{base}^{{{exponent}}}" if exponent else base)
    return r"\ ".join(parts)


def name_and_unit(quantity: Quantity) -> tuple[str, str]:
    """The short name and the unit symbol of a quantity, as plain text. Either can be empty.

    Names stored as paths (e.g. '/sasentry01/sasdata01/I' from HDF5 files) are shortened to their last part.
    """
    name = getattr(quantity, "name", "") or ""
    name = name.rstrip("/").split("/")[-1]
    units = getattr(quantity, "units", None)
    symbol = units.ascii_symbol if units is not None else ""
    return name, "" if symbol == "none" else symbol


def axis_label(quantity: Quantity) -> str:
    """Axis label from the name and unit of a quantity, written as in the current SasView plots but with a space
    before the unit, e.g. '$\\rm{Q}\\ (A^{-1})$'.

    If the label can't be written as a matplotlib math expression, it is returned as plain text, e.g. 'Q (A^-1)'.
    """
    name, symbol = name_and_unit(quantity)
    unit = unit_label(symbol)
    if not name and not unit:
        return ""

    label = rf"\rm{{{_axis_names.get(name, name)}}}" if name else ""
    if unit:
        # A plain space is ignored in a math expression, so use an explicit one
        label += rf"\ ({unit})" if label else f"({unit})"
    label = f"${label}$"
    if not _is_valid_math_text(label):
        # Fall back to plain text
        return f"{name} ({symbol})" if name and unit else name or symbol
    return label
