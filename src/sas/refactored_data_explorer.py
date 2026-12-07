import logging
import os.path
from collections.abc import Iterator

from PySide6.QtCore import Qt, Signal, Slot
from PySide6.QtGui import QDragEnterEvent, QDragLeaveEvent, QDragMoveEvent, QDropEvent
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from sasdata.data import SasData
from sasdata.data_io.importer import Importer
from sasdata.data_io.importers import AsciiImporter

from sas.ascii_dialog.dialog import AsciiDialog
from sas.data_explorer_drop_hint import DropHint
from sas.data_explorer_filter_button import DataExplorerFilterButton
from sas.data_explorer_tree import DataExplorerTree, tracked_data_name
from sas.data_manager import NewDataManager as DataManager
from sas.data_manager import TrackedData
from sas.dummy_perspective import DummyPerspective
from sas.qtgui.Perspectives.Inversion.InversionWidget import InversionWidget
from sas.qtgui.Utilities.MuMag.MuMag import MuMag
from sas.refactored import Perspective, number_perspective
from sas.tracked_objects import TrackedPlot

# TODO: Eventually, the values (should) never be None.
# FIXME: Linter is complaining about DummyPew
perspectives: dict[str, None | Perspective] = {
    "Corfunc": None,
    "Fitting": None,
    "Invariant": None,
    "Inversion": InversionWidget,
    "Dummy": DummyPerspective,
    "Mumag": MuMag,
}


