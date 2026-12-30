# Terrain Mesh Triangulation

How CEA turns a terrain elevation raster (`terrain.tif`) into the 3D triangle mesh written to `radiance_geometry.rad` and the elevation lookup used to place building and tree footprints.

- **Pure meshing module:** `cea/resources/radiation/terrain_tin.py`
- **Raster wrapper & callers:** `ElevationMap` in `cea/resources/radiation/geometry_generator.py` (`ElevationMap.generate_tin()`, `ElevationMap.elevation_at_point()`, `ElevationMap.get_elevation_map_from_geometry()`, `burn_buildings()`, `calc_building_solids()`, `tree_geometry_generator()`)

## Comparison Across Methods

| Aspect | Original Delaunay + OCC | Fixed-diagonal regular grid | Adaptive RTIN + 4-triangle split (current) |
|---|---|---|---|
| **Triangulation rule** | `scipy.spatial.Delaunay` over all valid samples | Every valid 2×2 cell split along `(1, 0)–(0, 1)` (2 triangles/cell) | Hierarchical RTIN binary right-triangle tree on `[0, 2^k]^2`, plus 4-triangle centre-point split on curved unit cells |
| **Elevation lookup** | OCC ray-cast against full terrain shell | Direct barycentric interpolation on the same `(1, 0)–(0, 1)` split | `RTINView` `O(log N)` tree descent matching the global RTIN surface (including on cropped per-building maps) |
| **Cross-OS determinism** | No — cocircular 2×2 grid cells let Delaunay flip diagonals per platform, shifting whole buildings vertically | Yes | Yes |
| **Ridge / valley directional bias** | Depends on platform tie-break | Yes — biased toward the `(1, 0)–(0, 1)` diagonal | No — curved cells split symmetrically at the cell centre |
| **`nodata` / NaN handling** | All samples fed to Delaunay | Valid cells split directly; only gaps bridged by jitter-stabilised Delaunay | Border/gap-adjacent triangles forced to unit grid edges (`+∞` error); gaps bridged by jitter-stabilised Delaunay |
| **Triangle count (flat / gentle terrain)** | `2 × (H − 1) × (W − 1)` | `2 × (H − 1) × (W − 1)` | Typically 10×–100×+ fewer (e.g. synthetic `1025×1025` hills: ~20k, or ~150k with ±2 cm noise, vs 2.1M fixed-diagonal / 4.2M 4-triangle) |
| **Terrain mesh build time** | ~32 s on `300×300` (OCC face per triangle) | ~0.6 s on `300×300` (without gaps) | ~8.8 ms on `301×301`, ~50–75 ms on `1025×1025` (pure NumPy) |

### Evolution

1. **Original Delaunay + OCC faces.** Built a `scipy.spatial.Delaunay` triangulation of all valid raster points and wrapped each triangle in an OpenCASCADE `TopoDS_Face` just to read its vertices back for `.rad` export and to ray-cast building footprints. Because every 2×2 cell of a regular grid is cocircular in `(x, y)`, floating-point tie-breaking chose different diagonals across OSes, shifting entire buildings vertically.
2. **Fixed-diagonal regular grid.** Replaced full-grid Delaunay with a deterministic `(1, 0)–(0, 1)` split shared by `generate_tin()` and `elevation_at_point()`, wrote the `(n, 3, 3)` NumPy array directly to `.rad`, and restricted jitter-stabilised Delaunay to `nodata` gaps. Two limitations remained:
   - **Directional bias on curved cells.** For a symmetric saddle cell `[[10, 0], [0, 10]]` vs its 90°-rotated counterpart `[[0, 10], [10, 0]]`, a fixed diagonal evaluates the cell centre `(1, 1)` at `0.0 m` in one orientation and `10.0 m` in the other.
   - **Uniform triangle density.** Every cell produced 2 triangles even on flat urban plains or high-resolution DEMs.
3. **Adaptive RTIN + 4-triangle centre-point split (current).** Combines hierarchical Right-Triangulated Irregular Network (RTIN) simplification with a symmetric 4-triangle ("Union Jack") split below unit cells when `max_error` (`DEFAULT_TERRAIN_MAX_ERROR_M = 0.1 m`) is exceeded. Both saddle orientations above resolve symmetrically to `5.0 m` at the cell centre, while flat and gently sloping areas collapse to large right triangles.

## How the Current Method Works

### Fixed-diagonal vs 4-triangle centre-point unit cell

```text
Fixed-diagonal (2 triangles)        Centre-point / "Union Jack" (4 triangles)
  (0,0) -------- (1,0)                (0,0) -------- (1,0)
    |          /   |                    |  \      /  |
    |        /     |                    |    (c,c)   |
    |      /       |                    |  /      \  |
  (0,1) -------- (1,1)                (0,1) -------- (1,1)
```

For a fully valid unit cell with corner elevations `z_00, z_10, z_01, z_11` [m], the centre vertex sits at `(mean(x), mean(y), z_mid)`:

