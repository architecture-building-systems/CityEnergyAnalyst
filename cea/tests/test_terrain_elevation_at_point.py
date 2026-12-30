"""`ElevationMap.generate_tin` and `ElevationMap.elevation_at_point` share a deterministic adaptive
Right-Triangulated Irregular Network (RTIN) binary triangle tree extended one level below unit grid
cells to a 4-triangle ("Union Jack") centre-point split.

Every 2x2 cell of a regular grid is cocircular in (x, y) -- a textbook Delaunay degeneracy where
floating-point tie-breaking differs across platforms and shifts buildings vertically (see #4080),
while a single fixed diagonal introduces directional ridge/valley bias (see #4180). The RTIN merges
flat and gently sloping terrain within ``max_error`` [m] while splitting curved cells symmetrically
at ``mean(z00, z10, z01, z11)``. Only ``nodata`` gaps are bridged by Delaunay triangulation.
"""

import numpy as np
import pytest
import shapely
from py4design.py3dmodel import construct

from cea.resources.radiation.geometry_generator import ElevationMap, burn_buildings, calc_intersection
from cea.resources.radiation.radiance import RadSurface, assemble_rad_geometry


def grid(values, x_size=2.0, y_size=2.0, nodata=-9999.0, max_error=0.1):
    values = np.array(values, dtype=float)
    y, x = values.shape
    x_coords = np.arange(x) * x_size
    y_coords = np.arange(y) * y_size
    return ElevationMap(values, x_coords, y_coords, x_size, y_size, nodata, max_error=max_error)


def shell(tin):
    return construct.make_shell([construct.make_polygon(points) for points in tin.tolist()])


def normals(tin):
    return np.cross(tin[:, 1] - tin[:, 0], tin[:, 2] - tin[:, 0])


def assert_watertight_manifold(tin):
    """Verify every interior edge has an exact opposite 3D half-edge (no T-junctions or 3D cracks)."""
    polys = shapely.polygons(tin[:, :, :2])
    union_geom = shapely.union_all(polys)
    assert shapely.area(polys).sum() == pytest.approx(union_geom.area, rel=1e-7, abs=1e-9)

    v_round = np.round(tin, 8)
    half_edges = {}
    for tri in v_round:
        for i in range(3):
            p0 = tuple(tri[i])
            p1 = tuple(tri[(i + 1) % 3])
            rev = (p1, p0)
            if rev in half_edges:
                del half_edges[rev]
            else:
                assert (p0, p1) not in half_edges, f"Duplicate half-edge {p0} -> {p1}"
                half_edges[(p0, p1)] = True

    boundary = union_geom.boundary
    for p0, p1 in half_edges:
        mid_2d = shapely.Point(0.5 * (p0[0] + p1[0]), 0.5 * (p0[1] + p1[1]))
        assert boundary.distance(mid_2d) < 1e-6, f"Interior crack / T-junction on edge {p0} -> {p1}"


def test_matches_the_flat_case_exactly():
    em = grid([[5.0, 5.0], [5.0, 5.0]])
    assert em.elevation_at_point(0.5, 0.5) == pytest.approx(5.0)
    assert em.elevation_at_point(1.7, 0.3) == pytest.approx(5.0)


def test_interpolates_linearly_along_each_axis():
    # a simple ramp in x: elevation = x, everywhere, for any grid resolution and any point in the cell
    em = grid([[0.0, 2.0], [0.0, 2.0]], x_size=2.0)
    assert em.elevation_at_point(0.5, 1.0) == pytest.approx(0.5)
    assert em.elevation_at_point(1.5, 0.3) == pytest.approx(1.5)


@pytest.mark.parametrize("x,y", [(0.3, 0.3), (1.7, 0.3), (0.3, 1.7), (1.7, 1.7), (1.0, 1.0)])
def test_is_deterministic_regardless_of_which_diagonal_a_point_sits_near(x, y):
    em = grid([[0.0, 3.0], [1.0, 9.0]], x_size=2.0)
    first = em.elevation_at_point(x, y)
    second = em.elevation_at_point(x, y)
    assert first == second
    assert first is not None


