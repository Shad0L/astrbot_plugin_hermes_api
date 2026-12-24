"""Build a plugin archive from an explicit allowlist."""

import sys
from zipfile import ZIP_DEFLATED, ZipFile

from check import ROOT, check

FILES = (
    "__init__.py",
    "main.py",
    "service.py",
    "api_client.py",
    "state_store.py",
    "interaction_manager.py",
    "progress_tracker.py",
    "_conf_schema.json",
    "requirements.txt",
    "metadata.yaml",
    "LICENSE",
    "README.md",
    "CHANGELOG.md",
)


def build(tag=None):
    name, version = check(tag)
    path = ROOT / "dist" / f"{name}-{version}.zip"
    path.parent.mkdir(exist_ok=True)
    with ZipFile(path, "w", compression=ZIP_DEFLATED) as archive:
        for file in FILES:
            archive.write(ROOT / file, f"{name}/{file}")
    with ZipFile(path) as archive:
        if archive.testzip() or archive.namelist() != [f"{name}/{file}" for file in FILES]:
            raise SystemExit("Archive failed validation")
    print(path)


if __name__ == "__main__":
    build(*sys.argv[1:])
