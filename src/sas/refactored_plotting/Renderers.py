import logging
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

import matplotlib
import numpy as np
from matplotlib.axes import Axes
from matplotlib.cm import ScalarMappable
from matplotlib.colorbar import Colorbar
from matplotlib.colors import Colormap, LogNorm, Normalize
from matplotlib.figure import Figure
from matplotlib.lines import Line2D

from sasdata.abscissa import GridAbscissa
from sasdata.data import SasMeasurement
from sasdata.quantities.quantity import Quantity

from sas.refactored_plotting.Labels import axis_label, name_and_unit
from sas.refactored_plotting.PlotKinds import PlotError, PlotKind, plot_kind

if TYPE_CHECKING:
    from sas.refactored import TrackedFit

logger = logging.getLogger(__name__)

ColourScale = Literal["log", "linear"]

DATA_TAB = "Data"
FIT_TAB = "Fit"
DEFAULT_COLOUR_MAP = "jet"
DEFAULT_COLOUR_SCALE: ColourScale = "log"
# Colour of the image cells that have no value, or no value that the colour scale can show.
NO_DATA_COLOUR = "lightgrey"
# How many points are averaged into a hexagon of an image of points that aren't on a grid, on average. With one, as
# many cells as the non-refactored SasView has, a lot of hexagons get no point and are left empty.
POINTS_PER_BIN = 4


@dataclass
class RenderContext:
    axes: Axes
    lines: list[Line2D] = field(default_factory=list)
    # The images. Empty for a plot of lines.
    mappables: list[ScalarMappable] = field(default_factory=list)
    colorbar: Colorbar | None = None
    colorbar_label: str = ""


class Renderer(ABC):
    kind: PlotKind

    @abstractmethod
    def tabs(self, fit: "TrackedFit | None") -> list[str]:
        """Names of the tabs the plot has, each of which gets its own figure."""

    @abstractmethod
    def draw(self, figure: Figure, tab: str, data: SasMeasurement, fit: "TrackedFit | None") -> RenderContext:
        """Draw the given tab into an empty figure."""


class LineRenderer(Renderer):
    kind = PlotKind.LINE

    def tabs(self, fit: "TrackedFit | None") -> list[str]:
        # This may get a third tab later if residuals are involved.
        return [DATA_TAB, FIT_TAB] if fit else [DATA_TAB]

    def draw(self, figure: Figure, tab: str, data: SasMeasurement, fit: "TrackedFit | None") -> RenderContext:
        q_axis = data.abscissae.axes[0]
        x = np.asarray(q_axis.value, dtype=float).ravel()
        y = np.asarray(data.ordinate.value, dtype=float).ravel()
        axes = figure.subplots()
        axes.set_title(data.name)
        lines = axes.plot(x, y, marker="o", linestyle="")
        if fit and tab == FIT_TAB:
            lines += axes.plot(fit.fit.abscissae.axes[0].value, fit.fit.ordinate.value)

        shown = np.isfinite(x) & np.isfinite(y)
        if not shown.any():
            axes.set_xlabel(axis_label(q_axis))
            axes.set_ylabel(axis_label(data.ordinate))
            axes.text(0.5, 0.5, "No data to display", transform=axes.transAxes, ha="center", va="center")
            return RenderContext(axes, lines=lines)
        # Each axis is logarithmic, unless none of its values could be shown that way.
        for values, quantity, set_scale, set_label in (
            (x[shown], q_axis, axes.set_xscale, axes.set_xlabel),
            (y[shown], data.ordinate, axes.set_yscale, axes.set_ylabel),
        ):
            scale = "log" if np.any(values > 0) else "linear"
            set_scale(scale)
            set_label(axis_label(quantity) + _fallback_note("log", scale))
        return RenderContext(axes, lines=lines)


class ImageRenderer(Renderer):
    kind = PlotKind.IMAGE

    def tabs(self, fit: "TrackedFit | None") -> list[str]:
        # TODO: Fits of 2D data aren't drawn yet. draw() logs that the fit is left out.
        return [DATA_TAB]

    def draw(self, figure: Figure, tab: str, data: SasMeasurement, fit: "TrackedFit | None") -> RenderContext:
        if fit is not None:
            logger.info(f"{data.name}: the fit isn't shown in the plot. Fits of 2D data can't be drawn yet.")
        x_axis, y_axis = data.abscissae.axes
        axes = figure.subplots()
        axes.set_title(data.name)
        axes.set_xlabel(axis_label(x_axis))
        axes.set_ylabel(axis_label(y_axis))
        if x_axis.units == y_axis.units:
            # So that rings look like rings.
            axes.set_aspect("equal")
        axes.format_coord = _readout(x_axis, y_axis)

        image = _draw_image(axes, data)
        if image is None:
            axes.text(0.5, 0.5, "No data to display", transform=axes.transAxes, ha="center", va="center")
            return RenderContext(axes)
        context = RenderContext(
            axes, mappables=[image], colorbar=figure.colorbar(image, ax=axes), colorbar_label=axis_label(data.ordinate)
        )
        set_colour_scale(context, DEFAULT_COLOUR_SCALE)
        return context


