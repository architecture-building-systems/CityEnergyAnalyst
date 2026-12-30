"""File hashes and persisted paths must not depend on where a scenario lives on the host."""

import hashlib
import os

import pytest

from cea.utilities import fingerprint
from cea.utilities.fingerprint import hash_files, portable_path


@pytest.fixture
def scenario(tmp_path):
    folder = tmp_path / "scenario"
    (folder / "inputs").mkdir(parents=True)
    (folder / "inputs" / "a.txt").write_bytes(b"alpha")
    return folder


def test_base_dir_is_required(scenario):
    with pytest.raises(TypeError):
        hash_files([str(scenario / "inputs" / "a.txt")])


def test_hash_of_a_scenario_file_is_stable(scenario):
    """Existing `inputs/provenance.json` entries rely on this exact encoding."""
    inner = hashlib.sha256(b"inputs/a.txt" + b"alpha").digest()
    expected = hashlib.sha256(inner).hexdigest()
    assert hash_files([str(scenario / "inputs" / "a.txt")], base_dir=str(scenario)) == expected


def test_portable_path_inside_the_base_dir(scenario):
    assert portable_path(str(scenario / "inputs" / "a.txt"), str(scenario)) == "inputs/a.txt"
    assert portable_path(str(scenario / "..a.txt"), str(scenario)) == "..a.txt"


def test_a_file_outside_the_base_dir_keeps_only_its_name(tmp_path, scenario):
    hashes = set()
    for folder in ("host_a", "host_b"):
        outside = tmp_path / folder / "shared.csv"
        outside.parent.mkdir()
        outside.write_bytes(b"same")
        assert portable_path(str(outside), str(scenario)) == "external/shared.csv"
        hashes.add(hash_files([str(outside)], base_dir=str(scenario)))
    assert len(hashes) == 1


def test_a_file_on_another_drive_is_external(monkeypatch):
    def different_drives(path, start):
        raise ValueError("path is on mount 'D:', start on mount 'C:'")

    monkeypatch.setattr(fingerprint.os.path, "relpath", different_drives)
    assert portable_path(os.path.join("data", "shared.csv"), "scenario") == "external/shared.csv"
