from sas.refactored import FittingPerspectiveModelParameters
from sasdata.quantities.unit_parser import parse_unit
from sasmodels.core import build_model
from sasmodels.modelinfo import ModelInfo
from sasmodels.bumps_model import create_parameters
from sasdata.quantities.units import symbol_lookup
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
from sas import config

angstroms = symbol_lookup["Ang"]
inverse_cm = parse_unit("1/cm")


class NewFittingModel:
    _data: SasMeasurement | None
    _model_info: ModelInfo | None
    _kernel_model: KernelModel | None
    _params: list[Parameter]

    def __init__(self, data: SasMeasurement | None, model_to_use: ModelInfo | None):
        self._data = data
        self._model_info = model_to_use
        if self._model_info:
            self._kernel_model = build_model(self._model_info)
            self._params = list(create_parameters(self._model_info)[0].values())
            # TODO: This is temporary. In a later branch, this should all be
            # configurable from the widget.
            self._params[0].fixed = False
            print(self._params)
        else:
            self._params = []
            self._kernel_model = None

    @property
    def is_theory(self) -> bool:
        return self._data is None

    # Note that both `data`, and `model` are both immutable. If either changes,
    # a new instance of this class should be created. Both of them *should not*
    # be reassigned.
    @property
    def data(self) -> SasMeasurement | None:
        return self._data

    @property
    def model(self) -> ModelInfo | None:
        return self._model_info

    @property
    def model_params(self) -> FittingPerspectiveModelParameters:
        if not self.model:
            raise ValueError("No model has been selected.")
        return FittingPerspectiveModelParameters(
            model_info=self.model,
            params=self._params
        )

    def set_parameter(self, param_name: str, new_value: Quantity):
        for p in self._params:
            if param_name == p.name:
                # TODO: Handle unit conversions.
                p.value = new_value.value
                return
        raise ValueError(f"{param_name} doesn't exist in this model.")

    def do_fit(self) -> SasMeasurement:
        calculator = self._kernel_model.make_kernel([q_axis.value for q_axis in self._data.abscissae.axes])
        # TODO: We need to handle what to do for theory curves.
        if self._data is None:
            raise NotImplementedError("Theory is not supported yet.")
        fitness = NewSasFitness(self._data, calculator, self._params)
        problem = FitProblem(fitness)
        # TODO: Do stuff with the results as well.
        fit(problem, method=config.FITTING_DEFAULT_OPTIMIZER)
        # TODO: Really, we should be able to merge the data, and theory while
        # preserving the information in units.
        return SasMeasurement("Fit", {"Q": Quantity(self._data.abscissae.axes[0].value, angstroms), "I": Quantity(fitness.theory, inverse_cm)}, one_dim)
