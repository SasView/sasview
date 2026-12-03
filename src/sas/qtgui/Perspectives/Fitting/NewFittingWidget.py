from sasdata.dataset_types import two_dim
from sas.qtgui.Perspectives.Fitting.UI.FittingWidgetUI import Ui_FittingWidgetUI
from sasdata.data import SasMeasurement
from PySide6.QtWidgets import QWidget


class NewFittingWidget(QWidget, Ui_FittingWidgetUI):
    _data: SasMeasurement | None

    def __init__(self, parent: QWidget | None = None, data: SasMeasurement | None = None):
        super().__init__(parent)
        self._data = data
        self.setupUi(self)

    # Note that `data` is immutable. If the data changes, a new widget should be
    # created. `data` *should not* be reassigned.
    @property
    def data(self) -> SasMeasurement | None:
        return self._data

    @property
    def is2D(self) -> bool:
        return self._data.dataset_type == two_dim if self._data else self.chk2DView.isChecked()
