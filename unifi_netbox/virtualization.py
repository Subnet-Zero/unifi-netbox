"""Optional inventory for virtual machines, LXC guests and published services."""

import re

from .api import SyncError


def import_proxmox(plan, source, options):
    kind = plan.reference("virtualization/cluster-types", {"slug": "proxmox-ve"}, {"name": "Proxmox VE"})
    cluster = plan.reference(
        "virtualization/clusters",
        {"name": options["cluster"], "scope_type": "dcim.site", "scope_id": plan.site},
        {"type": kind},
    )
    names, ids = set(), set()
    for node in options["nodes"]:
        for guest in source.guests(node):
            vmid = guest["vmid"]
            if not str(vmid).isdecimal():
                raise SyncError("Proxmox: invalid VMID.")
            name = guest.get("name") or f"vm-{vmid}"
            serial = f"PVE-{vmid}"
            if name in names or serial in ids:
                raise SyncError("Proxmox: duplicate guest name or VMID. Check the cluster.")
            names.add(name)
            ids.add(serial)
            fields = {"name": name, "site": plan.site, "description": f"Proxmox {node}, VMID {vmid}"}
            if guest.get("status") in ("running", "stopped", "paused", "suspended"):
                fields["status"] = {"running": "active", "stopped": "offline"}.get(
                    guest["status"], "paused"
                )
            for key, field, unit in (
                ("cpus", "vcpus", 1),
                ("maxmem", "memory", options.get("ram_base", 1000) ** 2),
                ("maxdisk", "disk", options.get("disk_base", 1000) ** 2),
            ):
                if guest.get(key) is not None:
                    size = int(guest[key])
                    if size < 0:
                        raise SyncError("Proxmox: negative resource value. Check the guest.")
                    fields[field] = (size + unit // 2) // unit
            path = "virtualization/virtual-machines"
            existing = plan.find(path, name=name, cluster=cluster)
            if existing and existing.get("serial") != serial:
                raise SyncError(f"VM {name!r} already exists with a different ID. Check the cluster.")
            identity = {"cluster": cluster, "serial": serial}
            current = plan.find(path, **identity)
            if current and current.get("virtual_disk_count"):
                # When virtual disks exist, NetBox calculates this total itself.
                fields.pop("disk", None)
            plan.managed(path, identity, fields)
    if not names:
        raise SyncError("Proxmox: no guests found. Check nodes and read permissions.")


def port_mappings(ports):
    """The left side of a Docker port mapping contains published host ports."""
    published = set()
    for part in ports.split(","):
        if "->" not in part:
            continue
        left, right = part.strip().split("->", 1)
        host = left.rsplit(":", 1)[-1]
        match = re.fullmatch(r"(\d+)(?:-(\d+))?", host)
        protocol = right.rsplit("/", 1)[-1]
        if not match or protocol not in ("tcp", "udp", "sctp"):
            raise SyncError("Docker: cannot parse published ports. Check docker ps output.")
        start = int(match[1])
        end = int(match[2] or start)
        if not 1 <= start <= end <= 65535:
            raise SyncError("Docker: invalid port range. Check host port mappings.")
        published.update(f"{protocol}/{p}" for p in range(start, end + 1))
    return sorted(published)


def import_docker(plan, rows, options):
    if "vm" in options:
        path, kind, name = "virtualization/virtual-machines", "virtualization.virtualmachine", options["vm"]
    else:
        path, kind, name = "dcim/devices", "dcim.device", options["device"]
    parent = plan.find(path, name=name, site=plan.site)
    if parent is None:
        raise SyncError(f"Docker: target {name!r} missing at this site. Check the NetBox VM or device.")
    for row in rows:
        ports = port_mappings(row.get("Ports", ""))
        if not ports:
            plan.notes.append(f"Docker {row['Names']!r} skipped because it has no published ports.")
            continue
        keys = {"parent_object_type": kind, "parent_object_id": parent["id"], "name": row["Names"]}
        plan.managed(
            "ipam/services", keys, {"port_mappings": ports, "description": row.get("Image", "")[:200]}
        )
