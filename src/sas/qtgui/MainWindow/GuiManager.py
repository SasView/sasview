import logging
import os
import sys
import traceback
import webbrowser
from typing import cast

from packaging.version import Version
from PySide6.QtCore import QLocale, Qt, QTimer, Slot
from PySide6.QtGui import QStandardItem, QTextCursor
from PySide6.QtWidgets import (
    QDialog,
    QDockWidget,
    QLabel,
    QMdiSubWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QTabWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)
from shiboken6 import isValid
from twisted.internet import reactor

from sasdata.data_io.importers.import_ascii import AsciiImporter

import sas

# Perspectives
import sas.qtgui.Plotting.PlotHelper as PlotHelper
import sas.qtgui.Utilities.GuiUtils as GuiUtils
import sas.qtgui.Utilities.ObjectLibrary as ObjectLibrary
import sas.system.version
from sas import config
from sas.data_load_controller import DataLoadController
from sas.data_load_discovery import LoadOutcome, LoadResult
from sas.data_manager import NewDataManager, TrackedData
from sas.qtgui.Calculators.DataOperationUtilityPanel import DataOperationUtilityPanel
from sas.qtgui.Calculators.DensityPanel import DensityPanel
from sas.qtgui.Calculators.KiessigPanel import KiessigPanel
from sas.qtgui.Calculators.ResolutionCalculatorPanel import ResolutionCalculatorPanel
from sas.qtgui.Calculators.Shape2SAS.DesignWindow import DesignWindow as Shape2SAS
from sas.qtgui.Calculators.SldPanel import SldPanel
from sas.qtgui.Calculators.SlitSizeCalculator import SlitSizeCalculator
from sas.qtgui.MainWindow.Acknowledgements import Acknowledgements
from sas.qtgui.MainWindow.CategoryManager import CategoryManager
from sas.qtgui.MainWindow.PackageGatherer import PackageGatherer
from sas.qtgui.MainWindow.WelcomePanel import WelcomePanel
from sas.qtgui.Perspectives.Corfunc.CorfuncPerspective import CorfuncWindow
from sas.qtgui.Perspectives.Fitting.FitThread import fits_idle, stop_all_fits
from sas.qtgui.Perspectives.Fitting.FittingPerspective import FittingWindow
from sas.qtgui.Perspectives.Invariant.InvariantPerspective import InvariantWindow
from sas.qtgui.Perspectives.Inversion.InversionPerspective import InversionWindow
from sas.qtgui.Perspectives.perspective import Perspective
from sas.qtgui.Perspectives.SizeDistribution.SizeDistributionPerspective import SizeDistributionWindow
from sas.qtgui.Utilities.About.About import About
from sas.qtgui.Utilities.About.Credits import Credits
from sas.qtgui.Utilities.FileConverter import FileConverterWidget
from sas.qtgui.Utilities.GridPanel import BatchOutputPanel
from sas.qtgui.Utilities.HidableDialog import hidable_dialog
from sas.qtgui.Utilities.ImageViewer import ImageViewer
from sas.qtgui.Utilities.ModelEditors.AddMultEditor.AddMultEditor import AddMultEditor
from sas.qtgui.Utilities.ModelEditors.ReparamEditor.ReparameterizationEditor import ReparameterizationEditor
from sas.qtgui.Utilities.ModelEditors.TabbedEditor.TabbedModelEditor import TabbedModelEditor
from sas.qtgui.Utilities.MuMag.MuMag import MuMag
from sas.qtgui.Utilities.NewVersion.NewVersionAvailable import get_current_release_version
from sas.qtgui.Utilities.OrientationViewer.OrientationViewer import show_orientation_viewer
from sas.qtgui.Utilities.PluginManager import PluginManager
from sas.qtgui.Utilities.Preferences.PreferencesPanel import PreferencesPanel, restart_main
from sas.qtgui.Utilities.Reports.ReportDialog import ReportDialog
from sas.qtgui.Utilities.ResultPanel import ResultPanel
from sas.qtgui.Utilities.SASBDB.sasbdb_loader import load_downloaded_dataset
from sas.qtgui.Utilities.SASBDB.SASBDBDownloadDialog import SASBDBDownloadDialog

# General SAS imports
from sas.qtgui.Utilities.SasviewLogger import setup_qt_logging
from sas.qtgui.Utilities.WhatsNew.WhatsNew import WhatsNewWidget
from sas.refactored import Perspective as NewPerspective
from sas.refactored_data_explorer import NewDataExplorer
from sas.system import HELP_SYSTEM, web
from sas.system.user import create_user_files_if_needed
from sas.system.version import __release_date__ as SASVIEW_RELEASE_DATE
from sas.system.version import __version__ as SASVIEW_VERSION

logger = logging.getLogger(__name__)

# How often (in ms) quitting checks whether loading and fitting have stopped.
QUIT_POLL_MS = 50


class ClosingDialog(QDialog):
    """
    Shown while quitting waits for loading and fitting to stop. Application-modal, so no new work can be
    started meanwhile. Its one button quits without waiting; Esc does nothing.
    """

    def __init__(self, parent: QWidget, quit_now):
        # No close button in the title bar: the only way out is "Quit now"
        flags = Qt.WindowType.Dialog | Qt.WindowType.CustomizeWindowHint | Qt.WindowType.WindowTitleHint
        super().__init__(parent, flags)
        self.setWindowTitle("Closing SasView")
        self.setWindowModality(Qt.WindowModality.ApplicationModal)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        busy = QProgressBar(self)
        busy.setRange(0, 0)
        busy.setTextVisible(False)
        self.quit_button = QPushButton("Quit now", self)
        self.quit_button.setToolTip("Quit without waiting. Files still being read are not loaded.")
        self.quit_button.clicked.connect(quit_now)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Waiting for loading and fitting to stop…", self))
        layout.addWidget(busy)
        layout.addWidget(self.quit_button, 0, Qt.AlignmentFlag.AlignRight)

    def reject(self):
        """Esc would only hide the dialog and lift its modality; quitting goes on regardless."""


