from copy import copy

from bumps.fitproblem import FitProblem
from bumps.fitters import fit
from bumps.parameter import Parameter

from sasdata.data import Quantity, SasMeasurement
from sasdata.dataset_types import one_dim
from sasdata.quantities import units
from sasdata.quantities.unit_parser import parse_named_unit, parse_unit
from sasdata.quantities.units import NamedUnit, symbol_lookup
from sasmodels.bumps_model import create_parameters
from sasmodels.core import build_model
from sasmodels.kernel import KernelModel
from sasmodels.modelinfo import ModelInfo

from sas import config
from sas.data_items import FittingPerspectiveModelParameters
from sas.qtgui.Perspectives.Fitting.NewSasFitness import NewSasFitness

angstroms = symbol_lookup["Ang"]
inverse_cm = parse_unit("1/cm")


def _resolve_bounds(
    param: Parameter,
    lower_bound: float | None = None,
    upper_bound: float | None = None,
) -> tuple[float, float]:
    """
    This functions takes in bounds which may be None, and will return a tuple
    of bounds. If either bound is given as None, it'll fall back to the old
    bound the parameter is currently configured to.
    """
    cur_lo, cur_hi = param.prior.limits
    return (
        cur_lo if lower_bound is None else lower_bound,
        cur_hi if upper_bound is None else upper_bound,
    )

def _get_raw_parameter_unit(model_info: ModelInfo, param_name: str) -> str:
    try:
        sasmodels_param = model_info.parameters[param_name]
        return sasmodels_param.units
    except KeyError:
        raise ValueError(f"{param_name} doesn't exist in model.")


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
            # Don't include the polydispersity parameters for now; we'll handle them later.
            self._params = [
                param
                for name, param in create_parameters(self._model_info)[0].items()
                if "pd" not in name
            ]
            for p in self._params:
                p.reset_prior()
        else:
            self._params = []
            self._kernel_model = None

    @property
    def is_theory(self) -> bool:
        return self._data is None

    @property
    def can_fit(self) -> bool:
        return self._data is not None and any(not p.fixed for p in self._params)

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

    def parameter_from_name(self, param_name: str) -> Parameter:
        for p in self._params:
            if param_name == p.name:
                return p
        raise ValueError(f"{param_name} doesn't exist in this model.")

    def get_raw_parameter_unit(self, param: Parameter) -> str:
        # These assertions should always be True because the parameter tree
        # should not be generated without a model, and parameters existing in
        # that model. If they ever fail, then that indicates something wrong has
        # happened.
        assert self._model_info, "No model has been selected."
        assert param.name, "Parameter has no name."
        return _get_raw_parameter_unit(self._model_info, param.name).strip()

    def get_parameter_unit(self, param: Parameter) -> NamedUnit:
        raw_unit = self.get_raw_parameter_unit(param)
        if raw_unit.lower() == "none":
            return units.none
        return parse_named_unit(raw_unit)

    def get_parameter(self, index: int) -> Parameter:
        return self._params[index]

    def set_parameter(
        self,
        raw_param: Parameter | str,
        *,
        value: float | None = None,
        lower_bound: float | None = None,
        upper_bound: float | None = None,
        fixed: bool | None = None,
    ):
        if isinstance(raw_param, str):
            param = self.parameter_from_name(raw_param)
        else:
            assert isinstance(raw_param, Parameter)
            param = raw_param
        new_bounds = _resolve_bounds(param, lower_bound, upper_bound)

        # Create a candidate so that if the new param isn't valid, we can fail
        # without any changes being made.
        candidate = copy(param)
        if value is not None:
            # TODO: Handle unit conversions (e.g. via Quantity).
            candidate.value = value
        candidate.bounds = new_bounds
        if fixed is not None:
            candidate.fixed = fixed
        candidate.reset_prior()
        if not candidate.valid():
            raise ValueError(f"Invalid parameter update for {param.name}.")

        if value is not None:
            param.value = value
        param.bounds = new_bounds
        if fixed is not None:
            param.fixed = fixed
        param.reset_prior()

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
