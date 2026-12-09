"""Tests for the text of the plot axes."""

from types import SimpleNamespace

import numpy as np
import pytest
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure

from sasdata.quantities import units
from sasdata.quantities.quantity import NamedQuantity, Quantity

from sas.refactored_plotting.Labels import axis_label, name_and_unit, unit_label


def quantity(name: str, symbol: str | None):
    """A stand-in for a quantity, for unit symbols that sasdata may not have. None for a quantity without units."""
    return SimpleNamespace(name=name, units=None if symbol is None else SimpleNamespace(ascii_symbol=symbol))


def draws(label: str) -> bool:
    """Whether matplotlib can draw the label."""
    figure = Figure()
    FigureCanvasAgg(figure)
    figure.text(0, 0, label)
    try:
        figure.canvas.draw()
    except ValueError:
        return False
    return True


def test_draws_tells_a_label_that_cant_be_drawn():
    assert draws(r"$\rm{Q}\ (A^{-1})$")
    assert not draws(r"$\rm{Q{}$")


class UnitLabelTest:
    @pytest.mark.parametrize("symbol, expected", [
        ("Ang^-1", "A^{-1}"),
        ("Ang", "A"),
        ("cm^-1", "cm^{-1}"),
        ("m", "m"),
        ("Ang^-1 sr^-1", r"A^{-1}\ sr^{-1}"),
        ("", ""),
        ("none", ""),
    ])
    def test_unit_label(self, symbol, expected):
        assert unit_label(symbol) == expected


class NameAndUnitTest:
    def test_named_quantity(self):
        assert name_and_unit(NamedQuantity("Q", np.ones(2), units.per_angstrom)) == ("Q", "Ang^-1")

    @pytest.mark.parametrize("name, expected", [
        # names from HDF5 files are paths
        ("/sasentry01/sasdata01/I", "I"),
        ("/sasentry01/sasdata01/Qx/", "Qx"),
        ("Q", "Q"),
        ("", ""),
    ])
    def test_name_is_the_last_part_of_a_path(self, name, expected):
        assert name_and_unit(quantity(name, "Ang^-1"))[0] == expected

    def test_quantity_without_a_name(self):
        assert name_and_unit(Quantity(np.ones(2), units.per_angstrom)) == ("", "Ang^-1")
        assert name_and_unit(quantity(None, "cm^-1")) == ("", "cm^-1")

    def test_no_unit(self):
        assert name_and_unit(NamedQuantity("I", np.ones(2), units.none)) == ("I", "")
        assert name_and_unit(quantity("I", None)) == ("I", "")


class AxisLabelTest:
    @pytest.mark.parametrize("name, symbol, expected", [
        ("Q", "Ang^-1", r"$\rm{Q}\ (A^{-1})$"),
        # the names that the data loaders give are written as in the non-refactored SasView
        ("Qx", "Ang^-1", r"$\rm{Q_{x}}\ (A^{-1})$"),
        ("Qy", "Ang^-1", r"$\rm{Q_{y}}\ (A^{-1})$"),
        ("I", "cm^-1", r"$\rm{Intensity}\ (cm^{-1})$"),
        ("/sasentry01/sasdata01/I", "cm^-1", r"$\rm{Intensity}\ (cm^{-1})$"),
        ("Q", "none", r"$\rm{Q}$"),
        ("Q", "", r"$\rm{Q}$"),
        ("", "Ang^-1", r"$(A^{-1})$"),
        ("", "none", ""),
        ("", "", ""),
    ])
    def test_axis_label(self, name, symbol, expected):
        label = axis_label(quantity(name, symbol))
        assert label == expected
        assert draws(label)

    def test_named_quantity(self):
        assert axis_label(NamedQuantity("Q", np.ones(2), units.per_angstrom)) == r"$\rm{Q}\ (A^{-1})$"

    @pytest.mark.parametrize("name, symbol, expected", [
        # characters from the data that matplotlib can't draw as a math expression
        ("Q{", "Ang^-1", "Q{ (Ang^-1)"),
        (r"I\x", "cm^-1", r"I\x (cm^-1)"),
        ("Q{", "none", "Q{"),
        ("", "Ang^-1 {", "Ang^-1 {"),
    ])
    def test_invalid_math_text_falls_back_to_plain_text(self, name, symbol, expected):
        label = axis_label(quantity(name, symbol))
        assert label == expected
        assert draws(label)
