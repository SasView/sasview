"""Tests for drawing plots and for the plot modifiers. Every figure is really drawn, since some problems with colour
scales only show up then."""

import logging
import warnings

import matplotlib
import numpy as np
import pytest
from matplotlib.backend_bases import MouseEvent
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.collections import PolyCollection, QuadMesh
from matplotlib.colors import LogNorm, to_rgba
from matplotlib.figure import Figure

from sas.refactored_plotting.ModifierCreator import ModifierCreator
from sas.refactored_plotting.PlotKinds import PlotError, PlotKind, plot_kind
from sas.refactored_plotting.PlotModifiers import (
    ModifierColormap,
    ModifierColourScale,
    ModifierLinecolor,
    ModifierLinestyle,
)
from sas.refactored_plotting.Renderers import (
    DATA_TAB,
    DEFAULT_COLOUR_MAP,
    FIT_TAB,
    NO_DATA_COLOUR,
    RenderContext,
    check_plottable,
    renderer_for,
)
from sas.refactored_plotting.UnitTesting.plot_test_data import example_2d, measurement_1d, measurement_2d

NAN = np.nan
QX, QY = np.meshgrid([1.0, 2.0], [10.0, 20.0, 30.0])
LINEAR_FALLBACK = "(linear: no positive values)"


def draw(data, fit=None, tab: str = DATA_TAB, modifiers=()) -> tuple[Figure, RenderContext]:
    figure = Figure()
    FigureCanvasAgg(figure)
    context = renderer_for(data).draw(figure, tab, data, fit)
    for modifier in modifiers:
        modifier.apply(context)
    figure.canvas.draw()
    return figure, context


def draw_image(intensity, modifiers=()) -> tuple[Figure, RenderContext]:
    return draw(measurement_2d(QX, QY, intensity), modifiers=modifiers)


def is_linear(context: RenderContext) -> bool:
    return not isinstance(context.mappables[0].norm, LogNorm)


def limits(context: RenderContext) -> tuple[float, float]:
    return context.mappables[0].norm.vmin, context.mappables[0].norm.vmax


def cell_colours(context: RenderContext) -> np.ndarray:
    """The colour each cell is drawn in, in the layout of the image."""
    mesh = context.mappables[0]
    return mesh.to_rgba(mesh.get_array())


def value_under_cursor(context: RenderContext, x: float, y: float):
    """The value that the toolbar shows for the cell under the cursor at the given position."""
    canvas_x, canvas_y = context.axes.transData.transform((x, y))
    event = MouseEvent("motion_notify_event", context.axes.figure.canvas, canvas_x, canvas_y)
    return context.mappables[0].get_cursor_data(event)


class PlotKindTest:
    def test_kinds(self):
        assert plot_kind(measurement_1d([0.1, 0.2], [1.0, 2.0])) is PlotKind.LINE
        assert plot_kind(measurement_2d(QX, QY, np.ones((3, 2)))) is PlotKind.IMAGE

    def test_check_plottable(self):
        check_plottable(measurement_1d([0.1, 0.2], [1.0, 2.0]))
        check_plottable(measurement_2d(QX, QY, np.ones((3, 2))))
        for unplottable in (None, "text", measurement_1d([], []), measurement_2d([], [], [])):
            with pytest.raises(PlotError):
                check_plottable(unplottable)

    @pytest.mark.parametrize("filename", ["P_New.sans", "2P_New.sans"])
    def test_empty_example_files_are_rejected(self, filename):
        with pytest.raises(PlotError, match="no data points"):
            check_plottable(example_2d(filename))


