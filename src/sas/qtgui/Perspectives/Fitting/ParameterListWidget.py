"""
ParameterListWidget - Encapsulates parameter list UI and logic.

This widget handles parameter selection, constraints, and editing for a parameter table,
reducing the complexity in FittingWidget.
"""
import logging
import math
from collections.abc import Callable
from enum import IntEnum
from typing import cast

from bumps.parameter import Parameter
from PySide6 import QtCore, QtGui, QtWidgets
from PySide6.QtGui import QStandardItem, QStandardItemModel
from PySide6.QtWidgets import QAbstractItemView, QTreeView

from sasdata.quantities import units
from sasdata.quantities.units import NamedUnit

from sas.qtgui.Perspectives.Fitting.FittingUtilities import addHeadersToModel
from sas.qtgui.Perspectives.Fitting.NewFittingModel import NewFittingModel

logger = logging.getLogger(__name__)

PARAMETER_LIST_STYLESHEET = """

    QTreeView {
        paint-alternating-row-colors-for-empty-area:0;
    }

    QTreeView::item {
        border: 1px;
        padding: 2px 1px;
    }

    QTreeView::item:hover {
        background: qlineargradient(x1: 0, y1: 0, x2: 0, y2: 1, stop: 0 #e7effd, stop: 1 #cbdaf1);
        border: 1px solid #bfcde4;
    }

    QTreeView::item:selected {
        border: 1px solid #567dbc;
    }

    QTreeView::item:selected:active{
        background: qlineargradient(x1: 0, y1: 0, x2: 0, y2: 1, stop: 0 #6ea1f1, stop: 1 #567dbc);
    }

    QTreeView::item:selected:!active {
        background: qlineargradient(x1: 0, y1: 0, x2: 0, y2: 1, stop: 0 #6b9be8, stop: 1 #577fbf);
    }
    """


class ParameterColumn(IntEnum):
    NAME = 0
    VALUE = 1
    MIN = 2
    MAX = 3
    UNITS = 4


def _set_checked(item: QStandardItem, checked: bool):
    item.setCheckState(QtCore.Qt.CheckState.Checked if checked else QtCore.Qt.CheckState.Unchecked)


def _is_checked(item: QStandardItem) -> bool:
    return item.checkState() == QtCore.Qt.CheckState.Checked


def _c_locale() -> QtCore.QLocale:
    locale = QtCore.QLocale.c()
    locale.setNumberOptions(QtCore.QLocale.NumberOption.RejectGroupSeparator)
    return locale


def _format_unit(unit: NamedUnit) -> str:
    if unit == units.none:
        return "No Unit"
    return cast(str, unit.symbol)


class _BoundValidator(QtGui.QDoubleValidator):
    """QDoubleValidator that also accepts inf/-inf when within [bottom(), top()]."""

    def validate(self, input_str: str, pos: int):
        state, text, cursor = super().validate(input_str, pos)
        if state != QtGui.QValidator.State.Invalid:
            return state, text, cursor

        stripped = input_str.strip().lower()
        allowed: list[str] = []
        if math.isinf(self.top()) and self.top() > 0:
            allowed.extend(("inf", "+inf"))
        if math.isinf(self.bottom()) and self.bottom() < 0:
            allowed.append("-inf")

        if stripped in allowed:
            return QtGui.QValidator.State.Acceptable, input_str, pos
        if stripped and any(target.startswith(stripped) for target in allowed):
            return QtGui.QValidator.State.Intermediate, input_str, pos
        return state, text, cursor


class _ParameterItemDelegate(QtWidgets.QStyledItemDelegate):
    def __init__(self, fitting_model: NewFittingModel, parent: QtCore.QObject | None = None):
        super().__init__(parent)
        self._fitting_model = fitting_model
        self._locale = _c_locale()

    def createEditor(self, parent, option, index):
        editor = super().createEditor(parent, option, index)
        if not isinstance(editor, QtWidgets.QLineEdit) or not self._fitting_model.model:
            return editor

        param = self._fitting_model.model_params.params[index.row()]
        lo, hi = param.prior.limits
        hard_lo, hard_hi = param.limits

        match index.column():
            case ParameterColumn.VALUE:
                validator = QtGui.QDoubleValidator(lo, hi, 1000, editor)
            case ParameterColumn.MIN:
                validator = _BoundValidator(hard_lo, param.value, 1000, editor)
            case ParameterColumn.MAX:
                validator = _BoundValidator(param.value, hard_hi, 1000, editor)
            case _:
                return editor

        validator.setLocale(self._locale)
        editor.setValidator(validator)
        return editor


