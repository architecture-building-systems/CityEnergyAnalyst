"""Collect and compare radiation/PV sensor outputs produced by the CI integration tests on each OS.

Usage:
    python compare_radiation.py collect <out_dir>                                 # per-OS job: copy small radiation/PV outputs
    python compare_radiation.py compare <artifacts_dir> [--fail-on-geometry-diff] # compare job: artifacts_dir/radiation-<os>/<scenario>/...

Writes a markdown report to $GITHUB_STEP_SUMMARY (or stdout). Radiation Δ is advisory;
passing ``--fail-on-geometry-diff`` exits non-zero if any sensor geometry differs, or if the geometry of any OS,
scenario or building is missing or empty. Missing PV outputs are only reported.
"""
import os
import shutil
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.spatial import cKDTree

REFERENCE_OS = "ubuntu-latest"
EXPECTED_OSES = (REFERENCE_OS, "macos-latest", "windows-latest")  # keep in sync with the matrix in ci.yml
COORD_TOLERANCE_M = 1e-3
DIRECTION_TOLERANCE = 1e-6
SCENARIOS = ("zug_heating", "sg_cooling")


def _find_scenarios():
    """Yield (project_label, scenario_dir) for test projects (at most 2 levels below home) with radiation outputs."""
    home = Path.home()
    for project in [*home.glob("*"), *home.glob("*/*")]:
        if project.name in SCENARIOS and project.is_dir():
            for radiation_dir in project.rglob("solar-radiation"):
                if radiation_dir.parent.name == "data" and radiation_dir.parent.parent.name == "outputs":
                    yield project.name, radiation_dir.parents[2]


def collect(out_dir: Path):
    """Copy geometry and PV sensor CSVs (skips the large insolation feather files)."""
    found = False
    for label, scenario in _find_scenarios():
        found = True
        patterns = [GEOMETRY_GLOB,
                    "outputs/data/potentials/solar/sensors/*_PV_sensors.csv"]
        for pattern in patterns:
            for src in scenario.glob(pattern):
                dst = out_dir / label / src.relative_to(scenario)
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
    if not found:
        print(f"WARNING: no radiation outputs found under {Path.home()}")


COORDS = ["Xcoor", "Ycoor", "Zcoor"]
DIRECTION = ["Xdir", "Ydir", "Zdir"]
CATEGORIES = ["orientation", "intersection", "TYPE"]
GEOMETRY_GLOB = "outputs/data/solar-radiation/*_geometry.csv"


def _nearest(a: pd.DataFrame, b: pd.DataFrame):
    """Distance and index of the nearest sensor in ``b`` for every sensor in ``a`` (order-independent)."""
    if b.empty:
        return np.full(len(a), np.inf), np.zeros(len(a), dtype=int)
    dist, idx = cKDTree(b[COORDS].to_numpy()).query(a[COORDS].to_numpy())
    return dist, idx


def _compare_geometry(ref: pd.DataFrame, other: pd.DataFrame):
    """Match each ref sensor to its nearest sensor on the other OS.

    Identical if within tolerance and with the same area, direction and surface categories, and if no other ref
    sensor matches the same sensor.
    """
    if other.empty:
        return {"identical": 0, "moved": len(ref), "max_displacement": float("inf") if len(ref) else 0.0}
    dist, idx = _nearest(ref, other)
    matched = other.iloc[idx]
    same_area = np.isclose(ref["AREA_m2"].to_numpy(), matched["AREA_m2"].to_numpy(), rtol=0, atol=1e-6)
    same_direction = np.isclose(ref[DIRECTION].to_numpy(), matched[DIRECTION].to_numpy(),
                                rtol=0, atol=DIRECTION_TOLERANCE).all(axis=1)
    same_category = (ref[CATEGORIES].to_numpy() == matched[CATEGORIES].to_numpy()).all(axis=1)
    unique = ~pd.Series(idx).duplicated(keep=False).to_numpy()
    identical = (dist <= COORD_TOLERANCE_M) & same_area & same_direction & same_category & unique
    moved = ~identical
    return {"identical": int(identical.sum()), "moved": int(moved.sum()),
            "max_displacement": float(dist[moved].max()) if moved.any() else 0.0}


def _pct(ref: float, other: float) -> str:
    return f"{(other - ref) / ref * 100:+.1f}%" if ref else "n/a"


def _pv_match(a: pd.DataFrame, b: pd.DataFrame):
    """Match each selected sensor of ``a`` to the nearest selected sensor of ``b`` within half a grid cell.

    The tolerance is looser than for geometry so that a shifted grid still pairs up; returns (matched mask, index in b).
    """
    dist, idx = _nearest(a, b)
    return dist <= 0.5 * np.sqrt(a["AREA_m2"].to_numpy()), idx