def _draw_image(axes: Axes, data: SasMeasurement) -> ScalarMappable | None:
    """Draw 2D data
    """
    abscissae = data.abscissae
    x, y = (np.asarray(axis.value, dtype=float) for axis in abscissae.axes)
    z = np.asarray(data.ordinate.value, dtype=float)
    if not np.isfinite(z).any():
        return None
    cmap = colour_map(DEFAULT_COLOUR_MAP)
    if isinstance(abscissae, GridAbscissa):
        # sasdata stores I[ix, iy]; matplotlib wants the rows to be Qy.
        z = z.T
    if abscissae.is_grid and np.isfinite(x).all() and np.isfinite(y).all():
        # Increasing axis vectors, or a mesh that doesn't need to be rectangular. Matplotlib masks invalid intensities.
        return axes.pcolormesh(x, y, z, shading="nearest", cmap=cmap)

    # A list of points, or a mesh with points that have no position. Leaving those out also makes the arrays flat.
    placed = np.isfinite(x) & np.isfinite(y)
    x, y, z = x[placed], y[placed], z[placed]
    grid = _on_grid(x, y, z)
    if grid is not None:
        return axes.pcolormesh(*grid, shading="nearest", cmap=cmap)
    shown = np.isfinite(z)
    if not shown.any():
        return None
    # Matplotlib makes gridsize / sqrt(3) rows of hexagons, which must be at least one.
    gridsize = max(int(np.sqrt(shown.sum() / POINTS_PER_BIN)), 2)
    return axes.hexbin(x[shown], y[shown], C=z[shown], reduce_C_function=np.mean, gridsize=gridsize, cmap=cmap)


def _on_grid(x: np.ndarray, y: np.ndarray, z: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray] | None:
    """The points as a grid (Qx of the columns, Qy of the rows, intensities), if they fill one, one point to a cell, in
    any order. The 2D ASCII loaders give images like this. None for other points."""
    x_values, ix = np.unique(x, return_inverse=True)
    y_values, iy = np.unique(y, return_inverse=True)
    # A grid needs two columns and two rows, to tell how wide a cell is. The size is checked before anything as big
    # as the grid is made, since for points off a grid it can be enormous.
    if x_values.size < 2 or y_values.size < 2 or x_values.size * y_values.size != z.size:
        return None
    cells = iy * x_values.size + ix
    if np.unique(cells).size != z.size:
        return None
    grid = np.empty(z.size)
    grid[cells] = z
    return x_values, y_values, grid.reshape(y_values.size, x_values.size)


_renderers: dict[PlotKind, Renderer] = {renderer.kind: renderer for renderer in (LineRenderer(), ImageRenderer())}


def renderer_for(data: SasMeasurement) -> Renderer:
    return _renderers[plot_kind(data)]


def check_plottable(data: object):
    """Raise a PlotError that says why if the data can't be plotted. Meant to be called before a plot is created,
    so that a plot that can't be drawn is never left behind."""
    if not isinstance(data, SasMeasurement):
        raise PlotError("The selected item is not a data object. Only data objects can be plotted.")
    kind = plot_kind(data)
    if np.size(data.ordinate.value) == 0:
        raise PlotError(f"{data.name}: there are no data points.")
    if kind is PlotKind.IMAGE and not all(np.isfinite(axis.value).any() for axis in data.abscissae.axes):
        raise PlotError(f"{data.name}: none of the data points has a finite Qx and Qy.")


def colour_map(name: str) -> Colormap:
    """The named matplotlib colour map, with our colour for cells without a value. Always use this to set the colour
    map of an image: a map set by its name alone draws those cells transparent."""
    return matplotlib.colormaps[name].with_extremes(bad=NO_DATA_COLOUR)


def set_colour_scale(context: RenderContext, requested: ColourScale):
    """Set the colour scale of the images of a plot, and say so on the colour bar if a different scale had to be used:
    a log scale needs a positive value. Matplotlib sets the range of the scale from the values, leaving out those that
    a log scale can't show, which are drawn as cells without a value."""
    effective = requested
    for mappable in context.mappables:
        values = np.ma.masked_invalid(mappable.get_array())
        effective = "log" if requested == "log" and np.any(values.compressed() > 0) else "linear"
        norm = LogNorm() if effective == "log" else Normalize()
        # Scaled before it is set: the colour bar would otherwise briefly have a range that its old scale can't show.
        norm.autoscale_None(values)
        mappable.set_norm(norm)
    if context.colorbar is not None:
        context.colorbar.set_label(context.colorbar_label + _fallback_note(requested, effective))


def _fallback_note(requested: str, effective: str) -> str:
    """What to add to the label of an axis or a colour bar when a scale other than the requested one had to be used."""
    return "" if effective == requested else f" ({effective}: no positive values)"


def _readout(x_axis: Quantity, y_axis: Quantity) -> Callable[[float, float], str]:
    """The text that the toolbar shows for the position of the cursor, with units. Matplotlib adds the intensity of
    the cell under the cursor of an image on a grid."""

    def with_unit(quantity: Quantity, value: float) -> str:
        name, unit = name_and_unit(quantity)
        return f"{name}={value:.4g} {unit}".rstrip()

    return lambda x, y: f"{with_unit(x_axis, x)}, {with_unit(y_axis, y)}"