class ImageRendererTest:
    def test_image(self):
        intensity = np.array([[1.0, -2.0], [0.0, 10.0], [NAN, 100.0]])
        figure, context = draw_image(intensity)
        axes, colorbar_axes = figure.axes
        assert context.axes is axes and context.colorbar.ax is colorbar_axes
        mesh, = context.mappables
        assert isinstance(mesh, QuadMesh)
        # the values are drawn as measured: the colour scale does the scaling
        np.testing.assert_array_equal(mesh.get_array().filled(NAN), intensity)
        assert isinstance(mesh.norm, LogNorm) and limits(context) == (1.0, 100.0)
        assert mesh.get_cmap().name == "jet"
        assert axes.get_aspect() == 1.0
        assert axes.get_title() == "image"
        assert "Q_{x}" in axes.get_xlabel() and "Q_{y}" in axes.get_ylabel()
        assert "Intensity" in colorbar_axes.get_ylabel() and LINEAR_FALLBACK not in colorbar_axes.get_ylabel()
        # cells that the log scale can't show, and the cell without a value, have the colour for no data
        colours = cell_colours(context)
        for cell in [(0, 1), (1, 0), (2, 0)]:
            assert tuple(colours[cell]) == to_rgba(NO_DATA_COLOUR)
        assert tuple(colours[0, 0]) != to_rgba(NO_DATA_COLOUR)

    @pytest.mark.parametrize("intensity, expected_limits", [
        # matplotlib widens a range without width
        (np.zeros((3, 2)), (-0.1, 0.1)),
        (np.array([[-1.0, -2.0], [-3.0, -4.0], [-5.0, -6.0]]), (-6.0, -1.0)),
    ])
    def test_image_without_positive_values_is_linear(self, intensity, expected_limits):
        figure, context = draw_image(intensity)
        assert is_linear(context) and limits(context) == expected_limits
        assert LINEAR_FALLBACK in context.colorbar.ax.get_ylabel()

    def test_constant_image(self):
        _, context = draw_image(np.full((3, 2), 4.0))
        assert limits(context) == (3.6, 4.4)

    def test_image_without_values(self):
        figure, context = draw_image(np.full((3, 2), NAN))
        assert len(figure.axes) == 1 and context.mappables == [] and context.colorbar is None
        assert [text.get_text() for text in context.axes.texts] == ["No data to display"]
        # modifiers have nothing to change, and don't fail
        ModifierColourScale("linear").apply(context)
        ModifierColormap("viridis").apply(context)

    def test_grid_with_axis_vectors(self):
        intensity = np.array([[1.0, 2.0, 3.0], [4.0, 5.0, 6.0]])
        _, context = draw(measurement_2d([1.0, 2.0], [10.0, 20.0, 30.0], intensity))
        mesh, = context.mappables
        assert isinstance(mesh, QuadMesh)
        # the intensity is stored as I[ix, iy], and drawn with the rows being Qy
        np.testing.assert_array_equal(mesh.get_array(), intensity.T)
        assert value_under_cursor(context, 2.0, 10.0) == 4.0

    def test_curved_mesh_is_drawn_as_it_is(self):
        qx, qy = np.meshgrid(np.linspace(-1, 1, 6), np.linspace(-1, 1, 6))
        _, context = draw(measurement_2d(qx + 0.1 * qy**2, qy + 0.1 * qx**2, np.ones((6, 6))))
        assert isinstance(context.mappables[0], QuadMesh)

    def test_points_off_a_grid_are_averaged_in_hexagons(self):
        points = [(0.0, 0.0, value) for value in range(5)] + [(1.0, 1.0, value) for value in range(10, 15)]
        _, context = draw(measurement_2d(*np.array(points).T))
        hexagons, = context.mappables
        assert isinstance(hexagons, PolyCollection) and not isinstance(hexagons, QuadMesh)
        assert sorted(np.ma.masked_invalid(hexagons.get_array()).compressed()) == [2.0, 12.0]

    def test_points_on_a_grid_are_drawn_as_a_grid(self):
        qx, qy = np.meshgrid([1.0, 2.0, 3.0], [10.0, 20.0])
        intensity = np.array([[1.0, 2.0, 3.0], [4.0, NAN, 6.0]])
        order = [4, 0, 5, 2, 1, 3]
        _, context = draw(measurement_2d(qx.ravel()[order], qy.ravel()[order], intensity.ravel()[order]))
        mesh, = context.mappables
        assert isinstance(mesh, QuadMesh)
        np.testing.assert_array_equal(mesh.get_array().filled(NAN), intensity)

    @pytest.mark.parametrize("filename, shape", [
        ("P123_D2O_10_percent.dat", (100, 100)),
        ("33837rear_2D_1.75_16.5_NIST.dat", (150, 150)),
        ("33837rear_2D_1.75_16.5_NXcanSAS_v3.h5", (150, 150)),
    ])
    def test_example_files_on_a_grid(self, filename, shape):
        _, context = draw(example_2d(filename))
        mesh, = context.mappables
        assert isinstance(mesh, QuadMesh) and mesh.get_array().shape == shape

    def test_example_file_off_a_grid(self):
        _, context = draw(example_2d("SILIC010_noheader_3col.DAT"))
        hexagons, = context.mappables
        assert isinstance(hexagons, PolyCollection) and not isinstance(hexagons, QuadMesh)
        assert len(context.axes.texts) == 0

    def test_mesh_with_points_without_a_position_is_drawn_as_points(self):
        qx = QX.copy()
        qx[0, 0] = NAN
        _, context = draw(measurement_2d(qx, QY, np.ones((3, 2))))
        assert not isinstance(context.mappables[0], QuadMesh)

    def test_points_without_a_position_are_no_data(self):
        figure, context = draw(measurement_2d([NAN, NAN], [0.0, 1.0], [1.0, 2.0]))
        assert context.mappables == [] and len(figure.axes) == 1
        assert [text.get_text() for text in context.axes.texts] == ["No data to display"]

    def test_fit_of_an_image_is_left_out_and_logged(self, caplog):
        image = measurement_2d(QX, QY, np.ones((3, 2)))
        with caplog.at_level(logging.INFO, logger="sas.refactored_plotting.Renderers"):
            draw(image)
            assert caplog.records == []
            figure, context = draw(image, FakeFit(measurement_2d(QX, QY, np.ones((3, 2)), name="fit")))
        message, = (record.getMessage() for record in caplog.records)
        assert message.startswith("image: the fit isn't shown")
        assert len(context.mappables) == 1

    def test_readout(self):
        intensity = np.array([[1.0, -2.0], [0.0, 10.0], [NAN, 100.0]])
        _, context = draw_image(intensity)
        assert context.axes.format_coord(1.0, 10.0) == "Qx=1 Å⁻¹, Qy=10 Å⁻¹"
        # matplotlib adds the value of the cell under the cursor: the real value, also where the log scale can't show it
        assert value_under_cursor(context, 1.0, 10.0) == 1.0
        assert value_under_cursor(context, 2.0, 10.0) == -2.0
        assert np.ma.is_masked(value_under_cursor(context, 1.0, 30.0))
        assert value_under_cursor(context, 3.0, 10.0) is None


