"""Tests for turning 2D data into an image. They check values at named coordinates: comparing only the set of
values can't tell an image from its transpose or its mirror image."""

import numpy as np
import pytest

from sas.refactored_plotting.Image2D import Image2D, _fill_from_neighbours, to_image
from sas.refactored_plotting.PlotKinds import PlotError
from sas.refactored_plotting.UnitTesting.plot_test_data import example_2d, measurement_1d, measurement_2d

NAN = np.nan

# A grid that looks different under any transposition or reflection: 2 columns, 3 unevenly spaced rows, and a
# different intensity in each cell, one of them invalid.
QX = np.array([1.0, 2.0])
QY = np.array([10.0, 20.0, 40.0])
# INTENSITY[iy, ix], which is the layout of an image
INTENSITY = np.array([[1.0, 2.0], [3.0, NAN], [5.0, 6.0]])
MESH_QX, MESH_QY = np.meshgrid(QX, QY)
SHUFFLE = np.random.default_rng(0).permutation(INTENSITY.size)

STORAGES = {
    # sasdata wants an (nx, ny) image for two axis vectors
    "axis vectors": (QX, QY, INTENSITY.T),
    "mesh with Qy rows": (MESH_QX, MESH_QY, INTENSITY),
    "mesh with Qx rows": (MESH_QX.T, MESH_QY.T, INTENSITY.T),
    "mesh with decreasing axes": (MESH_QX[::-1, ::-1], MESH_QY[::-1, ::-1], INTENSITY[::-1, ::-1]),
    "points in any order": (MESH_QX.ravel()[SHUFFLE], MESH_QY.ravel()[SHUFFLE], INTENSITY.ravel()[SHUFFLE]),
}


def assert_values(image: Image2D, expected):
    """Compare the image with expected[iy, ix], in which NaN stands for a cell that isn't shown."""
    expected = np.asarray(expected, dtype=float)
    assert image.z.shape == expected.shape
    np.testing.assert_array_equal(image.z.mask, np.isnan(expected))
    np.testing.assert_allclose(image.z.filled(NAN), expected)


class ImageMappingTest:
    @pytest.mark.parametrize("storage", STORAGES)
    def test_every_storage_gives_the_same_image(self, storage):
        image = to_image(measurement_2d(*STORAGES[storage]))
        assert_values(image, INTENSITY)
        np.testing.assert_allclose(image.x_edges, [0.5, 1.5, 2.5])
        np.testing.assert_allclose(image.y_edges, [5.0, 15.0, 30.0, 50.0])
        assert not image.filled.any()
        assert image.source == ("reshaped" if storage == "points in any order" else "grid")

    def test_cell_at(self):
        image = to_image(measurement_2d(*STORAGES["axis vectors"]))
        assert image.cell_at(2.0, 10.0) == (0, 1)
        assert image.cell_at(1.0, 40.0) == (2, 0)
        # the outer edge belongs to the image, anything beyond it doesn't
        assert image.cell_at(2.5, 50.0) == (2, 1)
        assert image.cell_at(2.6, 20.0) is None
        assert image.cell_at(1.0, 4.9) is None

    def test_image_is_read_only(self):
        image = to_image(measurement_2d(*STORAGES["axis vectors"]))
        for array in (image.z.data, image.z.mask, image.filled, image.x_edges, image.y_edges):
            assert not array.flags.writeable

    def test_single_row_gets_cells_as_high_as_they_are_wide(self):
        image = to_image(measurement_2d([1.0, 2.0, 3.0], [7.0, 7.0, 7.0], [1.0, 2.0, 3.0]))
        assert_values(image, [[1.0, 2.0, 3.0]])
        np.testing.assert_allclose(image.y_edges, [6.5, 7.5])

    def test_single_point(self):
        image = to_image(measurement_2d([3.0], [7.0], [1.0]))
        assert_values(image, [[1.0]])
        np.testing.assert_allclose(image.x_edges, [2.5, 3.5])
        np.testing.assert_allclose(image.y_edges, [6.5, 7.5])

    def test_curvilinear_mesh_is_binned(self):
        qx, qy = np.meshgrid(np.linspace(-1, 1, 6), np.linspace(-1, 1, 6))
        image = to_image(measurement_2d(qx + 0.1 * qy**2, qy + 0.1 * qx**2, np.ones((6, 6))))
        assert image.source == "binned"


