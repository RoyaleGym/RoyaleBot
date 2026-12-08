"""Opt-in repair for the Nulls 16.635.1 post-battle JNI abort (no Play Store).

See docs/review-runtime.md. Uses only Python's standard library and Android build
tools; never downloads a game, installs an APK, or changes device/account data.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import tempfile
import zipfile


# The engine/profile actually validated with rb-build 0.1.4.
ENGINE = "lib/arm64-v8a/libg.so"
ENGINE_SHA256 = "0b580222e5a3502cf153bb5e6297ec32d2b154b605b777c74873dd75722e4eaa"
DEPENDENCIES = {
    "review-2.0.2": "1602026678231dba0f7482d1244e45ff83d9ff22fc8b6d6be8961228ac7a32dd",
    "core-common-2.0.4": "36400824014fc61d9379b13dd1ab13f6514847fb04347c0fdfe618bace78f3ed",
    "play-services-basement-18.4.0": "ce5c936fd66814b3602f5c6a5e929911ff973d4b05f6de9996da596bef97cad2",
    "play-services-tasks-18.2.0": "7f2aaa8f502068eaf54356ca92aec04271d6e7c416c52c45c0d23440fcbd1654",
}
DEX_NAME = re.compile(r"classes(?:[2-9]|[1-9][0-9]+)?\.dex\Z")
FACTORY = b"Lcom/google/android/play/core/review/ReviewManagerFactory;"


def digest_file(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def digest_entry(archive, name):
    with archive.open(name) as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def dex_classes(data):
    """Read defined class descriptors, including classes referenced only by JNI."""
    if (len(data) < 112 or data[:4] != b"dex\n"
            or data[4:8] not in (b"035\0", b"036\0", b"037\0", b"038\0", b"039\0", b"040\0")):
        raise ValueError("Unsupported or truncated DEX")
    if struct.unpack_from("<I", data, 40)[0] != 0x12345678:
        raise ValueError("Unsupported DEX byte order")

    def word(offset):
        if offset < 0 or offset + 4 > len(data):
            raise ValueError("DEX offset out of bounds")
        return struct.unpack_from("<I", data, offset)[0]

    def table(header, width):
        count, offset = word(header), word(header + 4)
        if offset + count * width > len(data):
            raise ValueError("DEX table out of bounds")
        return count, offset

    strings, strings_at = table(56, 4)
    types, types_at = table(64, 4)
    classes, classes_at = table(96, 32)
    result = set()
    for i in range(classes):
        type_id = word(classes_at + 32 * i)
        if type_id >= types:
            raise ValueError("Invalid DEX type index")
        string_id = word(types_at + 4 * type_id)
        if string_id >= strings:
            raise ValueError("Invalid DEX string index")
        pos = word(strings_at + 4 * string_id)
        # Skip the modified-UTF8 string's ULEB128 length. Compare raw descriptors:
        # the SDK namespaces are ASCII; other game class names need no decoding.
        for _ in range(5):
            if pos >= len(data):
                raise ValueError("Truncated DEX string")
            byte = data[pos]
            pos += 1
            if byte < 128:
                break
        else:
            raise ValueError("Invalid DEX string length")
        end = data.find(b"\0", pos)
        if end < 0:
            raise ValueError("Unterminated DEX string")
        result.add(data[pos:end])
    return result


def apk_classes(archive):
    result = set()
    for name in archive.namelist():
        if DEX_NAME.fullmatch(name):
            result.update(dex_classes(archive.read(name)))
    return result


def signature_entry(name):
    upper = name.upper()
    if not upper.startswith("META-INF/") or "/" in upper[9:]:
        return False
    leaf = upper[9:]
    return (leaf == "MANIFEST.MF" or leaf.startswith("SIG-")
            or leaf.endswith((".SF", ".RSA", ".DSA", ".EC")))


def validate_input(archive):
    names = archive.namelist()
    if len(names) != len(set(names)):
        raise ValueError("Duplicate APK ZIP entries")
    if "AndroidManifest.xml" not in names or "classes.dex" not in names:
        raise ValueError("Expected a standalone APK with classes.dex and a manifest")
    if not any(n.endswith("/libroyalebot.so") for n in names):
        raise ValueError("Run rb-build first: no libroyalebot.so in this APK")
    if ENGINE not in names or digest_entry(archive, ENGINE) != ENGINE_SHA256:
        raise ValueError("Unsupported engine: expected the validated Nulls 16.635.1 ARM64 profile")
    classes = apk_classes(archive)
    if FACTORY in classes:
        raise ValueError("ReviewManagerFactory already exists; this repair does not apply")
    return classes


def extract_dependencies(directory, output):
    jars, classes = [], set()
    for name, expected in DEPENDENCIES.items():
        aar = directory / (name + ".aar")
        if digest_file(aar) != expected:
            raise ValueError("Dependency SHA-256 mismatch: " + aar.name)
        jar = output / (name + ".jar")
        with zipfile.ZipFile(aar) as archive:
            jar.write_bytes(archive.read("classes.jar"))
        with zipfile.ZipFile(jar) as archive:
            added = {b"L" + n[:-6].encode("utf-8") + b";"
                     for n in archive.namelist() if n.endswith(".class")}
        if classes & added:
            raise ValueError("Duplicate class in SDK dependencies")
        classes.update(added)
        jars.append(jar)
    return jars, classes


def verify_payload(before_path, after_path, added_name, added_dex):
    """Hash every original payload entry; signing metadata is allowed to change."""
    with zipfile.ZipFile(before_path) as before, zipfile.ZipFile(after_path) as after:
        names = after.namelist()
        if len(names) != len(set(names)):
            raise ValueError("Duplicate output APK entries")
        original = {n for n in before.namelist() if not signature_entry(n)}
        final = {n for n in names if not signature_entry(n)}
        if final != original | {added_name}:
            raise ValueError("Unexpected added or removed APK payload")
        for name in sorted(original):
            if digest_entry(before, name) != digest_entry(after, name):
                raise ValueError("Original APK payload changed: " + name)
        if after.read(added_name) != added_dex:
            raise ValueError("Added DEX changed")


def run(*args):
    subprocess.run([str(a) for a in args], check=True)


def repair(args):
    source, target = args.apk.resolve(), args.out.resolve()
    if source == target or target.exists():
        raise ValueError("Output must be a new file, distinct from the input APK")
    if args.report and (args.report.resolve().exists()
                        or args.report.resolve() in (source, target)):
        raise ValueError("Report must be a new file, distinct from both APK paths")
    for path in (args.keystore, args.ks_pass_file):
        if not path.is_file():
            raise ValueError("Missing signing file: " + str(path))
    tools = args.build_tools.resolve()
    aligner = tools / ("zipalign.exe" if os.name == "nt" else "zipalign")
    for path in (aligner, tools / "lib/d8.jar", tools / "lib/apksigner.jar"):
        if not path.is_file():
            raise ValueError("Missing Android build tool: " + str(path))
    with zipfile.ZipFile(source) as archive:
        original_classes = validate_input(archive)
        index = 2
        while f"classes{index}.dex" in archive.namelist():
            index += 1
        added_name = f"classes{index}.dex"

    # Keep all intermediate APKs outside the source and clean up on failure.
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="review-runtime-", dir=target.parent) as temp:
        temp = Path(temp)
        jars, sdk_classes = extract_dependencies(args.aar_dir, temp)
        overlap = sdk_classes & original_classes
        if overlap:
            raise ValueError("APK already defines SDK classes (refusing partial/duplicate runtime): "
                             + repr(sorted(overlap)[:5]))
        dex_dir = temp / "dex"
        dex_dir.mkdir()
        run(args.java, "-cp", tools / "lib/d8.jar", "com.android.tools.r8.D8",
            "--min-api", "31", "--output", dex_dir, *jars)
        dex_files = list(dex_dir.glob("*.dex"))
        if len(dex_files) != 1:
            raise ValueError("Expected one SDK DEX")
        dex = dex_files[0].read_bytes()
        compiled = dex_classes(dex)
        if FACTORY not in compiled or compiled & original_classes:
            raise ValueError("Compiled DEX missing factory or conflicts with game classes")
        unsigned = temp / "unsigned.apk"
        shutil.copyfile(source, unsigned)
        with zipfile.ZipFile(unsigned, "a") as archive:
            archive.writestr(added_name, dex, compress_type=zipfile.ZIP_STORED)
        aligned, signed = temp / "aligned.apk", temp / "signed.apk"
        run(aligner, "-p", "4", unsigned, aligned)
        run(args.java, "-jar", tools / "lib/apksigner.jar", "sign", "--ks", args.keystore,
            "--ks-key-alias", args.ks_key_alias, "--ks-pass", "file:" + str(args.ks_pass_file),
            "--out", signed, aligned)
        run(args.java, "-jar", tools / "lib/apksigner.jar", "verify", "--verbose", signed)
        run(aligner, "-c", "-p", "4", signed)
        verify_payload(source, signed, added_name, dex)
        report = {
            "scope": "Nulls 16.635.1 / Android 12+ / no Play Store; not a manifest merger",
            "input_sha256": digest_file(source), "output_sha256": digest_file(signed),
            "added_dex": added_name, "added_dex_sha256": hashlib.sha256(dex).hexdigest(),
            "added_class_count": len(compiled), "dependencies": DEPENDENCIES,
            "original_payload_unchanged": True,
        }
        # Exclusive creation also guards against a file appearing during the build.
        with target.open("xb") as output, signed.open("rb") as stream:
            shutil.copyfileobj(stream, output)
    if args.report:
        with args.report.open("x", encoding="utf-8") as output:
            json.dump(report, output, indent=2)
            output.write("\n")
    print("Verified repaired APK: " + str(target))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apk", type=Path, required=True, help="rb-build prepared APK")
    parser.add_argument("--out", type=Path, required=True, help="new output APK")
    parser.add_argument("--aar-dir", type=Path, required=True, help="four pinned official AARs")
    parser.add_argument("--build-tools", type=Path, required=True, help="Android SDK build-tools directory")
    parser.add_argument("--java", default="java", help="Java 17 executable")
    parser.add_argument("--keystore", type=Path, required=True)
    parser.add_argument("--ks-key-alias", required=True)
    parser.add_argument("--ks-pass-file", type=Path, required=True, help="keystore password file")
    parser.add_argument("--report", type=Path, help="optional new JSON verification report")
    parser.add_argument("--no-play-store", action="store_true", required=True,
                        help="confirm Android 12+ test device has no Play Store (see docs)")
    args = parser.parse_args()
    try:
        repair(args)
    except (ValueError, OSError, zipfile.BadZipFile, KeyError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Repair failed: {error}\n")


if __name__ == "__main__":
    main()