def test_centre_point_split_removes_directional_ridge_and_saddle_bias():
    # Opposite-diagonal ridges/saddles must resolve to the same symmetric bilinear mean at the cell
    # centre (5.0 m) rather than 0.0 m vs 10.0 m depending on a fixed diagonal direction.
    ridge_a = grid([[10.0, 0.0], [0.0, 10.0]], x_size=2.0, y_size=2.0)
    ridge_b = grid([[0.0, 10.0], [10.0, 0.0]], x_size=2.0, y_size=2.0)

    assert len(ridge_a.generate_tin()) == 4
    assert len(ridge_b.generate_tin()) == 4
    assert ridge_a.elevation_at_point(1.0, 1.0) == pytest.approx(5.0)
    assert ridge_b.elevation_at_point(1.0, 1.0) == pytest.approx(5.0)
    # 90-degree rotation invariance: ridge_b at (2 - y, x) equals ridge_a at (x, y)
    for x, y in ((0.4, 0.2), (1.7, 0.6), (0.8, 1.5), (0.2, 1.1)):
        assert ridge_b.elevation_at_point(2.0 - y, x) == pytest.approx(ridge_a.elevation_at_point(x, y))


def test_falls_back_to_none_outside_the_grid():
    em = grid([[1.0, 1.0], [1.0, 1.0]], x_size=2.0)
    assert em.elevation_at_point(-1.0, 0.5) is None
    assert em.elevation_at_point(0.5, 100.0) is None


def test_falls_back_to_none_when_the_containing_cell_touches_nodata():
    # a 4x4 grid with nodata at (row=1, col=1): every cell that has it as one of its 4 corners
    # (the 2x2 block of cells around it) must fall back; cells entirely away from it must not.
    rows = [[1.0] * 4 for _ in range(4)]
    rows[1][1] = -9999.0
    em = grid(rows, x_size=2.0)
    assert em.elevation_at_point(0.5, 0.5) is None  # cell (0,0): touches the nodata corner
    assert em.elevation_at_point(4.5, 4.5) == pytest.approx(1.0)  # cell (2,2): nowhere near it
    # Querying directly on the shared grid edge bordering the nodata-touching cell must stay inside
    # the valid cell (2, 1) rather than stepping into the gap cell (1, 1).
    assert em.elevation_at_point(2.0, 4.5) == pytest.approx(1.0)
    assert em.elevation_at_point(3.0, 4.0) == pytest.approx(1.0)


@pytest.mark.parametrize("nodata", [-9999.0, np.nan])
def test_falls_back_to_none_when_the_containing_cell_touches_nan(nodata):
    rows = [[1.0, 1.0], [1.0, np.nan]]
    em = grid(rows, x_size=2.0, nodata=nodata)
    assert em.elevation_at_point(0.5, 0.5) is None


def test_four_triangles_of_a_curved_cell_agree_continuously_across_both_diagonals():
    em = grid([[0.0, 4.0], [2.0, 10.0]], x_size=2.0)
    centre = em.elevation_at_point(1.0, 1.0)
    assert centre == pytest.approx(4.0)
    for dx, dy in ((-1e-9, -1e-9), (1e-9, 1e-9), (-1e-9, 1e-9), (1e-9, -1e-9)):
        assert em.elevation_at_point(1.0 + dx, 1.0 + dy) == pytest.approx(centre, abs=1e-6)

    # Also continuous at arbitrary points along each diagonal away from the centre
    d1 = em.elevation_at_point(0.5, 0.5)
    assert em.elevation_at_point(0.5 - 1e-9, 0.5 + 1e-9) == pytest.approx(d1, abs=1e-6)
    d2 = em.elevation_at_point(0.5, 1.5)
    assert em.elevation_at_point(0.5 + 1e-9, 1.5 + 1e-9) == pytest.approx(d2, abs=1e-6)


def test_generate_tin_triangle_count_and_upward_normals():
    # Curved 3x3 grid (4 cells, each with sub-cell twist 0.125 m > 0.1 m) -> 4 * 4 = 16 triangles
    curved_values = [[1.0, 2.0, 3.0], [2.0, 3.5, 4.0], [3.0, 4.0, 5.0]]
    for y_size in (2.0, -2.0):
        em = grid(curved_values, x_size=2.0, y_size=y_size)
        tin = em.generate_tin()
        assert len(tin) == 4 * (3 - 1) * (3 - 1)
        assert (normals(tin)[:, 2] > 0).all()
        assert_watertight_manifold(tin)

    # Flat power-of-two+1 grid (17x17 = 256 cells) collapses all cells into 2 root RTIN triangles
    flat_values = np.full((17, 17), 12.5)
    for y_size in (2.0, -2.0):
        flat_em = grid(flat_values, x_size=2.0, y_size=y_size)
        flat_tin = flat_em.generate_tin()
        assert len(flat_tin) == 2
        assert (normals(flat_tin)[:, 2] > 0).all()


