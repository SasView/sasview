"""Turns 2D data, however it is stored, into one image form that can be drawn.

This is for display only: the data itself is never changed. Nothing here depends on Qt or matplotlib.
"""

from dataclasses import dataclass
from typing import Literal

import numpy as np

from sasdata.abscissa import GridAbscissa
from sasdata.data import SasData

from sas.refactored_plotting.PlotKinds import PlotError, PlotKind, plot_kind

# Coordinates closer than this fraction of the range of their axis are taken to be the same row or column.
RELATIVE_TOLERANCE = 1e-6
# How many points there are in a cell of a binned image, on average. With one, as in the non-refactored SasView,
# about a third of the cells of uniformly scattered points get no point and have to be interpolated. With four, about
# one in fifty does.
POINTS_PER_CELL = 4


@dataclass(frozen=True)
class Image2D:
    """An intensity image on a rectilinear grid: z[iy, ix] is the intensity at (Qx[ix], Qy[iy]).

    The arrays are read-only.
    """

    x_edges: np.ndarray  # nx + 1 values, strictly increasing
    y_edges: np.ndarray  # ny + 1 values, strictly increasing
    z: np.ma.MaskedArray  # (ny, nx), the intensities as measured. Masked where there is nothing to show.
    filled: np.ndarray  # (ny, nx) bool, True where the intensity was interpolated from the neighbouring cells
    # grid: the data was stored as an image. reshaped: a list of points that lay exactly on a grid.
    # binned: any other list of points, averaged into cells.
    source: Literal["grid", "reshaped", "binned"]

    def cell_at(self, x: float, y: float) -> tuple[int, int] | None:
        """The (iy, ix) index of the cell that contains the point, or None if the point is outside the image."""
        index = []
        for value, edges in ((y, self.y_edges), (x, self.x_edges)):
            if not edges[0] <= value <= edges[-1]:
                return None
            # A point on the outer edge belongs to the last cell.
            index.append(min(int(np.searchsorted(edges, value, side="right")) - 1, edges.size - 2))
        return index[0], index[1]


def to_image(data: SasData) -> Image2D:
    """The image that shows this 2D data. Raises PlotError if there is none."""
    if plot_kind(data) is not PlotKind.IMAGE:
        raise PlotError(f"{data.name}: only 2D data can be shown as an image.")
    abscissae = data.abscissae
    x, y = (np.asarray(axis.value, dtype=float) for axis in abscissae.axes)
    z = np.asarray(data.ordinate.value, dtype=float)
    if z.size == 0:
        raise PlotError(f"{data.name}: there are no data points.")

    if isinstance(abscissae, GridAbscissa):
        # Two axis vectors and an (nx, ny) image. Written out, this is a mesh whose rows are Qx.
        x, y = np.meshgrid(x, y, indexing="ij")
    if x.ndim == 2:
        image = _from_mesh(x, y, z)
        if image is not None:
            return image

    # A list of points. Points without a position can't be placed. Points without an intensity can: they still
    # say where the detector is.
    x, y, z = x.ravel(), y.ravel(), z.ravel()
    placed = np.isfinite(x) & np.isfinite(y)
    if not placed.any():
        raise PlotError(f"{data.name}: none of the data points has a finite Qx and Qy.")
    x, y, z = x[placed], y[placed], z[placed]
    return _from_product_scatter(x, y, z) or _binned(x, y, z)


def _image(x_edges: np.ndarray, y_edges: np.ndarray, values: np.ndarray, filled: np.ndarray | None, source) -> Image2D:
    """Make the image from intensities in which NaN means that there is nothing to show."""
    if filled is None:
        filled = np.zeros(values.shape, dtype=bool)
    mask = ~np.isfinite(values)
    for array in (x_edges, y_edges, values, mask, filled):
        array.flags.writeable = False
    return Image2D(x_edges, y_edges, np.ma.MaskedArray(values, mask=mask), filled, source)


def _single_cell(centre: float, width: float) -> np.ndarray:
    """Edges of an axis that has only one cell."""
    return centre + width * np.array([-0.5, 0.5])


def _edges(centres: np.ndarray) -> np.ndarray | None:
    """Cell edges from increasing cell centres: halfway between neighbours, with the outer cells as wide as their
    inner halves. None for a single centre, which doesn't say how wide its cell is."""
    if centres.size == 1:
        return None
    inner = (centres[1:] + centres[:-1]) / 2
    return np.concatenate(([2 * centres[0] - inner[0]], inner, [2 * centres[-1] - inner[-1]]))


def _complete_edges(x_edges: np.ndarray | None, y_edges: np.ndarray | None, x: float, y: float) -> tuple:
    """Give an axis that has a single cell (edges None, at position x or y) a cell as wide as the cells of the other
    axis. If neither axis says how wide a cell is, the cell is 1 wide."""
    known = x_edges if x_edges is not None else y_edges
    width = float(np.median(np.diff(known))) if known is not None else 1.0
    return (
        x_edges if x_edges is not None else _single_cell(x, width),
        y_edges if y_edges is not None else _single_cell(y, width),
    )