class ParameterListWidget(QtWidgets.QWidget):
    """
    Widget for managing a parameter list with selection, constraints, and editing capabilities.

    This encapsulates the lstParams, lstPoly, and lstMagnetic functionality from FittingWidget.
    """

    # Signals
    selectionChangedSignal = QtCore.Signal(list)  # list of selected row indices
    parameterSelectedSignal = QtCore.Signal(bool)  # parameter selected/deselected for fitting
    constraintRequestedSignal = QtCore.Signal(str, list)  # action type, selected rows
    parameterChanged = QtCore.Signal()

    # Fields
    _qt_tree_model: QStandardItemModel
    _delegate: _ParameterItemDelegate | None
    _tree_view_setup: bool

    def __init__(
        self,
        fitting_model: NewFittingModel,
        parameter_tree: QTreeView,
        parent: QtWidgets.QWidget | None = None,
        model_key: str = "standard"
    ) -> None:
        """
        Initialize the ParameterListWidget.

        Args:
            model: The NewFittingModel the parameters should be derived from.
            parent: Parent widget
            model_key: Key identifying this model ("standard", "poly", "magnet")
        """
        super().__init__(parent)

        self.tree_view = parameter_tree
        self._qt_tree_model = QStandardItemModel(self)
        self._delegate = None
        self._tree_view_setup = False
        self.tree_view.setModel(self._qt_tree_model)
        self.fitting_model = fitting_model
        if self.fitting_model.model:
            for param in self.fitting_model.model_params.params:
                self.addParameterToTree(param)
            self._setupTreeView()
        # TODO: This may be inferred from the fittng model instead.
        self.model_key = model_key

        # Callbacks for constraint checking (set by parent)
        self.rowHasConstraint: Callable[[int, str], bool] | None = None
        self.rowHasActiveConstraint: Callable[[int, str], bool] | None = None

        # Callbacks for actions (set by parent)
        self.onAddSimpleConstraint: Callable[[], None] | None = None
        self.onDeleteConstraint: Callable[[], None] | None = None
        self.onEditConstraint: Callable[[], None] | None = None
        self.onShowMultiConstraint: Callable[[QtWidgets.QTreeView], None] | None = None
        self.onSelectParameters: Callable[[], None] | None = None
        self.onDeselectParameters: Callable[[], None] | None = None
        self.onShowModelDescription: Callable[[], QtWidgets.QMenu] | None = None


    def _getUnitText(self, param: Parameter) -> str:
        assert self.fitting_model
        assert param.name, "Parameter has no name."
        try:
            unit = self.fitting_model.get_parameter_unit(param)
            return _format_unit(unit)
        except ValueError:
            # The unit can't be parsed as a NamedUnit, so just print it raw.
            return self.fitting_model.get_raw_parameter_unit(param)

    def addParameterToTree(self, param: Parameter):
        name_item = QStandardItem(param.name if param.name else str(param.id))
        name_item.setCheckable(True)
        _set_checked(name_item, not param.fixed)
        value_item = QStandardItem(str(param.value))
        lower_bound, upper_bound = param.prior.limits
        lower_limit_item = QStandardItem(str(lower_bound))
        upper_limit_item = QStandardItem(str(upper_bound))
        units_item = QStandardItem(self._getUnitText(param))
        items: list[QStandardItem] = [name_item, value_item, lower_limit_item, upper_limit_item, units_item]
        name_item.setEditable(False)
        units_item.setEditable(False)
        self._qt_tree_model.appendRow(items)

    def _setupTreeView(self) -> None:
        """Configure the tree view with context menu."""
        self.tree_view.setStyleSheet(PARAMETER_LIST_STYLESHEET)
        addHeadersToModel(self.tree_view.model())
        self._delegate = _ParameterItemDelegate(self.fitting_model, self)
        self.tree_view.setItemDelegate(self._delegate)
        self.tree_view.setEditTriggers(QAbstractItemView.CurrentChanged|QAbstractItemView.DoubleClicked|QAbstractItemView.EditKeyPressed|QAbstractItemView.SelectedClicked)
        self.tree_view.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.tree_view.setContextMenuPolicy(QtCore.Qt.CustomContextMenu)
        self.tree_view.customContextMenuRequested.connect(self.showContextMenu)
        self.tree_view.selectionModel().selectionChanged.connect(self._onSelectionChanged)
        self._qt_tree_model.itemChanged.connect(self._onItemChanged)
        self._tree_view_setup = True

    def cleanup(self):
        """Disconnect signals attached to the shared tree view and internal model."""
        if not self._tree_view_setup:
            return
        self.tree_view.customContextMenuRequested.disconnect(self.showContextMenu)
        if self.tree_view.model() is self._qt_tree_model:
            selection_model = self.tree_view.selectionModel()
            if selection_model is not None:
                selection_model.selectionChanged.disconnect(self._onSelectionChanged)
        self._qt_tree_model.itemChanged.disconnect(self._onItemChanged)
        self._tree_view_setup = False

    def updateTreeFromParameters(self):
        if not self.fitting_model.model:
            return
        with QtCore.QSignalBlocker(self._qt_tree_model):
            for row, param in enumerate(self.fitting_model.model_params.params):
                lower_bound, upper_bound = param.prior.limits
                _set_checked(self._qt_tree_model.item(row, ParameterColumn.NAME), not param.fixed)
                self._qt_tree_model.item(row, ParameterColumn.VALUE).setText(str(param.value))
                self._qt_tree_model.item(row, ParameterColumn.MIN).setText(str(lower_bound))
                self._qt_tree_model.item(row, ParameterColumn.MAX).setText(str(upper_bound))

    def _syncCellFromParam(self, item: QStandardItem, param: Parameter):
        with QtCore.QSignalBlocker(self._qt_tree_model):
            match item.column():
                # Name column is also where the selection checkbox is.
                case ParameterColumn.NAME:
                    _set_checked(item, not param.fixed)
                case ParameterColumn.VALUE:
                    item.setText(str(param.value))
                case ParameterColumn.MIN:
                    item.setText(str(param.prior.limits[0]))
                case ParameterColumn.MAX:
                    item.setText(str(param.prior.limits[1]))

    def _onItemChanged(self, item: QStandardItem):
        row = item.row()
        param_name = self._qt_tree_model.item(row, ParameterColumn.NAME).text()
        param = self.fitting_model.model_params.params[row]

        try:
            match item.column():
                case ParameterColumn.NAME:
                    self.fitting_model.set_parameter(param_name, fixed=not _is_checked(item))
                case ParameterColumn.VALUE:
                    self.fitting_model.set_parameter(param_name, value=float(item.text()))
                case ParameterColumn.MIN:
                    new_val = float(item.text())
                    self.fitting_model.set_parameter(param_name, lower_bound=new_val)
                    if param.prior.limits[0] != new_val:
                        raise ValueError
                case ParameterColumn.MAX:
                    new_val = float(item.text())
                    self.fitting_model.set_parameter(param_name, upper_bound=new_val)
                    if param.prior.limits[1] != new_val:
                        raise ValueError
                case _:
                    return
        # If the changes were rejected, revert back to what the model holds.
        except ValueError:
            self._syncCellFromParam(item, param)
            return

        self.parameterChanged.emit()

    def _onSelectionChanged(self) -> None:
        """Handle selection changes in the tree view."""
        if not self.tree_view:
            return
        selected_rows = self.getSelectedRows()
        self.selectionChangedSignal.emit(selected_rows)

    def getSelectedRows(self) -> list[int]:
        """
        Get list of selected row indices.

        Returns:
            List of selected row indices that are checkable
        """
        if not self.tree_view:
            return []

        return [s.row() for s in self.tree_view.selectionModel().selectedRows()]

    def showContextMenu(self, position: QtCore.QPoint) -> None:
        """
        Show context specific menu in the parameter table.

        When clicked on parameter(s): fitting/constraints options
        When clicked on white space: model description

        Args:
            position: Position where context menu was requested
        """
        if not self.tree_view:
            return

        rows = self.getSelectedRows()

        if not rows and self.onShowModelDescription:
            # Show model description
            menu = self.onShowModelDescription()
        else:
            # Show parameter context menu
            menu = self.createParameterContextMenu(rows)

        if menu:
            try:
                menu.exec_(self.tree_view.viewport().mapToGlobal(position))
            except AttributeError as ex:
                logger.error("Error generating context menu: %s" % ex)

    def toggleParameterFixed(self, new_value: bool):
        selected_indices = self.tree_view.selectionModel().selectedRows()
        rows = [i.row() for i in selected_indices]
        for i, r in zip(selected_indices, rows):
            # TODO: Need to get this index into a parameter. Might be good if
            # the parameter list in NewFittingModel is exposed, and that way I
            # can just look it up with the row number.
            selected_param = self.fitting_model.get_parameter(r)
            self.fitting_model.set_parameter(selected_param, fixed=new_value)
            self._syncCellFromParam(self._qt_tree_model.itemFromIndex(i), selected_param)
        if selected_indices:
            self.parameterChanged.emit()

    def onSelectParamsForFitting(self):
        self.toggleParameterFixed(False)

    def onDeselectParamsForFitting(self):
        self.toggleParameterFixed(True)

    def createParameterContextMenu(self, rows: list[int]) -> QtWidgets.QMenu | None:
        """
        Create context menu for the parameter selection.

        Args:
            rows: List of selected row indices

        Returns:
            QMenu with context-appropriate actions
        """
        menu = QtWidgets.QMenu()
        num_rows = len(rows)

        if num_rows < 1:
            return menu

        # Build menu text
        param_string = "parameter " if num_rows == 1 else "parameters "
        to_string = "to its current value" if num_rows == 1 else "to their current values"

        # Check constraint status
        has_constraints = False
        has_real_constraints = False

        if self.rowHasConstraint and self.rowHasActiveConstraint:
            has_constraints = any([self.rowHasConstraint(i, self.model_key) for i in rows])
            has_real_constraints = any([self.rowHasActiveConstraint(i, self.model_key) for i in rows])

        # Create actions
        actionSelect = QtGui.QAction(self)
        actionSelect.triggered.connect(self.onSelectParamsForFitting)
        actionSelect.setText("Select " + param_string + " for fitting")

        actionDeselect = QtGui.QAction(self)
        actionDeselect.triggered.connect(self.onDeselectParamsForFitting)
        actionDeselect.setText("De-select " + param_string + " from fitting")

        # TODO: Constraints are commented out for now until simulataneous fitting is supported.
        # actionConstrain = QtGui.QAction(self)
        # actionConstrain.setText("Constrain " + param_string + to_string)

        # actionRemoveConstraint = QtGui.QAction(self)
        # actionRemoveConstraint.setText("Remove constraint")

        # actionEditConstraint = QtGui.QAction(self)
        # actionEditConstraint.setText("Edit constraint")

        # actionMutualMultiConstrain = QtGui.QAction(self)
        # actionMutualMultiConstrain.setText("Mutual constrain of selected parameters...")

        # Build menu
        menu.addAction(actionSelect)
        menu.addAction(actionDeselect)
        menu.addSeparator()

        # if has_constraints:
        #     menu.addAction(actionRemoveConstraint)
        #     if num_rows == 1 and has_real_constraints:
        #         menu.addAction(actionEditConstraint)
        # else:
        #     if num_rows == 2:
        #         menu.addAction(actionMutualMultiConstrain)
        #     else:
        #         menu.addAction(actionConstrain)

        # Connect actions to callbacks
        if self.onSelectParameters:
            actionSelect.triggered.connect(self.onSelectParameters)
        if self.onDeselectParameters:
            actionDeselect.triggered.connect(self.onDeselectParameters)
        # if self.onAddSimpleConstraint:
        #     actionConstrain.triggered.connect(self.onAddSimpleConstraint)
        # if self.onDeleteConstraint:
        #     actionRemoveConstraint.triggered.connect(self.onDeleteConstraint)
        # if self.onEditConstraint:
        #     actionEditConstraint.triggered.connect(self.onEditConstraint)
        # if self.onShowMultiConstraint and self.tree_view:
        #     actionMutualMultiConstrain.triggered.connect(
        #         lambda: self.onShowMultiConstraint(self.tree_view)
        #     )

        return menu

    def setCallbacks(
        self,
        rowHasConstraint: Callable[[int, str], bool] | None = None,
        rowHasActiveConstraint: Callable[[int, str], bool] | None = None,
        onAddSimpleConstraint: Callable[[], None] | None = None,
        onDeleteConstraint: Callable[[], None] | None = None,
        onEditConstraint: Callable[[], None] | None = None,
        onShowMultiConstraint: Callable[[QtWidgets.QTreeView], None] | None = None,
        onSelectParameters: Callable[[], None] | None = None,
        onDeselectParameters: Callable[[], None] | None = None,
        onShowModelDescription: Callable[[], QtWidgets.QMenu] | None = None
    ) -> None:
        """
        Set callback functions for various operations.

        This allows the parent widget to provide implementations without tight coupling.
        """
        if rowHasConstraint:
            self.rowHasConstraint = rowHasConstraint
        if rowHasActiveConstraint:
            self.rowHasActiveConstraint = rowHasActiveConstraint
        if onAddSimpleConstraint:
            self.onAddSimpleConstraint = onAddSimpleConstraint
        if onDeleteConstraint:
            self.onDeleteConstraint = onDeleteConstraint
        if onEditConstraint:
            self.onEditConstraint = onEditConstraint
        if onShowMultiConstraint:
            self.onShowMultiConstraint = onShowMultiConstraint
        if onSelectParameters:
            self.onSelectParameters = onSelectParameters
        if onDeselectParameters:
            self.onDeselectParameters = onDeselectParameters
        if onShowModelDescription:
            self.onShowModelDescription = onShowModelDescription
