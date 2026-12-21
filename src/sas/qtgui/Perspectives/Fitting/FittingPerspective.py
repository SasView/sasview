from sas.data_references import IndependentReference, ReferenceField
from typing import override

from bumps import options
from PySide6 import QtCore
from PySide6.QtWidgets import QVBoxLayout, QWidget

from sas.data_items import SasDataItem, FitItem, PlotItem
from sas.data_manager import NewDataManager
from sas.qtgui.Perspectives.Fitting.FittingOptions import FittingOptions
from sas.qtgui.Perspectives.Fitting.GPUOptions import GPUOptions
from sas.qtgui.Perspectives.Fitting.NewFittingWidget import NewFittingWidget
from sas.qtgui.Perspectives.UndoRedo import UndoStack
from sas.qtgui.Utilities.Reports.reportdata import ReportData
from sas.refactored import DataFormat, DataHandler, Perspective
from sas.stored_item import StoredItem
from sas.refactored import Perspective, TrackedFit, TrackedPlot
from sas.system.config import config


class FittingWindow(Perspective):
    """
    """
    fittingStartedSignal = QtCore.Signal()
    fittingStoppedSignal = QtCore.Signal()
    _fitWidget: NewFittingWidget
    _parent: QWidget | None
    
    # The fitted curve of the latest calculation. It is independent data, which stays when the perspective is removed.
    _output: IndependentReference[SasDataItem] | None = ReferenceField()

    def __init__(self, data_manager: NewDataManager,  parent: QWidget | None = None):

        super().__init__(data_manager, parent)

        # Initialize fitting widget.
        self._parent = parent
        self.layout = QVBoxLayout(self)
        self._fitWidget = NewFittingWidget(self, self._parent)
        self.layout.addWidget(self._fitWidget)

        # Deal with signals
        self.fittingStartedSignal.connect(self.onFittingStarted)
        self.fittingStoppedSignal.connect(self.onFittingStopped)

        # Perspective window not allowed to close by default
        self._allow_close = False

        # Fit options - uniform for all tabs
        self.fit_options = options.FIT_CONFIG
        self.fit_options_widget = FittingOptions(config=self.fit_options)
        self.fit_options.selected_id = config.config.FITTING_DEFAULT_OPTIMIZER
        self.optimizer = self.fit_options.selected_name

        # Listen to GUI Manager signal updating fit options
        self.fit_options_widget.fit_option_changed.connect(self.onFittingOptionsChange)

        # GPU Options
        self.gpu_options_widget = GPUOptions()

        self.updateWindowTitle()

    @property
    @override
    def title(self) -> str:
        return "Fitting"

    @property
    @override
    def accepted_data(self) -> list[tuple[DataFormat, DataHandler]]:
        return [(SasDataItem, self.onSasData)]

    @property
    @override
    def supports_multiple_data(self) -> bool:
        return False

    def onSasData(self, datum: StoredItem):
        self.reinitFitWidget()

    def reinitFitWidget(self):
        new_widget = FittingWidget(
            self,
            self._parent,
            self.associatedDataItem.sas_data if self.associatedDataItem else None,
        )
        # TODO: We might want to warn the user if they've modified some of the
        # parameters in the widget, as these will all be removed.
        self.layout.replaceWidget(self._fitWidget, new_widget)
        self._fitWidget.hide()
        self._fitWidget.deleteLater()
        self._fitWidget = new_widget

    def onNewFit(self, fit_data: SasMeasurement):
        # TODO: Make model parameters contain data about the fit.
        fit_data_reference = self._data_manager.register_item(self, SasDataItem(fit_data), transfer_ownership=True)
        fit_item = FitItem(self._fitWidget.fitting_model.model_params)
        plot = PlotItem()
        self.addPlot(plot)
        plot.data = self._data_manager.add_reference(plot, self.associatedDataItem)
        plot.fit = self._data_manager.register_item(plot, fit_item)
        fit_item.curve = self._data_manager.add_reference(fit_item, self._output.get())
        fit_item.data = self._data_manager.add_reference(fit_item, self.associatedDataItem)
        for holder in (fit_item, plot, self):
            self._data_manager.notify_changed(holder)

    def updateWindowTitle(self):
        """
        Update the window title with the current optimizer name
        """
        self.optimizer = self.fit_options.selected_name
        self.setWindowTitle('Fit panel - Active Fitting Optimizer: %s' % self.optimizer)


    def setClosable(self, value=True):
        """
        Allow outsiders to close this widget
        """
        assert isinstance(value, bool)

        self._allow_close = value

    def clipboard_copy(self):
        self._fitWidget.clipboard_copy()

    def clipboard_paste(self):
        self._fitWidget.clipboard_paste()

    def excel_clipboard_copy(self):
        self._fitWidget.clipboard_copy_excel()

    def latex_clipboard_copy(self):
        self._fitWidget.clipboard_copy_latex()

    def save_parameters(self):
        self._fitWidget.save_parameters()

    def getSerializedFitpage(self):
        """
        Serialise the fit widget within this perspective.
        """
        state = {}
        fitpage_state = self._fitWidget.getFitPage()
        fitpage_state += self._fitWidget.getFitModel()
        # put the text into dictionary
        line_dict = {}
        for line in fitpage_state:
            #content = line.split(',')
            if len(line) > 1:
                line_dict[line[0]] = line[1:]

        if 'data_id' not in line_dict:
            return state
        id = line_dict['data_id'][0]
        if not isinstance(id, list):
            id = [id]
        for i in id:
            if 'is_constraint' in line_dict:
                state[i] = line_dict
            elif i in state and 'fit-params' in state[i]:
                state[i]['fit_params'].update(line_dict)
            else:
                state[i] = {'fit_params': [line_dict]}
        return state

    @property
    def preferences(self):
        return [self.fit_options_widget, self.gpu_options_widget]

    def updateFromParameters(self, parameters):
        """
        Pass the update parameters to the current fit page
        """
        self._fitWidget.createPageForParameters(parameters)

    # TODO: Serialisation code has been stripped out, but this is still true
    # because the intention is to return this functionality, although it will
    # function in a different way.
    def isSerializable(self):
        """
        Tell the caller that this perspective writes its state
        """
        return True

    def onFittingOptionsChange(self, fit_engine):
        """
        React to the fitting algorithm change by modifying window title
        """
        fitter = [f.id for f in options.FITTERS if f.name == str(fit_engine)][0]
        # set the optimizer
        self.fit_options.selected_id = str(fitter)
        # Update the title
        self.updateWindowTitle()

    def onFittingStarted(self):
        """Notify fitting widget that the fitting thread started

        """
        self._fitWidget.disableInteractiveElements()


    def onFittingStopped(self):
        """Notify fitting widget that the fitting thread stopped

        """
        self._fitWidget.enableInteractiveElements()

    @property
    def undo_stack(self) -> UndoStack:
        """Return undo stack for the currently selected fitting tab."""
        return self._fitWidget.undo_stack

    @property
    def supports_reports(self) -> bool:
        return True

    def getReport(self) -> ReportData:
        """ Get the report from the current tab"""
        return self._fitWidget.getReport()

    @property
    def supports_fitting_menu(self) -> bool:
        return True

    @property
    def supports_copy(self) -> bool:
        return True

    @property
    def supports_copy_excel(self) -> bool:
        return True

    @property
    def supports_copy_latex(self) -> bool:
        return True

    @property
    def supports_paste(self) -> bool:
        return True
