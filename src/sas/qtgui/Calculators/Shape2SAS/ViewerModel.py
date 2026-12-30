# Global
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg as FigureCanvas
from matplotlib.figure import Figure
from PySide6.QtCore import QSize
from PySide6.QtGraphs import QScatter3DSeries, QScatterDataItem, QtGraphs3D, QValue3DAxis
from PySide6.QtGraphsWidgets import Q3DScatterWidgetItem
from PySide6.QtGui import QVector3D
from PySide6.QtQuickWidgets import QQuickWidget
from PySide6.QtWidgets import QLabel, QSizePolicy, QSpacerItem, QVBoxLayout, QWidget

from sas.qtgui.Calculators.Shape2SAS.PlotAspects.plotAspects import ViewerPlotDesign

# Local Perspectives
from sas.qtgui.Calculators.Shape2SAS.ViewerAllOptions import ViewerButtons, ViewerModelRadius
from sas.sascalc.shape2sas.Models import ModelPointDistribution
from sas.sascalc.shape2sas.TheoreticalScattering import TheoreticalScattering


class SquarePlotContainer(QWidget):
    """Container that keeps its child canvas square and centred."""

    def __init__(self, canvas, parent=None):
        super().__init__(parent)

        self.canvas = canvas
        self.canvas.setParent(self)

        self.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Expanding,
        )

        # Prevent the combined layout from crushing the plot completely.
        self.setMinimumSize(QSize(250, 250))

    def resizeEvent(self, event):
        """Resize the canvas to be square and centred within the container."""
        super().resizeEvent(event)

        width = self.width()
        height = self.height()

        # Use whichever available dimension is smaller.
        side = min(width, height)

        # Centre the square canvas inside the container.
        x = (width - side) // 2
        y = (height - side) // 2

        self.canvas.setGeometry(x, y, side, side)
        self.canvas.draw_idle()


