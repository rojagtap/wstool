#!/usr/bin/env python3
"""Install a prebuilt release into a user-owned prefix; never builds source."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import subprocess
import tarfile
import urllib.request
import venv
import zipfile

ROOT = Path(__file__).resolve().parent
PROJECT = json.loads((ROOT / "release.json").read_text())
AGENTSYNC_VERSION = "0.47.0"
AGENTSYNC_DIGESTS = {
    "aarch64-apple-darwin": "b3a7084e8762cc055d66508a47e8c4a96c5b899a9171246b936806980afbd2bc",
    "x86_64-apple-darwin": "2b985a7a24624f97b6fed2e9e78a34acb060363e6628b0d85ba746234687ff11",
    "aarch64-unknown-linux-musl": "73fce82f786cf954cc4ac99c90d0914fa3b6844f561dd78c1dbd883114ccd1e3",
    "x86_64-unknown-linux-musl": "e80cfebd57c383bf1429dc678260ef41ab2d43460aad70fe1dda6ab2e3cd34b4",
    "x86_64-pc-windows-msvc": "cb226912d5fc93d048892fa0903af4609e63074cd049814307265da74017f5c1",
}

def download_agentsync(binary_dir: Path, force: bool) -> None:
    machine = {"arm64": "aarch64", "AMD64": "x86_64"}.get(platform.machine(), platform.machine())
    target = {"Darwin": "apple-darwin", "Linux": "unknown-linux-musl", "Windows": "pc-windows-msvc"}.get(platform.system())
    triple = f"{machine}-{target}"
    if triple not in AGENTSYNC_DIGESTS:
        raise RuntimeError("No optional AgentSync binary is configured for this platform")
    suffix = "zip" if os.name == "nt" else "tar.xz"
    filename = f"agentsync-{triple}.{suffix}"
    url = f"https://github.com/yelmuratoff/exuno/releases/download/{AGENTSYNC_VERSION}/{filename}"
    with urllib.request.urlopen(url, timeout=60) as response:
        archive_bytes = response.read(32 * 1024 * 1024 + 1)
    if len(archive_bytes) > 32 * 1024 * 1024:
        raise RuntimeError("AgentSync archive exceeds the size limit")
    if hashlib.sha256(archive_bytes).hexdigest() != AGENTSYNC_DIGESTS[triple]:
        raise RuntimeError("AgentSync checksum mismatch")
    # Read only the named regular binary; never extract archive paths or links.
    import io
    expected = "agentsync.exe" if os.name == "nt" else "agentsync"
    if suffix == "zip":
        with zipfile.ZipFile(io.BytesIO(archive_bytes)) as archive:
            matches = [i for i in archive.infolist() if Path(i.filename).name == expected and not i.is_dir()]
            if len(matches) != 1:
                raise RuntimeError("Unexpected AgentSync archive contents")
            binary = archive.read(matches[0])
    else:
        with tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:xz") as archive:
            matches = [i for i in archive.getmembers() if Path(i.name).name == expected and i.isfile()]
            if len(matches) != 1:
                raise RuntimeError("Unexpected AgentSync archive contents")
            binary = archive.extractfile(matches[0]).read()
    destination = binary_dir / expected
    if destination.exists() and not force:
        raise RuntimeError(f"Refusing to replace {destination}; use --force after reviewing it")
    if destination.is_symlink():
        raise RuntimeError("Refusing to replace an AgentSync symlink")
    destination.write_bytes(binary)
    destination.chmod(0o755)

def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prefix", type=Path, default=Path.home() / ".local")
    parser.add_argument("--force", action="store_true", help="replace an existing installation")
    if PROJECT["name"] == "wstool":
        parser.add_argument("--with-agentsync", action="store_true", help="download a checksum-verified optional upstream binary")
    args = parser.parse_args()
    prefix = args.prefix.expanduser().resolve()
    binary_dir = prefix / "bin"
    program_dir = prefix / "share" / PROJECT["name"] / PROJECT["version"]
    if program_dir.exists() and not args.force:
        raise RuntimeError(f"{program_dir} already exists; use --force to reinstall")
    for command in PROJECT["commands"]:
        launcher = binary_dir / (command + (".cmd" if os.name == "nt" else ""))
        if (launcher.exists() or launcher.is_symlink()) and not args.force:
            raise RuntimeError(f"Refusing to replace {launcher}; use --force after reviewing it")
    binary_dir.mkdir(parents=True, exist_ok=True)
    program_dir.mkdir(parents=True, exist_ok=True)
    wheels = list(ROOT.glob("*.whl")) or list((ROOT / "dist").glob("*.whl"))
    if len(wheels) != 1:
        raise RuntimeError("Expected one prebuilt wheel; use the release bundle, not a source checkout")
    environment = program_dir / "venv"
    venv.EnvBuilder(with_pip=True).create(environment)
    scripts = environment / ("Scripts" if os.name == "nt" else "bin")
    python = scripts / ("python.exe" if os.name == "nt" else "python")
    subprocess.run([str(python), "-m", "pip", "--isolated", "install", "--no-index", "--no-deps", "--no-compile", str(wheels[0])], check=True)
    for command in PROJECT["commands"]:
        if os.name == "nt":
            launcher = binary_dir / (command + ".cmd")
            launcher.write_text(f'@"{scripts / (command + ".exe")}" %*\n')
        else:
            launcher = binary_dir / command
            if launcher.exists() or launcher.is_symlink():
                launcher.unlink()
            launcher.symlink_to(scripts / command)
    if getattr(args, "with_agentsync", False):
        download_agentsync(binary_dir, args.force)
    print(f'Installed {PROJECT["name"]} {PROJECT["version"]}. Add {binary_dir} to PATH.')
    print("User data and agent configuration were not imported.")

if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, OSError, subprocess.CalledProcessError) as error:
        raise SystemExit(str(error))