class ProductGridDetectionTest:
    def scatter(self, jitter: float = 0.0):
        qx, qy = np.meshgrid(np.linspace(0.0, 1.0, 5), np.linspace(0.0, 2.0, 4))
        qx = qx + jitter * np.random.default_rng(1).uniform(-1, 1, qx.shape)
        return qx.ravel(), qy.ravel(), np.arange(20.0)

    def test_jitter_within_the_tolerance_is_still_a_grid(self):
        image = to_image(measurement_2d(*self.scatter(jitter=1e-8)))
        assert image.source == "reshaped"
        assert_values(image, np.arange(20.0).reshape(4, 5))

    def test_jitter_beyond_the_tolerance_is_binned(self):
        assert to_image(measurement_2d(*self.scatter(jitter=1e-3))).source == "binned"

    def test_missing_cell_is_binned(self):
        qx, qy, intensity = self.scatter()
        assert to_image(measurement_2d(qx[1:], qy[1:], intensity[1:])).source == "binned"

    def test_two_points_in_one_cell_are_binned(self):
        qx, qy, intensity = self.scatter()
        qx[1], qy[1] = qx[0], qy[0]
        assert to_image(measurement_2d(qx, qy, intensity)).source == "binned"

    def test_invalid_intensity_keeps_the_grid(self):
        qx, qy, intensity = self.scatter()
        intensity[7] = NAN
        image = to_image(measurement_2d(qx, qy, intensity))
        assert image.source == "reshaped"
        assert image.z.mask.sum() == 1 and image.z.mask[1, 2]

    def test_points_off_a_grid_dont_allocate_a_grid_of_all_their_coordinates(self):
        # 40 000 distinct Qx times 40 000 distinct Qy would be 1.6e9 cells
        rng = np.random.default_rng(2)
        image = to_image(measurement_2d(rng.uniform(size=40_000), rng.uniform(size=40_000), np.ones(40_000)))
        assert image.source == "binned"
        # about POINTS_PER_CELL points per cell
        assert image.z.shape == (100, 100)


class BinningTest:
    def test_mean_of_the_valid_points_in_each_cell(self):
        # Nine points, each given twice, give 2 x 2 cells, split at 0.5.
        points = 2 * [
            # (Qx, Qy, I)
            (0.0, 0.0, 1.0), (0.1, 0.1, 3.0),  # two points: their mean
            (1.0, 0.0, NAN), (0.9, 0.1, 5.0),  # an invalid point doesn't spoil the valid one
            (0.0, 1.0, NAN),  # only invalid points: measured, so masked and not filled
            (1.0, 1.0, 7.0), (0.9, 0.9, 9.0), (0.8, 1.0, 7.0), (1.0, 0.8, 9.0),
        ]
        image = to_image(measurement_2d(*np.array(points).T))
        assert image.source == "binned"
        np.testing.assert_allclose(image.x_edges, [-0.25, 0.5, 1.25])
        np.testing.assert_allclose(image.y_edges, [-0.25, 0.5, 1.25])
        assert_values(image, [[2.0, 5.0], [NAN, 8.0]])
        assert not image.filled.any()

    def test_cell_without_points_is_filled_from_its_neighbours(self):
        # Forty points give 3 x 3 cells. Every cell but the middle one gets five points, whose mean is `value`.
        points = []
        for value, (qx, qy) in enumerate([(0, 0), (0.5, 0), (1, 0), (0, 0.5), (1, 0.5), (0, 1), (0.5, 1), (1, 1)]):
            points += [(qx, qy, value + offset) for offset in (-2.0, -1.0, 0.0, 1.0, 2.0)]
        image = to_image(measurement_2d(*np.array(points).T))
        assert_values(image, [[0.0, 1.0, 2.0], [3.0, 3.5, 4.0], [5.0, 6.0, 7.0]])
        expected_filled = np.zeros((3, 3), dtype=bool)
        expected_filled[1, 1] = True
        np.testing.assert_array_equal(image.filled, expected_filled)

    @pytest.mark.parametrize("points", [
        [(0.0, 0.0, 1.0), (1.0, 1.0, 3.0)],
        [(0.0, 0.0, 1.0), (1.0, 1.0, 3.0), (0.3, 0.9, 2.0)],
        [(0.0, 0.0, 1.0), (0.0, 0.0, 3.0)],
        [(0.0, 0.0, 1.0), (0.0, 1.0, 3.0), (0.0, 3.0, 2.0)],
    ])
    def test_few_points_still_give_cells_with_a_size(self, points):
        image = to_image(measurement_2d(*np.array(points).T))
        assert image.z.size >= 1 and image.z.count() >= 1
        assert np.all(np.diff(image.x_edges) > 0) and np.all(np.diff(image.y_edges) > 0)


