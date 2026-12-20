"""Build one inspectable, dependency-free Python executable archive."""

import argparse
from io import BytesIO
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parent
OUTPUT = ROOT / "ShadowGauge.pyz"


def build(output=None):
    output = output or OUTPUT
    files = {"__main__.py": ROOT / "sg.py"}
    files.update(
        {p.relative_to(ROOT).as_posix(): p for p in sorted((ROOT / "shadowgauge").glob("*.py"))}
    )
    with ZipFile(output, "w") as package:
        for name, path in files.items():
            package.writestr(ZipInfo(name), path.read_bytes(), compress_type=ZIP_DEFLATED)
    return output


def bundle(path):
    """Package the executable and standalone guides without any local profiles."""
    files = {"ShadowGauge.pyz": build(BytesIO()).getvalue()}
    for name in ("quickstart.md", "quickstart.zh-CN.md"):
        files[name] = (ROOT / "docs" / name).read_bytes()
    with ZipFile(path, "x") as archive:
        for name, data in files.items():
            archive.writestr(ZipInfo(name), data, compress_type=ZIP_DEFLATED)
    return path


if __name__ == "__main__":
    args = argparse.ArgumentParser()
    mode = args.add_mutually_exclusive_group()
    mode.add_argument("--pilot", action="store_true", help="Build alongside existing installations")
    mode.add_argument("--bundle", type=Path, help="Write a new zip for a private trial")
    options = args.parse_args()
    print(
        bundle(options.bundle)
        if options.bundle
        else build(ROOT / "ShadowGauge-Pilot.pyz" if options.pilot else OUTPUT)
    )
