"""Adaptive Right-Triangulated Irregular Network (RTIN) with sub-cell 4-triangle centre-point split.

Combines hierarchical binary right-triangle tree simplification over regular elevation grids with
a symmetric 4-triangle ("Union Jack") centre-point split at curved unit cells, and bridges ``nodata``
gaps deterministically via Delaunay triangulation.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
from scipy.spatial import Delaunay

# Default vertical error bound [m] for adaptive RTIN simplification.
# 0.1 m lies well below typical DEM vertical noise (0.5-3 m for SRTM/Copernicus/3DEP) and
# resampling jitter from UTM warping, collapsing flat and gently sloping areas by 10x-100x
# while preserving ridges and splitting curved cells symmetrically into 4 triangles.
DEFAULT_TERRAIN_MAX_ERROR_M = 0.1

# Queries this close outside the raster's outermost sample line [cells] are snapped onto it, absorbing
# floating-point rounding of large projected coordinates.
_EDGE_SNAP_CELLS = 1e-6

# Triangle occupancy bitmask flags during bottom-up RTIN error propagation:
_HAS_VALID = np.uint8(1)
_HAS_OUT = np.uint8(2)
_HAS_GAP = np.uint8(4)
_MIXED_VALID_OUT = np.uint8(3)


@dataclass(slots=True)
class RTINHierarchy:
    """Global RTIN error hierarchy over a virtual ``[0, size]^2`` power-of-two cell grid."""

    levels: int
    size: int
    err_grid: np.ndarray
    cell_err: np.ndarray
    full_cells: np.ndarray


@dataclass(slots=True)
class RTINView:
    """Compact view of a global RTIN surface for ``O(log N)`` point lookup on full or cropped rasters."""

    levels: int
    size: int
    global_x0: float
    global_y0: float
    global_nx: int
    global_ny: int
    c0: int
    c1: int
    r0: int
    r1: int
    split_mask: np.ndarray
    sub_cell_split: np.ndarray
    ext_splits: dict[tuple[int, int], bool]
    ext_z: dict[tuple[int, int], float]

    @classmethod
    def from_hierarchy(
        cls,
        hierarchy: RTINHierarchy,
        max_error: float,
        global_x0: float,
        global_y0: float,
        elevation_map: np.ndarray,
    ) -> RTINView:
        """Create a root view covering ``[0..ncols-1] x [0..nrows-1]`` inside ``[0..size]^2``."""
        nrows, ncols = elevation_map.shape
        ny, nx = nrows - 1, ncols - 1
        S = hierarchy.size
        padded_view = cls(
            levels=hierarchy.levels,
            size=S,
            global_x0=float(global_x0),
            global_y0=float(global_y0),
            global_nx=nx,
            global_ny=ny,
            c0=0,
            c1=S,
            r0=0,
            r1=S,
            split_mask=hierarchy.err_grid > max_error,
            sub_cell_split=hierarchy.cell_err > max_error,
            ext_splits={},
            ext_z={},
        )
        if nx == S and ny == S:
            return padded_view
        cropped = padded_view.crop(0, nx, 0, ny, elevation_map)
        assert cropped is not None
        return cropped

    def _is_split(self, mx: int, my: int) -> bool:
        if self.c0 <= mx <= self.c1 and self.r0 <= my <= self.r1:
            return bool(self.split_mask[my - self.r0, mx - self.c0])
        return self.ext_splits[(mx, my)]

    def _vertex_z(self, vx: int, vy: int, local_z: np.ndarray) -> float:
        if self.c0 <= vx <= self.c1 and self.r0 <= vy <= self.r1:
            return float(local_z[vy - self.r0, vx - self.c0])
        return self.ext_z[(vx, vy)]

    def crop(
        self,
        c0_rel: int,
        c1_rel: int,
        r0_rel: int,
        r1_rel: int,
        parent_local_z: np.ndarray,
    ) -> RTINView | None:
        """Clip this global RTIN view to local sample slice ``[c0_rel..c1_rel] x [r0_rel..r1_rel]``.

        Records only the ``O(log N)`` ancestor split flags and boundary coarse-triangle vertex
        elevations lying outside the cropped window, so worker processes evaluate the exact global
        RTIN surface without pickling the full raster.
        """
        nc0 = self.c0 + c0_rel
        nc1 = self.c0 + c1_rel
        nr0 = self.r0 + r0_rel
        nr1 = self.r0 + r1_rel
        if nc1 <= nc0 or nr1 <= nr0:
            return None

        new_split_mask = self.split_mask[r0_rel:r1_rel + 1, c0_rel:c1_rel + 1]
        new_sub_cell_split = self.sub_cell_split[r0_rel:r1_rel, c0_rel:c1_rel]
        ext_splits: dict[tuple[int, int], bool] = {}
        ext_z: dict[tuple[int, int], float] = {}

        S = self.size
        max_depth = 2 * self.levels
        stack = [(0, 0, S, S, S, 0, 0), (S, S, 0, 0, 0, S, 0)]
        while stack:
            ax, ay, bx, by, cx, cy, depth = stack.pop()
            min_x = min(ax, bx, cx)
            max_x = max(ax, bx, cx)
            min_y = min(ay, by, cy)
            max_y = max(ay, by, cy)
            if max_x <= nc0 or min_x >= nc1 or max_y <= nr0 or min_y >= nr1:
                continue
            if min_x >= nc0 and max_x <= nc1 and min_y >= nr0 and max_y <= nr1:
                continue
            if depth == max_depth:
                continue

            mx = (ax + bx) >> 1
            my = (ay + by) >> 1
            do_split = self._is_split(mx, my)
            if not (nc0 <= mx <= nc1 and nr0 <= my <= nr1):
                ext_splits[(mx, my)] = do_split

            if do_split:
                stack.append((cx, cy, ax, ay, mx, my, depth + 1))
                stack.append((bx, by, cx, cy, mx, my, depth + 1))
            else:
                # Ignore pure out-of-bounds padding leaves whose AABB overlaps the crop rectangle
                cell_c = (ax + bx + cx) // 3
                cell_r = (ay + by + cy) // 3
                if 0 <= cell_c < self.global_nx and 0 <= cell_r < self.global_ny:
                    for vx, vy in ((ax, ay), (bx, by), (cx, cy)):
                        if not (nc0 <= vx <= nc1 and nr0 <= vy <= nr1):
                            ext_z[(vx, vy)] = self._vertex_z(vx, vy, parent_local_z)

        return RTINView(
            levels=self.levels,
            size=S,
            global_x0=self.global_x0,
            global_y0=self.global_y0,
            global_nx=self.global_nx,
            global_ny=self.global_ny,
            c0=nc0,
            c1=nc1,
            r0=nr0,
            r1=nr1,
            split_mask=new_split_mask,
            sub_cell_split=new_sub_cell_split,
            ext_splits=ext_splits,
            ext_z=ext_z,
        )

    def elevation_at(
        self,
        x: float,
        y: float,
        local_z: np.ndarray,
        x_size: float,
        y_size: float,
        nodata: float | None,
    ) -> float | None:
        """Evaluate terrain elevation [m] at ``(x, y)`` by descending the RTIN binary triangle tree.

        The cell is located from the global raster origin, also on cropped views, so that the validated
        cell is always the one the descent ends in. Points on the outermost sample lines belong to the
        adjacent cell inside the view.
        """
        fx = (x - self.global_x0) / x_size
        fy = (y - self.global_y0) / y_size
        if not (self.c0 - _EDGE_SNAP_CELLS <= fx <= self.c1 + _EDGE_SNAP_CELLS
                and self.r0 - _EDGE_SNAP_CELLS <= fy <= self.r1 + _EDGE_SNAP_CELLS):
            return None
        fx = min(max(fx, self.c0), self.c1)
        fy = min(max(fy, self.r0), self.r1)
        col_l = min(math.floor(fx), self.c1 - 1) - self.c0
        row_l = min(math.floor(fy), self.r1 - 1) - self.r0

        corners = (
            local_z[row_l, col_l],
            local_z[row_l, col_l + 1],
            local_z[row_l + 1, col_l],
            local_z[row_l + 1, col_l + 1],
        )
        if any(np.isnan(z) or (nodata is not None and z == nodata) for z in corners):
            return None

        S = self.size
        # Tie-break points lying directly on a cell boundary toward the containing valid cell's centre
        # so queries along an edge bordering a nodata gap never step into the gap cell.
        cc_x = self.c0 + col_l + 0.5
        cc_y = self.r0 + row_l + 0.5

        if fx > fy or (fx == fy and cc_x >= cc_y):
            ax, ay, bx, by, cx, cy = 0, 0, S, S, S, 0
        else:
            ax, ay, bx, by, cx, cy = S, S, 0, 0, 0, S

        for _ in range(2 * self.levels):
            mx = (ax + bx) >> 1
            my = (ay + by) >> 1
            if not self._is_split(mx, my):
                break
            dot = (fx - mx) * (ax - mx) + (fy - my) * (ay - my)
            if dot > 0.0 or (dot == 0.0 and (cc_x - mx) * (ax - mx) + (cc_y - my) * (ay - my) >= 0.0):
                ax, ay, bx, by, cx, cy = cx, cy, ax, ay, mx, my
            else:
                ax, ay, bx, by, cx, cy = bx, by, cx, cy, mx, my
        else:
            if self.sub_cell_split[row_l, col_l]:
                mx_f = self.c0 + col_l + 0.5
                my_f = self.r0 + row_l + 0.5
                z_mid = 0.25 * sum(float(z) for z in corners)
                dot = (fx - mx_f) * (ax - mx_f) + (fy - my_f) * (ay - my_f)
                if dot >= 0.0:
                    u0, v0, z0 = float(cx), float(cy), self._vertex_z(cx, cy, local_z)
                    u1, v1, z1 = float(ax), float(ay), self._vertex_z(ax, ay, local_z)
                else:
                    u0, v0, z0 = float(bx), float(by), self._vertex_z(bx, by, local_z)
                    u1, v1, z1 = float(cx), float(cy), self._vertex_z(cx, cy, local_z)
                return _barycentric_z(fx, fy, u0, v0, z0, u1, v1, z1, mx_f, my_f, z_mid)

        u0, v0, z0 = float(ax), float(ay), self._vertex_z(ax, ay, local_z)
        u1, v1, z1 = float(bx), float(by), self._vertex_z(bx, by, local_z)
        u2, v2, z2 = float(cx), float(cy), self._vertex_z(cx, cy, local_z)
        return _barycentric_z(fx, fy, u0, v0, z0, u1, v1, z1, u2, v2, z2)


def _barycentric_z(
    fx: float,
    fy: float,
    u0: float,
    v0: float,
    z0: float,
    u1: float,
    v1: float,
    z1: float,
    u2: float,
    v2: float,
    z2: float,
) -> float:
    """Interpolate elevation [m] linearly at ``(fx, fy)`` across triangle ``((u0,v0), (u1,v1), (u2,v2))``."""
    denom = (v1 - v2) * (u0 - u2) + (u2 - u1) * (v0 - v2)
    w0 = ((v1 - v2) * (fx - u2) + (u2 - u1) * (fy - v2)) / denom
    w1 = ((v2 - v0) * (fx - u2) + (u0 - u2) * (fy - v2)) / denom
    return float(w0 * z0 + w1 * z1 + (1.0 - w0 - w1) * z2)


def build_rtin_hierarchy(elevation_map: np.ndarray, valid: np.ndarray) -> RTINHierarchy | None:
    """Compute bottom-up RTIN midpoint and sub-cell vertical errors over an arbitrary regular grid.

    Sub-cell centre-point ("Union Jack") error on each fully valid unit cell ``(r, c)``::

        z_mid  = (z_00 + z_10 + z_01 + z_11) / 4                         [m]
        e_cell = |z_mid - (z_A + z_B) / 2| = |(z_00 + z_11) - (z_10 + z_01)| / 4  [m]

    Bottom-up RTIN midpoint error accumulation across quadtree scales ``s = 1, 2, ..., 2^(k-1)``::

        e(M) = |z(M) - (z(A) + z(B)) / 2| + max_{child c of diamond(M)} e(M_c)  [m]

    Summing (rather than taking the maximum) matters because midpoint offsets of successive levels can
    add up: ``e(M)`` is then an upper bound on the vertical deviation of an unsplit triangle from every
    raster sample it covers.

    Rasters with arbitrary ``(nrows, ncols)`` are embedded into ``[0, 2^k]^2`` where
    ``2^k >= max(nrows - 1, ncols - 1)``. Triangles straddling the raster boundary or touching
    in-bounds ``nodata`` cells receive ``+inf`` error so they refine cleanly down to unit grid edges
    without T-junctions, joining seamlessly with ``triangulate_nodata_gaps``.

    :param np.ndarray elevation_map: 2D raster elevation array [m] of shape ``(nrows, ncols)``.
    :param np.ndarray valid: 2D boolean mask of valid (non-nodata, non-NaN) samples of shape ``(nrows, ncols)``.
    :return: Precomputed error hierarchy, or ``None`` if the raster has no fully valid 2x2 cell.
    :rtype: RTINHierarchy | None
    :References:
        - [Evans2001] Evans, W.; Kirkpatrick, D.; Townsend, G. (2001). Right-Triangulated Irregular
          Networks. Algorithmica, 30(2), 264-286.
        - [Agafonkin2019] Agafonkin, V. (2019). MARTINI: Real-Time RTIN Terrain Mesh. Mapbox (mapbox/martini).
    """
    nrows, ncols = elevation_map.shape
    ny, nx = nrows - 1, ncols - 1
    if ny < 1 or nx < 1:
        return None

    full_cells = valid[:-1, :-1] & valid[:-1, 1:] & valid[1:, :-1] & valid[1:, 1:]
    if not full_cells.any():
        return None

    k = max(0, (max(nx, ny) - 1).bit_length())
    S = 1 << k

    z_clean = np.where(valid, elevation_map, 0.0).astype(np.float64, copy=False)
    z_pad = np.zeros((S + 1, S + 1), dtype=np.float64)
    z_pad[:nrows, :ncols] = z_clean

    z00 = z_clean[:-1, :-1]
    z10 = z_clean[:-1, 1:]
    z01 = z_clean[1:, :-1]
    z11 = z_clean[1:, 1:]

    cell_err = np.zeros((S, S), dtype=np.float64)
    cell_err[:ny, :nx] = np.where(full_cells, 0.25 * np.abs((z00 + z11) - (z10 + z01)), np.inf)

    tri0_st = np.full((S, S), _HAS_OUT, dtype=np.uint8)
    tri0_st[:ny, :nx] = np.where(full_cells, _HAS_VALID, _HAS_GAP)
    tri1_st = tri0_st.copy()

    tri0_err = cell_err.copy()
    tri1_err = cell_err.copy()
    err_grid = np.zeros((S + 1, S + 1), dtype=np.float64)

    for level in range(k):
        s = 1 << level
        step = s << 1

        tl_e0, tl_e1 = tri0_err[0::2, 0::2], tri1_err[0::2, 0::2]
        tr_e0, tr_e1 = tri0_err[0::2, 1::2], tri1_err[0::2, 1::2]
        bl_e0, bl_e1 = tri0_err[1::2, 0::2], tri1_err[1::2, 0::2]
        br_e0, br_e1 = tri0_err[1::2, 1::2], tri1_err[1::2, 1::2]

        tl_s0, tl_s1 = tri0_st[0::2, 0::2], tri1_st[0::2, 0::2]
        tr_s0, tr_s1 = tri0_st[0::2, 1::2], tri1_st[0::2, 1::2]
        bl_s0, bl_s1 = tri0_st[1::2, 0::2], tri1_st[1::2, 0::2]
        br_s0, br_s1 = tri0_st[1::2, 1::2], tri1_st[1::2, 1::2]

        # Four outer-edge triangles meeting at each 2s x 2s block centre
        top_st = tl_s0 | tr_s0
        right_st = tr_s1 | br_s0
        bot_st = bl_s1 | br_s1
        left_st = tl_s1 | bl_s0

        top_child_e = np.maximum(tl_e0, tr_e0)
        right_child_e = np.maximum(tr_e1, br_e0)
        bot_child_e = np.maximum(bl_e1, br_e1)
        left_child_e = np.maximum(tl_e1, bl_e0)

        # Horizontal edge midpoints: r = 0, 2s, ..., S; c = s, 3s, ..., S - s
        hr, hc = slice(0, S + 1, step), slice(s, S, step)
        h_local = np.abs(z_pad[hr, hc] - 0.5 * (z_pad[hr, :-step:step] + z_pad[hr, step::step]))
        h_err = np.zeros(h_local.shape, dtype=np.float64)
        h_has_valid = np.zeros(h_local.shape, dtype=bool)
        h_must_split = np.zeros(h_local.shape, dtype=bool)

        h_err[:-1, :] = np.maximum(h_err[:-1, :], np.where(top_st == _HAS_OUT, 0.0, top_child_e))
        h_has_valid[:-1, :] |= (top_st & _HAS_VALID) != 0
        h_must_split[:-1, :] |= (top_st == _MIXED_VALID_OUT) | ((top_st & _HAS_GAP) != 0)

        h_err[1:, :] = np.maximum(h_err[1:, :], np.where(bot_st == _HAS_OUT, 0.0, bot_child_e))
        h_has_valid[1:, :] |= (bot_st & _HAS_VALID) != 0
        h_must_split[1:, :] |= (bot_st == _MIXED_VALID_OUT) | ((bot_st & _HAS_GAP) != 0)

        h_err = np.where(h_must_split, np.inf, np.where(h_has_valid, h_err + h_local, 0.0))
        err_grid[hr, hc] = h_err

        # Vertical edge midpoints: r = s, 3s, ..., S - s; c = 0, 2s, ..., S
        vr, vc = slice(s, S, step), slice(0, S + 1, step)
        v_local = np.abs(z_pad[vr, vc] - 0.5 * (z_pad[:-step:step, vc] + z_pad[step::step, vc]))
        v_err = np.zeros(v_local.shape, dtype=np.float64)
        v_has_valid = np.zeros(v_local.shape, dtype=bool)
        v_must_split = np.zeros(v_local.shape, dtype=bool)

        v_err[:, :-1] = np.maximum(v_err[:, :-1], np.where(left_st == _HAS_OUT, 0.0, left_child_e))
        v_has_valid[:, :-1] |= (left_st & _HAS_VALID) != 0
        v_must_split[:, :-1] |= (left_st == _MIXED_VALID_OUT) | ((left_st & _HAS_GAP) != 0)

        v_err[:, 1:] = np.maximum(v_err[:, 1:], np.where(right_st == _HAS_OUT, 0.0, right_child_e))
        v_has_valid[:, 1:] |= (right_st & _HAS_VALID) != 0
        v_must_split[:, 1:] |= (right_st == _MIXED_VALID_OUT) | ((right_st & _HAS_GAP) != 0)

        v_err = np.where(v_must_split, np.inf, np.where(v_has_valid, v_err + v_local, 0.0))
        err_grid[vr, vc] = v_err

        # Propagate shared edge errors into the 2 diagonal triangles of each 2s x 2s block
        e_top, e_bot = h_err[:-1, :], h_err[1:, :]
        e_left, e_right = v_err[:, :-1], v_err[:, 1:]

        m_blocks = S // step
        even = ((np.arange(m_blocks)[:, None] + np.arange(m_blocks)[None, :]) & 1) == 0

        new_s0 = np.where(even, top_st | right_st, top_st | left_st)
        new_s1 = np.where(even, bot_st | left_st, bot_st | right_st)
        child_e0 = np.where(even, np.maximum(e_top, e_right), np.maximum(e_top, e_left))
        child_e1 = np.where(even, np.maximum(e_bot, e_left), np.maximum(e_bot, e_right))

        cr, cc = slice(s, S, step), slice(s, S, step)
        z_nw, z_ne = z_pad[:-step:step, :-step:step], z_pad[:-step:step, step::step]
        z_sw, z_se = z_pad[step::step, :-step:step], z_pad[step::step, step::step]
        diag_avg = np.where(even, 0.5 * (z_nw + z_se), 0.5 * (z_ne + z_sw))
        c_local = np.abs(z_pad[cr, cc] - diag_avg)

        c_must_split = (
            (new_s0 == _MIXED_VALID_OUT)
            | ((new_s0 & _HAS_GAP) != 0)
            | (new_s1 == _MIXED_VALID_OUT)
            | ((new_s1 & _HAS_GAP) != 0)
        )
        c_has_valid = ((new_s0 & _HAS_VALID) != 0) | ((new_s1 & _HAS_VALID) != 0)
        c_child = np.maximum(
            np.where(new_s0 == _HAS_OUT, 0.0, child_e0),
            np.where(new_s1 == _HAS_OUT, 0.0, child_e1),
        )
        c_err = np.where(c_must_split, np.inf, np.where(c_has_valid, c_child + c_local, 0.0))
        err_grid[cr, cc] = c_err

        tri0_st, tri1_st = new_s0, new_s1
        tri0_err, tri1_err = c_err, c_err

    return RTINHierarchy(levels=k, size=S, err_grid=err_grid, cell_err=cell_err, full_cells=full_cells)


def extract_rtin_triangles(
    elevation_map: np.ndarray,
    x_coords: np.ndarray,
    y_coords: np.ndarray,
    hierarchy: RTINHierarchy | None,
    max_error: float,
) -> np.ndarray:
    """Extract active 3D RTIN and sub-cell centre-point triangles for ``max_error`` [m].

    Cells whose sub-cell twist exceeds ``max_error`` are split into 4 triangles meeting at
    ``(mean(x), mean(y), mean(z_00, z_10, z_01, z_11))``.

    :param np.ndarray elevation_map: 2D raster elevation array [m] of shape ``(nrows, ncols)``.
    :param np.ndarray x_coords: 1D sample x-coordinates [m] of length ``ncols``.
    :param np.ndarray y_coords: 1D sample y-coordinates [m] of length ``nrows``.
    :param RTINHierarchy | None hierarchy: Precomputed RTIN hierarchy from ``build_rtin_hierarchy``.
    :param float max_error: Maximum vertical simplification error [m].
    :return: Triangle vertex coordinates [m] of shape ``(n_triangles, 3, 3)``.
    :rtype: np.ndarray
    """
    if hierarchy is None:
        return np.empty((0, 3, 3), dtype=np.float64)

    k, S = hierarchy.levels, hierarchy.size
    err_grid, cell_err, full_cells = hierarchy.err_grid, hierarchy.cell_err, hierarchy.full_cells
    nrows, ncols = elevation_map.shape
    ny, nx = nrows - 1, ncols - 1

    ax = np.array([0, S], dtype=np.int32)
    ay = np.array([0, S], dtype=np.int32)
    bx = np.array([S, 0], dtype=np.int32)
    by = np.array([S, 0], dtype=np.int32)
    cx = np.array([S, 0], dtype=np.int32)
    cy = np.array([0, S], dtype=np.int32)

    macro_leaves: list[np.ndarray] = []

    for _ in range(2 * k):
        if len(ax) == 0:
            break
        mx = (ax + bx) >> 1
        my = (ay + by) >> 1
        split = err_grid[my, mx] > max_error

        if not split.all():
            keep = ~split
            lx, ly = ax[keep], ay[keep]
            rx, ry = bx[keep], by[keep]
            px, py = cx[keep], cy[keep]
            # Unsplit leaves are homogeneous (all VALID or all OUT); test centroid cell
            cell_c = (lx + rx + px) // 3
            cell_r = (ly + ry + py) // 3
            in_bounds = (cell_c >= 0) & (cell_c < nx) & (cell_r >= 0) & (cell_r < ny)
            if in_bounds.any():
                idx_v = np.nonzero(in_bounds)[0]
                idx_v = idx_v[full_cells[cell_r[idx_v], cell_c[idx_v]]]
                if len(idx_v) > 0:
                    macro_leaves.append(
                        np.stack([lx[idx_v], ly[idx_v], rx[idx_v], ry[idx_v], px[idx_v], py[idx_v]], axis=1)
                    )

        if not split.any():
            ax = ay = bx = by = cx = cy = np.empty(0, dtype=np.int32)
            break

        sax, say = ax[split], ay[split]
        sbx, sby = bx[split], by[split]
        scx, scy = cx[split], cy[split]
        smx, smy = mx[split], my[split]

        n2 = len(sax) * 2
        nax = np.empty(n2, dtype=np.int32)
        nay = np.empty(n2, dtype=np.int32)
        nbx = np.empty(n2, dtype=np.int32)
        nby = np.empty(n2, dtype=np.int32)
        ncx = np.empty(n2, dtype=np.int32)
        ncy = np.empty(n2, dtype=np.int32)
        nax[0::2], nax[1::2] = scx, sbx
        nay[0::2], nay[1::2] = scy, sby
        nbx[0::2], nbx[1::2] = sax, scx
        nby[0::2], nby[1::2] = say, scy
        ncx[0::2], ncx[1::2] = smx, smx
        ncy[0::2], ncy[1::2] = smy, smy
        ax, ay, bx, by, cx, cy = nax, nay, nbx, nby, ncx, ncy

    parts_xyz: list[np.ndarray] = []

    if macro_leaves:
        m_arr = np.concatenate(macro_leaves, axis=0)
        c_idx = m_arr[:, [0, 2, 4]]
        r_idx = m_arr[:, [1, 3, 5]]
        parts_xyz.append(
            np.stack([x_coords[c_idx], y_coords[r_idx], elevation_map[r_idx, c_idx]], axis=-1).astype(np.float64)
        )

    if len(ax) > 0:
        cell_c = np.minimum(np.minimum(ax, bx), cx)
        cell_r = np.minimum(np.minimum(ay, by), cy)
        in_b = (cell_c < nx) & (cell_r < ny)
        valid_u = np.zeros(len(ax), dtype=bool)
        valid_u[in_b] = full_cells[cell_r[in_b], cell_c[in_b]]

        ax, ay = ax[valid_u], ay[valid_u]
        bx, by = bx[valid_u], by[valid_u]
        cx, cy = cx[valid_u], cy[valid_u]
        cell_c, cell_r = cell_c[valid_u], cell_r[valid_u]

        sub_split = cell_err[cell_r, cell_c] > max_error

        if (~sub_split).any():
            keep = ~sub_split
            c_idx = np.stack([ax[keep], bx[keep], cx[keep]], axis=1)
            r_idx = np.stack([ay[keep], by[keep], cy[keep]], axis=1)
            parts_xyz.append(
                np.stack([x_coords[c_idx], y_coords[r_idx], elevation_map[r_idx, c_idx]], axis=-1).astype(np.float64)
            )

        if sub_split.any():
            sax, say = ax[sub_split], ay[sub_split]
            sbx, sby = bx[sub_split], by[sub_split]
            scx, scy = cx[sub_split], cy[sub_split]
            scr, scc = cell_r[sub_split], cell_c[sub_split]

            mid_x = 0.5 * (x_coords[scc] + x_coords[scc + 1])
            mid_y = 0.5 * (y_coords[scr] + y_coords[scr + 1])
            mid_z = 0.25 * (
                elevation_map[scr, scc].astype(np.float64)
                + elevation_map[scr, scc + 1].astype(np.float64)
                + elevation_map[scr + 1, scc].astype(np.float64)
                + elevation_map[scr + 1, scc + 1].astype(np.float64)
            )
            mid_pt = np.stack([mid_x, mid_y, mid_z], axis=-1)
            pt_a = np.stack([x_coords[sax], y_coords[say], elevation_map[say, sax].astype(np.float64)], axis=-1)
            pt_b = np.stack([x_coords[sbx], y_coords[sby], elevation_map[sby, sbx].astype(np.float64)], axis=-1)
            pt_c = np.stack([x_coords[scx], y_coords[scy], elevation_map[scy, scx].astype(np.float64)], axis=-1)

            n_u = len(sax)
            sub_tris = np.empty((2 * n_u, 3, 3), dtype=np.float64)
            sub_tris[0::2, 0], sub_tris[0::2, 1], sub_tris[0::2, 2] = pt_c, pt_a, mid_pt
            sub_tris[1::2, 0], sub_tris[1::2, 1], sub_tris[1::2, 2] = pt_b, pt_c, mid_pt
            parts_xyz.append(sub_tris)

    if not parts_xyz:
        return np.empty((0, 3, 3), dtype=np.float64)
    return np.concatenate(parts_xyz, axis=0)


def triangulate_nodata_gaps(
    valid: np.ndarray,
    full_cells: np.ndarray,
    x_size: float,
    y_size: float,
) -> np.ndarray:
    """Triangulate ``nodata`` gaps inside the convex hull of valid raster samples deterministically.

    Every fully valid cell is a pair of triangles in any Delaunay triangulation of the samples (no
    other sample lies within its circumcircle), so dropping those pairs leaves only the gap-bridging
    triangles, sharing unit grid edges with the cells refined by the RTIN around every gap.

    A fixed tie-breaking jitter (used only to choose simplices, never in output coordinates) settles
    cocircular gap boundary samples identically across platforms.

    :param np.ndarray valid: 2D boolean mask of valid raster samples of shape ``(nrows, ncols)``.
    :param np.ndarray full_cells: 2D boolean mask of cells with 4 valid corners of shape ``(nrows - 1, ncols - 1)``.
    :param float x_size: Raster grid spacing along x [m].
    :param float y_size: Signed raster grid spacing along y [m].
    :return: Flat raster vertex indices of gap triangles of shape ``(n_gap_triangles, 3)``.
    :rtype: np.ndarray
    """
    row, col = np.nonzero(valid)
    if len(row) < 3:
        return np.empty((0, 3), dtype=int)

    cell_size = np.abs([x_size, y_size])
    samples = np.stack([col, row], axis=1) * (cell_size / cell_size.max())
    samples += np.random.RandomState(0).uniform(-1e-4, 1e-4, samples.shape)
    if np.linalg.matrix_rank(samples - samples[0]) < 2:
        return np.empty((0, 3), dtype=int)

    simplices = np.sort(Delaunay(samples).simplices, axis=1)
    simplices = simplices[np.lexsort(simplices.T[::-1])]

    r, c = row[simplices], col[simplices]
    r_min, c_min = r.min(axis=1), c.min(axis=1)
    within_one_cell = (np.ptp(r, axis=1) == 1) & (np.ptp(c, axis=1) == 1)
    in_full_cell = within_one_cell.copy()
    in_full_cell[within_one_cell] = full_cells[r_min[within_one_cell], c_min[within_one_cell]]
    in_line = (c[:, 1] - c[:, 0]) * (r[:, 2] - r[:, 0]) == (c[:, 2] - c[:, 0]) * (r[:, 1] - r[:, 0])

    keep = ~in_full_cell & ~in_line
    return r[keep] * valid.shape[1] + c[keep]


def generate_terrain_tin(
    elevation_map: np.ndarray,
    x_coords: np.ndarray,
    y_coords: np.ndarray,
    x_size: float,
    y_size: float,
    valid: np.ndarray,
    hierarchy: RTINHierarchy | None,
    max_error: float = DEFAULT_TERRAIN_MAX_ERROR_M,
    min_area: float = 1e-6,
) -> np.ndarray:
    """Assemble upward-facing 3D terrain triangles [m] combining RTIN + centre-point split and gap bridging."""
    nrows, ncols = elevation_map.shape
    if nrows < 2 or ncols < 2:
        return np.empty((0, 3, 3), dtype=np.float64)

    rtin_tris = extract_rtin_triangles(elevation_map, x_coords, y_coords, hierarchy, max_error)
    if not valid.all():
        full_cells = (
            hierarchy.full_cells
            if hierarchy is not None
            else (valid[:-1, :-1] & valid[:-1, 1:] & valid[1:, :-1] & valid[1:, 1:])
        )
        gap_verts = triangulate_nodata_gaps(valid, full_cells, x_size, y_size)
        if len(gap_verts) > 0:
            xg, yg = np.meshgrid(x_coords, y_coords)
            points = np.stack([xg, yg, elevation_map], axis=-1).astype(np.float64).reshape(-1, 3)
            gap_tris = points[gap_verts]
            triangles = np.concatenate([rtin_tris, gap_tris], axis=0) if len(rtin_tris) > 0 else gap_tris
        else:
            triangles = rtin_tris
    else:
        triangles = rtin_tris

    if len(triangles) == 0:
        return np.empty((0, 3, 3), dtype=np.float64)

    normals = np.cross(triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0])
    downward = normals[:, 2] < 0
    triangles[downward] = triangles[downward][:, [0, 2, 1]]
    return triangles[0.5 * np.linalg.norm(normals, axis=1) > min_area]