# TODO: Just using the word 'new' to avoid conflicts. The final version
# shouldn't have that name.
class NewDataExplorer(QWidget):
    new_perspective = Signal(object)

    def __init__(self, data_manager: DataManager, parent: QWidget | None = ...) -> None:
        super().__init__(parent)
        self._data_manager = data_manager
        self.setAcceptDrops(True)

        self.layout = QVBoxLayout(self)

        self.add_data_row = QHBoxLayout()

        self.load_data_row = QPushButton("Load Data", self)
        _ = self.load_data_row.clicked.connect(self.onLoadFile)
        # self.add_perspective = QPushButton("+ New Perspective", self)
        #
        # TODO: This list is temporary. We should have all the perspectives
        # registered somewhere so its easy to add a new one.
        self.add_perspective_button = QComboBox(self)
        self.add_perspective_button.addItem("+ New Perspectives")
        for p in perspectives:
            self.add_perspective_button.addItem(p)
        self.add_perspective_button.currentTextChanged.connect(self.add_perspective)

        self.filter_button = DataExplorerFilterButton(self)

        self.add_data_row.addWidget(self.load_data_row)
        self.add_data_row.addWidget(self.add_perspective_button)
        self.add_data_row.addWidget(self.filter_button)

        # TODO: I suspect this may end up being a separate widget. For now, just
        # use an empty tree view.
        self.tree_view = DataExplorerTree(self._data_manager, self)
        self.tree_view.current_datum_removed.connect(self.onRemove)
        self.tree_view.load_requested.connect(self.onLoadFile)

        # While the tree is empty, show a hint that files can be loaded or dropped.
        self.drop_hint = DropHint(self)
        self.drop_hint.load_requested.connect(self.onLoadFile)
        self.tree_stack = QStackedWidget(self)
        self.tree_stack.addWidget(self.drop_hint)
        self.tree_stack.addWidget(self.tree_view)
        self.tree_view.model().rowsInserted.connect(self.updateDropHint)
        self.tree_view.model().rowsRemoved.connect(self.updateDropHint)
        self.tree_view.model().modelReset.connect(self.updateDropHint)
        self.filter_button.filters_changed.connect(self.tree_view.setShownTypes)

        # TODO: Is there a better name for this?
        self.final_row = QHBoxLayout()

        self.remove_button = QPushButton("Remove", self)
        self.remove_button.setToolTip("Remove the selected data from SasView")
        self.remove_button.clicked.connect(self.onRemove)
        self.plot_button = QPushButton("Plot", self)
        self.plot_button.setToolTip("Plot the selected data.")
        self.plot_button.clicked.connect(self.onPlot)
        self.send_button = QPushButton("Send", self)
        self.send_button.setEnabled(False)
        self.send_button.clicked.connect(self.onSend)

        self.final_row.addWidget(self.remove_button)
        self.final_row.addWidget(self.plot_button)
        self.final_row.addWidget(self.send_button)

        # Perspectives in order of most recent use; the last one is where Send
        # goes. Kept as a list so closing the target falls back to the previous one.
        self._recent_perspectives: list[Perspective] = []
        # Connected after the tree's own callbacks, so the tree is up to date when the Send state is refreshed.
        self._data_manager.data_added.connect(self.onDataAdded)
        self._data_manager.data_removed.connect(self.onTrackingChanged)
        self._data_manager.data_destroyed.connect(self.onDataDestroyed)
        self._data_manager.reference_added.connect(self.onTrackingChanged)
        self._data_manager.reference_removed.connect(self.onTrackingChanged)
        self._data_manager.data_changed.connect(self.onTrackingChanged)
        self.tree_view.itemSelectionChanged.connect(self.onSelectionChanged)

        self.layout.addLayout(self.add_data_row)
        self.layout.addWidget(self.tree_stack)
        self.layout.addLayout(self.final_row)

    @Slot()
    def updateDropHint(self):
        empty = self.tree_view.dataItemCount() == 0
        self.tree_stack.setCurrentWidget(self.drop_hint if empty else self.tree_view)

    @Slot()
    def add_perspective(self):
        # This is here because, when we reset the index to 0, this event gets
        # triggered again which we don't want.
        if self.add_perspective_button.currentIndex() == 0:
            return
        to_add = self.add_perspective_button.currentText()
        # TODO: temporary fix for errors until perspectives are re-enabled
        if not perspectives[to_add]:
            return
        # TODO: Placeholder
        new_perspective_dialog = perspectives[to_add](self._data_manager)
        number_perspective(new_perspective_dialog, self._data_manager.data_of_type(Perspective))
        self._data_manager.add_data(new_perspective_dialog)
        logging.info(to_add)
        self.add_perspective_button.setCurrentIndex(0)

    @property
    def targetPerspective(self) -> Perspective | None:
        return self._recent_perspectives[-1] if self._recent_perspectives else None

    def setTargetPerspective(self, perspective: Perspective):
        # moves the target perspective to the end of the list
        self._recent_perspectives = [p for p in self._recent_perspectives if p is not perspective]
        self._recent_perspectives.append(perspective)
        self.refreshSendState()

    def onDataAdded(self, datum: object):
        if isinstance(datum, Perspective):
            self.setTargetPerspective(datum)
        else:
            self.refreshSendState()

    def onTrackingChanged(self, datum: object, **kwargs: object):
        # Removing data or (un)referencing it can change what may be sent.
        self.refreshSendState()

    def onDataDestroyed(self, datum: object):
        # Only perspectives can be Send targets.
        if isinstance(datum, Perspective):
            self._recent_perspectives = [p for p in self._recent_perspectives if p is not datum]
            self.refreshSendState()

    @Slot()
    def onSelectionChanged(self):
        selected = self.tree_view.currentTrackedData
        if len(selected) == 1 and isinstance(selected[0], Perspective):
            self.setTargetPerspective(selected[0])
        else:
            self.refreshSendState()

    @Slot()
    def refreshSendState(self):
        target = self.targetPerspective
        self.tree_view.dimUnaccepted(target)
        if target is None:
            self.send_button.setEnabled(False)
            self.send_button.setToolTip("Open a perspective to send data to it")
            return
        self.send_button.setToolTip(f"Send the selected data to {target.formatName}")
        # Mixed selections are rejected outright: everything selected must be accepted.
        self.send_button.setEnabled(target.canAccept(self.tree_view.currentTrackedData))

    @Slot()
    def onSend(self):
        target = self.targetPerspective
        if target is None:
            return
        self.tree_view.sendToPerspective(target, self.tree_view.currentTrackedData)

    @Slot()
    def onRemove(self):
        """Remove the selected items. Everything using them is removed too, after
        the user confirms it, so nothing is left using removed data."""
        selected: list[TrackedData] = []
        for datum in self.tree_view.currentTrackedData:
            if not any(datum is seen for seen in selected):
                selected.append(datum)
        affected: list[TrackedData] = []
        for datum in selected:
            for user in self._data_manager.all_dependents_of(datum):
                if not any(user is seen for seen in selected + affected):
                    affected.append(user)
        if affected and not self.confirmRemoval(affected):
            return
        for datum in selected:
            # It may already be gone, if it used something removed before it.
            if self._data_manager.is_tracked(datum):
                self._data_manager.remove_data(datum)

    def confirmRemoval(self, affected: list[TrackedData]) -> bool:
        """Ask whether to go ahead, given that the affected items will be removed
        along with the selection."""
        names = "\n".join(f"• {tracked_data_name(datum)}" for datum in affected)
        box = QMessageBox(QMessageBox.Icon.Warning, "Remove Data",
                          f"These use the selected items, and will be removed too:\n\n{names}", parent=self)
        remove = box.addButton("Remove All", QMessageBox.ButtonRole.DestructiveRole)
        box.setDefaultButton(box.addButton(QMessageBox.StandardButton.Cancel))
        box.exec()
        return box.clickedButton() is remove

    @Slot()
    def onPlot(self):
        to_plot = self.tree_view.currentTrackedDatum
        if isinstance(to_plot, SasData):
            plot_object = TrackedPlot()
            self._data_manager.add_data(plot_object)
            plot_object.data = self._data_manager.reference(plot_object, to_plot)
            self._data_manager.notify_changed(plot_object)
        else:
            QMessageBox.critical(
                self, "Plotting Error", "The selected item is not a data object. Only data objects can be plotted."
            )

    @Slot()
    def onLoadFile(self):
        filenames, _ = QFileDialog.getOpenFileNames(
            self,
            "Open Data File",
        )
        self.loadPaths(filenames)

    @Slot()
    def onLoadFolder(self):
        folder = QFileDialog.getExistingDirectory(self, "Open Data Folder")
        if folder:
            self.loadPaths([folder])

    def loadPaths(self, paths: list[str]):
        """Load files and folders into the data manager. Anything that can't be
        loaded is reported together at the end."""
        if len(paths) == 0:
            return
        clean_paths = self._get_files_from_directories(paths)
        measurements, failures = Importer().import_data(clean_paths)
        for measurement in measurements:
            self._data_manager.add_data(measurement)

        if failures:
            message = "The following files could not be loaded:"
            QMessageBox.critical(self, "Data Loading Error", f"{message}\n\n" + "\n".join(failures))
            logging.warning(f"{message} " + "; ".join(failures))

    @staticmethod
    def _get_files_from_directories(paths):
        new_paths = []
        for path in paths:
            if os.path.isdir(path):
                with os.scandir(path) as entries:
                    new_paths.extend(
                        sorted(entry.path for entry in entries if entry.is_file() and not entry.name.startswith(".")))
            elif os.path.isfile(path):
                new_paths.append(path)
        return new_paths

    @staticmethod
    def _droppedPaths(event: QDragEnterEvent | QDragMoveEvent | QDropEvent) -> Iterator[str]:
        """Local files and folders in a drag. Nothing is checked or opened here;
        whatever the user drops is attempted, and problems are reported on load."""
        for url in event.mimeData().urls():
            if path := url.toLocalFile():
                yield path

    @classmethod
    def _hasDroppablePaths(cls, event: QDragEnterEvent | QDragMoveEvent) -> bool:
        return any(cls._droppedPaths(event))

    def dragEnterEvent(self, event: QDragEnterEvent):
        # Accept any drag carrying local files or folders. Only drags without
        # any (e.g. text or web links) show the drop isn't allowed.
        if self._hasDroppablePaths(event):
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
            self._setDropActive(True)
        else:
            event.ignore()

    def dragMoveEvent(self, event: QDragMoveEvent):
        if self._hasDroppablePaths(event):
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
        else:
            event.ignore()

    def _setDropActive(self, active: bool):
        self.drop_hint.setActive(active)
        self.tree_view.setDropActive(active)

    def dragLeaveEvent(self, event: QDragLeaveEvent):
        self._setDropActive(False)

    def dropEvent(self, event: QDropEvent):
        self._setDropActive(False)
        filenames = list(self._droppedPaths(event))
        if not filenames:
            event.ignore()
            return
        event.setDropAction(Qt.DropAction.CopyAction)
        event.accept()
        self.loadPaths(filenames)

    @Slot()
    def onAdvancedLoad(self):
        dialog = AsciiDialog()
        status = dialog.exec()
        if status == 1:
            try:
                loaded = AsciiImporter(params=dialog.params).load_data()
            except Exception as err:
                # A number of errors can be thrown here, a few examples include:
                #    TypeError: thrown when the ascii loader doesn't recognize the file
                #    FileNotFoundError: the file wasn't accessible
                #    ValueError: Unlikely, but could happen during loading on float() conversion
                logging.error(err)
                loaded = {}
            for datum in loaded.values():
                self._data_manager.add_data(datum)