def test_rtin_simplifies_flat_and_gentle_terrain_within_error_bound():
    rng = np.random.RandomState(42)
    n = 65
    yy, xx = np.meshgrid(np.linspace(0, 1, n), np.linspace(0, 1, n), indexing="ij")
    # Gentle noisy plain (within +-0.02 m) plus a steep hill in one corner
    dem = 10.0 + 2.0 * xx + 1.5 * yy + rng.uniform(-0.02, 0.02, (n, n))
    dem += 40.0 * np.exp(-((xx - 0.8) ** 2 + (yy - 0.8) ** 2) / 0.015)

    adaptive = grid(dem, x_size=2.0, y_size=-2.0, max_error=0.1)
    exact = grid(dem, x_size=2.0, y_size=-2.0, max_error=0.0)

    tin_adaptive = adaptive.generate_tin()
    tin_exact = exact.generate_tin()
    assert len(tin_adaptive) < len(tin_exact) / 5
    assert_watertight_manifold(tin_adaptive)

    for _ in range(100):
        qx = rng.uniform(0.1, (n - 1) * 2.0 - 0.1)
        qy = rng.uniform(-(n - 1) * 2.0 + 0.1, -0.1)
        assert abs(adaptive.elevation_at_point(qx, qy) - exact.elevation_at_point(qx, qy)) <= 0.1 + 1e-9


def test_midpoint_errors_of_successive_levels_accumulate():
    # Each midpoint offset is below max_error, but merging everything would leave (1, 1) 0.12 m off.
    dem = np.zeros((5, 5))
    dem[1, 1] = 0.12
    dem[2, 2] = 0.08
    em = grid(dem, x_size=1.0, y_size=1.0, max_error=0.1)
    terrain = shell(em.generate_tin())
    for row in range(5):
        for col in range(5):
            assert abs(em.elevation_at_point(col, row) - dem[row, col]) <= 0.1 + 1e-9
    inter_pt, _ = calc_intersection(terrain, (1.0, 1.0, 0.0), (0, 0, 1), 1e-6)
    assert abs(inter_pt.Z() - dem[1, 1]) <= 0.1 + 1e-9


@pytest.mark.parametrize("seed", range(5))
def test_every_raster_sample_is_within_max_error_of_the_mesh(seed):
    n = 65
    yy, xx = np.mgrid[0:n, 0:n] / (n - 1)
    dem = 3.0 * np.sin(5.0 * xx + seed) * np.cos(4.0 * yy)
    dem += np.random.RandomState(seed).uniform(-0.05, 0.05, (n, n))
    em = grid(dem, x_size=1.0, y_size=-1.0, max_error=0.1)
    surface = np.array([[em.elevation_at_point(col, -row) for col in range(n)] for row in range(n)])
    assert np.abs(surface - dem).max() <= 0.1 + 1e-9


def test_generate_tin_is_deterministic_across_calls():
    em = grid([[0.0, 3.0, 1.0], [1.0, 9.0, 2.0], [2.0, 4.0, 5.0]], x_size=2.0)
    assert np.array_equal(em.generate_tin(), em.generate_tin())


@pytest.mark.parametrize("y_size", [2.0, -2.0])
def test_generate_tin_matches_elevation_at_point_on_curved_cell(y_size):
    em = grid([[0.0, 4.0], [2.0, 10.0]], x_size=2.0, y_size=y_size)
    terrain = shell(em.generate_tin())
    s = 1.0 if y_size > 0 else -1.0

    # Sample all 4 Union-Jack triangles as well as the cell centre
    for x, y in ((1.0, 0.25 * s), (1.75, 1.0 * s), (1.0, 1.75 * s), (0.25, 1.0 * s), (1.0, 1.0 * s)):
        inter_pt, _ = calc_intersection(terrain, (x, y, 0.0), (0, 0, 1), 1e-6)
        assert inter_pt is not None
        assert inter_pt.Z() == pytest.approx(em.elevation_at_point(x, y), abs=1e-9)