class GuiManager:
    """
    Main SasView window functionality
    """
    def __init__(self, parent=None):
        """
        Initialize the manager as a child of MainWindow.
        """
        self._workspace = parent
        self._parent = parent

        # Decide on a locale
        QLocale.setDefault(QLocale('en_US'))

        # Ensure the user directory has all required layout and files
        create_user_files_if_needed()

        # Add signal callbacks
        self.addCallbacks()

        # Assure categories are present
        self.addCategories()

        # Create the data manager
        # TODO: pull out all required methods from DataManager and reimplement
        # self._data_manager = DataManager()
        self._data_manager = NewDataManager()
        self._data_manager.new_association.connect(self.handleNewAssociation)
        self._data_manager.removed_perspective.connect(self.removed_perspective)
        self._data_manager.new_perspective.connect(self.new_perspective)
        self._data_manager.new_plot.connect(self.new_plot_window)
        self._data_manager.removed_plot.connect(self.removed_plot)
        self._data_manager.replace_plot.connect(self.replace_plot)

        # Loads data files in the background for the data explorer
        self.setupDataLoader()

        # Create action triggers
        self.addTriggers()

        # Currently displayed perspective
        self._current_perspective: Perspective | None = None
        self.loadedPerspectives: dict[str, Perspective] = {}
        self._connected_undo_stack = None
        self._connected_tabbed_perspective = None

        # Populate the main window with stuff
        self.addWidgets()

        # Fork off logging messages to the Log Window
        handler = setup_qt_logging()
        handler.postman.messageWritten.connect(self.appendLog)

        # Log the start of the session
        logger.info(f" --- SasView session started, version {SASVIEW_VERSION}, {SASVIEW_RELEASE_DATE} ---")
        # Log the python version
        logger.info("Python: %s" % sys.version)
        #logger.debug("Debug messages are shown.")
        #logger.warn("Warnings are shown.")
        #logger.error("Errors are shown.")

        # Set up the status bar
        self.statusBarSetup()

        if self.WhatsNew.has_new_messages():
            self.actionWhatsNew()

    def handleNewAssociation(self, datum1: TrackedData, datum2: TrackedData):
        # If any perspectives have new data, then they need to be notified.
        for perspective, other in ((datum1, datum2), (datum2, datum1)):
            if isinstance(perspective, NewPerspective):
                perspective.receive(other)

        self.filesWidget.tree_view.addAssociation(datum1, datum2)


    def info(self, type, value, tb):
        logger.error("".join(traceback.format_exception(type, value, tb)))


    def addWidgets(self):
        """
        Populate the main window with widgets
        """
        # Add the console window as another docked widget
        self.logDockWidget = QDockWidget("Log Explorer", self._workspace)
        self.logDockWidget.setObjectName("LogDockWidget")
        self.logDockWidget.visibilityChanged.connect(self.updateLogContextMenus)
        # make it hidden by default
        self.logDockWidget.setVisible(False)

        self.listWidget = QTextBrowser()
        # We could put error log styling here:
        # self.listWidget.setStyleSheet("QTextBrowser { line-height: 1.0; }")
        self.logDockWidget.setWidget(self.listWidget)
        self._workspace.addDockWidget(Qt.BottomDockWidgetArea, self.logDockWidget)

        # Preferences Panel initialized in loadAllPerspectives()
        self.preferences = PreferencesPanel(self._parent)

        # Add FileDialog widget as docked - Perspectives must be loaded to ensure default perspective is shown
        # self.filesWidget = DataExplorerWindow(self._parent, self, manager=self._data_manager)
        # TODO: Is this a good opportunity to change this name? dataExplorer would be better I think.
        self.filesWidget = NewDataExplorer(self._data_manager, self._load_controller, self._parent)
        self.filesWidget.new_perspective.connect(self.new_perspective)
        ObjectLibrary.addObject('DataExplorer', self.filesWidget)

        self.dockedFilesWidget = QDockWidget("Data Explorer", self._workspace)
        self.dockedFilesWidget.setFloating(False)
        self.dockedFilesWidget.setWidget(self.filesWidget)
        # Modify menu items on widget visibility change
        self.dockedFilesWidget.visibilityChanged.connect(self.updateContextMenus)

        self._workspace.addDockWidget(Qt.LeftDockWidgetArea, self.dockedFilesWidget)
        self._workspace.resizeDocks([self.dockedFilesWidget], [305], Qt.Horizontal)
        self._workspace.workspace.subWindowActivated.connect(self.current_window_perspective_changed)
        self.filesWidget.tree_view.currentItemChanged.connect(self.current_index_perspective_changed)

        # Add other, minor widgets
        self.ackWidget = Acknowledgements()
        self.categoryManagerWidget = CategoryManager(self._parent, manager=self)

        self.grid_window = None
        self.grid_window = BatchOutputPanel(parent=self)
        if sys.platform == "darwin":
            self.grid_window.menubar.setNativeMenuBar(False)
        self.workspace_manager.add(self.grid_window, visible=False)
        self.grid_window.windowClosedSignal.connect(
            lambda: self.workspace_manager.set_visible(self.grid_window, False))

        self.results_panel = ResultPanel(parent=self._parent, manager=self)
        self.workspace_manager.add(self.results_panel, visible=False)
        self.results_panel.windowClosedSignal.connect(
            lambda: self.workspace_manager.set_visible(self.results_panel, False))

        self._workspace.toolBar.setVisible(config.TOOLBAR_SHOW)

        # Add calculators - floating for usability
        self.SLDCalculator = SldPanel(self)
        self.DVCalculator = DensityPanel(self)
        self.KIESSIGCalculator = KiessigPanel(self)
        self.MuMag_Fitter = MuMag(self)
        self.SlitSizeCalculator = SlitSizeCalculator(self)
        self.ResolutionCalculator = ResolutionCalculatorPanel(self)
        self.Shape2SASCalculator =  Shape2SAS(self)
        self.GENSASCalculator = None
        self.DataOperation = DataOperationUtilityPanel(self)
        self.FileConverter = FileConverterWidget(self)
        self.WhatsNew = WhatsNewWidget(self._parent)

    def closeAllPerspectives(self):
        # Close all perspectives if they are open
        if isinstance(self.loadedPerspectives, dict):
            for name, perspective in self.loadedPerspectives.items():
                try:
                    perspective.setClosable(True)
                    # Take the perspective out of its window and drop its placement record,
                    # so the old instance is not kept alive by the workspace manager
                    self.workspace_manager.forget(perspective)
                    perspective.close()
                except Exception as e:
                    logger.warning(f"Unable to close {name} perspective\n{e}")
        self.preferences = None
        self.loadedPerspectives = {}
        self._current_perspective = None


    # NOTE: These perspective methods are from the refactor. They should eventually replace the old ones before it.
    @Slot(QDialog)
    def new_perspective(self, new_perspective: QDialog):
        self._workspace.workspace.addSubWindow(new_perspective)
        new_perspective.show()
        # TODO: There is inevitably other stuff to put here.

    @Slot(QTabWidget)
    def new_plot_window(self, plot_window: QTabWidget):
        self._workspace.workspace.addSubWindow(plot_window)
        plot_window.show()


    @Slot(QDialog)
    def removed_perspective(self, to_remove: QDialog):
        # Need to find the subwindow that contains the perspective so we can remove that.
        for sub_window in self._workspace.workspace.subWindowList():
            if sub_window.widget() == to_remove:
                self._workspace.workspace.removeSubWindow(sub_window)
                break

    @Slot(QTabWidget)
    def removed_plot(self, to_remove: QTabWidget):
        # TODO: This repeats the function before. Probably try to merge them together.
        for sub_window in self._workspace.workspace.subWindowList():
            if sub_window.widget() == to_remove:
                self._workspace.workspace.removeSubWindow(sub_window)

    @Slot(QTabWidget, QTabWidget)
    def replace_plot(self, old: QTabWidget, new: QTabWidget):
        for sub_window in self._workspace.workspace.subWindowList():
            if sub_window.widget() is old:
                sub_window.setWidget(new)
                old.deleteLater()
                new.show()


    @Slot(QMdiSubWindow)
    def current_window_perspective_changed(self, perspective_window: QMdiSubWindow | None):
        if perspective_window is not None and isinstance(perspective_window.widget(), NewPerspective):
            perspective = cast(NewPerspective, perspective_window.widget())
            # does not select the perspective in the tree to avoid wiping the user selection
            self.filesWidget.setTargetPerspective(perspective)

    @Slot()
    def current_index_perspective_changed(self):
        new_selected  = self.filesWidget.tree_view.currentTrackedDatum
        if isinstance(new_selected, NewPerspective):
            # Need to find the sub window that contains that perspective
            sub_window_list: list[QMdiSubWindow] = self._workspace.workspace.subWindowList()
            for sub_window in sub_window_list:
                if sub_window.widget() == new_selected:
                    self._workspace.workspace.setActiveSubWindow(sub_window)


    @staticmethod
    def addCategories():
        """
        Make sure categories.json exists and if not compile it and install in ~/.sasview
        """
        try:
            from sas.qtgui.Utilities.CategoryInstaller import CategoryInstaller
            from sas.sascalc.fit.models import ModelManager
            model_list = ModelManager().cat_model_list()
            CategoryInstaller.check_install(model_list=model_list)
        except Exception:
            logger.error("Category manager: could not load SasView models")
            logger.error(traceback.format_exc())


    def updatePlotItems(self, graphs):
        """
        Wrapper for adding/removing actions in the windows menu
        """
        plot, delete = graphs
        if not plot.data:
            return
        if delete:
            self.removePlotItemsInWindowsMenu(plot)
        else:
            self.addPlotItemsInWindowsMenu(plot)


    def addPlotItemsInWindowsMenu(self, plot):
        """
        Dynamically update the QMenu content and assign signals
        """
        if not plot:
            return

        name = plot[1].name
        for action in self._workspace.menuWindow.actions():
            if action.text() == name:
                # action with this name already exists
                return

        # create action for this plot
        action = self._workspace.menuWindow.addAction(name)
        # connect action to slot
        action.triggered.connect(lambda: self.plotSelectedSlot(name))
        # add action to windows menu
        self._workspace.menuWindow.addAction(action)


    def plotSelectedSlot(self, plot_name):
        """
        Set focus on the selected plot
        """
        # loop over all visible plots and find the requested plot
        for plot in PlotHelper.currentPlotIds():
            # take last plot
            if PlotHelper.plotById(plot).data[-1].name == plot_name:
                # restore, raise and focus the plot, attached or detached
                self.workspace_manager.activate(PlotHelper.plotById(plot))
                return


    def removePlotItemsInWindowsMenu(self, plot):
        """
        Dynamically update the QMenu content and disconnect signals
        """
        if not plot: # watch out for quick plots
            return
        name = plot.data[-1].name
        # loop over actions
        for action in self._workspace.menuWindow.actions():
            if action.text() == name:
                # disconnect action to slot
                action.triggered.disconnect()
                self._workspace.menuWindow.removeAction(action)
                return


    def updateLogContextMenus(self, visible=False):
        """
        Modify the View/Data Explorer menu item text on widget visibility
        """
        if visible:
            self._workspace.actionHide_LogExplorer.setText("Hide Log Explorer")
        else:
            self._workspace.actionHide_LogExplorer.setText("Show Log Explorer")


    def updateContextMenus(self, visible=False):
        """
        Modify the View/Data Explorer menu item text on widget visibility
        """
        if visible:
            self._workspace.actionHide_DataExplorer.setText("Hide Data Explorer")
        else:
            self._workspace.actionHide_DataExplorer.setText("Show Data Explorer")


    def statusBarSetup(self):
        """
        Define the status bar.
        | <message label> .... | Progress Bar |

        Progress bar invisible until explicitly shown
        """
        self.progress = QProgressBar()
        self._workspace.statusbar.setSizeGripEnabled(False)

        self.statusLabel = QLabel()
        self.statusLabel.setText("Welcome to SasView")
        self._workspace.statusbar.addPermanentWidget(self.statusLabel, 1)
        self._workspace.statusbar.addPermanentWidget(self.progress, stretch=0)
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setTextVisible(True)
        self.progress.setVisible(False)

    def setupDataLoader(self):
        """
        Create the background loader for data files
        """
        self._load_controller = DataLoadController(self._data_manager, self._parent)
        self._load_controller.request_started.connect(self.onLoadStarted)
        self._load_controller.request_progress.connect(self.onLoadProgress)
        self._load_controller.request_finished.connect(self.onLoadFinished)
        self._quit_finished = False
        self._quit_draining = False
        self._restart_requested = False
        self._waiting_dialog: ClosingDialog | None = None

    def onLoadStarted(self, request_id: int, paths: list[str]):
        # Only names here
        if len(paths) == 1:
            what = os.path.basename(os.path.normpath(paths[0])) or paths[0]
        else:
            what = f"{len(paths)} items"
        self.communicator.statusBarUpdateSignal.emit(f"Scanning {what}…")

    def onLoadProgress(self, request_id: int, attempted: int, total: int | None):
        if not total:
            # Still scanning, or nothing to load: busy mode, without a percentage.
            self.progress.setRange(0, 0)
            self.progress.setTextVisible(False)
            self.progress.setVisible(True)
            return
        # Discovery is done, so the number of files is known
        self.communicator.statusBarUpdateSignal.emit(f"Loading {total} file(s): {attempted} read")
        self.progress.setRange(0, 100)
        self.progress.setTextVisible(True)
        self.updateProgressBar(int(100 * attempted / total))

    def onLoadFinished(self, result: LoadResult):
        if result.outcome is LoadOutcome.SHUTDOWN:
            return
        self.communicator.statusBarUpdateSignal.emit(result.summary())

        if self._load_controller.isSettled():
            self.progress.setRange(0, 100)
            self.updateProgressBar(-1)


    def fileWasRead(self, data):
        """
        Callback for fileDataReceivedSignal
        """
        pass


    @classmethod
    def showHelp(cls, url):
        """Open documentation in the default browser."""
        HELP_SYSTEM.show_help(url)


    def workspace(self):
        """
        Accessor for the main window workspace
        """
        return self._workspace.workspace

    @property
    def workspace_manager(self):
        """
        The WorkspaceManager that owns all workspace windows, attached or detached
        """
        return self._workspace.workspace_manager

    def perspectiveChanged(self, new_perspective_name: str):
        """
        Respond to change of the perspective signal
        """

        self._disconnect_undo_redo_hooks()

        if new_perspective_name not in self.loadedPerspectives:
            keylist = ', '.join(self.loadedPerspectives.keys())
            raise KeyError(
                f"Perspective {new_perspective_name} is not in the dictionary "
                f"- options are: {keylist} - probably one failed to load")

        # Uncheck all menu items
        for menuItem in self._workspace.menuAnalysis.actions():
            menuItem.setChecked(False)

        if self._current_perspective is not None:

            # Remove the fitting menu for now, will be replaced later if we move back to a perspective that supports it
            # I do not like that this requires the menu action to exist to be correct
            if self._current_perspective.supports_fitting_menu:
                self._workspace.menubar.removeAction(self._workspace.menuFitting.menuAction())

            # Remove perspective and store in Perspective dictionary
            self.loadedPerspectives[self._current_perspective.name] = self._current_perspective

            # Take it out of its window without closing it. Its placement is remembered.
            self.workspace_manager.remove(self._current_perspective)

        # Get new perspective - note that _current_perspective is of type Optional[Perspective],
        # but new_perspective is of type Perspective, thus call to Perspective members are safe
        new_perspective = self.loadedPerspectives[new_perspective_name]

        # Report options
        self._workspace.actionReport.setEnabled(new_perspective.supports_reports)

        # Copy paste options
        self._workspace.actionCopy.setEnabled(new_perspective.supports_copy)
        self._workspace.actionLatex.setEnabled(new_perspective.supports_copy_latex)
        self._workspace.actionExcel.setEnabled(new_perspective.supports_copy_excel)
        self._workspace.actionPaste.setEnabled(new_perspective.supports_paste)

        # Serialisation/saving things
        self._workspace.actionOpen_Analysis.setEnabled(False)
        self._workspace.actionSave_Analysis.setEnabled(False)

        if new_perspective.isSerializable():
            self._workspace.actionOpen_Analysis.setEnabled(True)
            self._workspace.actionSave_Analysis.setEnabled(True)

        if new_perspective.supports_fitting_menu:
            # Put the fitting menu back in
            # This is a bit involved but it is needed to preserve the menu ordering
            self._workspace.menubar.removeAction(self._workspace.menuWindow.menuAction())
            self._workspace.menubar.removeAction(self._workspace.menuHelp.menuAction())

            self._workspace.menubar.addAction(self._workspace.menuFitting.menuAction())

            self._workspace.menubar.addAction(self._workspace.menuWindow.menuAction())
            self._workspace.menubar.addAction(self._workspace.menuHelp.menuAction())

        #
        # Selection on perspective choice menu
        #
        # checking `isinstance`` fails in PySide6 with
        # AttributeError: type object 'FittingWindow' has no attribute '_abc_impl'
        if type(new_perspective) == FittingWindow: # noqa: E721
            self.checkAnalysisOption(self._workspace.actionFitting)

        elif type(new_perspective) == InvariantWindow: # noqa: E721
            self.checkAnalysisOption(self._workspace.actionInvariant)

        elif type(new_perspective) == InversionWindow: # noqa: E721
            self.checkAnalysisOption(self._workspace.actionInversion)

        elif type(new_perspective) == CorfuncWindow: # noqa: E721
            self.checkAnalysisOption(self._workspace.actionCorfunc)

        elif type(new_perspective) == SizeDistributionWindow: # noqa: E721
            self.checkAnalysisOption(self._workspace.actionSizeDistribution)


        #
        # Set up the window
        #
        # The preference decides where a perspective is first shown in a session.
        # After that, the perspective returns to wherever the user last left it.
        placement = self.workspace_manager.last_placement(new_perspective)
        if placement is None:
            detached = bool(config.OPEN_PERSPECTIVE_DETACHED)
            first_geometry = True
        else:
            detached = placement.detached
            first_geometry = (placement.floating_geometry if detached else placement.mdi_geometry) is None

        if detached and first_geometry:
            # Size the content before the floating window is built around it.
            # In the workspace, the window takes the perspective's size hint.
            workspace_height = self._workspace.workspace.sizeHint().height()
            new_perspective.resize(new_perspective.sizeHint().width(), workspace_height-10)

        self._current_perspective = new_perspective
        self.workspace_manager.add(new_perspective, detached=detached)
        self._connect_undo_redo_hooks()


    def updatePerspective(self, data):
        """
        Update perspective with data sent.
        """
        assert isinstance(data, list)
        if self._current_perspective is not None:
            self._current_perspective.setData(list(data.values()))
        else:
            msg = "No perspective is currently active."
            logger.info(msg)


    def communicator(self):
        """ Accessor for the communicator """
        return self.communicate


    def perspective(self):
        """ Accessor for the perspective """
        return self._current_perspective


    def updateProgressBar(self, value):
        """
        Update progress bar with the required value (0-100)
        """
        if value < -1 or value > 100:
            return
        if value == -1:
            self.progress.setVisible(False)
            return
        if not self.progress.isVisible():
            self.progress.setTextVisible(True)
            self.progress.setVisible(True)

        self.progress.setValue(value)


    def updateStatusBar(self, text):
        """
        Set the status bar text
        """
        self.statusLabel.setText(text)


    def appendLog(self, signal):
        """Appends a message to the list widget in the Log Explorer. Use this
        instead of listWidget.insertPlainText() to facilitate auto-scrolling"""
        (message, record) = signal

        # Move cursor to the end of text and append the next log message;
        # Don't use append() to add the block since it messes up the formatting
        # we do is SasviewLogger. Instead put a <br> between every entry.
        # Scroll the text so that it is visible.
        cursor = self.listWidget.textCursor()
        cursor.movePosition(QTextCursor.End)
        cursor.insertHtml(f"\n<br>\n{message.strip()}")
        self.listWidget.ensureCursorVisible()

        # Show the mess inside the log widget. Qt is doing too much!
        # print("\n\n===log contains: ", self.listWidget.toHtml())

        # Display log if message is warning (30) or higher
        # 10: Debug
        # 20: Info
        # 30: Warning
        # 40: Error
        # 50: Critical

        if record.levelno >= 30:
            self.logDockWidget.setVisible(True)


    def createGuiData(self, item, p_file=None):
        """
        Access the Data1D -> plottable Data1D conversion
        """
        return self._data_manager.create_gui_data(item, p_file)


    def setData(self, data):
        """
        Sends data to current perspective
        """
        if self._current_perspective is not None:
            self._current_perspective.setData(list(data.values()))
        else:
            msg = "Guiframe does not have a current perspective"
            logger.info(msg)


    def findItemFromFilename(self, filename):
        """
        Queries the data explorer for the index corresponding to the filename within
        """
        return self.filesWidget.itemFromFilename(filename)


    def quitApplication(self, restart: bool = False) -> bool:
        """
        Close the reactor and exit nicely, then restart SasView if requested.

        Returns True if the application may close now.
        """
        if self._quit_finished:
            return True
        if self._quit_draining:
            return False

        # Display confirmation messagebox
        quit_msg = "Are you sure you want to exit the application?"

        answer = hidable_dialog("Exit SasView", quit_msg, config.SHOW_EXIT_MESSAGE, parent=self._parent)

        if not answer.result:
            return False

        # Only set ask again on accepted quit, otherwise the user might
        # never be able to leave SasView (@butlerpd might prefer this behaviour though)
        config.SHOW_EXIT_MESSAGE = answer.ask_again
        self._restart_requested = restart

        if self._backgroundIdle():
            self._finishQuit()
            return True

        self._quit_draining = True
        self._load_controller.shutdown()
        stop_all_fits()
        self._waiting_dialog = ClosingDialog(self._parent, self._quitNow)
        self._waiting_dialog.show()
        self.communicator.statusBarUpdateSignal.emit("SasView is closing")
        # Not called directly: closing the window from within its own closeEvent would recurse.
        QTimer.singleShot(QUIT_POLL_MS, self._closeWhenIdle)
        return False

    def _backgroundIdle(self) -> bool:
        return self._load_controller.isIdle() and fits_idle()

    def _closeWhenIdle(self):
        """Polled while quitting. Closes the window once the loader and the fits have stopped."""
        if self._quit_finished:
            return
        # Again on every poll, in case a fit started after the quit began
        stop_all_fits()
        if not self._backgroundIdle():
            QTimer.singleShot(QUIT_POLL_MS, self._closeWhenIdle)
            return
        self._finishQuit()
        # closeEvent -> quitApplication() -> True, so the window is accepted this time
        self._parent.close()

    def _quitNow(self):
        """
        Quit without waiting. A thread can't be stopped from outside, and Qt waits for its thread pools when
        they are destroyed at exit, so the process ends here rather than through the event loop.
        """
        if self._backgroundIdle():
            self._closeWhenIdle()
            return
        logger.warning("Quitting without waiting for loading or fitting to stop")
        self._finishQuit()
        logging.shutdown()
        os._exit(0)

    def _finishQuit(self):
        """The close sequence. Runs at most once: when the loader and the fits are idle, or on "Quit now"."""
        if self._quit_finished:
            return
        self._quit_finished = True
        if self._waiting_dialog is not None and isValid(self._waiting_dialog):
            self._waiting_dialog.close()

        # Close detached windows explicitly; owning them does not close them
        self.workspace_manager.close_all_floating()

        # save the paths etc.
        self.saveCustomConfig()
        self.communicator.closeSignal.emit()
        reactor.callFromThread(reactor.stop)

        if self._restart_requested:
            # Replaces the process, so running threads don't matter
            restart_main()


    def checkUpdate(self):
        """
        Check with the deployment server whether a new version
        of the application is available.
        A thread is started for the connecting with the server. The thread calls
        a call-back method when the current version number has been obtained.
        """
        latest_version = get_current_release_version()
        if latest_version is None:
            logger.info("Failed to connect to www.sasview.org:")
        self.processVersion(latest_version)


    def log_installed_packages(self):
        """
        Log version number of locally installed python packages
        """
        PackageGatherer().log_installed_modules()


    def log_imported_packages(self):
        """
        Log version number of python packages imported in this instance of SasView.
        """
        PackageGatherer().log_imported_packages()


    def processVersion(self, version_info: tuple[str, str, Version]):
        """
        Call-back method for the process of checking for updates.
        This methods is called by a VersionThread object once the current
        version number has been obtained. If the check is being done in the
        background, the user will not be notified unless there's an update.

        :param version_info: tuple of version string, download url, and the
        version object.
        """
        version_str, download_url, _ = version_info
        try:
            if version_str.__gt__(sas.system.version.__version__):
                msg = "Version %s is available! " % str(version_info)
                if download_url is not None:
                    webbrowser.open(version_info["download_url"])
                else:
                    webbrowser.open(web.download_url)
                self.communicator.statusBarUpdateSignal.emit(msg)
            else:
                msg = "You have the latest version"
                self.communicator.statusBarUpdateSignal.emit(msg)
        except:
            msg = "guiframe: could not get latest application"
            msg += " version number\n  %s" % sys.exc_info()[1]
            logger.error(msg)
            msg = "Could not connect to the application server."
            msg += " Please try again later."
            self.communicator.statusBarUpdateSignal.emit(msg)


    def actionWelcome(self):
        """ Show the Welcome panel """
        self.welcomePanel = WelcomePanel()
        self.workspace_manager.add(self.welcomePanel)


    def actionWhatsNew(self):
        self.WhatsNew = WhatsNewWidget(self._parent, only_recent=False)
        self.WhatsNew.show()


    def showWelcomeMessage(self):
        """ Show the Welcome panel, when required """
        if config.SHOW_WELCOME_PANEL:
            self.actionWelcome()


    def addCallbacks(self):
        """
        Method defining all signal connections for the gui manager
        """
        self.communicator = GuiUtils.communicator
        self.communicator.fileDataReceivedSignal.connect(self.fileWasRead)
        self.communicator.statusBarUpdateSignal.connect(self.updateStatusBar)
        self.communicator.updatePerspectiveWithDataSignal.connect(self.updatePerspective)
        self.communicator.progressBarUpdateSignal.connect(self.updateProgressBar)
        self.communicator.perspectiveChangedSignal.connect(self.perspectiveChanged)
        self.communicator.updateTheoryFromPerspectiveSignal.connect(self.updateTheoryFromPerspective)
        self.communicator.deleteIntermediateTheoryPlotsSignal.connect(self.deleteIntermediateTheoryPlotsByTabId)
        self.communicator.plotRequestedSignal.connect(self.showPlot)
        self.communicator.plotFromNameSignal.connect(self.showPlotFromName)
        self.communicator.updateModelFromDataOperationPanelSignal.connect(self.updateModelFromDataOperationPanel)
        self.communicator.activeGraphsSignal.connect(self.updatePlotItems)
        self.communicator.undoRedoUpdateSignal.connect(self._update_undo_redo_actions)


    def addTriggers(self):
        """
        Trigger definitions for all menu/toolbar actions.
        """
        # disable not yet fully implemented actions
        self._workspace.actionUndo.setEnabled(False)
        self._workspace.actionRedo.setEnabled(False)
        self._workspace.actionReset.setVisible(False)
        self._workspace.actionStartup_Settings.setVisible(False)
        #self._workspace.actionImage_Viewer.setVisible(False)
        self._workspace.actionCombine_Batch_Fit.setVisible(False)

        # Show orientation viewer menu item only if not running Linux/Wayland
        if "XDG_SESSION_TYPE" in os.environ and os.environ["XDG_SESSION_TYPE"] == "wayland":
            self._workspace.actionOrientation_Viewer.setVisible(False)
        else:
            self._workspace.actionOrientation_Viewer.setVisible(True)

        # File
        self._workspace.actionLoadData.triggered.connect(self.actionLoadData)
        self._workspace.actionAdvanced_Load.triggered.connect(self.actionAdvancedLoad)
        self._workspace.actionLoad_Data_Folder.triggered.connect(self.actionLoad_Data_Folder)
        self._workspace.actionLoad_SASBDB.triggered.connect(self.actionLoad_SASBDB)
        self._workspace.actionOpen_Project.triggered.connect(self.actionOpen_Project)
        self._workspace.actionOpen_Analysis.triggered.connect(self.actionOpen_Analysis)
        self._workspace.actionSave.triggered.connect(self.actionSave_Project)
        self._workspace.actionSave_Analysis.triggered.connect(self.actionSave_Analysis)
        self._workspace.actionClose_Project.triggered.connect(self.actionClose_Project)
        self._workspace.actionPreferences.triggered.connect(self.actionOpen_Preferences)
        self._workspace.actionQuit.triggered.connect(self.actionQuit)
        # Edit
        self._workspace.actionUndo.triggered.connect(self.actionUndo)
        self._workspace.actionRedo.triggered.connect(self.actionRedo)
        self._workspace.actionCopy.triggered.connect(self.actionCopy)
        self._workspace.actionPaste.triggered.connect(self.actionPaste)
        self._workspace.actionReport.triggered.connect(self.actionReport)
        self._workspace.actionReset.triggered.connect(self.actionReset)
        self._workspace.actionExcel.triggered.connect(self.actionExcel)
        self._workspace.actionLatex.triggered.connect(self.actionLatex)
        self._workspace.actionSaveParamsAs.triggered.connect(self.actionSaveParamsAs)

        # View
        self._workspace.actionShow_Grid_Window.triggered.connect(self.actionShow_Grid_Window)
        self._workspace.actionHide_Toolbar.triggered.connect(self.actionHide_Toolbar)
        self._workspace.actionStartup_Settings.triggered.connect(self.actionStartup_Settings)
        self._workspace.actionCategory_Manager.triggered.connect(self.actionCategory_Manager)
        self._workspace.actionHide_DataExplorer.triggered.connect(self.actionHide_DataExplorer)
        self._workspace.actionHide_LogExplorer.triggered.connect(self.actionHide_LogExplorer)
        # Tools
        self._workspace.actionData_Operation.triggered.connect(self.actionData_Operation)
        self._workspace.actionSLD_Calculator.triggered.connect(self.actionSLD_Calculator)
        self._workspace.actionDensity_Volume_Calculator.triggered.connect(self.actionDensity_Volume_Calculator)
        self._workspace.actionKeissig_Calculator.triggered.connect(self.actionKiessig_Calculator)
        self._workspace.actionMuMag_Fitter.triggered.connect(self.actionMuMag_Fitter)
        #self._workspace.actionKIESSING_Calculator.triggered.connect(self.actionKIESSING_Calculator)
        self._workspace.actionSlit_Size_Calculator.triggered.connect(self.actionSlit_Size_Calculator)
        self._workspace.actionSAS_Resolution_Estimator.triggered.connect(self.actionSAS_Resolution_Estimator)
        self._workspace.actionGeneric_Scattering_Calculator.triggered.connect(self.actionGeneric_Scattering_Calculator)
        self._workspace.actionShape2SAS_Calculator.triggered.connect(self.actionShape2SAS_Calculator)
        self._workspace.actionPython_Shell_Editor.triggered.connect(self.actionPython_Shell_Editor)
        self._workspace.actionImage_Viewer.triggered.connect(self.actionImage_Viewer)
        self._workspace.actionFile_Converter.triggered.connect(self.actionFile_Converter)
        self._workspace.actionOrientation_Viewer.triggered.connect(self.actionOrientation_Viewer)
        self._workspace.actionFreeze_Theory.triggered.connect(self.actionFreeze_Theory)
        # Fitting
        self._workspace.actionNew_Fit_Page.triggered.connect(self.actionNew_Fit_Page)
        self._workspace.actionConstrained_Fit.triggered.connect(self.actionConstrained_Fit)
        self._workspace.actionCombine_Batch_Fit.triggered.connect(self.actionCombine_Batch_Fit)
        self._workspace.actionFit_Options.triggered.connect(self.actionFit_Options)
        self._workspace.actionGPU_Options.triggered.connect(self.actionGPU_Options)
        self._workspace.actionFit_Results.triggered.connect(self.actionFit_Results)
        self._workspace.actionAdd_Custom_Model.triggered.connect(self.actionAdd_Custom_Model)
        self._workspace.actionEdit_Custom_Model.triggered.connect(self.actionEdit_Custom_Model)
        self._workspace.actionManage_Custom_Models.triggered.connect(self.actionManage_Custom_Models)
        self._workspace.actionReparameterize_Model.triggered.connect(self.actionReparameterize_Model)
        self._workspace.actionAddMult_Models.triggered.connect(self.actionAddMult_Models)
        self._workspace.actionEditMask.triggered.connect(self.actionEditMask)

        # Window
        self._workspace.actionCascade.triggered.connect(self.actionCascade)
        self._workspace.actionTile.triggered.connect(self.actionTile)
        self._workspace.actionArrange_Icons.triggered.connect(self.actionArrange_Icons)
        self._workspace.actionNext.triggered.connect(self.actionNext)
        self._workspace.actionPrevious.triggered.connect(self.actionPrevious)
        self._workspace.actionMinimizePlots.triggered.connect(self.actionMinimizePlots)
        self._workspace.actionClosePlots.triggered.connect(self.actionClosePlots)
        self._workspace.actionDetachWindow.triggered.connect(self.actionDetachWindow)
        # Keep the Detach/Attach menu entry in step with the active window
        workspace_manager = self.workspace_manager
        workspace_manager.activeWidgetChanged.connect(self.updateDetachWindowAction)
        workspace_manager.widgetDetached.connect(self.updateDetachWindowAction)
        workspace_manager.widgetAttached.connect(self.updateDetachWindowAction)
        workspace_manager.widgetClosed.connect(self.updateDetachWindowAction)
        self._workspace.menuWindow.aboutToShow.connect(self.updateDetachWindowAction)
        self.updateDetachWindowAction()
        # Analysis
        self._workspace.actionFitting.triggered.connect(self.actionFitting)
        self._workspace.actionInversion.triggered.connect(self.actionInversion)
        self._workspace.actionInvariant.triggered.connect(self.actionInvariant)
        self._workspace.actionCorfunc.triggered.connect(self.actionCorfunc)
        self._workspace.actionSizeDistribution.triggered.connect(self.actionSizeDistribution)
        # Help
        self._workspace.actionDocumentation.triggered.connect(self.actionDocumentation)
        self._workspace.actionTutorial.triggered.connect(self.actionTutorial)
        self._workspace.actionModel_Marketplace.triggered.connect(self.actionMarketplace)
        self._workspace.actionAcknowledge.triggered.connect(self.actionAcknowledge)
        self._workspace.actionAbout.triggered.connect(self.actionAbout)
        self._workspace.actionCredits.triggered.connect(self.actionCredits)
        self._workspace.actionWelcomeWidget.triggered.connect(self.actionWelcome)
        self._workspace.actionCheck_for_update.triggered.connect(self.actionCheck_for_update)
        self._workspace.actionWhat_s_New.triggered.connect(self.actionWhatsNew)
        # Dev
        self._workspace.menuDev.menuAction().setVisible(config.DEV_MENU)
        self._workspace.actionParticle_Editor.triggered.connect(self.particleEditor)
        self._workspace.actionAscii_Loader.triggered.connect(self.asciiLoader)


        self.communicator.sendDataToGridSignal.connect(self.showBatchOutput)
        self.communicator.resultPlotUpdateSignal.connect(self.showFitResults)


    #============ FILE =================
    def actionLoadData(self):
        """
        Menu File/Load Data File(s)
        """
        self.filesWidget.onLoadFile()

    def actionAdvancedLoad(self):
        self.filesWidget.onAdvancedLoad()


    def actionLoad_Data_Folder(self):
        """
        Menu File/Load Data Folder
        """
        self.filesWidget.onLoadFolder()

    def actionLoad_SASBDB(self):
        """
        Menu File/Load from SASBDB

        Opens a dialog to download and load a dataset from SASBDB.
        """
        dialog = SASBDBDownloadDialog(parent=self._workspace)
        if dialog.exec():
            load_downloaded_dataset(
                self.filesWidget,
                self._workspace,
                dialog.getDownloadedFilepath(),
                dialog.getDatasetInfo(),
            )

    def actionOpen_Project(self):
        """
        Menu Open Project
        """
        self.filesWidget.loadProject()


    def actionOpen_Analysis(self):
        """
        """
        self.filesWidget.loadAnalysis()


    def actionSave_Project(self) -> bool:
        """
        Menu Save Project
        return: True if save was successful, False otherwise
        """
        filename = self.filesWidget.saveProject()
        if not filename:
            return False

        # datasets
        all_data = self.filesWidget.getSerializedData()
        final_data = {}
        for id, data in all_data.items():
            final_data[id] = {'fit_data': data}

        # Save from all serializable perspectives
        # Analysis should return {data-id: serialized-state}
        for name, per in self.loadedPerspectives.items():
            if hasattr(per, 'isSerializable') and per.isSerializable():
                analysis = per.serializeAll()
                for key, value in analysis.items():
                    if key in final_data:
                        final_data[key].update(value)
                    elif 'cs_tab' in key:
                        final_data[key] = value

        final_data['is_batch'] = analysis.get('is_batch', 'False')
        final_data['batch_grid'] = self.grid_window.data_dict
        final_data['visible_perspective'] = self._current_perspective.name

        with open(filename, 'w') as outfile:
            GuiUtils.saveData(outfile, final_data)
        return True


    def actionSave_Analysis(self):
        """
        Menu File/Save Analysis
        """
        per = self.perspective()
        if not hasattr(per, 'isSerializable') or not per.isSerializable:
            return
        # get fit page serialization
        all_data = self.filesWidget.getSerializedData()
        analysis = {}
        state = per.serializeCurrentPage()
        for id, params in state.items():
            if id in all_data:
                analysis[id] = {'fit_data': all_data[id]}
                analysis[id].update(params)
        if len(analysis) > 0:
            tab_id = 1 if not hasattr(per,
                                      'currentTab') else per.currentTab.tab_id
            self.filesWidget.saveAnalysis(analysis, tab_id, per.ext)
        else:
            logger.warning('No analysis was available to be saved.')


    def actionOpen_Preferences(self):
        self.preferences.show()


    def actionQuit(self):
        """
        Close the reactor, exit the application.
        """
        self.quitApplication()


    #============ EDIT =================
    def actionUndo(self):
        """
        """
        stack = self._active_undo_stack()
        if stack is not None:
            stack.undo()


    def actionRedo(self):
        """
        """
        stack = self._active_undo_stack()
        if stack is not None:
            stack.redo()

    def _active_undo_stack(self):
        """Return the undo stack for the active perspective, if available."""
        if self._current_perspective is None:
            return None
        return getattr(self._current_perspective, "undo_stack", None)

    def _disconnect_undo_redo_hooks(self):
        """Disconnect temporary undo/redo signal hooks."""
        if self._connected_undo_stack is not None:
            try:
                self._connected_undo_stack.stackChanged.disconnect(
                    self._update_undo_redo_actions
                )
            except (RuntimeError, TypeError):
                pass
            self._connected_undo_stack = None

        if self._connected_tabbed_perspective is not None:
            try:
                self._connected_tabbed_perspective.currentChanged.disconnect(
                    self._on_perspective_tab_changed
                )
            except (RuntimeError, TypeError):
                pass
            self._connected_tabbed_perspective = None

    def _connect_undo_redo_hooks(self):
        """Connect action refresh hooks for active perspective and stack."""
        perspective = self._current_perspective
        if perspective is None:
            self._update_undo_redo_actions()
            return

        if hasattr(perspective, "currentChanged"):
            try:
                perspective.currentChanged.connect(self._on_perspective_tab_changed)
                self._connected_tabbed_perspective = perspective
            except (RuntimeError, TypeError):
                self._connected_tabbed_perspective = None

        stack = self._active_undo_stack()
        if stack is not None and hasattr(stack, "stackChanged"):
            try:
                stack.stackChanged.connect(self._update_undo_redo_actions)
                self._connected_undo_stack = stack
            except (RuntimeError, TypeError):
                self._connected_undo_stack = None

        self._update_undo_redo_actions()

    def _on_perspective_tab_changed(self, *_):
        """Rewire undo hooks when active tab changes (e.g., fitting tabs)."""
        self._disconnect_undo_redo_hooks()
        self._connect_undo_redo_hooks()

    def _update_undo_redo_actions(self):
        """Refresh undo/redo enabled state and action tooltips."""
        stack = self._active_undo_stack()

        if stack is None:
            self._workspace.actionUndo.setEnabled(False)
            self._workspace.actionRedo.setEnabled(False)
            self._workspace.actionUndo.setToolTip("Undo")
            self._workspace.actionRedo.setToolTip("Redo")
            return

        self._workspace.actionUndo.setEnabled(stack.can_undo())
        self._workspace.actionRedo.setEnabled(stack.can_redo())
        self._workspace.actionUndo.setToolTip(stack.undo_text())
        self._workspace.actionRedo.setToolTip(stack.redo_text())


    def actionCopy(self):
        """
        Response to copy menu / button trigger
        """
        if self._current_perspective is not None:
            self._current_perspective.clipboard_copy()


    def actionPaste(self):
        """
        Response to paste menu / button trigger
        """
        if self._current_perspective is not None:
            self._current_perspective.clipboard_paste()


    def actionReport(self):
        """
        Show the Fit Report dialog.
        """
        if self._current_perspective is not None:
            report_data = self._current_perspective.getReport()

            if report_data is None:
                logger.info("Report data is empty, dialog not shown")
            else:
                self.report_dialog = ReportDialog(report_data=report_data, parent=self._parent)
                self.report_dialog.show()


    def actionReset(self):
        """
        """
        logger.warning(" *** actionOpen_Analysis logging *******")
        print("actionReset print TRIGGERED")
        sys.stderr.write("STDERR - TRIGGERED")


    def actionExcel(self):
        """
        Send a signal to the fitting perspective so parameters
        can be saved to the clipboard
        """
        if self._current_perspective is not None:
            self._current_perspective.excel_clipboard_copy()


    def actionLatex(self):
        """
        Send a signal to the fitting perspective so parameters
        can be saved to the clipboard
        """
        if self._current_perspective is not None:
            self._current_perspective.latex_clipboard_copy()


    def actionSaveParamsAs(self):
        """
        Menu Save Params
        """
        if self._current_perspective is not None:
            self._current_perspective.save_parameters()


    #============ VIEW =================
    def actionShow_Grid_Window(self):
        """
        """
        self.showBatchOutput(None)


    def showBatchOutput(self, output_data):
        """
        Display/redisplay the batch fit viewer
        """
        self.workspace_manager.set_visible(self.grid_window, True)
        self.workspace_manager.activate(self.grid_window)
        if output_data:
            self.grid_window.addFitResults(output_data)


    def actionHide_Toolbar(self):
        """
        Toggle toolbar vsibility
        """
        if self._workspace.toolBar.isVisible():
            self._workspace.actionHide_Toolbar.setText("Show Toolbar")
            self._workspace.toolBar.setVisible(False)
        else:
            self._workspace.actionHide_Toolbar.setText("Hide Toolbar")
            self._workspace.toolBar.setVisible(True)


    def actionHide_DataExplorer(self):
        """
        Toggle Data Explorer vsibility
        """
        if self.dockedFilesWidget.isVisible():
            self.dockedFilesWidget.setVisible(False)
        else:
            self.dockedFilesWidget.setVisible(True)


    def actionHide_LogExplorer(self):
        """
        Toggle Data Explorer vsibility
        """
        if self.logDockWidget.isVisible():
            self.logDockWidget.setVisible(False)
        else:
            self.logDockWidget.setVisible(True)


    def actionStartup_Settings(self):
        """
        """
        print("actionStartup_Settings TRIGGERED")


    def actionCategory_Manager(self):
        """
        """
        self.categoryManagerWidget.show()


    #============ TOOLS =================
    def actionData_Operation(self):
        """
        """
        data, theory = self.filesWidget.getAllFlatData()
        self.communicator.sendDataToPanelSignal.emit(dict(data, **theory))

        self.DataOperation.show()


    def actionSLD_Calculator(self):
        """
        """
        self.SLDCalculator.show()


    def actionDensity_Volume_Calculator(self):
        """
        """
        self.DVCalculator.show()


    def actionKiessig_Calculator(self):
        """
        """
        self.KIESSIGCalculator.show()


    def actionMuMag_Fitter(self):
        """
        """
        self.MuMag_Fitter.show()


    def actionSlit_Size_Calculator(self):
        """
        """
        self.SlitSizeCalculator.show()


    def actionSAS_Resolution_Estimator(self):
        """
        """
        try:
            self.ResolutionCalculator.show()
        except Exception as ex:
            logger.error(str(ex))
            return


    def actionGeneric_Scattering_Calculator(self):
        """
        """
        try:
            # delayed import due to numba instantiation in GSC
            from sas.qtgui.Calculators.GenericScatteringCalculator import GenericScatteringCalculator
            if self.GENSASCalculator is None:
                self.GENSASCalculator = GenericScatteringCalculator(self)
            self.GENSASCalculator.show()
            self.updateStatusBar("The Generic Scattering Calculator is open, but it sometimes opens behind the main "
                                 "window.")
        except Exception as ex:
            logger.error(str(ex))
            return


    def actionShape2SAS_Calculator(self):
        try:
            self.Shape2SASCalculator.show()
        except Exception as ex:
            logger.error(str(ex))
            return


    def actionPython_Shell_Editor(self):
        """
        Display the Jupyter console as a docked widget.
        """
        # Import moved here for startup performance reasons
        from sas.qtgui.Utilities.IPythonWidget import IPythonWidget
        terminal = IPythonWidget()

        # Add the console window as another docked widget
        self.ipDockWidget = QDockWidget("IPython", self._workspace)
        self.ipDockWidget.setObjectName("IPythonDockWidget")
        self.ipDockWidget.setWidget(terminal)
        self._workspace.addDockWidget(Qt.RightDockWidgetArea, self.ipDockWidget)


    def actionFreeze_Theory(self):
        """
        Convert a child index with data into a separate top level dataset
        """
        self.filesWidget.freezeCheckedData()


    def actionOrientation_Viewer(self):
        """
        Make sasmodels orientation & jitter viewer available
        """
        show_orientation_viewer()


    def actionImage_Viewer(self):
        """
        """
        try:
            self.image_viewer = ImageViewer(self)
            if sys.platform == "darwin":
                self.image_viewer.menubar.setNativeMenuBar(False)
            self.image_viewer.show()
        except Exception as ex:
            logger.error(str(ex))
            return


    def actionFile_Converter(self):
        """
        Shows the File Converter widget.
        """
        try:
            self.FileConverter.show()
        except Exception as ex:
            logger.error(str(ex))
            return


    #============ FITTING =================
    def actionNew_Fit_Page(self):
        """
        Add a new, empty Fit page in the fitting perspective.
        """
        # Make sure the perspective is correct
        per = self.perspective()
        if not isinstance(per, FittingWindow):
            return
        per.addFit(None)


    def actionConstrained_Fit(self):
        """
        Add a new Constrained and Simult. Fit page in the fitting perspective.
        """
        per = self.perspective()
        if not isinstance(per, FittingWindow):
            return
        per.addConstraintTab()


    def actionCombine_Batch_Fit(self):
        """
        """
        print("actionCombine_Batch_Fit TRIGGERED")


    def actionFit_Options(self):
        """
        """
        if hasattr(self._current_perspective, "fit_options_widget"):
            self.preferences.show()
            self.preferences.setMenuByName(self._current_perspective.fit_options_widget.name)


    def actionGPU_Options(self):
        """
        Load the OpenCL selection dialog if the fitting perspective is active
        """
        if hasattr(self._current_perspective, "gpu_options_widget"):
            self.preferences.show()
            self.preferences.setMenuByName(self._current_perspective.gpu_options_widget.name)


    def actionFit_Results(self):
        """
        """
        self.showFitResults(None)


    def showFitResults(self, output_data):
        """
        Show bumps convergence plots
        """
        self.workspace_manager.set_visible(self.results_panel, True)
        if output_data and len(output_data) > 0 and len(output_data[0]) > 0:
            self.results_panel.onPlotResults(output_data, optimizer=self.perspective().optimizer)


    def actionAdd_Custom_Model(self):
        """
        """
        self.model_editor = TabbedModelEditor(self)
        self.model_editor.show()


    def actionEdit_Custom_Model(self):
        """
        """
        self.model_editor = TabbedModelEditor(self, edit_only=True)
        self.model_editor.show()


    def actionManage_Custom_Models(self):
        """
        """
        self.model_manager = PluginManager(self)
        self.model_manager.show()


    def actionReparameterize_Model(self):
        """
        """
        self.reparameterizer = ReparameterizationEditor(self)
        self.reparameterizer.show()


    def actionAddMult_Models(self):
        """
        """
        # Add Simple Add/Multiply Editor
        self.add_mult_editor = AddMultEditor(self)
        self.add_mult_editor.show()


    def actionEditMask(self):

        self.communicator.extMaskEditorSignal.emit()


    #============ ANALYSIS =================
    def actionFitting(self):
        """
        Change to the Fitting perspective
        """
        self.perspectiveChanged("Fitting")
        # Notify other widgets
        self.filesWidget.onAnalysisUpdate("Fitting")


    def actionInversion(self):
        """
        Change to the Inversion perspective
        """
        self.perspectiveChanged("Inversion")
        self.filesWidget.onAnalysisUpdate("Inversion")


    def actionInvariant(self):
        """
        Change to the Invariant perspective
        """
        self.perspectiveChanged("Invariant")
        self.filesWidget.onAnalysisUpdate("Invariant")


    def actionCorfunc(self):
        """
        Change to the Corfunc perspective
        """
        self.perspectiveChanged("Corfunc")
        self.filesWidget.onAnalysisUpdate("Corfunc")


    def actionSizeDistribution(self):
        """
        Change to the Size perspective
        """
        self.perspectiveChanged("SizeDistribution")
        self.filesWidget.onAnalysisUpdate("SizeDistribution")


    #============ WINDOW =================
    def actionCascade(self):
        """
        Arranges all the child windows in a cascade pattern.
        Detached windows are not affected.
        """
        self._workspace.workspace.cascadeSubWindows()


    def actionTile(self):
        """
        Tile workspace windows. Detached windows are not affected.
        """
        self._workspace.workspace.tileSubWindows()


    def actionArrange_Icons(self):
        """
        Arranges all iconified windows at the bottom of the workspace
        """
        self._workspace.workspace.arrangeIcons()


    def actionNext(self):
        """
        Gives the input focus to the next window in the list of child windows.
        Includes detached windows; hidden panels are skipped.
        """
        self._cycleWindows(1)


    def actionPrevious(self):
        """
        Gives the input focus to the previous window in the list of child windows.
        Includes detached windows; hidden panels are skipped.
        """
        self._cycleWindows(-1)

    def _cycleWindows(self, step):
        """
        Activate the window `step` places away from the active one
        """
        workspace_manager = self.workspace_manager
        widgets = workspace_manager.hosted_widgets()
        if not widgets:
            return
        current = workspace_manager.active_widget()
        if current in widgets:
            target = widgets[(widgets.index(current) + step) % len(widgets)]
        else:
            target = widgets[0] if step > 0 else widgets[-1]
        workspace_manager.activate(target)

    def actionDetachWindow(self):
        """
        Detach the active window from the workspace, or attach it back
        """
        workspace_manager = self.workspace_manager
        if (widget := workspace_manager.active_widget()) is None:
            return
        workspace_manager.toggle(widget)
        self.updateDetachWindowAction()

    def updateDetachWindowAction(self, *args):
        """
        Update the text and enabled state of the Window/Detach menu entry
        """
        action = self._workspace.actionDetachWindow
        # Workspace notifications can still arrive while the main window is being destroyed
        if not isValid(action):
            return
        workspace_manager = self.workspace_manager
        widget = workspace_manager.active_widget()
        action.setEnabled(widget is not None)
        if widget is not None and workspace_manager.is_detached(widget):
            action.setText("Attach Window to Workspace")
        else:
            action.setText("Detach Window from Workspace")


    def actionClosePlots(self):
        """
        Closes all Plotters and Plotter2Ds.
        """
        self.filesWidget.closeAllPlots()


    def actionMinimizePlots(self):
        """
        Minimizes all Plotters and Plotter2Ds, attached or detached.
        """
        self.filesWidget.minimizeAllPlots()


    #============ HELP =================
    def actionDocumentation(self):
        """
        Display the documentation

        TODO: use QNetworkAccessManager to assure _helpLocation is valid
        """
        helpfile = "/index.html"
        self.showHelp(helpfile)


    def actionTutorial(self):
        """
        Open the page with tutorial PDF links
        """

        tutorialfile = "/user/tutorial.html"
        self.showHelp(tutorialfile)


    def actionAcknowledge(self):
        """
        Open the Acknowledgements widget
        """
        self.ackWidget.show()


    def actionMarketplace(self):
        """
        Open the marketplace link in default browser
        """
        webbrowser.open_new(web.marketplace_url)


    def actionAbout(self):
        """
        Open the About box
        """
        # Update the about box with current version and stuff

        # TODO: proper sizing
        about = About()
        about.exec()


    def actionCredits(self):
        """
        Open the Credits/Licenses box
        """
        # TODO: proper sizing
        credits = Credits()
        credits.exec()


    def actionClose_Project(self):
        """
        Menu File/Close Project
        """
        # Make sure this is what the user really wants
        reply = QMessageBox.question(self._parent, 'Close Project',
                                    "Do you want to save the project before closing?\n"
                                    "All unsaved changes will be lost if you don't save.",
                                    QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel,
                                    QMessageBox.Cancel)
        if reply == QMessageBox.Save:
            saved = self.actionSave_Project()
            if saved:
                self.resetProject()
        elif reply == QMessageBox.Discard:
            self.resetProject()
        # else Cancel, do nothing


    def actionCheck_for_update(self):
        """
        Menu Help/Check for Update
        """
        self.checkUpdate()


    def updateTheoryFromPerspective(self, index):
        """
        Catch the theory update signal from a perspective
        Send the request to the DataExplorer for updating the theory model.
        """
        item = self.filesWidget.updateTheoryFromPerspective(index)
        # Now notify the perspective that the item was/wasn't replaced
        per = self.perspective()
        if not isinstance(per, FittingWindow):
            # currently only fitting supports generation of theories.
            return
        per.currentTab.setTheoryItem(item)


    def deleteIntermediateTheoryPlotsByTabId(self, tab_id):
        """
        Catch the signal to delete items in the Theory item model which correspond to a model ID.
        Send the request to the DataExplorer for updating the theory model.
        """
        self.filesWidget.deleteIntermediateTheoryPlotsByTabId(tab_id)


    def updateModelFromDataOperationPanel(self, new_item, new_datalist_item):
        """
        :param new_item: item to be added to list of loaded files
        :param new_datalist_item:
        """
        if not isinstance(new_item, QStandardItem) or \
                not isinstance(new_datalist_item, dict):
            msg = "Wrong data type returned from calculations."
            raise AttributeError(msg)

        self.filesWidget.model.appendRow(new_item)
        self._data_manager.add_data(new_datalist_item)


    def showPlotFromName(self, name):
        """
        Pass the show plot request to the data explorer
        """
        if hasattr(self, "filesWidget"):
            self.filesWidget.displayDataByName(name=name, is_data=True)


    def showPlot(self, plot):
        """
        Pass the show plot request to the data explorer
        """
        if hasattr(self, "filesWidget"):
            self.filesWidget.displayData(plot)
            # update windows menu
            self.addPlotItemsInWindowsMenu(plot)


    def uncheckAllMenuItems(self, menuObject):
        """
        Uncheck all options in a given menu
        """
        menuObjects = menuObject.actions()

        for menuItem in menuObjects:
            menuItem.setChecked(False)


    def checkAnalysisOption(self, analysisMenuOption):
        """
        Unchecks all the items in the analysis menu and checks the item passed
        """
        self.uncheckAllMenuItems(self._workspace.menuAnalysis)
        analysisMenuOption.setChecked(True)


    def saveCustomConfig(self):
        """
        Save the config file based on current session values
        """
        config.save()


    def resetProject(self):
        """
        Reset the project to an empty state
        """
        # perspectives
        for per in self.loadedPerspectives.values():
            if hasattr(per, 'reset'):
                per.reset()
        # file manager
        self.filesWidget.reset()


    # ============= DEV =================

    def particleEditor(self):
        from sas.qtgui.Perspectives.ParticleEditor.DesignWindow import show_particle_editor
        show_particle_editor()


    def asciiLoader(self):
        from sas.ascii_dialog.dialog import AsciiDialog
        dialog = AsciiDialog()
        status = dialog.exec()
        if status == 1:
            loaded = AsciiImporter.load_data(dialog.params)
            for datum in loaded:
                logger.info(datum.summary())
