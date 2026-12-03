from sasdata.dataset_types import one_dim, two_dim
from sas.qtgui.Perspectives.Fitting.OptionsWidget import OptionsWidget
from sasdata.data import SasMeasurement, Quantity
from sasdata.quantities.unit_parser import parse_unit
from sasdata.quantities.units import symbol_lookup
import numpy as np

# TODO: This is a temporary solution until we work out the optimal way to fetch
# specific units.
angstroms = symbol_lookup["Ang"]


def generate_1d_theory(npts: int, log: bool) -> SasMeasurement:
    qmin, qmax = OptionsWidget.QMIN_DEFAULT, OptionsWidget.QMAX_DEFAULT
    if log:
        qmin = -10.0 if qmin < 1.0e-10 else np.log10(qmin)
        qmax = 10.0 if qmax > 1.0e10 else np.log10(qmax)
        interval = np.logspace(start=qmin, stop=qmax, num=npts, endpoint=True, base=10.0)
    else:
        interval = np.linspace(start=qmin, stop=qmax, num=npts, endpoint=True)
    q_quantity = Quantity(interval, angstroms)
    i_quantity = Quantity(np.linspace(start=qmin, stop=qmax), angstroms)
    return SasMeasurement(name="1D Theory", data_contents={"Q": q_quantity, "I": i_quantity}, dataset_type=one_dim)


def generate_2d_theory(qmax: float, qstep: int) -> SasMeasurement:
    # theory default: assume the beam
    # center is located at the center of sqr detector
    qmin = -qmax
    q = np.linspace(start=qmin, stop=qmax, num=qstep, endpoint=True)
    qx = Quantity(q.copy(), angstroms)
    qy = Quantity(q.copy(), angstroms)
    return SasMeasurement("2D Theory", data_contents={"Qx": qx, "Qy": qy}, dataset_type=two_dim)
