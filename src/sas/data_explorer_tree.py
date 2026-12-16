from collections.abc import Iterator
from typing import TYPE_CHECKING, cast

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QCursor, QPalette
from PySide6.QtWidgets import QAbstractItemView, QDialog, QTreeWidget, QTreeWidgetItem, QWidget

from sas.data_explorer_drop_hint import AddDataRow
from sas.data_explorer_error_message import DataExplorerErrorMessage
from sas.data_explorer_menu import DataExplorerMenu, DataExplorerMenuAction
from sas.data_items import PlotItem, SasDataItem, TrendItem
from sas.data_manager import NewDataManager as DataManager
from sas.data_references import IndependentReference, Reference
from sas.qtgui.MainWindow.DataViewer import DataViewer
from sas.qtgui.MainWindow.TrendCreation import TrendCreation
from sas.refactored import Perspective
from sas.refactored_plotting.ModifierCreator import ModifierCreator
from sas.stored_item import ItemCategory, StoredItem

if TYPE_CHECKING:
    from sas.refactored_data_explorer import NewDataExplorer


class DataExplorerTree(QTreeWidget):
    current_datum_removed = Signal()
    view_data_activated = Signal()
    load_requested = Signal()

    def __init__(
        self, data_manager: DataManager, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self._data_manager = data_manager
        self._data_manager.item_added.connect(self.addToTable)
        self._data_manager.item_removed.connect(self.removeFromTable)
        self._data_manager.reference_added.connect(self.addReference)
        self._data_manager.reference_removed.connect(self.removeReference)
        self._data_manager.item_changed.connect(self.onItemChanged)
        _ = self.view_data_activated.connect(self.showViewData)

        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        _ = self.customContextMenuRequested.connect(self.showContextMenu)
        self.headerItem().setHidden(True)
        self._addLoadRow()

        self._shown_types: set[ItemCategory] = set(ItemCategory)
        # The objects an item made and handed over to the data manager (see `IndependentReference`), keyed by id, with
        # that item. Each is shown under that item instead of at the top level, until the item releases it.
        self._handed_over: dict[int, tuple[StoredItem, StoredItem]] = {}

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

    def _makeItem(self, datum: StoredItem, borrowed: bool = False) -> QTreeWidgetItem:
        """An item for datum, with items for everything it references below it.
        borrowed marks it as used by the item above, rather than part of it."""
        item = QTreeWidgetItem([datum.display_name])
        item.setData(0, Qt.ItemDataRole.UserRole, datum)
        if borrowed:
            font = item.font(0)
            font.setItalic(True)
            item.setFont(0, font)
            item.setToolTip(0, "Used by the item above, but not part of it")
        for target in self._data_manager.references_of(datum):
            item.addChild(self._makeChild(datum, target))
        return item

    def _makeChild(self, holder: StoredItem, target: StoredItem) -> QTreeWidgetItem:
        made_by_holder = self._data_manager.owns(holder, target) or self._handedOverBy(target) is holder
        return self._makeItem(target, borrowed=not made_by_holder)

    def _handedOverBy(self, datum: StoredItem) -> StoredItem | None:
        """The item that made datum and handed it over to the data manager, while it holds datum."""
        maker, _ = self._handed_over.get(id(datum), (None, None))
        return maker

    def _applyFilterAtTopLevel(self, datum: StoredItem):
        for item in self._itemsOf(datum):
            if item.parent() is None:
                self._apply_filter(item, recursive=True)

    def _allDataItems(self, root: QTreeWidgetItem | None = None) -> Iterator[QTreeWidgetItem]:
        """All the data items under root (the whole tree by default), at any depth."""
        for item in self._dataItems(root):
            yield item
            yield from self._allDataItems(item)

    def _itemsOf(self, datum: StoredItem) -> list[QTreeWidgetItem]:
        """All the items showing datum, wherever they are in the tree."""
        return [item for item in self._allDataItems() if item.data(0, Qt.ItemDataRole.UserRole) is datum]

    def addToTable(self, datum: StoredItem):
        item = self._makeItem(datum)
        self.insertTopLevelItem(self.indexOfTopLevelItem(self._load_row), item)
        self._apply_filter(item, recursive=True)

    def removeFromTable(self, datum: StoredItem):
        root = self.invisibleRootItem()
        for item in self._itemsOf(datum):
            if item.parent() is None:
                root.removeChild(item)

    def addReference(self, holder: StoredItem, target: StoredItem, kind: type[Reference]):
        if issubclass(kind, IndependentReference):
            self._handed_over[id(target)] = (holder, target)
            self._applyFilterAtTopLevel(target)
        for item in self._itemsOf(holder):
            child = self._makeChild(holder, target)
            item.addChild(child)
            self._apply_filter(child, recursive=True)
        # The new reference may have changed some names, so update those.
        self.updateNames()

    def removeReference(self, holder: StoredItem, target: StoredItem, kind: type[Reference]):
        for item in self._itemsOf(holder):
            for child in self._dataItems(item):
                if child.data(0, Qt.ItemDataRole.UserRole) is target:
                    item.removeChild(child)
                    break
        if issubclass(kind, IndependentReference):
            del self._handed_over[id(target)]
            self._applyFilterAtTopLevel(target)
        self.updateNames()

    def setShownTypes(self, shown_types: set[ItemCategory]):
        """Show only the items whose category (see `StoredItem.category`) is in
        shown_types. Hiding an item hides everything under it."""
        self._shown_types = set(shown_types)
        for item in self._dataItems(self.invisibleRootItem()):
            self._apply_filter(item, recursive=True)

    def _apply_filter(self, item: QTreeWidgetItem, recursive: bool = False):
        datum = cast(StoredItem, item.data(0, Qt.ItemDataRole.UserRole))
        shown_elsewhere = item.parent() is None and id(datum) in self._handed_over  # Under the item that made it.
        item.setHidden(shown_elsewhere or datum.category not in self._shown_types)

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

    def onItemChanged(self, datum: StoredItem):
        # Names depend on references, which holders only store after reference_added (e.g. "Plot of ...").
        self.updateNames()

    def updateNames(self):
        """Refresh the names of all data items."""
        for item in self._allDataItems():
            item.setText(0, cast(StoredItem, item.data(0, Qt.ItemDataRole.UserRole)).display_name)

    def showContextMenu(self):
        view_data = len(self.currentStoredItems) == 1 and isinstance(self.currentStoredItems[0], SasDataItem)
        make_trend = len(self.currentStoredItems) > 1 and all([isinstance(datum, SasDataItem) for datum in self.currentStoredItems])
        plot = len(self.currentStoredItems) == 1 and isinstance(self.currentStoredItem, SasDataItem)
        create_modifier = len(self.currentStoredItems) == 1 and isinstance(self.currentStoredItem, PlotItem)
        menu = DataExplorerMenu(self, self._data_manager, self.currentStoredItems, view_data, make_trend, plot,
                                create_modifier)
        action = menu.exec(QCursor.pos())
        # Result will be None if the user exited the menu without selecting anything.
        if action is None:
            return
        result: DataExplorerMenuAction = action.data()
        match result.action:
            case "remove":
                self.current_datum_removed.emit()
            case "view_data":
                self.view_data_activated.emit()
            case "send_to":
                assert result.action_data is not None, "send_to actions always carry a perspective"
                self.sendToPerspective(result.action_data, self.currentStoredItems)
            case "make_trend":
                trend_data = cast(list[SasDataItem], self.currentStoredItems)
                default_name = f"Trend #{len(self._data_manager.items_of_type(TrendItem)) + 1}"
                trend_creation_dialog = TrendCreation([datum.sas_data for datum in trend_data], default_name)
                creation_result = trend_creation_dialog.exec()
                if creation_result == QDialog.DialogCode.Accepted:
                    trend = TrendItem(trend_creation_dialog.proposed_trend)
                    self._data_manager.register_item(None, trend)
                    trend.data.extend(self._data_manager.add_reference(trend, datum) for datum in trend_data)
            case "plot":
                self._data_explorer.onPlot()
            case "create_modifier":
                dialog = ModifierCreator()
                modifier_result = dialog.exec()
                if modifier_result == QDialog.DialogCode.Accepted:
                    modifier = dialog.proposed_modifier
                    plot = cast(PlotItem, self.currentStoredItem)
                    plot.modifiers.append(self._data_manager.register_item(plot, modifier))
                    self._data_manager.notify_changed(plot)

    def sendToPerspective(self, perspective: Perspective, data: list[StoredItem]):
        """Send the given data to the given perspective. If any of the data can't be sent, show an error message instead."""
        try:
            perspective.accept_data(data)
        except ValueError as err:
            box = DataExplorerErrorMessage(self, [err])
            box.show()

    def dimUnaccepted(self, perspective: Perspective | None):
        """Dim the top level data items that can't be sent to the given perspective. Passing None clears all dimming."""
        dimmed = self.palette().brush(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text)
        for item in self._dataItems():
            datum = cast(StoredItem, item.data(0, Qt.ItemDataRole.UserRole))
            if isinstance(datum, Perspective):
                continue
            if perspective is not None and not perspective.can_accept(datum):
                item.setForeground(0, dimmed)
            else:
                item.setData(0, Qt.ItemDataRole.ForegroundRole, None)

    def showViewData(self):
        datum = cast(SasDataItem, self.currentStoredItem)
        trends = self._data_manager.dependents_of(datum, TrendItem)
        viewer = DataViewer(datum.sas_data, trends[0].trend if trends else None)
        viewer.exec()

    @property
    def currentStoredItem(self) -> StoredItem | None:
        if len(self.currentStoredItems) == 0:
            return None
        return self.currentStoredItems[0]

    @property
    def currentStoredItems(self) -> list[StoredItem]:
        """The selected objects. Each is listed once, even if it is selected in several places in the tree."""
        selected: list[StoredItem] = []
        for item in self.selectedItems():
            datum = item.data(0, Qt.ItemDataRole.UserRole)
            if item is not self._load_row and not any(datum is seen for seen in selected):
                selected.append(datum)
        return selected

    # Annoyingly, there is no way to get all the items in a tree. So we have to
    # do this recursively instead.
    def setCurrentStoredItem(
        self, datum: StoredItem, root: QTreeWidgetItem | None = None
    ):
        if root is None:
            root = self.invisibleRootItem()
        for item in self._dataItems(root):
            item_datum = cast(StoredItem, item.data(0, Qt.ItemDataRole.UserRole))
            if item_datum is datum:
                self.setCurrentItem(item)
                return
            self.setCurrentStoredItem(datum, item)