class ImageModifierTest:
    INTENSITY = np.array([[1.0, -2.0], [0.0, 10.0], [NAN, 100.0]])

    def test_colour_map(self):
        _, context = draw_image(self.INTENSITY, [ModifierColormap("viridis")])
        assert context.mappables[0].get_cmap().name == "viridis"
        assert tuple(cell_colours(context)[2, 0]) == to_rgba(NO_DATA_COLOUR)

    def test_colour_map_options_are_matplotlibs(self):
        options = ModifierColormap.options()
        assert options[0] == DEFAULT_COLOUR_MAP
        assert sorted(options) == sorted(matplotlib.colormaps)
        assert {"viridis", "gray_r"} <= set(options)

    def test_linear_scale_shows_the_values_that_log_cant(self):
        _, context = draw_image(self.INTENSITY, [ModifierColourScale("linear")])
        assert is_linear(context) and limits(context) == (-2.0, 100.0)
        colours = cell_colours(context)
        assert tuple(colours[0, 1]) != to_rgba(NO_DATA_COLOUR)
        assert tuple(colours[2, 0]) == to_rgba(NO_DATA_COLOUR)

    def test_last_modifier_of_a_type_wins(self):
        modifiers = [ModifierColourScale("linear"), ModifierColormap("viridis"), ModifierColourScale("log")]
        measurement = measurement_2d(QX, QY, self.INTENSITY)
        _, context = draw(measurement, modifiers=modifiers)
        assert isinstance(context.mappables[0].norm, LogNorm) and limits(context) == (1.0, 100.0)
        assert tuple(cell_colours(context)[0, 1]) == to_rgba(NO_DATA_COLOUR)
        # the data isn't changed by being drawn
        np.testing.assert_array_equal(measurement.ordinate.value, self.INTENSITY)

    def test_log_scale_on_an_image_without_positive_values(self):
        _, context = draw_image(np.zeros((3, 2)), [ModifierColourScale("linear"), ModifierColourScale("log")])
        assert is_linear(context)
        assert LINEAR_FALLBACK in context.colorbar.ax.get_ylabel()

    def test_linear_scale_is_not_called_a_fallback(self):
        _, context = draw_image(np.zeros((3, 2)), [ModifierColourScale("linear")])
        assert LINEAR_FALLBACK not in context.colorbar.ax.get_ylabel()


class FakeFit:
    """Stands in for a TrackedFit, of which the renderer only uses the fitted curve."""

    def __init__(self, fit):
        self.fit = fit


