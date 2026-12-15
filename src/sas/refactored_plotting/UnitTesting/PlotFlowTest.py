"""Tests for plotting from the data explorer: what ends up in the data manager and in the plot window."""

from unittest import mock

import numpy as np
import pytest
from matplotlib.collections import QuadMesh
from PySide6.QtWidgets import QMessageBox

from sas.data_manager import NewDataManager
from sas.refactored import TrackedPlot
from sas.refactored_data_explorer import NewDataExplorer
from sas.refactored_plotting.PlotKinds import PlotKind
from sas.refactored_plotting.PlotModifiers import ModifierColormap, ModifierLinestyle
from sas.refactored_plotting.PlotWindow import PlotWindow
from sas.refactored_plotting.UnitTesting.plot_test_data import example_2d, measurement_1d, measurement_2d


@pytest.fixture
def manager(qapp):
    return NewDataManager()


@pytest.fixture
def explorer(manager):
    explorer = NewDataExplorer(manager, None)
    yield explorer
    # The tree empties itself while the explorer is being destroyed, and would call back into what is left of it.
    explorer.tree_view.model().blockSignals(True)


@pytest.fixture
def signals(manager):
    """The plot windows that the data manager announced, by signal."""
    received = {"new_plot": [], "replace_plot": []}
    manager.new_plot.connect(received["new_plot"].append)
    manager.replace_plot.connect(lambda old, new: received["replace_plot"].append((old, new)))
    return received


def plot(explorer: NewDataExplorer, manager: NewDataManager, datum) -> TrackedPlot | None:
    """Add the datum, press Plot on it and return the plot that was made, if any."""
    manager.add_data(datum)
    explorer.tree_view.setCurrentTrackedDatum(datum)
    explorer.onPlot()
    plots = [entry for entry in manager.all_data if isinstance(entry, TrackedPlot)]
    return plots[0] if plots else None


def add_modifier(manager: NewDataManager, tracked_plot: TrackedPlot, modifier):
    manager.add_data(modifier)
    manager.make_association(tracked_plot, modifier)
    tracked_plot.update_plot()


class PlotFlowTest:
    def test_plot_of_2d_data_is_an_image(self, explorer, manager, signals):
        tracked_plot = plot(explorer, manager, example_2d("P123_D2O_10_percent.dat"))
        assert tracked_plot.kind is PlotKind.IMAGE
        window, = signals["new_plot"]
        assert isinstance(window, PlotWindow) and window is tracked_plot.plot_widget
        assert [window.tabText(i) for i in range(window.count())] == ["Data"]
        axes, _colorbar_axes = window.figures[0].axes
        mesh, = axes.collections
        assert isinstance(mesh, QuadMesh) and mesh.get_array().shape == (100, 100)

    def test_plot_of_1d_data_is_a_line(self, explorer, manager, signals):
        tracked_plot = plot(explorer, manager, measurement_1d([0.1, 0.2], [2.0, 1.0]))
        assert tracked_plot.kind is PlotKind.LINE
        axes, = signals["new_plot"][0].figures[0].axes
        assert len(axes.get_lines()) == 1 and len(axes.collections) == 0

    def test_modifier_replaces_the_window(self, explorer, manager, signals):
        tracked_plot = plot(explorer, manager, measurement_2d([0.0, 1.0], [0.0, 1.0], np.ones((2, 2))))
        first_window = tracked_plot.plot_widget
        add_modifier(manager, tracked_plot, ModifierColormap("viridis"))
        assert signals["replace_plot"] == [(first_window, tracked_plot.plot_widget)] and len(signals["new_plot"]) == 1
        assert tracked_plot.plot_widget.figures[0].axes[0].collections[0].get_cmap().name == "viridis"

    def test_modifier_for_another_kind_of_plot_is_left_out(self, explorer, manager):
        tracked_plot = plot(explorer, manager, measurement_2d([0.0, 1.0], [0.0, 1.0], np.ones((2, 2))))
        add_modifier(manager, tracked_plot, ModifierLinestyle("dashed"))
        assert tracked_plot.plot_widget.count() == 1

    def test_failing_modifier_doesnt_stop_the_plot(self, explorer, manager):
        tracked_plot = plot(explorer, manager, measurement_2d([0.0, 1.0], [0.0, 1.0], np.ones((2, 2))))
        with mock.patch.object(ModifierColormap, "apply", side_effect=RuntimeError("broken")):
            add_modifier(manager, tracked_plot, ModifierColormap("viridis"))
        assert tracked_plot.plot_widget.count() == 1

    @pytest.mark.parametrize("unplottable", [
        measurement_2d([], [], [], name="empty image"),
        measurement_1d([], [], name="empty curve"),
        measurement_2d([np.nan], [np.nan], [1.0], name="nowhere"),
    ])
    def test_data_that_cant_be_plotted_leaves_nothing_behind(self, explorer, manager, signals, unplottable):
        with mock.patch.object(QMessageBox, "critical") as message_box:
            tracked_plot = plot(explorer, manager, unplottable)
        assert unplottable.name in message_box.call_args.args[2]
        assert tracked_plot is None and manager.all_data == [unplottable] and manager.associations == []
        assert signals["new_plot"] == []

    def test_plot_without_a_selection(self, explorer, manager):
        with mock.patch.object(QMessageBox, "critical") as message_box:
            explorer.onPlot()
        message_box.assert_called_once()
        assert manager.all_data == []
