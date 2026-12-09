import numpy as np
import numpy.typing as npt
from bumps.parameter import Parameter

from sasdata.data import SasMeasurement
from sasmodels.direct_model import call_kernel
from sasmodels.kernel import Kernel


class NewSasFitness:
    _data: SasMeasurement
    _calculator: Kernel
    _pars: list[Parameter]

    def __init__(self, data: SasMeasurement, calculator: Kernel, pars: list[Parameter]):
        self._data = data
        self._calculator = calculator
        self._pars = pars

    def parameters(self) -> list[Parameter]:
        return self._pars

    def numpoints(self) -> int:
        return len(self._data.ordinate.value)

    @property
    def theory(self) -> npt.NDArray:
        return call_kernel(self._calculator, {p.name: p.value for p in self._pars})

    def residuals(self) -> npt.NDArray[np.floating]:
        return (self.theory - self._data.ordinate.value) / self._data.ordinate.standard_error.value

    def nllf(self) -> float:
        r = self.residuals()
        return 0.5 * np.sum(r**2)
