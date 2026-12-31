"""Resolve relative paths from the configuration file."""

import getpass
import os
import re
import tomllib
import warnings
from importlib.resources import files
from pathlib import Path

from .api import SyncError, endpoint, secret


def initialize(path):
    path = Path(path)
    try:
        data = files("unifi_netbox").joinpath("config.example.toml").read_bytes()
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
    except FileExistsError:
        raise SyncError(f"{path} already exists. Edit it or choose another path with --config.") from None
    except OSError:
        raise SyncError(f"Cannot create {path}. Check the directory and write permissions.") from None
    print(f"Created {path}. Edit the URLs, site and username, then run --setup.")


SWITCHES = (
    "wlans",
    "management_ips",
    "prefixes",
    "clients",
    "dhcp",
    "topology",
    "poe",
    "port_speeds",
    "firewall",
    "vpn",
    "cleanup",
    "reactivate",
)


def section(name, data, required, optional=()):
    if not isinstance(data, dict) or set(data) - set(required) - set(optional):
        raise SyncError(f"{name}: unknown option. Compare with config.example.toml.")
    for key in required:
        if key not in data:
            raise SyncError(f"{name}: missing {key}.")
    for key, value in data.items():
        if key in SWITCHES:
            valid = isinstance(value, bool)
        elif key == "cleanup_after_days":
            valid = type(value) is int and 0 <= value <= 3650
        elif key == "cleanup_action":
            valid = value in ("offline", "decommissioning")
        elif key == "dhcp_conflicts":
            valid = value in ("stop", "skip")
        elif key == "firewall_api":
            valid = value in ("auto", "classic", "zones")
        elif key in ("ram_base", "disk_base"):
            valid = type(value) is int and value in (1000, 1024)
        elif key == "controller":
            valid = value in ("unifi-os", "classic")
        elif key == "nodes":
            valid = (
                isinstance(value, list)
                and value
                and all(isinstance(n, str) and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]*", n) for n in value)
                and len(set(value)) == len(value)
            )
        else:
            valid = isinstance(value, str) and value and value.isprintable() and value.strip() == value
        if not valid:
            raise SyncError(f"{name}: invalid {key}. Compare with config.example.toml.")


def load(path):
    path = Path(path)
    try:
        with path.open("rb") as stream:
            config = tomllib.load(stream)
    except (OSError, ValueError):
        raise SyncError(f"{path}: cannot read TOML. Check the path and syntax, or use --init.") from None
    if set(config) - {"netbox", "unifi", "proxmox", "docker"}:
        raise SyncError("Unknown section. Compare with config.example.toml.")
    section("netbox", config.get("netbox", {}), ("site", "site_slug", "url", "token_file"), ("ca_file",))
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,62}", config["netbox"]["site_slug"]):
        raise SyncError(
            "netbox: site_slug must use 1 to 63 lowercase letters, digits, hyphens or underscores."
        )
    section(
        "unifi",
        config.get("unifi", {}),
        ("url", "username", "password_file"),
        (
            *SWITCHES,
            "site",
            "ca_file",
            "controller",
            "cleanup_after_days",
            "cleanup_action",
            "dhcp_conflicts",
            "firewall_api",
        ),
    )
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", config["unifi"].get("site", "default")):
        raise SyncError("unifi: enter the internal site key.")
    if "proxmox" in config:
        section(
            "proxmox",
            config["proxmox"],
            ("url", "token_id", "token_file", "cluster", "nodes"),
            ("ca_file", "ram_base", "disk_base"),
        )
    if not isinstance(config.get("docker", []), list):
        raise SyncError("Use one [[docker]] section per Docker source.")
    targets = set()
    for entry in config.get("docker", []):
        section("docker", entry, ("context",), ("vm", "device"))
        if ("vm" in entry) == ("device" in entry):
            raise SyncError("Docker: set exactly one of vm and device per context.")
        key = (entry.get("vm"), entry.get("device"))
        if key in targets:
            raise SyncError("Docker: configure each target only once.")
        targets.add(key)
    for name in ("netbox", "unifi", "proxmox"):
        if name not in config:
            continue
        obj = config[name]
        endpoint(name, obj["url"])
        for key in ("ca_file", "password_file", "token_file"):
            if key in obj:
                obj[key] = path.parent / obj[key]
    try:
        paths = [config[name][key].resolve() for name, key in CREDENTIALS if name in config]
    except (OSError, RuntimeError):
        raise SyncError("Cannot resolve credential paths. Check directories and links.") from None
    if len(set(paths)) != len(paths):
        raise SyncError("Use a separate file for each credential.")
    return config


CREDENTIALS = {
    ("netbox", "token_file"): "NetBox token",
    ("unifi", "password_file"): "UniFi password",
    ("proxmox", "token_file"): "Proxmox token secret",
}


def setup(config):
    for (name, key), label in CREDENTIALS.items():
        if name not in config:
            continue
        path = config[name][key]
        if path.exists() or path.is_symlink():
            secret(path)
            print(f"{label} already exists.")
            continue
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", getpass.GetPassWarning)
                text = getpass.getpass(f"{label}: ")
            if not text.strip() or any(ch in text for ch in "\x00\r\n") or len(text.encode()) > 8191:
                raise SyncError(f"{label}: enter one non-empty line.")
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as file:
                file.write(text + "\n")
        except (getpass.GetPassWarning, EOFError, KeyboardInterrupt):
            raise SyncError("Secure prompt cancelled. Run --setup in a terminal.") from None
        except OSError:
            raise SyncError(f"{label}: file not created. Check path and write permissions.") from None
        print(f"{label} saved.")