def test_cropped_elevation_map_matches_global_rtin_surface():
    rng = np.random.RandomState(5)
    # 33x33 gentle noisy plain + local hill: global RTIN merges large coarse triangles whose
    # vertices sit well outside a small building's cropped ElevationMap window.
    n = 33
    yy, xx = np.meshgrid(np.linspace(0, 1, n), np.linspace(0, 1, n), indexing="ij")
    dem = 15.0 + 1.2 * xx - 0.8 * yy + rng.uniform(-0.03, 0.03, (n, n))
    dem += 25.0 * np.exp(-((xx - 0.25) ** 2 + (yy - 0.25) ** 2) / 0.02)

    global_em = ElevationMap(
        dem,
        np.arange(n) * 10.0,
        np.arange(n) * -10.0,
        x_size=10.0,
        y_size=-10.0,
        nodata=-9999.0,
        max_error=0.2,
    )
    global_shell = shell(global_em.generate_tin())

    # Test interior footprints, footprints near the right/bottom raster boundary, and nested crops
    footprints = [
        shapely.box(215.0, -235.0, 228.0, -222.0),
        shapely.box(75.0, -88.0, 92.0, -72.0),
        shapely.box(295.0, -312.0, 312.0, -295.0),
    ]
    for fp in footprints:
        cropped = global_em.get_elevation_map_from_geometry(fp)
        assert cropped.elevation_map.shape[0] < n
        cx, cy = fp.centroid.x, fp.centroid.y
        assert cropped.elevation_at_point(cx, cy) == global_em.elevation_at_point(cx, cy)

        nested = cropped.get_elevation_map_from_geometry(fp, extra_points=1)
        assert nested.elevation_at_point(cx, cy) == global_em.elevation_at_point(cx, cy)

        _, burned_z = burn_buildings(fp, cropped, 1e-12)
        inter_pt, _ = calc_intersection(global_shell, (cx, cy, 0.0), (0, 0, 1), 1e-6)
        assert inter_pt is not None
        assert burned_z == pytest.approx(inter_pt.Z(), abs=1e-9)


def test_cropped_footprint_on_the_outermost_sample_line_uses_the_global_surface():
    # The 0.08 m bump is merged away globally, but would reappear in a mesh rebuilt from the crop alone.
    dem = np.zeros((17, 17))
    dem[8, 16] = 0.08
    em = grid(dem, x_size=1.0, y_size=-1.0)
    footprint = shapely.box(15.5, -8.5, 16.5, -7.5)
    inter_pt, _ = calc_intersection(shell(em.generate_tin()), (16.0, -8.0, 0.0), (0, 0, 1), 1e-6)

    cropped = em.get_elevation_map_from_geometry(footprint)
    assert cropped.elevation_map.shape[1] < 17
    assert cropped.elevation_at_point(16.0, -8.0) == em.elevation_at_point(16.0, -8.0)
    # rounding of projected coordinates must not push the point off the grid
    assert cropped.elevation_at_point(16.0 + 1e-9, -8.0) == em.elevation_at_point(16.0, -8.0)
    _, burned_z = burn_buildings(footprint, cropped, 1e-12)
    assert burned_z == pytest.approx(inter_pt.Z(), abs=1e-9)


@pytest.mark.parametrize("spacing", [0.3, 0.7, 1.1])
def test_cropped_lookup_on_sample_lines_with_fractional_spacing(spacing):
    # At UTM-sized origins, rounding puts a point on a sample line into different cells depending on
    # whether it is located from the cropped or the global origin.
    n = 33
    dem = np.random.RandomState(0).uniform(0.0, 5.0, (n, n))
    dem[14:17, 14:17] = np.nan
    em = ElevationMap(dem, 460000.0 + np.arange(n) * spacing, 5200000.0 - np.arange(n) * spacing,
                      spacing, -spacing)
    for row in range(6, n - 6):
        for col in range(6, n - 6):
            x, y = em.x_coords[col], em.y_coords[row] - 0.37 * spacing
            cropped = em.get_elevation_map_from_geometry(shapely.Point(x, y).buffer(spacing))
            z = cropped.elevation_at_point(x, y)
            assert z == em.elevation_at_point(x, y)
            if z is not None:
                expected = 0.63 * dem[row, col] + 0.37 * dem[row + 1, col]
                assert z == pytest.approx(expected, abs=1e-6)


def test_generate_tin_handles_nodata_and_none_nodata():
    # Planar 2x2 cell -> 2 triangles; warped 2x2 cell -> 4 centre-point triangles
    planar = grid([[1.0, 2.0], [3.0, 4.0]], x_size=2.0, nodata=None)
    assert len(planar.generate_tin()) == 2
    warped = grid([[1.0, 2.0], [3.0, 5.0]], x_size=2.0, nodata=None)
    assert len(warped.generate_tin()) == 4

    # One nodata corner -> Delaunay fallback over 3 valid corners -> 1 triangle
    one_hole = grid([[1.0, 2.0], [3.0, -9999.0]], x_size=2.0, nodata=-9999.0)
    assert len(one_hole.generate_tin()) == 1


