from sasdata.data import Quantity
from sasmodels.bumps_model import Model
from sasmodels.kernel import KernelModel
from sasdata.data import SasMeasurement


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

    def do_fit(self):
        raise NotImplementedError()
