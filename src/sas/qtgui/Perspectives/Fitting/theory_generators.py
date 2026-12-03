from sasdata.dataset_types import one_dim
from sas.qtgui.Perspectives.Fitting.OptionsWidget import OptionsWidget
from sasdata.data import SasMeasurement, Quantity
from sasdata.quantities.unit_parser import parse_unit
from sasdata.quantities.units import symbol_lookup
import numpy as np


def generate_1d_theory(npts: int, log: bool) -> SasMeasurement:
    qmin, qmax = OptionsWidget.QMIN_DEFAULT, OptionsWidget.QMAX_DEFAULT
    if log:
        qmin = -10.0 if qmin < 1.0e-10 else np.log10(qmin)
        qmax = 10.0 if qmax > 1.0e10 else np.log10(qmax)
        interval = np.logspace(start=qmin, stop=qmax, num=npts, endpoint=True, base=10.0)
    else:
        interval = np.linspace(start=qmin, stop=qmax, num=npts, endpoint=True)
    angstroms = symbol_lookup["Ang"]
    q_quantity = Quantity(interval, angstroms)
    i_quantity = Quantity(np.linspace(start=qmin, stop=qmax), angstroms)
    return SasMeasurement(name="1D Theory", data_contents={"Q": q_quantity, "I": i_quantity}, dataset_type=one_dim)
