from sasdata.dataset_types import two_dim
from sas.qtgui.Perspectives.Fitting.UI.FittingWidgetUI import Ui_FittingWidgetUI
from sasdata.data import SasMeasurement
from PySide6.QtWidgets import QWidget


class NewFittingWidget(QWidget, Ui_FittingWidgetUI):
    data: SasMeasurement | None

    def __init__(self, parent: QWidget | None = None, data: SasMeasurement | None = None):
        super().__init__(parent)
        self.data = data
        self.setupUi(self)

    @property
    def is2D(self) -> bool:
        return self.data.dataset_type == two_dim if self.data else self.chk2DView.isChecked()
