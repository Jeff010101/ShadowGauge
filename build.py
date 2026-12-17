"""Build one inspectable, dependency-free Python executable archive."""

import argparse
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


if __name__ == "__main__":
    args = argparse.ArgumentParser()
    args.add_argument("--pilot", action="store_true", help="Build alongside existing installations")
    print(build(ROOT / "ShadowGauge-Pilot.pyz" if args.parse_args().pilot else OUTPUT))