class ViewerModel(QWidget):
    """Graphics view of designed model"""

    def __init__(self, parent=None):
        super().__init__()

        ### Qt setup ###
        ### 3D plot view of model
        self.scatterContainer = QWidget()
        scatterLayout = QVBoxLayout(self.scatterContainer)
        scatterLayout.setContentsMargins(0, 0, 0, 0)

        self.scatterWidget = QQuickWidget(self.scatterContainer)
        self.scatterWidget.setResizeMode(QQuickWidget.ResizeMode.SizeRootObjectToView)
        self.scatter = Q3DScatterWidgetItem(self.scatterContainer)
        self.scatter.setWidget(self.scatterWidget)
        scatterLayout.addWidget(self.scatterWidget)

        # remove shadows
        self.scatter.setShadowQuality(QtGraphs3D.ShadowQuality.None_)

        # Allow negative vertical camera angles (e.g. ZX view at -90 deg)
        self.scatter.setMinCameraYRotation(-90.0)

        """
        NOTE: Orignal intend was to create
        QScatter3DSeries() in setPlot() method. However,
        this causes some initialisation problems.
        Initialising setPlot() method might fix this,
        but then a fictive model would be needed.
        TODO: Investigate a better solution.
        """
        self.seriesRed = QScatter3DSeries()
        self.seriesGreen = QScatter3DSeries()
        self.seriesBlue = QScatter3DSeries()
        self.seriesRed.setBaseColor("Red")
        self.seriesGreen.setBaseColor("Green")
        self.seriesBlue.setBaseColor("Blue")
        self.scatter.addSeries(self.seriesRed)
        self.scatter.addSeries(self.seriesGreen)
        self.scatter.addSeries(self.seriesBlue)
        self.dict_series = {"Red": self.seriesRed, "Green": self.seriesGreen, "Blue": self.seriesBlue}

        self.scatterContainer.setMinimumSize(QSize(271, 271))
        self.scatter.setHorizontalAspectRatio(1.0)
        self.scatter.setAspectRatio(1.0)
        self.scatterContainer.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        self.initialiseAxis()

        # General controls
        ### xy, xz, yz buttons (Class ViewerButtons)
        self.viewerButtons = ViewerButtons()
        self.viewerModelRadius = ViewerModelRadius()

        self.viewerButtons.pushButton_2.clicked.connect(self.onXYClicked)
        self.viewerButtons.pushButton_3.clicked.connect(self.onYZClicked)
        self.viewerButtons.pushButton.clicked.connect(self.onZXClicked)
        self.scatter.cameraZoomLevelChanged.connect(self.onZoomChanged)
        self.viewerModelRadius.doubleSpinBox.valueChanged.connect(self.setZoom)

        # 2D plot of P(q)
        self.scatteringFigure = Figure(dpi=120)
        self.scatteringFigure.subplots_adjust(
            left=0.16,
            right=0.96,
            top=0.90,
            bottom=0.15,
        )

        self.scatteringAxes = self.scatteringFigure.add_subplot(111)

        self.scattering = FigureCanvas(self.scatteringFigure)
        self.scattering.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Expanding,
        )

        # Create a container to keep the scattering plot square and centered
        self.scatteringContainer = SquarePlotContainer(self.scattering)

        ###Layout for GUI
        layout = QVBoxLayout()
        layout.setContentsMargins(0, 10, 0, 0)  # remove margins

        spacer = QSpacerItem(271, 20, QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        subunitTableLabel = QLabel("Scattering of P(q)")

        layout.addWidget(self.scatterContainer)
        layout.addWidget(self.viewerButtons)
        layout.addWidget(self.viewerModelRadius)
        layout.addItem(spacer)
        layout.addWidget(subunitTableLabel)

    def setScatteringPlot(self, theo: TheoreticalScattering):
        """Set the scattering plot."""

        ax = self.scatteringAxes
        ax.clear()

        ax.set_title("P(q) plot")
        ax.set_xlabel("q")
        ax.set_ylabel("P(q)")

        ax.plot(theo.q, theo.I, "-k", label="P(q)")

        ax.set_xscale("log")
        ax.set_yscale("log")

        ax.grid(True)

        # Redraw at the canvas's current widget size.
        self.scattering.draw_idle()

    def initialiseAxis(self):
        """Initialise axis for the model"""

        self.X_ax = QValue3DAxis()
        self.X_ax.setTitle("X")
        self.X_ax.setRange(-10, 10)

        self.Y_ax = QValue3DAxis()
        self.Y_ax.setTitle("Y")
        self.Y_ax.setRange(-10, 10)

        self.Z_ax = QValue3DAxis()
        self.Z_ax.setTitle("Z")
        self.Z_ax.setRange(-10, 10)

        self.X_ax.setLabelFormat("%.2f")  # Set the label format
        self.Y_ax.setLabelFormat("%.2f")
        self.Z_ax.setLabelFormat("%.2f")

        self.X_ax.setLabelAutoAngle(30)  # Set the label auto-rotation
        self.Y_ax.setLabelAutoAngle(30)
        self.Z_ax.setLabelAutoAngle(30)

        self.X_ax.setTitleVisible(True)
        self.Y_ax.setTitleVisible(True)
        self.Z_ax.setTitleVisible(True)

        self.scatter.setAxisX(self.X_ax)
        self.scatter.setAxisY(self.Y_ax)
        self.scatter.setAxisZ(self.Z_ax)

    def setAxis(self, x_range: (float, float), y_range: (float, float), z_range: (float, float)):
        """Set axis for the model with equal aspect ratio"""

        # Calculate the overall range to ensure equal aspect ratio
        x_min, x_max = x_range
        y_min, y_max = y_range
        z_min, z_max = z_range
        x_center = (x_min + x_max) / 2
        y_center = (y_min + y_max) / 2
        z_center = (z_min + z_max) / 2
        max_range = max(x_max - x_min, y_max - y_min, z_max - z_min)

        # Add some padding
        half_range = (max_range * 1.1) / 2

        # Set equal ranges for all axes centered on their respective centers
        self.X_ax.setRange(x_center - half_range, x_center + half_range)
        self.Y_ax.setRange(y_center - half_range, y_center + half_range)
        self.Z_ax.setRange(z_center - half_range, z_center + half_range)

        self.scatter.setAxisX(self.X_ax)
        self.scatter.setAxisY(self.Y_ax)
        self.scatter.setAxisZ(self.Z_ax)

    def setPlot(self, distr: ModelPointDistribution, design: ViewerPlotDesign):
        """Plot the model"""

        colours = design.colour

        for series in self.dict_series.values():
            data = []
            series.dataProxy().resetArray(data)

        # Check if we have any data at all
        if not distr.x or len(distr.x) == 0:
            return

        minx, maxx = min(distr.x[0]), max(distr.x[0])
        miny, maxy = min(distr.y[0]), max(distr.y[0])
        minz, maxz = min(distr.z[0]), max(distr.z[0])

        for subunit in range(len(colours)):
            # Skip empty subunits - handle numpy arrays properly
            try:
                if subunit >= len(distr.x) or not hasattr(distr.x[subunit], "__len__") or len(distr.x[subunit]) == 0:
                    continue
            except (ValueError, TypeError):
                # Handle numpy array comparison issues
                continue

            series = self.dict_series[colours[subunit]]
            data = []
            for index in range(len(distr.x[subunit])):
                data.append(
                    QScatterDataItem(
                        QVector3D(distr.x[subunit][index], distr.y[subunit][index], distr.z[subunit][index])
                    )
                )

            minx = min(minx, min(distr.x[subunit]))
            maxx = max(maxx, max(distr.x[subunit]))
            miny = min(miny, min(distr.y[subunit]))
            maxy = max(maxy, max(distr.y[subunit]))
            minz = min(minz, min(distr.z[subunit]))
            maxz = max(maxz, max(distr.z[subunit]))

            series.dataProxy().addItems(data)

        self.setAxis((minx, maxx), (miny, maxy), (minz, maxz))

    def onXYClicked(self):
        """XY view"""
        self.scatter.setCameraPosition(0, 0, 110)
        self.scatterWidget.rootObject().update()

    def onYZClicked(self):
        """YZ view"""
        self.scatter.setCameraPosition(-90, 0, 110)
        self.scatterWidget.rootObject().update()

    def onZXClicked(self):
        """ZX view"""
        self.scatter.setCameraPosition(0, -90, 110)
        self.scatterWidget.rootObject().update()

    def setZoom(self):
        """Zoom in/out"""
        self.scatter.setCameraZoomLevel(self.viewerModelRadius.doubleSpinBox.value())

    def onZoomChanged(self):
        """Change zoom value on doubleSpinBox"""
        zoom_val = self.scatter.cameraZoomLevel()
        self.viewerModelRadius.doubleSpinBox.setValue(zoom_val)

    def setClearScatteringPlot(self):
        """Clear the Scattering plot"""
        self.scatteringAxes.clear()
        self.scattering.draw_idle()

    def setClearModelPlot(self):
        """Clear the model plot"""

        # reset model
        for series in self.dict_series.values():
            data = []
            series.dataProxy().resetArray(data)

        # reset view
        self.scatter.setCameraPosition(0, 0, 110)

        # reset axis
        self.setAxis((-10, 10), (-10, 10), (-10, 10))
