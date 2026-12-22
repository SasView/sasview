from copy import copy

from bumps.fitproblem import FitProblem
from bumps.fitters import fit
from bumps.parameter import Parameter

from sasdata.data import Quantity, SasMeasurement
from sasdata.dataset_types import one_dim
from sasdata.quantities import units
from sasdata.quantities.unit_parser import find_named_unit, parse_unit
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
    cur_lo, cur_hi = param.prior.limits
    return (
        cur_lo if lower_bound is None else lower_bound,
        cur_hi if upper_bound is None else upper_bound,
    )

def _get_raw_parameter_unit(model_info: ModelInfo, param_name: str) -> str:
    base_name = param_name.removesuffix("_pd")
    try:
        sasmodels_param = model_info.parameters[base_name]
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
            self._params = list(create_parameters(self._model_info)[0].values())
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

    def get_parameter_unit(self, param: Parameter) -> NamedUnit | None:
        if not self._model_info:
            raise ValueError("No model has been selected.")
        if param not in self._params or param.name is None:
            raise ValueError(f"{param.name} doesn't exist in this model.")
        raw_unit = _get_raw_parameter_unit(self._model_info, param.name).strip()
        if not raw_unit or raw_unit.lower() == "none":
            return units.none
        try:
            # Try to find the named unit, but sometimes the raw unit string
            # might not be parsable. If this is the case, then we'll just return
            # None, and the caller can deal with this.
            return find_named_unit(parse_unit(raw_unit))
        except ValueError:
            return None

    def set_parameter(
        self,
        param_name: str,
        *,
        value: float | None = None,
        lower_bound: float | None = None,
        upper_bound: float | None = None,
        fixed: bool | None = None,
    ):
        param = self.parameter_from_name(param_name)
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
            raise ValueError(f"Invalid parameter update for {param_name}.")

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
