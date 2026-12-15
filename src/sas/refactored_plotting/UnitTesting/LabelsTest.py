"""Tests for the text of the plot axes."""

import logging

import numpy as np
import pytest
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure

from sasdata.quantities import units
from sasdata.quantities.quantity import NamedQuantity, Quantity
from sasdata.quantities.units import Dimensions, NamedUnit

from sas.refactored_plotting.Labels import axis_label, name_and_unit


def unit(symbol: str) -> NamedUnit:
    """A unit with the same symbol in every form, for symbols that sasdata doesn't have."""
    return NamedUnit(1, Dimensions(), name="test", ascii_symbol=symbol, latex_symbol=symbol, symbol=symbol)


def quantity(name: str, quantity_units) -> Quantity:
    return NamedQuantity(name, np.ones(2), quantity_units)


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
    assert draws(r"$\rm{Q}\ (\AA^{-1})$")
    assert not draws(r"$\rm{Q{}$")


class NameAndUnitTest:
    def test_named_quantity(self):
        assert name_and_unit(quantity("Q", units.per_angstrom)) == ("Q", "Å⁻¹")

    @pytest.mark.parametrize("name, expected", [
        # names from HDF5 files are paths
        ("/sasentry01/sasdata01/I", "I"),
        ("/sasentry01/sasdata01/Qx/", "Qx"),
        ("Q", "Q"),
        ("", ""),
    ])
    def test_name_is_the_last_part_of_a_path(self, name, expected):
        assert name_and_unit(quantity(name, units.per_angstrom))[0] == expected

    def test_quantity_without_a_name(self):
        assert name_and_unit(Quantity(np.ones(2), units.per_angstrom)) == ("", "Å⁻¹")

    def test_no_unit(self):
        assert name_and_unit(quantity("I", units.none)) == ("I", "")
        # units made by arithmetic have no symbol
        assert name_and_unit(quantity("P", units.kilowatts / units.stradians)) == ("P", "")


class AxisLabelTest:
    @pytest.mark.parametrize("name, quantity_units, expected", [
        ("Q", units.per_angstrom, r"$\rm{Q}\ (\AA^{-1})$"),
        # the names that the data loaders give are written as in the non-refactored SasView
        ("Qx", units.per_angstrom, r"$\rm{Q_{x}}\ (\AA^{-1})$"),
        ("Qy", units.per_nanometer, r"$\rm{Q_{y}}\ (nm^{-1})$"),
        ("I", units.per_centimeter, r"$\rm{Intensity}\ (cm^{-1})$"),
        ("/sasentry01/sasdata01/I", units.per_centimeter, r"$\rm{Intensity}\ (cm^{-1})$"),
        ("Q", units.none, r"$\rm{Q}$"),
        ("P", units.kilowatts / units.stradians, r"$\rm{P}$"),
        ("", units.per_angstrom, r"$(\AA^{-1})$"),
        ("", units.none, ""),
    ])
    def test_axis_label(self, name, quantity_units, expected):
        label = axis_label(quantity(name, quantity_units))
        assert label == expected
        assert draws(label)

    @pytest.mark.parametrize("name, quantity_units, expected", [
        # characters from the data that matplotlib can't draw as a math expression
        ("Q{", units.per_angstrom, "Q{ (Å⁻¹)"),
        (r"I\x", units.per_centimeter, r"I\x (cm⁻¹)"),
        ("Q{", units.none, "Q{"),
        ("", unit("Ang^-1 {"), "Ang^-1 {"),
    ])
    def test_invalid_math_text_falls_back_to_plain_text(self, name, quantity_units, expected):
        label = axis_label(quantity(name, quantity_units))
        assert label == expected
        assert draws(label)

    def test_quantity_without_a_name_is_logged(self, caplog):
        with caplog.at_level(logging.WARNING, logger="sas.refactored_plotting.Labels"):
            axis_label(quantity("Q", units.per_angstrom))
            assert caplog.records == []
            axis_label(quantity("", units.per_angstrom))
        assert len(caplog.records) == 1
