from sasdata.dataset_types import one_dim
from bumps.fitproblem import FitProblem
from bumps.curve import Curve
from bumps.fitters import fit
from sasdata.data import Quantity
from sasmodels.bumps_model import Model, Experiment
from sasmodels.kernel import KernelModel
from sasdata.data import SasMeasurement

angstroms = symbol_lookup["Ang"]


class NewFittingModel:
    _data: SasMeasurement
    _raw_model: KernelModel
    _model_with_params: Model

    def __init__(self, data: SasMeasurement, model_to_use: KernelModel):
        self._data = data
        self._raw_model = model_to_use
        # TODO: Init _model_with_params with the default parameters. We need to
        # get this from `model_to_use` somehow.

    def set_parameter(param_name: str, new_value: Quantity):
        raise NotImplementedError()

    def do_fit(self) -> SasMeasurement:
        def model_fn(q):
            raise NotImplementedError()

        curve = Curve(model_fn, self._data.abscissae.axes[0].value, self._data.ordinate.value)
        problem = FitProblem(curve)
        # TODO: Get fitter from config (or through constructor)
        # TODO: Do stuff with the results as well.
        fit(problem, method="lm")
        # TODO: Better name.
        return SasMeasurement("Fit", {"Q": Quantity(curve.x, angstroms), "I": Quantity(curve.y, angstroms)}, one_dim)
