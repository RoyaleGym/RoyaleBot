"""Regression checks for the opt-in APK repair; no game/SDK artifacts required."""

import hashlib
import importlib.util
from pathlib import Path
import struct
import zipfile

import pytest

SPEC = importlib.util.spec_from_file_location(
    "repair_review_runtime", Path(__file__).parents[1] / "tools/repair_review_runtime.py"
)
repair = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(repair)


def dex(*descriptors):
    """Minimal independent DEX table fixture (not executable bytecode)."""
    count = len(descriptors)
    strings_at = 112
    types_at = strings_at + 4 * count
    classes_at = types_at + 4 * count
    data = bytearray(classes_at + 32 * count)
    data[:8] = b"dex\n039\0"
    struct.pack_into("<I", data, 36, 112)
    struct.pack_into("<I", data, 40, 0x12345678)
    for offset, address in ((56, strings_at), (64, types_at), (96, classes_at)):
        struct.pack_into("<II", data, offset, count, address)
    for i, name in enumerate(descriptors):
        assert len(name) < 128
        struct.pack_into("<I", data, strings_at + 4 * i, len(data))
        struct.pack_into("<I", data, types_at + 4 * i, i)
        struct.pack_into("<I", data, classes_at + 32 * i, i)
        data.extend(bytes([len(name)]) + name + b"\0")
    struct.pack_into("<I", data, 32, len(data))
    return bytes(data)


def apk(path, **entries):
    with zipfile.ZipFile(path, "w") as archive:
        for name, content in entries.items():
            archive.writestr(name, content)
    return path


def test_scan_all_dex_files_including_jni_only_class(tmp_path):
    source = apk(tmp_path / "input.apk", **{
        "classes.dex": dex(b"Lgame/Main;"), "classes12.dex": dex(repair.FACTORY),
        "assets/classes.dex": b"not code",
    })
    with zipfile.ZipFile(source) as archive:
        assert repair.apk_classes(archive) == {b"Lgame/Main;", repair.FACTORY}


@pytest.mark.parametrize("content", [b"", b"dex\n041\0" + bytes(120),
                                      dex(b"Lgame/Main;")[:-2]])
def test_refuse_invalid_dex(content):
    with pytest.raises(ValueError):
        repair.dex_classes(content)


def test_refuse_out_of_bounds_dex_table():
    data = bytearray(dex())
    struct.pack_into("<II", data, 96, 100, 112)
    with pytest.raises(ValueError, match="table out of bounds"):
        repair.dex_classes(data)


def test_profile_and_already_repaired_checks(tmp_path, monkeypatch):
    engine = b"fixture engine"
    monkeypatch.setattr(repair, "ENGINE_SHA256", hashlib.sha256(engine).hexdigest())
    entries = {"AndroidManifest.xml": b"manifest", "classes.dex": dex(b"Lgame/Main;"),
               repair.ENGINE: engine, "lib/arm64-v8a/libroyalebot.so": b"probe"}
    source = apk(tmp_path / "input.apk", **entries)
    with zipfile.ZipFile(source) as archive:
        assert repair.validate_input(archive) == {b"Lgame/Main;"}
    for change, error in [({repair.ENGINE: b"other build"}, "Unsupported engine"),
                          ({"classes2.dex": dex(repair.FACTORY)}, "already exists")]:
        source = apk(source, **(entries | change))
        with zipfile.ZipFile(source) as archive, pytest.raises(ValueError, match=error):
            repair.validate_input(archive)


def test_dependency_hash_checked_before_extracting(tmp_path, monkeypatch):
    aar = tmp_path / "test.aar"
    aar.write_bytes(b"tampered, not even a ZIP")
    monkeypatch.setattr(repair, "DEPENDENCIES", {"test": "0" * 64})
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        repair.extract_dependencies(tmp_path, tmp_path)


def test_refuse_duplicate_zip_entries(tmp_path):
    source = apk(tmp_path / "input.apk", **{"classes.dex": dex()})
    with zipfile.ZipFile(source, "a") as archive, pytest.warns(UserWarning):
        archive.writestr("classes.dex", dex())
    with zipfile.ZipFile(source) as archive, pytest.raises(ValueError, match="Duplicate"):
        repair.validate_input(archive)


def test_payload_check_allows_only_added_dex_and_signatures(tmp_path):
    entries = {"AndroidManifest.xml": b"manifest", "classes.dex": dex(),
               "lib/arm64-v8a/libg.so": b"engine", "assets/data": b"game data",
               "META-INF/LICENSE": b"retain this notice", "META-INF/OLD.SF": b"old"}
    before = apk(tmp_path / "before.apk", **entries)
    final = entries | {"classes2.dex": dex(repair.FACTORY), "META-INF/OLD.SF": b"new"}
    after = apk(tmp_path / "after.apk", **final)
    repair.verify_payload(before, after, "classes2.dex", final["classes2.dex"])
    for name in ("AndroidManifest.xml", "classes.dex", "lib/arm64-v8a/libg.so",
                 "assets/data", "META-INF/LICENSE"):
        apk(after, **(final | {name: b"unexpected change"}))
        with pytest.raises(ValueError, match="payload changed"):
            repair.verify_payload(before, after, "classes2.dex", final["classes2.dex"])
    apk(after, **(final | {"extra.txt": b"unexpected"}))
    with pytest.raises(ValueError, match="Unexpected added"):
        repair.verify_payload(before, after, "classes2.dex", final["classes2.dex"])
