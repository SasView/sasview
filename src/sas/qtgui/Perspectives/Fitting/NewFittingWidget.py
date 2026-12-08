from sas.qtgui.MainWindow.CategoryManager import Categories
from sas.qtgui.Perspectives.Fitting.NewFittingModel import NewFittingModel
from sasmodels.sasview_model import SasviewModel
from sasdata.dataset_types import two_dim
from sas.qtgui.Perspectives.Fitting.UI.FittingWidgetUI import Ui_FittingWidgetUI
from sasdata.data import SasMeasurement
from PySide6.QtWidgets import QWidget


class NewFittingWidget(QWidget, Ui_FittingWidgetUI):
    _data: SasMeasurement | None
    _fitting_model: NewFittingModel
    _categories: Categories

    def __init__(self, parent: QWidget | None = None, data: SasMeasurement | None = None):
        super().__init__(parent)
        self._data = data
        self._fitting_model = NewFittingModel(data, None)
        self._categories = Categories()
        self.setupUi(self)
        self.setEnablementForDataLoaded()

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
    def is2D(self) -> bool:
        return self._data.dataset_type == two_dim if self._data else self.chk2DView.isChecked()
