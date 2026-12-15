"""Data for the plotting tests."""

import os

import numpy as np
import pytest

import sasdata
from sasdata.data import SasMeasurement
from sasdata.data_io.importer import Importer
from sasdata.dataset_types import one_dim, two_dim
from sasdata.quantities import units
from sasdata.quantities.quantity import NamedQuantity


def measurement_2d(qx, qy, intensity, name: str = "image") -> SasMeasurement:
    contents = {
        "Qx": NamedQuantity("Qx", np.asarray(qx, dtype=float), units.per_angstrom),
        "Qy": NamedQuantity("Qy", np.asarray(qy, dtype=float), units.per_angstrom),
        "I": NamedQuantity("I", np.asarray(intensity, dtype=float), units.per_centimeter),
    }
    return SasMeasurement(name, contents, two_dim)


def measurement_1d(q, intensity, name: str = "curve") -> SasMeasurement:
    contents = {
        "Q": NamedQuantity("Q", np.asarray(q, dtype=float), units.per_angstrom),
        "I": NamedQuantity("I", np.asarray(intensity, dtype=float), units.per_centimeter),
    }
    return SasMeasurement(name, contents, one_dim)


def example_2d(filename: str) -> SasMeasurement:
    """One of the 2D example files of sasdata, as the data explorer loads it."""
    path = os.path.join(sasdata.data_path, "2d_data", filename)
    if not os.path.exists(path):
        pytest.skip(f"The sasdata example file {filename} is not available.")
    measurements, failures = Importer().import_data([path])
    assert not failures
    return measurements[0]
