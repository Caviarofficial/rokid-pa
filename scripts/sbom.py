"""Inventory installed distributions and preserve their shipped license/notice files."""
import argparse
import hashlib
import importlib.metadata
import json
import re
from pathlib import Path
from urllib.parse import quote

parser = argparse.ArgumentParser()
parser.add_argument("--environment", required=True)
args = parser.parse_args()
root = Path("reports")
licenses = root / ("licenses-" + args.environment)
licenses.mkdir(parents=True, exist_ok=True)
components = []
for distribution in sorted(importlib.metadata.distributions(), key=lambda d: d.metadata.get("Name", "").lower()):
    name = distribution.metadata.get("Name")
    if not name:
        continue
    version = distribution.version
    notices = []
    for entry in distribution.files or []:
        if ".dist-info" not in str(entry):
            continue
        if not re.match(r"^(license|notice|copying)", entry.name, re.I):
            continue
        source = distribution.locate_file(entry)
        if not source.is_file():
            continue
        content = source.read_bytes()
        digest = hashlib.sha256(content).hexdigest()
        safe = re.sub(r"[^a-zA-Z0-9_.-]", "_", name + "-" + version + "-" + entry.name)
        target = licenses / (digest[:12] + "-" + safe)
        target.write_bytes(content)
        notices.append({"name": "license_file", "value": str(target)})
    component = {"type": "library", "name": name, "version": version,
        "purl": "pkg:pypi/" + quote(name.lower()) + "@" + quote(version),
        "properties": [{"name": "environment", "value": args.environment}, *notices]}
    expression = distribution.metadata.get("License-Expression")
    if expression:
        component["licenses"] = [{"expression": expression}]
    else:
        label = distribution.metadata.get("License") or "Not declared in installed metadata"
        component["properties"].append({"name": "license_metadata", "value": label})
    components.append(component)
output = root / ("sbom-" + args.environment + ".json")
output.write_text(json.dumps({"bomFormat": "CycloneDX", "specVersion": "1.6", "version": 1,
                              "components": components}, ensure_ascii=False, indent=2))
print(str(output), len(components), "components")
