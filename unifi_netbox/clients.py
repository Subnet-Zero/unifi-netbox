"""Model connected clients and fixed DHCP mappings without assuming a lease lifetime."""

import ipaddress
import re

from .api import SyncError
from .plan import matches, value

ADDRESSES = "ipam/ip-addresses"
CLIENTS = "dcim/devices"
MAC = r"[0-9A-F]{2}(?::[0-9A-F]{2}){5}"
MARKER = re.compile(rf"^UniFi (DHCP|client) ({MAC})(?: |$)")


def client_mac(row):
    mac = row["mac"].upper()
    if not re.fullmatch(MAC, mac):
        raise SyncError("Invalid client MAC address. Check the UniFi client and DHCP records.")
    return mac


def client_type(plan):
    vendor = plan.reference(
        "dcim/manufacturers", {"slug": "unifi-unspecified"}, {"name": "Unspecified (UniFi)"}
    )
    kind = plan.reference(
        "dcim/device-types",
        {"manufacturer": vendor, "model": "Network client"},
        {},
        {"slug": "unifi-client", "u_height": 0},
    )
    role = plan.reference(
        "dcim/device-roles", {"slug": "unifi-client"}, {"name": "UniFi Client"}, {"color": "78909c"}
    )
    if kind > 0 and plan.find("dcim/interface-templates", device_type=kind, name="Client"):
        raise SyncError("Remove the Client interface template from the generic client device type.")
    return {"role": role, "device_type": kind}


def label(row):
    return str(row.get("name") or row.get("hostname") or "").strip()


def record_client(plan, row, mac, defaults, devices):
    name = "client-" + mac.replace(":", "").lower()
    existing = plan.find(CLIENTS, name=name, site=plan.site)
    if existing and value(existing.get("role")) != defaults["role"]:
        raise SyncError(f"Device name {name!r} belongs to a different role. Check the client name.")
    parts = [label(row)]
    if row.get("is_wired") is True:
        switch = devices.get(str(row.get("sw_mac")).upper(), "wired")
        parts.append(f"{switch} port {row['sw_port']}" if row.get("sw_port") is not None else switch)
    elif row.get("ap_mac") or row.get("essid"):
        parts.extend([devices.get(str(row.get("ap_mac")).upper(), "Wi-Fi"), row.get("essid")])
    fields = {**defaults, "description": " / ".join(p for p in parts if p)[:200]}
    device = plan.managed(CLIENTS, {"name": name, "site": plan.site}, fields, {"status": "active"})
    plan.observed_devices.add(device["id"])
    iface = plan.managed(
        "dcim/interfaces", {"device": device["id"], "name": "Client"}, {}, {"type": "other"}
    )
    target = {"assigned_object_type": "dcim.interface", "assigned_object_id": iface["id"]}
    current = plan.find("dcim/mac-addresses", mac_address=mac)
    if current and not matches(current, target):
        raise SyncError(f"Client MAC {mac} already assigned elsewhere. Check NetBox.")
    if value(iface.get("primary_mac_address")) not in (None, current["id"] if current else None):
        raise SyncError(f"Client {name} has a different primary MAC. Check NetBox.")
    obj = plan.managed("dcim/mac-addresses", {"mac_address": mac}, target)
    plan.update("dcim/interfaces", iface, {"primary_mac_address": obj["id"]})
    return iface["id"]


def addresses(row):
    for field in ("ip", "ipv6", "ipv6_addresses"):
        raw = row.get(field)
        for text in raw if isinstance(raw, list) else [raw]:
            if text:
                if not isinstance(text, str) or "%" in text:
                    raise SyncError("Invalid UniFi client address. Check the connected client list.")
                ip = ipaddress.ip_address(text)
                if not (ip.is_link_local or ip.is_loopback or ip.is_multicast or ip.is_unspecified):
                    yield ip


def host_address(ip, prefixes):
    network = max(
        (network for network in prefixes if ip in network), key=lambda p: p.prefixlen, default=None
    )
    if network is None:
        return f"{ip}/{ip.max_prefixlen}"
    if network.prefixlen < ip.max_prefixlen - 1 and (
        ip == network.network_address or (ip.version == 4 and ip == network.broadcast_address)
    ):
        raise SyncError(f"{ip} is not a host address in {network}. Check the UniFi subnet and address.")
    return f"{ip}/{network.prefixlen}"


