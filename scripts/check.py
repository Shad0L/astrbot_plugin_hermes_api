"""Validate release inputs without importing AstrBot or contacting the gateway."""

import json
import sys
from pathlib import Path

import yaml

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib

ROOT = Path(__file__).resolve().parents[1]


def check(tag=None):
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf8"))["project"]
    metadata = yaml.safe_load((ROOT / "metadata.yaml").read_text(encoding="utf8"))
    expected = "v" + project["version"]
    if metadata["name"] != project["name"] or metadata["version"] != expected:
        raise SystemExit("metadata.yaml and pyproject.toml disagree")
    if tag is not None and tag != expected:
        raise SystemExit(f"Expected tag {expected}")
    schema = json.loads((ROOT / "_conf_schema.json").read_text(encoding="utf8"))
    if schema["api_key"]["default"] or not schema["api_base_url"]["default"]:
        raise SystemExit("Invalid gateway defaults")
    return project["name"], expected


if __name__ == "__main__":
    print(*check(*sys.argv[1:]))
