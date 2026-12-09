"""Drawing of data into a matplotlib figure. There is one renderer for each kind of plot (see PlotKind)."""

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

from sasdata.data import SasMeasurement

from sas.refactored_plotting.Image2D import Image2D, to_image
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


@dataclass
class RenderContext:
    """What a renderer drew in one figure. Plot modifiers change the plot through this."""

    axes: Axes
    lines: list[Line2D] = field(default_factory=list)
    # The images and what they show, one to one. Both are empty for a plot of lines.
    mappables: list[ScalarMappable] = field(default_factory=list)
    images: list[Image2D] = field(default_factory=list)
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
        image = to_image(data)
        x_axis, y_axis = data.abscissae.axes
        axes = figure.subplots()
        axes.set_title(data.name)
        axes.set_xlabel(axis_label(x_axis))
        axes.set_ylabel(axis_label(y_axis))
        if image.z.count() == 0:
            axes.text(0.5, 0.5, "No data to display", transform=axes.transAxes, ha="center", va="center")
            return RenderContext(axes)

        mesh = axes.pcolormesh(image.x_edges, image.y_edges, image.z, cmap=colour_map(DEFAULT_COLOUR_MAP), shading="flat")
        if x_axis.units == y_axis.units:
            # So that rings look like rings.
            axes.set_aspect("equal")
        axes.format_coord = _readout(image, data)
        if image.source == "binned":
            axes.annotate(
                _binning_note(image), xy=(1, 0), xycoords="axes fraction", xytext=(0, -44), textcoords="offset points",
                ha="right", va="top", fontsize="small",
            )
        context = RenderContext(
            axes, mappables=[mesh], images=[image], colorbar=figure.colorbar(mesh, ax=axes),
            colorbar_label=axis_label(data.ordinate),
        )
        set_colour_scale(context, DEFAULT_COLOUR_SCALE)
        return context


_renderers: dict[PlotKind, Renderer] = {renderer.kind: renderer for renderer in (LineRenderer(), ImageRenderer())}


def renderer_for(data: SasMeasurement) -> Renderer:
    return _renderers[plot_kind(data)]


def check_plottable(data: object):
    """Raise a PlotError that says why if the data can't be plotted. Meant to be called before a plot is created,
    so that a plot that can't be drawn is never left behind."""
    if not isinstance(data, SasMeasurement):
        raise PlotError("The selected item is not a data object. Only data objects can be plotted.")
    if plot_kind(data) is PlotKind.IMAGE:
        to_image(data)
    elif np.size(data.ordinate.value) == 0:
        raise PlotError(f"{data.name}: there are no data points.")


def colour_map(name: str) -> Colormap:
    """The named matplotlib colour map, with our colour for cells without a value. Always use this to set the colour
    map of an image: a map set by its name alone draws those cells transparent."""
    result = matplotlib.colormaps[name].copy()
    result.set_bad(NO_DATA_COLOUR)
    return result


def resolve_norm(z: np.ma.MaskedArray, requested: ColourScale) -> tuple[Normalize, ColourScale]:
    """The colour normalisation for an image with at least one value, and the scale that it really is: a log scale
    isn't possible without positive values, and a linear scale is used in its place.

    On a log scale matplotlib leaves out the values that aren't positive, so they are drawn as cells without a value.
    """
    values = z.compressed()
    if requested == "log":
        positive = values[values > 0]
        if positive.size > 0:
            low, high = positive.min(), positive.max()
            if low == high:
                low, high = low / 10, high * 10
            return LogNorm(low, high), "log"
    low, high = values.min(), values.max()
    if low == high:
        margin = max(abs(low), 1) / 2
        low, high = low - margin, high + margin
    return Normalize(low, high), "linear"


def set_colour_scale(context: RenderContext, requested: ColourScale):
    """Set the colour scale of the images of a plot, and say so on the colour bar if a different scale had to be used."""
    effective = requested
    for mappable, image in zip(context.mappables, context.images):
        norm, effective = resolve_norm(image.z, requested)
        mappable.set_norm(norm)
    if context.colorbar is not None:
        context.colorbar.set_label(context.colorbar_label + _fallback_note(requested, effective))


def _fallback_note(requested: str, effective: str) -> str:
    """What to add to the label of an axis or a colour bar when a scale other than the requested one had to be used."""
    return "" if effective == requested else f" ({effective}: no positive values)"


def _binning_note(image: Image2D) -> str:
    ny, nx = image.z.shape
    note = f"binned for display, {nx} × {ny}"
    return note + "; empty cells interpolated" if image.filled.any() else note


def _readout(image: Image2D, data: SasMeasurement) -> Callable[[float, float], str]:
    """The text that the toolbar shows for the position of the cursor. Matplotlib leaves the intensity out for this
    type of image."""

    def with_unit(quantity, value: float, sign: str = "=") -> str:
        name, unit = name_and_unit(quantity)
        return f"{name}{sign}{value:.4g} {unit}".rstrip()

    x_axis, y_axis = data.abscissae.axes

    def readout(x: float, y: float) -> str:
        position = f"{with_unit(x_axis, x)}, {with_unit(y_axis, y)}"
        cell = image.cell_at(x, y)
        if cell is None:
            return position
        if image.z.mask[cell]:
            return f"{position}, no data"
        if image.filled[cell]:
            return f"{position}, {with_unit(data.ordinate, image.z[cell], '≈')} (interpolated)"
        mean = " (bin mean)" if image.source == "binned" else ""
        return f"{position}, {with_unit(data.ordinate, image.z[cell])}{mean}"

    return readout
