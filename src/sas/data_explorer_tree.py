import logging
from collections.abc import Iterator
from typing import TYPE_CHECKING, cast

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QCursor, QPalette
from PySide6.QtWidgets import QAbstractItemView, QDialog, QTreeWidget, QTreeWidgetItem, QWidget

from sasdata.data import SasData
from sasdata.trend import NamedTrend, Trend

from sas.data_explorer_drop_hint import AddDataRow
from sas.data_explorer_error_message import DataExplorerErrorMessage
from sas.data_explorer_filter_button import FILTER_TYPES
from sas.data_explorer_menu import DataExplorerMenu, DataExplorerMenuAction
from sas.data_manager import NewDataManager as DataManager
from sas.data_manager import TrackedData
from sas.qtgui.MainWindow.DataViewer import DataViewer
from sas.qtgui.MainWindow.TrendCreation import TrendCreation
from sas.refactored import Perspective
from sas.refactored_plotting.ModifierCreator import ModifierCreator
from sas.refactored_plotting.PlotModifiers import PlotModifier
from sas.tracked_objects import TrackedPlot

if TYPE_CHECKING:
    from sas.refactored_data_explorer import NewDataExplorer


# TODO: Is this the right place for this?
def tracked_data_name(data: TrackedData) -> str:
    if isinstance(data, SasData):
        return data.name
    elif isinstance(data, NamedTrend):
        return data.name
    elif isinstance(data, Trend):
        # Trends created in the data explorer should be named trends. If they're
        # not, that indicates something has gone wrong. We won't fail here, but
        # instead log a warning.
        logging.warning("Trend doesn't have a name. This shouldn't be happening.")
        return 'Unnamed Trend'
    elif isinstance(data, PlotModifier):
        return data.explorer_item_name
    else:
        return data.formatName


def tracked_data_type(data: TrackedData) -> str:
    """The filter key (see FILTER_TYPES) for the kind of item this is."""
    if isinstance(data, Perspective):
        return "Perspective"
    if isinstance(data, Trend):
        return "Trend"
    if isinstance(data, TrackedPlot):
        return "Plot"
    # TODO: Theories aren't tracked yet; classify them once they are.
    return "Data"