def _compare_pv(ref_pv: pd.DataFrame, other_pv: pd.DataFrame):
    """Selection differences and annual radiation change (%) of sensors selected on both OSes.

    Sensors at an identical position (geometry tolerance) isolate DAYSIM differences from mesh differences.
    """
    if ref_pv.empty or other_pv.empty:
        # e.g. every sensor of a building falls below annual-radiation-threshold on one OS only
        none = np.array([])
        return {"only_ref": len(ref_pv), "only_other": len(other_pv), "rad_pct_mean": None, "rad_pct_max": None,
                "same_pct": none, "shifted_pct": none,
                "only_rad_Whm2": np.concatenate([ref_pv["total_rad_Whm2"], other_pv["total_rad_Whm2"]])}
    matched, idx = _pv_match(ref_pv, other_pv)
    matched_other, _ = _pv_match(other_pv, ref_pv)
    dist = _nearest(ref_pv, other_pv)[0]
    same_position = matched & (dist <= COORD_TOLERANCE_M) & np.isclose(
        ref_pv["AREA_m2"].to_numpy(), other_pv["AREA_m2"].to_numpy()[idx], atol=1e-6)
    rad_ref = ref_pv["total_rad_Whm2"].to_numpy()
    with np.errstate(divide="ignore", invalid="ignore"):
        rad_pct = np.abs(other_pv["total_rad_Whm2"].to_numpy()[idx] - rad_ref) / rad_ref * 100
    valid = matched & np.isfinite(rad_pct)
    return {"only_ref": int((~matched).sum()), "only_other": int((~matched_other).sum()),
            "rad_pct_mean": float(rad_pct[valid].mean()) if valid.any() else None,
            "rad_pct_max": float(rad_pct[valid].max()) if valid.any() else None,
            "same_pct": rad_pct[valid & same_position], "shifted_pct": rad_pct[valid & ~same_position],
            "only_rad_Whm2": np.concatenate([rad_ref[~matched],
                                             other_pv["total_rad_Whm2"].to_numpy()[~matched_other]])}


def _stats(pct: np.ndarray) -> str:
    if not len(pct):
        return "n=0"
    return f"n={len(pct)}, exactly equal {int((pct == 0).sum())}, mean {pct.mean():.2f}%, max {pct.max():.2f}%"


def _read(path: Path):
    return pd.read_csv(path) if path.exists() else None


def _selected(pv: pd.DataFrame) -> pd.DataFrame:
    """PV sensors CSV holds zero-filled placeholder rows when a building has no PV sensors."""
    return pv[pv["area_installed_module_m2"] > 0]


def _missing_outputs(artifacts_dir: Path) -> list[str]:
    """Expected OS/scenario combinations without any sensor geometry."""
    return [f"{scenario} on {os_name}" for os_name in EXPECTED_OSES for scenario in SCENARIOS
            if not any((artifacts_dir / f"radiation-{os_name}" / scenario).glob(GEOMETRY_GLOB))]


