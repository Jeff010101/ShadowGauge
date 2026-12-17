"""Build one inspectable, dependency-free Python executable archive."""

from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parent
OUTPUT = ROOT / "ShadowGauge.pyz"


def build():
    files = {"__main__.py": ROOT / "sg.py"}
    files.update(
        {p.relative_to(ROOT).as_posix(): p for p in sorted((ROOT / "shadowgauge").glob("*.py"))}
    )
    with ZipFile(OUTPUT, "w") as package:
        for name, path in files.items():
            package.writestr(ZipInfo(name), path.read_bytes(), compress_type=ZIP_DEFLATED)
    return OUTPUT


if __name__ == "__main__":
    print(build())