def test_generate_tin_bridges_interior_nodata_gap():
    # North-up 3x3 raster with an interior nodata sample at the centre (2.0, -2.0).
    # `elevation_at_point` returns None because the cell touches nodata; the Delaunay
    # fallback in `generate_tin` must bridge the gap so `burn_buildings` still resolves 5.0.
    values = np.full((3, 3), 5.0)
    values[1, 1] = -9999.0
    em = ElevationMap(
        values,
        np.array([0.0, 2.0, 4.0]),
        np.array([0.0, -2.0, -4.0]),
        x_size=2.0,
        y_size=-2.0,
        nodata=-9999.0,
    )
    assert em.elevation_at_point(2.0, -2.0) is None

    terrain = shell(em.generate_tin())
    inter_pt, _ = calc_intersection(terrain, (2.0, -2.0, 0.0), (0, 0, 1), 1e-6)
    assert inter_pt is not None
    assert inter_pt.Z() == pytest.approx(5.0)


def test_generate_tin_filters_by_tolerance():
    # Each triangle of a planar 2x2 cell with spacing 2.0 has area 2.0
    em = grid([[0.0, 0.0], [0.0, 0.0]], x_size=2.0, y_size=2.0)
    assert len(em.generate_tin(tolerance=1.99)) == 2
    assert len(em.generate_tin(tolerance=2.0)) == 0


def test_generate_tin_is_watertight_and_consistent_across_nodata_gaps():
    rng = np.random.RandomState(1)
    values = rng.uniform(0, 0.05, (12, 15))
    values[7:11, 9:14] += rng.uniform(0, 5, (4, 5))
    values[0, :4] = values[5:8, 6:9] = values[3, 12] = -9999.0
    em = grid(values, max_error=0.15)
    tin = em.generate_tin()

    # Must join adaptive RTIN cells and Delaunay gap triangles without 3D cracks or T-junctions
    assert_watertight_manifold(tin)

    terrain = shell(tin)
    for _ in range(25):
        qx = rng.uniform(0.1, 14 * 2.0 - 0.1)
        qy = rng.uniform(0.1, 11 * 2.0 - 0.1)
        z_pt = em.elevation_at_point(qx, qy)
        if z_pt is not None:
            inter_pt, _ = calc_intersection(terrain, (qx, qy, 0.0), (0, 0, 1), 1e-6)
            assert inter_pt is not None
            assert inter_pt.Z() == pytest.approx(z_pt, abs=1e-9)


def test_generate_tin_covers_the_hull_of_valid_samples_once():
    values = np.random.RandomState(1).uniform(0, 5, (12, 15))
    values[0, :4] = values[5:8, 6:9] = values[3, 12] = np.nan
    em = grid(values)
    tin = em.generate_tin()

    rows, cols = np.nonzero(em.valid_samples())
    hull = shapely.MultiPoint(np.stack([em.x_coords[cols], em.y_coords[rows]], axis=1)).convex_hull
    triangles = shapely.polygons(tin[:, :, :2])
    assert not np.isnan(tin).any()
    assert (normals(tin)[:, 2] > 0).all()
    assert_watertight_manifold(tin)
    assert shapely.area(triangles).sum() == pytest.approx(hull.area)
    assert shapely.union_all(triangles).area == pytest.approx(hull.area)


@pytest.mark.parametrize(
    "values",
    [[[-9999.0] * 3] * 3, [[1.0, 2.0, 3.0], [-9999.0] * 3], [[1.0, 2.0, 3.0]], [[1.0, 2.0, -9999.0]]],
)
def test_generate_tin_is_empty_without_an_area_to_cover(values):
    assert grid(values).generate_tin().shape == (0, 3, 3)


@pytest.mark.parametrize("missing", [-9999.0, np.nan])
def test_burn_buildings_reports_missing_terrain(missing):
    values = np.full((3, 3), 5.0)
    values[0, 0] = missing
    with pytest.raises(ValueError, match="no elevation data"):
        burn_buildings(shapely.box(0.1, 0.1, 0.5, 0.5), grid(values), 1e-12)


def test_terrain_is_written_to_radiance_like_occ_faces(tmp_path):
    tin = grid([[0.0, 4.0, 1.5], [2.0, 10.0, 3.1]]).generate_tin()
    path = tmp_path / "geometry.rad"
    assemble_rad_geometry(path, tin, ())

    expected = "".join(
        RadSurface(f"terrain_srf{i}", construct.make_polygon(points), "reflectance0.2").rad()
        for i, points in enumerate(tin.tolist())
    )
    assert path.read_text() == expected
