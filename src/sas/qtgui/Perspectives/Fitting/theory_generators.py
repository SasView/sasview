from sasdata.dataset_types import one_dim
from sas.qtgui.Perspectives.Fitting.OptionsWidget import OptionsWidget
from sasdata.data import SasMeasurement, Quantity
from sasdata.quantities.unit_parser import parse_unit
from sasdata.quantities.units import symbol_lookup
import numpy as np


def generate_1d_theory(npts: int, log: bool) -> SasMeasurement:
    if log:
        qmin = -10.0 if OptionsWidget.QMIN_DEFAULT < 1.0e-10 else np.log10(OptionsWidget.QMIN_DEFAULT)
        qmax = 10.0 if OptionsWidget.QMAX_DEFAULT > 1.0e10 else np.log10(OptionsWidget.QMAX_DEFAULT)
        interval = np.logspace(start=qmin, stop=qmax, num=npts, endpoint=True, base=10.0)
    else:
        interval = np.linspace(
            start=OptionsWidget.QMIN_DEFAULT, stop=OptionsWidget.QMAX_DEFAULT, num=npts, endpoint=True
        )
    angstroms = symbol_lookup["Ang"]
    q_quantity = Quantity(interval, angstroms)
    i_quantity = Quantity(np.linspace(start=OptionsWidget.QMIN_DEFAULT, stop=OptionsWidget.QMAX_DEFAULT), angstroms)
    return SasMeasurement(name="1D Theory", data_contents={"Q": q_quantity, "I": i_quantity}, dataset_type=one_dim)
