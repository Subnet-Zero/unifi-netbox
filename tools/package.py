"""Build the offline Python app and source ZIP from an explicit file list."""

import argparse
import hashlib
import io
import stat
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = (
    "unifi_netbox/__init__.py",
    "unifi_netbox/__main__.py",
    "unifi_netbox/api.py",
    "unifi_netbox/cleanup.py",
    "unifi_netbox/clients.py",
    "unifi_netbox/config.py",
    "unifi_netbox/policies.py",
    "unifi_netbox/topology.py",
    "unifi_netbox/config.example.toml",
    "unifi_netbox/demo.py",
    "unifi_netbox/network.py",
    "unifi_netbox/plan.py",
    "unifi_netbox/sources.py",
    "unifi_netbox/virtualization.py",
    "LICENSE",
)
FILES = (
    *PACKAGE,
    "README.md",
    "README.de.md",
    "docs/guide.md",
    "docs/guide.de.md",
    "pyproject.toml",
    ".gitignore",
    "tests/test_sync.py",
    "tests/test_topology.py",
    "tests/test_cli.py",
    "tests/test_package.py",
    "tools/package.py",
)
ENTRY = b"from unifi_netbox.__main__ import main\nraise SystemExit(main())\n"


def archive(app=False):
    output = io.BytesIO()
    prefix = "" if app else "unifi-netbox/"
    if app:
        output.write(b"#!/usr/bin/env python3\n")
    with ZipFile(output, "w") as bundle:
        for name in (*PACKAGE, "__main__.py") if app else FILES:
            if name == "__main__.py":
                data = ENTRY
            else:
                path = ROOT / name
                if path.resolve() != path or not path.is_file():
                    raise ValueError(f"{name} must be a regular file in this checkout.")
                data = path.read_bytes()
            info = ZipInfo(prefix + name, date_time=(2026, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = (stat.S_IFREG | 0o644) << 16
            bundle.writestr(info, data, compress_type=ZIP_DEFLATED)
    with ZipFile(output) as bundle:
        if bundle.testzip() is not None:
            raise ValueError("Archive verification failed.")
    return output.getvalue()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / "dist")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    data = {"unifi-netbox.zip": archive(), "unifi-netbox.pyz": archive(app=True)}
    targets = [args.out / key for key in (*data, "SHA256SUMS")]
    if any(path.exists() or path.is_symlink() for path in targets):
        parser.error("Choose an empty output directory with --out to avoid replacing an existing build.")
    for name, content in data.items():
        path = args.out / name
        with path.open("xb") as stream:
            stream.write(content)
        if path.suffix == ".pyz":
            path.chmod(0o755)
    with (args.out / "SHA256SUMS").open("x", encoding="ascii", newline="\n") as sums:
        for name in data:
            digest = hashlib.sha256((args.out / name).read_bytes()).hexdigest()
            print(f"{digest}  {name}", file=sums)
            print(args.out / name)


if __name__ == "__main__":
    main()