class FillTest:
    def fill(self, values):
        values = np.array(values, dtype=float)
        filled = _fill_from_neighbours(values, np.isnan(values))
        return values, filled

    def test_fill_does_not_wrap_around_the_edges(self):
        # The non-refactored SasView writes this 9 into the top left corner.
        values, filled = self.fill([[NAN, NAN, NAN], [NAN, NAN, NAN], [NAN, 9.0, NAN]])
        np.testing.assert_array_equal(values, [[NAN, NAN, NAN], [9.0, 9.0, 9.0], [9.0, 9.0, 9.0]])
        np.testing.assert_array_equal(filled, [[False] * 3, [True] * 3, [True, False, True]])

    def test_wide_hole_is_only_filled_at_its_rim(self):
        values = np.ones((5, 5))
        values[1:4, 1:4] = NAN
        values, filled = self.fill(values)
        assert np.isnan(values[2, 2]) and not filled[2, 2]
        assert np.nansum(values) == 24 and filled.sum() == 8

    def test_only_empty_cells_are_filled(self):
        values = np.array([[1.0, NAN], [3.0, NAN]])
        filled = _fill_from_neighbours(values, np.array([[False, True], [False, False]]))
        np.testing.assert_array_equal(values, [[1.0, 2.0], [3.0, NAN]])
        np.testing.assert_array_equal(filled, [[False, True], [False, False]])

    @pytest.mark.parametrize("values", [[[1.0, NAN, 3.0]], [[1.0], [NAN], [3.0]]])
    def test_single_row_and_single_column(self, values):
        values, _ = self.fill(values)
        assert values.ravel().tolist() == [1.0, 2.0, 3.0]


class UnplottableDataTest:
    def test_no_points(self):
        with pytest.raises(PlotError, match="no data points"):
            to_image(measurement_2d([], [], []))

    def test_no_finite_coordinates(self):
        with pytest.raises(PlotError, match="finite"):
            to_image(measurement_2d([NAN, NAN], [0.0, 1.0], [1.0, 2.0]))

    def test_data_that_is_not_2d(self):
        with pytest.raises(PlotError, match="2D"):
            to_image(measurement_1d([0.1, 0.2], [1.0, 2.0]))


def assert_shows_the_points(image: Image2D, measurement, picks):
    """Check that the image has, at the coordinates of the chosen points of the measurement, their intensities."""
    qx, qy = (np.asarray(axis.value, dtype=float).ravel() for axis in measurement.abscissae.axes)
    intensity = np.asarray(measurement.ordinate.value, dtype=float).ravel()
    for pick in picks:
        assert image.z[image.cell_at(qx[pick], qy[pick])] == intensity[pick]


class ExampleFilesTest:
    @pytest.mark.parametrize("filename, shape", [
        ("P123_D2O_10_percent.dat", (100, 100)),
        ("P123_D2O_30_percent.dat", (100, 100)),
        ("P123_D2O_40_percent.dat", (100, 100)),
        ("33837rear_2D_1.75_16.5_NIST.dat", (150, 150)),
    ])
    def test_points_on_a_grid(self, filename, shape):
        measurement = example_2d(filename)
        image = to_image(measurement)
        assert image.source == "reshaped" and image.z.shape == shape
        qx, qy = (axis.value for axis in measurement.abscissae.axes)
        # the corners, where a transposed or mirrored image would be wrong, and some points in between
        corners = [np.argmin(qx + qy), np.argmax(qx + qy), np.argmin(qx - qy), np.argmax(qx - qy)]
        assert_shows_the_points(image, measurement, corners + [17, 1234, 5678])

    @pytest.mark.parametrize("filename, shape", [
        ("33837rear_2D_1.75_16.5_NXcanSAS.h5", (150, 150)),
        ("33837rear_2D_1.75_16.5_NXcanSAS_v3.h5", (150, 150)),
        ("14250_2D_NoDetInfo_NXcanSAS_v3.h5", (160, 160)),
    ])
    def test_meshes(self, filename, shape):
        measurement = example_2d(filename)
        image = to_image(measurement)
        assert image.source == "grid" and image.z.shape == shape
        assert_shows_the_points(image, measurement, [0, shape[1] - 1, shape[0] * shape[1] - shape[1], 4321])

    def test_points_off_a_grid(self):
        image = to_image(example_2d("SILIC010_noheader_3col.DAT"))
        assert image.source == "binned" and image.z.shape == (64, 64)
        assert image.z.count() > 0