def _from_centres(x_centres: np.ndarray, y_centres: np.ndarray, values: np.ndarray, source) -> Image2D | None:
    """The image for values[iy, ix] measured at (x_centres[ix], y_centres[iy]), in any order. None if two columns or
    two rows are at the same position."""
    x_order, y_order = np.argsort(x_centres), np.argsort(y_centres)
    x_centres, y_centres = x_centres[x_order], y_centres[y_order]
    if np.any(np.diff(x_centres) <= 0) or np.any(np.diff(y_centres) <= 0):
        return None
    x_edges, y_edges = _complete_edges(_edges(x_centres), _edges(y_centres), x_centres[0], y_centres[0])
    return _image(x_edges, y_edges, values[np.ix_(y_order, x_order)], None, source)


def _constant_along(array: np.ndarray, axis: int) -> bool:
    """Whether a 2D array only changes in the other direction. False if it has non-finite values."""
    return bool(np.all(np.ptp(array, axis=axis) <= RELATIVE_TOLERANCE * np.ptp(array)))


def _from_mesh(x: np.ndarray, y: np.ndarray, z: np.ndarray) -> Image2D | None:
    """The image for a mesh in which Qx changes along one direction of the arrays and Qy along the other. None for
    any other mesh."""
    # First with the rows being Qy, which is how an image is stored, then with the rows being Qx.
    for xs, ys, zs in ((x, y, z), (x.T, y.T, z.T)):
        if _constant_along(xs, axis=0) and _constant_along(ys, axis=1):
            image = _from_centres(xs[0, :], ys[:, 0], zs, "grid")
            if image is not None:
                return image
    return None


def _columns(values: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Group coordinates that are the same within the tolerance. Returns the increasing centres of the groups and,
    for each coordinate, the index of its group."""
    span = np.ptp(values)
    if span == 0:
        return values[:1], np.zeros(values.size, dtype=int)
    # Rounding to a fixed step, unlike joining neighbours that are close, can't chain a run of values together.
    steps = np.round((values - values.min()) / (RELATIVE_TOLERANCE * span)).astype(np.int64)
    _, index = np.unique(steps, return_inverse=True)
    return np.bincount(index, weights=values) / np.bincount(index), index


def _from_product_scatter(x: np.ndarray, y: np.ndarray, z: np.ndarray) -> Image2D | None:
    """The image for points that fill a grid exactly, one point in each cell, in any order. None for other points."""
    x_centres, ix = _columns(x)
    y_centres, iy = _columns(y)
    # Checked before anything of the size of the grid is made: for points off a grid it can be enormous.
    if x_centres.size * y_centres.size != z.size:
        return None
    cell = iy * x_centres.size + ix
    if np.unique(cell).size != z.size:
        return None
    values = np.empty(z.size)
    values[cell] = z
    return _from_centres(x_centres, y_centres, values.reshape(y_centres.size, x_centres.size), "reshaped")


def _bin_edges(values: np.ndarray, count: int) -> np.ndarray | None:
    """Edges of the bins for coordinates along one axis: `count` edges, half a step beyond the data at both ends.
    None if all the coordinates are the same."""
    span = np.ptp(values)
    if span == 0:
        return None
    count = max(count, 2)
    step = span / (count - 1)
    return np.linspace(values.min() - step / 2, values.max() + step / 2, count)


def _binned(x: np.ndarray, y: np.ndarray, z: np.ndarray) -> Image2D:
    """The image for points that aren't on a grid: the mean of the points in each cell of a roughly square grid of
    about POINTS_PER_CELL points per cell, with the cells that no point fell into filled from their neighbours.

    This is how the non-refactored SasView draws such data (PlotUtilities.build_matrix), except that its grid has about
    one point per cell, an invalid intensity is left out of the mean of its cell and the fill doesn't wrap around the
    edges of the image.
    """
    cells = z.size // POINTS_PER_CELL
    ny = max(int(np.sqrt(cells)), 1)
    nx = max(cells // ny, 1)
    x_edges, y_edges = _complete_edges(_bin_edges(x, nx + 1), _bin_edges(y, ny + 1), x[0], y[0])

    def per_cell(weights: np.ndarray | None) -> np.ndarray:
        return np.histogram2d(y, x, bins=(y_edges, x_edges), weights=weights)[0]

    valid = np.isfinite(z)
    hits, valid_hits, total = per_cell(None), per_cell(valid.astype(float)), per_cell(np.where(valid, z, 0.0))
    values = np.full(hits.shape, np.nan)
    np.divide(total, valid_hits, out=values, where=valid_hits > 0)
    # A cell whose points were all invalid was measured, so it isn't filled.
    filled = _fill_from_neighbours(values, hits == 0)
    return _image(x_edges, y_edges, values, filled, "binned")


def _fill_from_neighbours(values: np.ndarray, empty: np.ndarray) -> np.ndarray:
    """Give each empty cell the mean of the finite cells among the eight around it, in one pass, so a filled cell is
    never used to fill another. Changes `values`. Returns which cells were filled."""
    ny, nx = values.shape
    padded = np.pad(values, 1, constant_values=np.nan)
    neighbours = np.stack([
        padded[1 + dy : 1 + dy + ny, 1 + dx : 1 + dx + nx] for dy in (-1, 0, 1) for dx in (-1, 0, 1) if (dy, dx) != (0, 0)
    ])
    finite = np.isfinite(neighbours)
    count = finite.sum(axis=0)
    filled = empty & (count > 0)
    values[filled] = np.where(finite, neighbours, 0.0).sum(axis=0)[filled] / count[filled]
    return filled
