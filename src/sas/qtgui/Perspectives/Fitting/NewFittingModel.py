from sas.qtgui.Perspectives.Fitting.NewSasFitness import NewSasFitness
from sasmodels.direct_model import call_kernel
from sasdata.dataset_types import one_dim
from bumps.fitproblem import FitProblem
from bumps.curve import Curve
from bumps.fitters import fit
from bumps.parameter import Parameter
from sasdata.data import Quantity
from sasmodels.bumps_model import Model, Experiment
from sasmodels.kernel import KernelModel
from sasdata.data import SasMeasurement

angstroms = symbol_lookup["Ang"]


class NewFittingModel:
    _data: SasMeasurement
    _raw_model: KernelModel
    _params: list[Parameter]

    def __init__(self, data: SasMeasurement, model_to_use: KernelModel):
        self._data = data
        self._raw_model = model_to_use
        # TODO: Init with default parameters for `_raw_model`. Need to fetch
        # this from somewhere.
        self._params = []

    def set_parameter(self, param_name: str, new_value: Quantity):
        for p in self._params:
            if param_name == p.name:
                # TODO: Handle unit conversions.
                p.value = new_value.value
                return
        raise ValueError(f"{param_name} doesn't exist in this model.")

    def do_fit(self) -> SasMeasurement:
        calculator = self._raw_model.make_kernel(self._data.abscissae.axes[0].value)
        fitness = NewSasFitness(self._data, calculator)

        def model_fn(_, **kwargs):
            return call_kernel(calculator, kwargs)

        problem = FitProblem(fitness)
        # TODO: Get fitter from config (or through constructor)
        # TODO: Do stuff with the results as well.
        fit(problem, method="lm")
        # TODO: Better name.
        return SasMeasurement("Fit", {"Q": Quantity(curve.x, angstroms), "I": Quantity(curve.y, angstroms)}, one_dim)
