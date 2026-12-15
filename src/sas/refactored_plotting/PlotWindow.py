import logging
from typing import TYPE_CHECKING

from matplotlib.backends.backend_qt import NavigationToolbar2QT
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
from matplotlib.figure import Figure
from PySide6.QtWidgets import QDockWidget, QMainWindow, QTabWidget, QVBoxLayout, QWidget

from sas.refactored_plotting.PlotKinds import PlotKind
from sas.refactored_plotting.Renderers import RenderContext, renderer_for

if TYPE_CHECKING:
    from sas.refactored import TrackedPlot


class PlotWindow(QTabWidget):
    """
    The window of one plot. It has a tab, with a figure and a toolbar, for each of the tabs that the renderer for the
    kind of data being plotted asks for (see Renderers). The renderer draws the figures. The modifiers of the plot are
    applied here.
    """

    plot_object: "TrackedPlot"
    tabs: list[FigureCanvasQTAgg]
    figures: list[Figure]

    def grayOutOnDock(self, dock_container: QMainWindow, dock_widget: QDockWidget):
        """
        Function that is connected to the topLevelChanged slot of the dock widget for the plot widget. When the
        dock is floating, the area where the dock widget was before, is grayed out. When it is docked in again,
        the state is reverted.
        """
        name = dock_container.objectName()
        if dock_widget.isFloating():
            dock_container.setStyleSheet("QMainWindow#" + name + " { background-color: gray }")
        else:
            print("white")
            dock_container.setStyleSheet("QMainWindow#" + name + " { background-color: white }")

    def __init__(self, plot_object: "TrackedPlot", parent: QWidget | None = None):
        super().__init__(parent)
        self.plot_object = plot_object
        self.tabs = []
        self.figures = []
        self.draw()

    def draw(self):
        data = self.plot_object.to_plot
        if data is None:
            raise ValueError("There is nothing to plot!")
        fit = self.plot_object.fit
        renderer = renderer_for(data)
        for tab in renderer.tabs(fit):
            layout = QVBoxLayout()
            figure = Figure(figsize=(5, 5))
            tab_canvas = FigureCanvasQTAgg(figure)
            layout.addWidget(tab_canvas)
            layout.addWidget(NavigationToolbar2QT(tab_canvas))
            self.applyModifiers(renderer.kind, renderer.draw(figure, tab, data, fit))
            figure.tight_layout()
            canvas_widget = QWidget()
            canvas_widget.setLayout(layout)
            self.addTab(canvas_widget, tab)
            self.figures.append(figure)

    def applyModifiers(self, kind: PlotKind, context: RenderContext):
        """Apply the modifiers of the plot that are meant for this kind of plot, in the order they were added, so
        that the last of two modifiers of the same type wins."""
        for modifier in self.plot_object.modifiers:
            if kind not in modifier.applies_to:
                continue
            try:
                modifier.apply(context)
            except Exception:
                # A modifier that fails shouldn't take the plot down with it.
                logging.exception(f"Could not apply the plot modifier '{modifier.explorer_item_name}'.")
