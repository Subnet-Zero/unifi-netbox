"""Command line interface."""

import argparse
import sys

if sys.version_info < (3, 11) or sys.platform == "win32":
    sys.exit("Use Python 3.11 or later on Linux, macOS or WSL.")

from . import __version__
from .api import NetBox, SyncError, endpoint, secret
from .config import initialize, load, setup
from .network import import_unifi
from .plan import Plan
from .sources import ProxmoxClient, UniFiClient, docker_containers
from .virtualization import import_docker, import_proxmox


def sync(config, apply=False):
    nb = config["netbox"]
    client = NetBox(nb["url"], secret(nb["token_file"]), nb.get("ca_file"), write=apply)
    plan = Plan(client, nb["site"], nb["site_slug"])
    uc = config["unifi"]
    source = UniFiClient(
        uc["url"],
        uc["username"],
        secret(uc["password_file"]),
        uc.get("site", "default"),
        uc.get("ca_file"),
        controller=uc.get("controller", "unifi-os"),
    )
    import_unifi(plan, source, uc)
    if "proxmox" in config:
        pve = config["proxmox"]
        proxmox = ProxmoxClient(pve["url"], pve["token_id"], secret(pve["token_file"]), pve.get("ca_file"))
        import_proxmox(plan, proxmox, pve)
    for docker in config.get("docker", []):
        import_docker(plan, docker_containers(context=docker["context"]), docker)
    plan.run(apply)


class Parser(argparse.ArgumentParser):
    def error(self, message):
        # Unrecognized arguments can contain passwords. Do not echo them.
        self.exit(2, "Invalid arguments. See --help. Use --setup for credentials.\n")


def main(argv=None):
    parser = Parser(
        prog="unifi-netbox", description="Sync UniFi Network inventory to NetBox.", allow_abbrev=False
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument(
        "--config",
        default="config.toml",
        metavar="FILE",
        help="TOML configuration file (default: ./config.toml)",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--demo", action="store_true", help="preview a sample site offline")
    mode.add_argument(
        "--init", action="store_true", help="create an example configuration without overwriting files"
    )
    mode.add_argument(
        "--setup", action="store_true", help="prompt for missing credentials without echoing them"
    )
    mode.add_argument("--dry-run", action="store_true", help="read inventory and preview changes (default)")
    mode.add_argument("--apply", action="store_true", help="write the planned changes to NetBox")
    args = parser.parse_args(argv)
    try:
        if args.demo:
            from .demo import preview

            preview()
        elif args.init:
            initialize(args.config)
        else:
            config = load(args.config)
            for name in ("netbox", "unifi", "proxmox"):
                if name in config and endpoint(name, config[name]["url"]).hostname in (
                    "netbox.example.org",
                    "console.example.org",
                    "pve.example.org",
                ):
                    raise SyncError(f"Replace the {name} example URL in {args.config} before continuing.")
            if args.setup:
                setup(config)
            else:
                sync(config, args.apply)
    except SyncError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except (ValueError, KeyError, TypeError, AttributeError, ArithmeticError):
        print("Error: unexpected data. Check API versions and required fields.", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Interrupted. Run a dry run to check for partial changes.", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
