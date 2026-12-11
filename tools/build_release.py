#!/usr/bin/env python3
"""Build prebuilt release archives without host metadata."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tomllib
import zipfile

ROOT = Path(__file__).resolve().parents[1]
CONFIG = json.loads((ROOT / "release.json").read_text())
DIST = ROOT / "dist"

def zip_payload(path: Path, files: dict[str, bytes], prefix: str) -> None:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for name, data in sorted(files.items()):
            info = zipfile.ZipInfo(prefix + "/" + name, (1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = (0o100644 << 16)
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, data)

def main() -> None:
    DIST.mkdir(exist_ok=True)
    name, version = CONFIG.get("artifact", CONFIG["name"]), CONFIG["version"]
    metadata = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    if metadata["version"] != version:
        raise SystemExit("Package and release versions disagree")
    payload = {p: (ROOT / p).read_bytes() for p in ("install.py", "release.json", "README.md", "LICENSE", "DEPENDENCIES.md", "RELEASING.md")}
    for path in sorted((ROOT / "docs").rglob("*")):
        if path.is_file():
            payload[path.relative_to(ROOT).as_posix()] = path.read_bytes()
    subprocess.run([sys.executable, "-m", "build", "--wheel", "--no-isolation", "--outdir", str(DIST)], cwd=ROOT, check=True)
    wheels = list(DIST.glob("*.whl"))
    if len(wheels) != 1:
        raise SystemExit("Clean stale wheel artifacts before building a release")
    # Normalize the wheel ZIP metadata while preserving the RECORD bytes.
    with zipfile.ZipFile(wheels[0]) as archive:
        entries = {i.filename: archive.read(i) for i in archive.infolist() if not i.is_dir()}
    with zipfile.ZipFile(wheels[0], "w", zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for filename, data in sorted(entries.items()):
            info = zipfile.ZipInfo(filename, (1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, data)
    payload[wheels[0].name] = wheels[0].read_bytes()
    zip_payload(DIST / f"{name}-{version}.zip", payload, f"{name}-{version}")
    artifacts = sorted(p for p in DIST.iterdir() if p.suffix in {".zip", ".whl", ".tgz"})
    (DIST / "SHA256SUMS").write_text("".join(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}\n" for p in artifacts))
    print("Built release assets; nothing was published.")

if __name__ == "__main__":
    main()