```text
z_mid  = (z_00 + z_10 + z_01 + z_11) / 4                         [m]
e_cell = |z_mid - (z_A + z_B) / 2| = |(z_00 + z_11) - (z_10 + z_01)| / 4  [m]
```

Cells with `e_cell > max_error` split into 4 triangles meeting at `z_mid`; planar or nearly planar cells stay unsplit (or merge into larger ancestor right triangles). Because the centre vertex lies strictly inside the cell and the 4 outer edges remain the original grid edges, sub-cell splits never introduce T-junctions with neighbours.

### Bottom-up error propagation and `nodata` handling

`build_rtin_hierarchy()` embeds an arbitrary `(nrows, ncols)` raster into a virtual power-of-two grid `[0, 2^k]^2` where `2^k >= max(nrows - 1, ncols - 1)`, then accumulates vertical midpoint errors bottom-up across quadtree scales `s = 1, 2, ..., 2^(k-1)`:

```text
e(M) = |z(M) - (z(A) + z(B)) / 2| + max_{child c of diamond(M)} e(M_c)  [m]
```

- **Error bound.** Midpoint offsets of successive levels can add up, so they are summed rather than maximised. `e(M)` is therefore an upper bound on how far an unsplit triangle lies from any raster sample it covers. The bound is conservative: noisy terrain keeps more triangles than the tolerance strictly needs.
- **Watertightness (no T-junctions or 3D cracks).** Propagating the larger child error across both triangles sharing a diamond midpoint `M` ensures a triangle never stays unsplit if a neighbour across `M` requires refinement.
- **Boundary and gap occupancy flags.** Each triangle tracks bitmask flags `_HAS_VALID` (1), `_HAS_OUT` (2), and `_HAS_GAP` (4). Triangles that mix valid and out-of-bounds cells (`_MIXED_VALID_OUT = 3`) or touch in-bounds `nodata` cells receive `+∞` error, forcing refinement down to unit grid edges. Pure out-of-bounds padding triangles get `0.0` error and are discarded during extraction. `triangulate_nodata_gaps()` bridges only the remaining `nodata` gaps using Delaunay triangulation with a fixed tie-breaking jitter (used solely to pick simplices, never in output coordinates).

### Global-to-cropped lookup consistency (`RTINView`)

`calc_building_solids()` and `tree_geometry_generator()` pre-slice `ElevationMap` per footprint before multiprocessing. Because an adaptive RTIN depends on the global grid hierarchy, running simplification independently on a local crop would disagree with the global `.rad` terrain mesh.

Instead, `RTINView` stores the global split mask, and `RTINView.crop()` clips it to each building's window while recording only the `O(log N)` external ancestor split flags and coarse boundary vertex elevations (~0.5–2 KB per building). Worker processes call `elevation_at_point()` on the cropped `ElevationMap` and descend the exact same global RTIN tree, keeping footprint bases flush with `radiance_geometry.rad` without pickling the full raster.

Points on the outermost sample lines are evaluated in the adjacent cell. If a footprint centre falls outside the grid or in a cell touching `nodata`, `elevation_at_point()` returns `None` and `burn_buildings()` falls back to `generate_tin()` + OCC ray-casting.

### Design Choices

- **Code-level tolerance (`DEFAULT_TERRAIN_MAX_ERROR_M = 0.1` m).** Kept as a constant in `terrain_tin.py` (overridable via `ElevationMap(..., max_error=...)`) rather than adding a new `default.config` parameter. `0.1 m` sits well below typical DEM vertical noise (0.5–3 m for SRTM/Copernicus/3DEP) and resampling jitter from UTM reprojection, so it simplifies flat/gentle regions without exposing an extra knob most users do not need.
- **Pure NumPy rather than Numba.** Benchmarks on typical to 1-megapixel city DEMs show pure NumPy runs in ~1–50 ms (`build` + `extract`), whereas `import numba` alone takes ~716 ms plus ~1.7 s cold JIT compile when disk caches are absent (as in ephemeral `cea-worker` containers). Numba would only pay off for much larger DEMs (e.g. `≥ 4097×4097`) in long-lived workers.

## Impact on Simulation Results

- **Terrain and footprint heights change relative to previous methods:** Curved cells are no longer biased toward the `(1, 0)–(0, 1)` diagonal, and flat/gently sloping terrain is simplified within `±0.1 m` vertical error.
- **Consistency preserved:** Building and tree bases remain flush with the generated `.rad` terrain mesh, and terrain meshing stays deterministic across OSes.

## References

- Evans, W.; Kirkpatrick, D.; Townsend, G. (2001). *Right-Triangulated Irregular Networks*. Algorithmica, 30(2), 264–286.
- Agafonkin, V. (2019). *MARTINI: Real-Time RTIN Terrain Mesh*. Mapbox (`mapbox/martini`).