class DataExplorerTree(QTreeWidget):
    current_datum_removed = Signal()
    view_data_activated = Signal()
    load_requested = Signal()

    def __init__(
        self, data_manager: DataManager, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self._data_manager = data_manager
        self._data_manager.data_added.connect(self.addToTable)
        self._data_manager.data_removed.connect(self.removeFromTable)
        self._data_manager.reference_added.connect(self.addReference)
        self._data_manager.reference_removed.connect(self.removeReference)
        self._data_manager.data_changed.connect(self.onDataChanged)
        _ = self.view_data_activated.connect(self.showViewData)

        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        _ = self.customContextMenuRequested.connect(self.showContextMenu)
        self.headerItem().setHidden(True)
        self._addLoadRow()

        self._shown_types: set[str] = set(FILTER_TYPES)

    @property
    def _data_explorer(self) -> "NewDataExplorer":
        return cast( "NewDataExplorer", self.parent())

    def initTable(self):
        self.clear()
        self.setColumnCount(1)
        self.header().setStretchLastSection(True)
        self._addLoadRow()

    def _addLoadRow(self):
        """Add a last row that offers to load more data, so there's always a way
        to load files from the list itself. New data is inserted above it."""
        self._load_row = QTreeWidgetItem()
        # Not selectable, and skipped by keyboard navigation.
        self._load_row.setFlags(Qt.ItemFlag.NoItemFlags)
        self.addTopLevelItem(self._load_row)
        self.load_hint = AddDataRow()
        self.load_hint.load_requested.connect(self.load_requested)
        # Zero width so the row never forces a horizontal scrollbar.
        self._load_row.setSizeHint(0, QSize(0, self.load_hint.sizeHint().height()))
        self.setItemWidget(self._load_row, 0, self.load_hint)

    def setDropActive(self, active: bool):
        """Highlight the load row while files are being dragged over the explorer."""
        self.load_hint.setActive(active)

    def _dataItems(self, root: QTreeWidgetItem | None = None) -> list[QTreeWidgetItem]:
        """The data items directly under root (the top level by default)."""
        if root is None:
            root = self.invisibleRootItem()
        return [root.child(i) for i in range(root.childCount()) if root.child(i) is not self._load_row]

    def dataItemCount(self) -> int:
        """Number of top level data items (the load row isn't counted)."""
        return len(self._dataItems())

    # These methods listen to the data manager's signals, keeping the tree in sync with it. Each top-level item is a
    # top-level item of the data manager, with the objects it references as its children.

    def _makeItem(self, datum: TrackedData, borrowed: bool = False) -> QTreeWidgetItem:
        """An item for datum, with items for everything it references below it.
        borrowed marks it as used by the item above, rather than part of it."""
        item = QTreeWidgetItem([tracked_data_name(datum)])
        item.setData(0, Qt.ItemDataRole.UserRole, datum)
        if borrowed:
            font = item.font(0)
            font.setItalic(True)
            item.setFont(0, font)
            item.setToolTip(0, "Used by the item above, but not part of it")
        for target in self._data_manager.references_of(datum):
            item.addChild(self._makeChild(datum, target))
        return item

    def _makeChild(self, holder: TrackedData, target: TrackedData) -> QTreeWidgetItem:
        return self._makeItem(target, borrowed=not self._data_manager.owns(holder, target))

    def _allDataItems(self, root: QTreeWidgetItem | None = None) -> Iterator[QTreeWidgetItem]:
        """All the data items under root (the whole tree by default), at any depth."""
        for item in self._dataItems(root):
            yield item
            yield from self._allDataItems(item)

    def _itemsOf(self, datum: TrackedData) -> list[QTreeWidgetItem]:
        """All the items showing datum, wherever they are in the tree."""
        return [item for item in self._allDataItems() if item.data(0, Qt.ItemDataRole.UserRole) is datum]

    def addToTable(self, datum: TrackedData):
        item = self._makeItem(datum)
        self.insertTopLevelItem(self.indexOfTopLevelItem(self._load_row), item)
        self._apply_filter(item, recursive=True)

    def removeFromTable(self, datum: TrackedData):
        root = self.invisibleRootItem()
        for item in self._itemsOf(datum):
            if item.parent() is None:
                root.removeChild(item)

    def addReference(self, holder: TrackedData, target: TrackedData):
        for item in self._itemsOf(holder):
            child = self._makeChild(holder, target)
            item.addChild(child)
            self._apply_filter(child, recursive=True)
        # The new reference may have changed some names, so update those.
        self.updateNames()

    def removeReference(self, holder: TrackedData, target: TrackedData):
        for item in self._itemsOf(holder):
            for child in self._dataItems(item):
                if child.data(0, Qt.ItemDataRole.UserRole) is target:
                    item.removeChild(child)
                    break
        self.updateNames()

    def setShownTypes(self, shown_types: set[str]):
        """Show only the items whose type (see tracked_data_type) is in
        shown_types. Hiding an item hides everything under it."""
        self._shown_types = set(shown_types)
        for item in self._dataItems(self.invisibleRootItem()):
            self._apply_filter(item, recursive=True)

    def _apply_filter(self, item: QTreeWidgetItem, recursive: bool = False):
        datum = cast(TrackedData, item.data(0, Qt.ItemDataRole.UserRole))
        item.setHidden(tracked_data_type(datum) not in self._shown_types)

        # deselect all hidden items to avoid accidental interactions with them
        if not self._is_visible(item):
            item.setSelected(False)
        if recursive:
            for child in self._dataItems(item):
                self._apply_filter(child, recursive=True)

    @staticmethod
    def _is_visible(item: QTreeWidgetItem | None) -> bool:
        while item is not None:
            if item.isHidden():
                return False
            item = item.parent()
        return True

    def onDataChanged(self, datum: TrackedData):
        # Names depend on references, which holders only store after reference_added (e.g. "Plot of ...").
        self.updateNames()

    def updateNames(self):
        """Refresh the names of all data items."""
        for item in self._allDataItems():
            item.setText(0, tracked_data_name(item.data(0, Qt.ItemDataRole.UserRole)))

    def showContextMenu(self):
        send_to = all([isinstance(datum, SasData) or isinstance(datum, Trend) for datum in self.currentTrackedData])
        view_data = len(self.currentTrackedData) == 1 and isinstance(self.currentTrackedData[0], SasData)
        make_trend = len(self.currentTrackedData) > 1 and all([isinstance(datum, SasData) for datum in self.currentTrackedData])
        plot = len(self.currentTrackedData) == 1 and isinstance(self.currentTrackedDatum, SasData)
        create_modifier = len(self.currentTrackedData) == 1 and isinstance(self.currentTrackedDatum, TrackedPlot)
        menu = DataExplorerMenu(self, self._data_manager, send_to, view_data, make_trend, plot, create_modifier)
        action = menu.exec(QCursor.pos())
        # Result will be None if the user exited the menu without selecting anything.
        if action is None:
            return
        result: DataExplorerMenuAction = action.data()
        match result.action:
            case "remove":
                # TODO: Work for all data.
                self.current_datum_removed.emit()
            case "view_data":
                self.view_data_activated.emit()
            case "send_to":
                assert result.action_data is not None, "send_to actions always carry a perspective"
                self.sendToPerspective(result.action_data, self.currentTrackedData)
            case "make_trend":
                trend_data = cast(list[SasData], self.currentTrackedData)
                trend_creation_dialog = TrendCreation(trend_data, self._data_manager.default_new_trend_name)
                creation_result = trend_creation_dialog.exec()
                if creation_result == QDialog.DialogCode.Accepted:
                    self._data_manager.register_trend(trend_creation_dialog.proposed_trend)
            case "plot":
                self._data_explorer.onPlot()
            case "create_modifier":
                dialog = ModifierCreator()
                modifier_result = dialog.exec()
                if modifier_result == QDialog.DialogCode.Accepted:
                    modifier = dialog.proposed_modifier
                    self._data_manager.add_data(modifier)
                    plot = cast(TrackedPlot, self.currentTrackedDatum)
                    plot.modifiers.append(self._data_manager.reference(plot, modifier))
                    self._data_manager.notify_changed(plot)

    def sendToPerspective(self, perspective: Perspective, data: list[TrackedData]):
        """Send the given data to the given perspective. If any of the data can't be sent, show an error message instead."""
        try:
            perspective.acceptData(data)
        except ValueError as err:
            box = DataExplorerErrorMessage(self, [err])
            box.show()

    def dimUnaccepted(self, perspective: Perspective | None):
        """Dim the top level data items that can't be sent to the given perspective. Passing None clears all dimming."""
        dimmed = self.palette().brush(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text)
        for item in self._dataItems():
            datum = cast(TrackedData, item.data(0, Qt.ItemDataRole.UserRole))
            if isinstance(datum, Perspective):
                continue
            if perspective is not None and not perspective.canAccept(datum):
                item.setForeground(0, dimmed)
            else:
                item.setData(0, Qt.ItemDataRole.ForegroundRole, None)

    def showViewData(self):
        trends = self._data_manager.dependents_of(self.currentTrackedDatum, Trend)
        trend = trends[0] if trends else None
        viewer = DataViewer(self.currentTrackedDatum, trend)
        viewer.exec()

    @property
    def currentTrackedDatum(self) -> TrackedData | None:
        if len(self.currentTrackedData) == 0:
            return None
        return self.currentTrackedData[0]

    @property
    def currentTrackedData(self) -> list[TrackedData]:
        # items = self.selectedItems()
        # for item in items:
        #     item.index
        return [
            item.data(0, Qt.ItemDataRole.UserRole)
            for item in self.selectedItems()
            if item is not self._load_row
        ]

    # Annoyingly, there is no way to get all the items in a tree. So we have to
    # do this recursively instead.
    def setCurrentTrackedDatum(
        self, datum: TrackedData, root: QTreeWidgetItem | None = None
    ):
        if root is None:
            root = self.invisibleRootItem()
        for item in self._dataItems(root):
            item_datum = cast(TrackedData, item.data(0, Qt.ItemDataRole.UserRole))
            if item_datum is datum:
                self.setCurrentItem(item)
                return
            self.setCurrentTrackedDatum(datum, item)
