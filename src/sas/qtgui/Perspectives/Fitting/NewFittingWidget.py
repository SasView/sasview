from typing import TYPE_CHECKING, cast

from PySide6.QtWidgets import QWidget

from sasdata.data import SasMeasurement
from sasdata.dataset_types import two_dim
from sasmodels.core import load_model_info

from sas.qtgui.MainWindow.CategoryManager import Categories
from sas.qtgui.Perspectives.Fitting.NewFittingModel import NewFittingModel
from sas.qtgui.Perspectives.Fitting.ParameterListWidget import ParameterListWidget
from sas.qtgui.Perspectives.Fitting.UI.FittingWidgetUI import Ui_FittingWidgetUI

if TYPE_CHECKING:
    from sas.qtgui.Perspectives.Fitting.FittingPerspective import FittingWindow

class NewFittingWidget(QWidget, Ui_FittingWidgetUI):
    _parent_perspective: "FittingWindow"
    _data: SasMeasurement | None
    _fitting_model: NewFittingModel
    _categories: Categories
    _parameter_list_widget: ParameterListWidget

    def __init__(self, parent_perspective: "FittingWindow",  parent: QWidget | None = None, data: SasMeasurement | None = None):
        super().__init__(parent)
        self.setupUi(self)
        self._parent_perspective = parent_perspective
        self._data = data
        self._fitting_model = NewFittingModel(data, None)
        self._createParameterListWidget()
        self._categories = Categories()
        self.setEnablementForDataLoaded()
        self.initCategoryOptions()

        self.cbCategory.currentTextChanged.connect(self.onChangeCategory)
        self.cbModel.currentTextChanged.connect(self.onModelChange)
        self.cmdFit.clicked.connect(self.onFit)

    def _createParameterListWidget(self):
        self._parameter_list_widget = ParameterListWidget(self.fitting_model, self.lstParams, self)
        self._parameter_list_widget.parameterChanged.connect(self._updateFitButtonState)
        self._updateFitButtonState()

    def _destroyParameterListWidget(self):
        self._parameter_list_widget.parameterChanged.disconnect(self._updateFitButtonState)
        self._parameter_list_widget.cleanup()
        self._parameter_list_widget.deleteLater()

    def recreateParameterListWidget(self):
        self._destroyParameterListWidget()
        self._createParameterListWidget()

    def _updateFitButtonState(self):
        self.cmdFit.setEnabled(self._fitting_model.can_fit)

    def initCategoryOptions(self):
        for category_name in self._categories.master_category_dict.keys():
            self.cbCategory.addItem(category_name)

    def onChangeCategory(self):
        # TODO: Add structure factor as well.
        # The typing here is a bit dodgy. The `list[str | bool]` should really
        # be `tuple[str, bool]` but this needs to work with what the
        # `Categories` class produces.
        new_category_name = self.cbCategory.currentText()
        self.cbModel.clear()
        category_models: list[list[str | bool]] = self._categories.master_category_dict[new_category_name]
        for model_name, model_enabled in category_models:
            if model_enabled:
                self.cbModel.addItem(cast(str, model_name))

    @property
    def current_model_name(self) -> str:
        return self.cbModel.currentText()

    def onModelChange(self):
        self._fitting_model = NewFittingModel(self._data, load_model_info(self.current_model_name))
        self.recreateParameterListWidget()

    def setEnablementForDataLoaded(self):
        if not self._data:
            # No data loaded, so we don't need to set any of these fields.
            return
        self.label.setText(f"Data loaded from {self._data.name}")
        self.chk2DView.setEnabled(False)
        self.chk2DView.setEnabled(False)

        # TODO: Handle batch fitting.
        # TODO: Send data to other widgets. Although maybe init them in the constructor.

    # Note that `data` is immutable. If the data changes, a new widget should be
    # created. `data` *should not* be reassigned.
    @property
    def data(self) -> SasMeasurement | None:
        return self._data

    @property
    def fitting_model(self) -> NewFittingModel:
        return self._fitting_model

    @property
    def is2D(self) -> bool:
        return self._data.dataset_type == two_dim if self._data else self.chk2DView.isChecked()

    def onFit(self):
        fit_data = self._fitting_model.do_fit()
        self._parameter_list_widget.updateTreeFromParameters()
        self._parent_perspective.onNewFit(fit_data)