def sync_addresses(plan, records, attached, prefixes, live, dhcp, disputed):
    # Index by host address rather than mask. Reuse an old lease when DHCP moves it to another client.
    existing = {}
    for item in plan.rows(ADDRESSES):
        if item.get("vrf") is None:
            ip = ipaddress.ip_interface(item["address"]).ip
            existing.setdefault(ip, []).append(item)
    client_ids = {
        row["id"]
        for row in plan.rows(CLIENTS)
        if value(row.get("site")) == plan.site
        and plan.is_managed(row)
        and (row.get("name") or "").startswith("client-")
    }
    ports = {
        row["id"]
        for row in plan.rows("dcim/interfaces")
        if row["name"] == "Client" and value(row["device"]) in client_ids and plan.is_managed(row)
    }
    for ip, (mac, desc, fixed) in records.items():
        current = existing.get(ip, [])
        if len(current) > 1:
            raise SyncError(f"Multiple global address records for {ip}. Check IPAM.")
        iface = attached.get(mac)
        address = host_address(ip, prefixes)
        kind = "DHCP" if fixed else "client"
        fields = {
            "status": "reserved" if fixed else "active",
            "description": f"UniFi {kind} {mac} {desc}".strip()[:200],
        }
        if iface is not None:
            fields.update(assigned_object_type="dcim.interface", assigned_object_id=iface)
        if current:
            item = current[0]
            prev = MARKER.match(item.get("description", ""))
            old_port = item.get("assigned_object_id")
            if (
                not prev
                or not plan.is_managed(item)
                or (
                    old_port is not None
                    and (item.get("assigned_object_type") != "dcim.interface" or old_port not in ports)
                )
            ):
                raise SyncError(f"Client IP {ip} is in use. Check IPAM assignments.")
            if prev[1] == "DHCP" and not dhcp:
                if prev[2] != mac:
                    raise SyncError(f"Client IP {ip} is reserved for another MAC. Check DHCP.")
                fields = {k: v for k, v in fields.items() if k.startswith("assigned_")}
            if prev[2] != mac and old_port and iface is None:
                if not live:
                    raise SyncError(
                        f"DHCP address {ip} belongs to another client. Enable clients to reconcile."
                    )
                fields.update(assigned_object_type=None, assigned_object_id=None)
            if (
                old_port
                and old_port != fields.get("assigned_object_id", old_port)
                and any(
                    value(d.get("primary_ip" + str(ip.version))) == item["id"]
                    or value(d.get("oob_ip")) == item["id"]
                    for d in plan.rows(CLIENTS)
                )
            ):
                raise SyncError(f"Client IP {ip} is a primary address in NetBox. Check IPAM.")
            plan.update(ADDRESSES, item, {"address": address, **fields})
        else:
            plan.managed(ADDRESSES, {"address": address, "vrf": None}, fields)
    # Keep replaced addresses for history and mark them deprecated.
    observed = {(mac, ip.version, fixed) for ip, (mac, _, fixed) in records.items()}
    for ip, items in existing.items():
        if ip in records or ip in disputed:
            continue
        for item in items:
            marker = MARKER.match(item.get("description", ""))
            if not marker or not plan.is_managed(item):
                continue
            fixed = marker[1] == "DHCP"
            if (marker[2], ip.version, fixed) not in observed:
                continue
            if item.get("assigned_object_id") and (
                item.get("assigned_object_type") != "dcim.interface"
                or item["assigned_object_id"] not in ports
            ):
                continue
            plan.update(ADDRESSES, item, {"status": "deprecated"})


def import_clients(plan, source, options, prefixes, devices):
    live, dhcp = options.get("clients", True), options.get("dhcp", True)
    if not live and not dhcp:
        return
    inventory = {row["mac"].upper(): row.get("name") or row["model"] for row in devices}
    attached, records, labels = {}, {}, {}
    defaults = None
    for row in source.clients() if live else []:
        mac = client_mac(row)
        if mac in inventory:
            continue
        if mac in attached:
            raise SyncError(f"Duplicate connected client {mac}. Check UniFi.")
        if defaults is None:
            defaults = client_type(plan)
        attached[mac] = record_client(plan, row, mac, defaults, inventory)
        labels[mac] = label(row)
        for ip in addresses(row):
            if ip in records and records[ip][0] != mac:
                raise SyncError(f"Two UniFi clients report {ip}. Check DHCP and client addresses.")
            records[ip] = (mac, labels[mac], False)
    management = {}
    if dhcp and options.get("management_ips", True):
        for device in devices:
            if device.get("ip"):
                management[device["mac"].upper()] = ipaddress.ip_address(device["ip"])
    disputed = set()
    for row in source.reservations() if dhcp else []:
        mac = client_mac(row)
        ip = ipaddress.ip_address(row["fixed_ip"])
        if ip.is_unspecified or ip.is_link_local or ip.is_multicast or ip.is_loopback:
            raise SyncError("Invalid DHCP reservation. Check fixed addresses in UniFi.")
        if ip in disputed:
            continue
        if ip in records and records[ip][0] != mac:
            if options.get("dhcp_conflicts") != "skip" or ip in management.values():
                raise SyncError(
                    f"Conflicting DHCP reservation for {ip}. Check the MAC assignments. "
                    'Use dhcp_conflicts = "skip" to omit disputed client addresses.'
                )
            # Neither a lease nor a reservation proves ownership. Keep existing IPAM data intact.
            disputed.add(ip)
            del records[ip]
            plan.notes.append(f"Skipping disputed DHCP address {ip}. Check MAC assignments in UniFi.")
            continue
        records[ip] = (mac, label(row) or labels.get(mac, ""), True)
    if management:
        sync_management_reservations(plan, management, records)
    if records:
        sync_addresses(plan, records, attached, prefixes, live, dhcp, disputed)


def sync_management_reservations(plan, management, records):
    # A fixed management address is one IPAM object, still assigned to the management interface.
    by_ip = {ip: mac for mac, ip in management.items()}
    for item in plan.rows(ADDRESSES):
        if item.get("vrf") is not None or not plan.is_managed(item):
            continue
        ip = ipaddress.ip_interface(item["address"]).ip
        mac = by_ip.get(ip)
        if not mac:
            continue
        record = records.get(ip)
        if record and record[0] != mac:
            raise SyncError(f"Client or reservation conflicts with management IP {ip}. Check DHCP.")
        text = item.get("description") or ""
        if record:
            records.pop(ip)
            fields = {"status": "reserved"}
            if not text or MARKER.match(text):
                fields["description"] = f"UniFi DHCP {mac}"
            else:
                raise SyncError(f"Management IP {ip} has a manual description. Check the DHCP mapping.")
            plan.update(ADDRESSES, item, fields)
        elif text == f"UniFi DHCP {mac}":
            plan.update(ADDRESSES, item, {"description": "", "status": "active"})