def compare(artifacts_dir: Path) -> tuple[str, bool]:
    """Return the markdown report, and whether any sensor geometry differs or is missing."""
    intro = "\n".join([
        f"**Reference:** `{REFERENCE_OS}` (radiation Δ is advisory; sensor geometry is enforced with `--fail-on-geometry-diff`).",
        "",
        (f"- **Geometry:** each sensor is matched to the nearest sensor on the other OS by XYZ, not row order. "
         f"It is *moved* if none sits within {COORD_TOLERANCE_M} m with the same area (1e-6 m²), direction and surface type."),
        ("- **PV selection:** sensors are paired if within half a grid cell (0.5 x sqrt(area)), "
         "so shifted grids still pair up."),
        ("- **Radiation Δ:** annual `total_rad_Whm2` difference of sensors selected on both OSes "
         "(mean / max, in %)."),
        "- **Area Δ:** (other - ref) / ref.",
    ])
    lines = ["## Cross-OS radiation comparison", "", intro, ""]
    missing = _missing_outputs(artifacts_dir)
    if missing:
        lines += [f"**Missing sensor geometry:** {', '.join(missing)}.", ""]
    if not artifacts_dir.is_dir():
        # download-artifact creates nothing when no job uploaded outputs (e.g. unit tests failed, so integration was skipped)
        return "\n".join(lines + ["No radiation artifacts were uploaded (integration tests did not run); nothing to compare."]), True
    oses = sorted(p.name.removeprefix("radiation-") for p in artifacts_dir.iterdir() if p.is_dir())
    ref_root = artifacts_dir / f"radiation-{REFERENCE_OS}"
    if not ref_root.is_dir():
        return "\n".join(lines + [f"Reference artifact for `{REFERENCE_OS}` not found; nothing to compare."]), True

    has_geometry_diff = bool(missing)

    for other_os in [o for o in oses if o != REFERENCE_OS]:
        other_root = artifacts_dir / f"radiation-{other_os}"
        lines += [f"### {other_os} vs {REFERENCE_OS}", "",
                  ("| Scenario | Building | PV selected (ref/other) | PV only ref/other | PV area m² (ref/other) | "
                   "PV area Δ | Radiation Δ mean/max |"),
                  "|---|---|---|---|---|---|---|"]
        totals = {}
        sensor_totals = {}
        sensor_diffs = []
        pair = {"same_pct": [], "shifted_pct": [], "only_rad_Whm2": []}
        for rel in sorted({path.relative_to(root) for root in (ref_root, other_root)
                           for path in root.glob(f"*/{GEOMETRY_GLOB}")}):
            scenario, building = rel.parts[0], rel.name.removesuffix("_geometry.csv")
            ref_df, other_df = _read(ref_root / rel), _read(other_root / rel)
            if ref_df is None or other_df is None:
                missing_os = REFERENCE_OS if ref_df is None else other_os
                sensor_diffs.append(f"| {scenario} | {building} | missing on {missing_os} | | | |")
                sensor_totals.setdefault(scenario, [0, 0, 0, 0])[3] += 1
                continue
            geom = _compare_geometry(ref_df, other_df)
            differs = geom["moved"] > 0 or len(ref_df) != len(other_df) or ref_df.empty
            sensor_total = sensor_totals.setdefault(scenario, [0, 0, 0, 0])
            sensor_total[:3] = [sensor_total[0] + len(ref_df), sensor_total[1] + geom["moved"],
                                sensor_total[2] + differs]
            if differs:
                sensor_diffs.append(f"| {scenario} | {building} | {len(ref_df)}/{len(other_df)} | "
                                    f"{geom['identical']} | {geom['moved']} | {geom['max_displacement']:.3f} |")
            pv_rel = Path(scenario) / "outputs" / "data" / "potentials" / "solar" / "sensors" / f"{building}_PV_sensors.csv"
            ref_pv, other_pv = _read(ref_root / pv_rel), _read(other_root / pv_rel)
            if ref_pv is None or other_pv is None:
                lines.append(f"| {scenario} | {building} | missing PV sensors | | | | |")
                continue
            ref_pv, other_pv = _selected(ref_pv), _selected(other_pv)
            pv = _compare_pv(ref_pv, other_pv)
            for key, values in pair.items():
                values.append(pv[key])
            area_ref, area_other = (df["area_installed_module_m2"].sum() for df in (ref_pv, other_pv))
            rad = "n/a" if pv["rad_pct_mean"] is None else f"{pv['rad_pct_mean']:.1f}% / {pv['rad_pct_max']:.1f}%"
            total = totals.setdefault(scenario, [0, 0, 0.0, 0.0])
            total[:] = [total[0] + pv["only_ref"], total[1] + pv["only_other"],
                        total[2] + area_ref, total[3] + area_other]
            lines.append(f"| {scenario} | {building} | {len(ref_pv)}/{len(other_pv)} | "
                         f"{pv['only_ref']}/{pv['only_other']} | {area_ref:.1f}/{area_other:.1f} | "
                         f"{_pct(area_ref, area_other)} | {rad} |")
        for scenario, (only_ref, only_other, area_ref, area_other) in totals.items():
            lines.append(f"| **{scenario}** | **Total** | | {only_ref}/{only_other} | "
                         f"{area_ref:.1f}/{area_other:.1f} | **{_pct(area_ref, area_other)}** | |")
        lines.append("")
        for scenario, (n, moved, n_differ, n_missing) in sensor_totals.items():
            if n_differ or n_missing:
                has_geometry_diff = True
            if not n and n_missing:
                result = f"nothing to compare ({n_missing} building(s) missing on one OS)"
            else:
                result = f"all {n} sensors identical" if not n_differ else \
                    f"{moved} of {n} sensors moved, {n_differ} building(s) differ"
                if n_missing:
                    result += f"; {n_missing} building(s) missing on one OS (not counted)"
            lines.append(f"- **Sensor geometry, {scenario}**: {result}")
        if sensor_diffs:
            lines += ["", "Buildings with sensor differences:", "",
                      "| Scenario | Building | Sensors (ref/other) | Identical | Moved | Max displacement m |",
                      "|---|---|---|---|---|---|", *sensor_diffs]
        same, shifted, only = (np.concatenate(pair[k]) if pair[k] else np.array([]) for k in pair)
        lines += ["",
                  ("- **Radiation Δ, sensors selected on both OSes at an identical position** "
                   f"(isolates DAYSIM from mesh): {_stats(same)}"),
                  f"- **Radiation Δ, selected on both OSes but shifted (< half cell)**: {_stats(shifted)}"]
        if len(only):
            kwh = only / 1000
            lines.append(f"- **Sensors selected on one OS only**: n={len(only)}, annual radiation on the selecting OS "
                         f"min {kwh.min():.0f} / median {np.median(kwh):.0f} / max {kwh.max():.0f} kWh/m² "
                         f"(compare with `annual-radiation-threshold`)")
        lines.append("")
    return "\n".join(lines), has_geometry_diff


def main():
    args = sys.argv[1:]
    if len(args) == 2 and args[0] == "collect":
        collect(Path(args[1]))
        return
    fail_on_geometry_diff = False
    if len(args) == 3 and args[0] == "compare" and args[2] == "--fail-on-geometry-diff":
        fail_on_geometry_diff = True
        target = Path(args[1])
    elif len(args) == 2 and args[0] == "compare":
        target = Path(args[1])
    else:
        sys.exit(__doc__)
    report, has_geometry_diff = compare(target)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write(report + "\n")
    print(report)
    if fail_on_geometry_diff and has_geometry_diff:
        sys.exit(1)


if __name__ == "__main__":
    main()