class LineRendererTest:
    DATA = measurement_1d([0.1, 0.2, 0.3], [10.0, 5.0, 1.0])
    FIT = FakeFit(measurement_1d([0.1, 0.2, 0.3], [9.0, 5.5, 1.5], name="fit"))

    def test_tabs(self):
        renderer = renderer_for(self.DATA)
        assert renderer.tabs(None) == [DATA_TAB]
        assert renderer.tabs(self.FIT) == [DATA_TAB, FIT_TAB]
        # fits of images aren't drawn yet
        assert renderer_for(measurement_2d(QX, QY, np.ones((3, 2)))).tabs(self.FIT) == [DATA_TAB]

    def test_data_tab(self):
        figure, context = draw(self.DATA, self.FIT)
        axes, = figure.axes
        line, = context.lines
        assert line.get_marker() == "o" and line.get_linestyle() == "None"
        np.testing.assert_array_equal(line.get_ydata(), [10.0, 5.0, 1.0])
        assert axes.get_xscale() == "log" and axes.get_yscale() == "log"
        assert axes.get_title() == "curve"
        assert "Q" in axes.get_xlabel() and "Intensity" in axes.get_ylabel()

    def test_fit_tab(self):
        _, context = draw(self.DATA, self.FIT, tab=FIT_TAB)
        data_line, fit_line = context.lines
        np.testing.assert_array_equal(fit_line.get_ydata(), [9.0, 5.5, 1.5])
        assert fit_line.get_linestyle() == "-"

    @pytest.mark.parametrize("q, intensity, x_scale, y_scale", [
        ([0.1, 0.2, 0.3], [-1.0, 0.0, -3.0], "log", "linear"),
        ([-0.3, -0.2, 0.0], [10.0, 5.0, 1.0], "linear", "log"),
        ([-0.3, 0.0, -0.1], [0.0, -1.0, NAN], "linear", "linear"),
        # one positive value is enough for a log scale
        ([-0.1, 0.0, 0.1], [-1.0, 0.0, 2.0], "log", "log"),
        # but not a positive value of a point that can't be drawn
        ([0.1, -0.2, 0.3], [NAN, 1.0, NAN], "linear", "log"),
    ])
    def test_axis_without_positive_values_is_linear(self, q, intensity, x_scale, y_scale):
        with warnings.catch_warnings():
            # matplotlib warns about a log scale that has nothing to show
            warnings.simplefilter("error")
            figure, _ = draw(measurement_1d(q, intensity))
        axes, = figure.axes
        assert axes.get_xscale() == x_scale and axes.get_yscale() == y_scale
        assert (LINEAR_FALLBACK in axes.get_xlabel()) == (x_scale == "linear")
        assert (LINEAR_FALLBACK in axes.get_ylabel()) == (y_scale == "linear")
        assert "Q" in axes.get_xlabel() and "Intensity" in axes.get_ylabel()

    def test_log_scales_have_no_note(self):
        figure, _ = draw(self.DATA)
        axes, = figure.axes
        assert LINEAR_FALLBACK not in axes.get_xlabel() and LINEAR_FALLBACK not in axes.get_ylabel()

    @pytest.mark.parametrize("q, intensity", [
        ([0.1, 0.2], [NAN, NAN]),
        ([NAN, NAN], [1.0, 2.0]),
    ])
    def test_line_without_values(self, q, intensity):
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            figure, context = draw(measurement_1d(q, intensity), modifiers=[ModifierLinecolor("red")])
        axes, = figure.axes
        assert [text.get_text() for text in axes.texts] == ["No data to display"]
        assert "Q" in axes.get_xlabel() and "Intensity" in axes.get_ylabel()
        assert context.lines[0].get_color() == "red"

    def test_line_modifiers_change_the_last_line(self):
        modifiers = [ModifierLinestyle("dashed"), ModifierLinecolor("red")]
        _, context = draw(self.DATA, self.FIT, modifiers=modifiers)
        assert context.lines[0].get_linestyle() == "--" and context.lines[0].get_color() == "red"
        _, context = draw(self.DATA, self.FIT, tab=FIT_TAB, modifiers=modifiers)
        assert context.lines[0].get_linestyle() == "None"
        assert context.lines[1].get_linestyle() == "--" and context.lines[1].get_color() == "red"


class ModifierCreatorTest:
    def test_only_modifiers_for_the_kind_of_plot_are_offered(self, qapp):
        def offered(kind):
            dialog = ModifierCreator(kind)
            combo_box = dialog.modifierComboBox
            return [combo_box.itemText(i) for i in range(combo_box.count())]

        assert offered(PlotKind.LINE) == ["Line Style", "Line Colour"]
        assert offered(PlotKind.IMAGE) == ["Colour Map", "Colour Scale"]

    def test_proposed_modifier(self, qapp):
        dialog = ModifierCreator(PlotKind.IMAGE)
        dialog.modifierComboBox.setCurrentText("Colour Scale")
        dialog.modifierValueComboBox.setCurrentText("linear")
        modifier = dialog.proposed_modifier
        assert isinstance(modifier, ModifierColourScale) and modifier.modifier_value == "linear"
