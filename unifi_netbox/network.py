"""Map UniFi Network inventory to NetBox DCIM, IPAM and wireless objects."""

import ipaddress
import re

from .api import SyncError
from .cleanup import cleanup
from .clients import MARKER, host_address, import_clients
from .plan import matches, value
from .policies import import_firewall, import_vpns, is_vpn
from .topology import import_topology

ROLES = {
    "udm": "Gateway",
    "ugw": "Gateway",
    "uxg": "Gateway",
    "usw": "Switch",
    "uap": "Access Point",
    "ups": "UPS",
    "uups": "UPS",
}


def vlan_number(raw):
    if raw in (None, "", 0, "0"):
        return None
    if not str(raw).isdecimal() or not 1 <= int(raw) <= 4094:
        raise SyncError("UniFi: invalid VLAN ID. Check the network settings.")
    return int(raw)


def networks(plan, rows):
    mapping = {}
    vlans = {}
    group = None
    for network in rows:
        key = network["_id"]
        vid = vlan_number(network.get("vlan"))
        if key in mapping or vid in vlans:
            raise SyncError("UniFi: duplicate network or VLAN ID. Check the selected site.")
        mapping[key] = vid
        if vid is None:
            continue
        if group is None:
            group = plan.reference(
                "ipam/vlan-groups",
                {"slug": plan.slug, "scope_type": "dcim.site", "scope_id": plan.site},
                {"name": plan.slug},
            )
        row = plan.managed(
            "ipam/vlans", {"group": group, "vid": vid}, {"name": network["name"]}, {"status": "active"}
        )
        vlans[vid] = row["id"]
    return mapping, vlans


def port_fields(port, mapping, vlans):
    fields = {}
    if isinstance(port.get("enable"), bool):
        fields["enabled"] = port["enable"]
    modes = {"block_all": "access", "auto": "tagged-all", "custom": "tagged"}
    mode = port.get("tagged_vlan_mgmt")
    if mode not in modes or "native_networkconf_id" not in port:
        return fields
    native = port.get("native_networkconf_id")
    excluded = (port.get("excluded_networkconf_ids") or []) if mode == "custom" else []
    if (native and native not in mapping) or any(key not in mapping for key in excluded):
        raise SyncError("UniFi: a port references an unknown network. Check site and read permissions.")
    native_vid = mapping.get(native)
    tagged = []
    if mode == "custom":
        omitted = {mapping[key] for key in excluded} | {native_vid}
        tagged = sorted(ref for vid, ref in vlans.items() if vid not in omitted)
    fields.update(mode=modes[mode], untagged_vlan=vlans.get(native_vid), tagged_vlans=tagged)
    return fields


def wireless(plan, rows, mapping, vlans):
    if not rows:
        return
    group = plan.reference("wireless/wireless-lan-groups", {"slug": plan.slug}, {"name": plan.slug})
    seen = set()
    for row in rows:
        ssid = row["name"]
        if ssid in seen:
            raise SyncError("UniFi: duplicate SSID. Check the site or set wlans = false.")
        seen.add(ssid)
        key = row.get("networkconf_id")
        if key and key not in mapping:
            raise SyncError("UniFi: a wireless LAN references an unknown network. Check site permissions.")
        vid = mapping.get(key)
        if not key and row.get("vlan_enabled"):
            vid = vlan_number(row.get("vlan"))
            if vid not in vlans:
                raise SyncError("UniFi: wireless VLAN missing from network inventory.")
        fields = {"vlan": vlans.get(vid), "scope_type": "dcim.site", "scope_id": plan.site}
        if isinstance(row.get("enabled"), bool):
            fields["status"] = "active" if row["enabled"] else "disabled"
        plan.managed("wireless/wireless-lans", {"group": group, "ssid": ssid}, fields)


def management_ip(plan, device, iface, raw, prefixes, mac):
    ip = ipaddress.ip_address(raw)
    if ip.is_unspecified or ip.is_loopback or ip.is_multicast or ip.is_link_local:
        plan.notes.append(f"Skipping unusable management IP on {device['name']!r}.")
        return
    address = host_address(ip, prefixes)
    path = "ipam/ip-addresses"
    target = {"assigned_object_type": "dcim.interface", "assigned_object_id": iface["id"]}
    current = []
    for row in plan.rows(path):
        if row.get("vrf") is not None:
            continue
        other = ipaddress.ip_interface(row["address"]).ip
        if matches(row, target) and other.version == ip.version:
            current.append(row)
        elif other == ip:
            reservation = MARKER.match(row.get("description", ""))
            if (
                plan.is_managed(row)
                and reservation
                and reservation.groups() == ("DHCP", mac)
                and row.get("assigned_object_id") is None
                and value(row.get("status")) == "reserved"
            ):
                current.append(row)
                continue
            raise SyncError(
                f"Management IP for {device['name']!r} already in use. Check NetBox assignments."
            )
    if len(current) > 1:
        raise SyncError(f"Multiple management addresses for {device['name']!r}. Check the interface.")
    primary = f"primary_ip{ip.version}"
    if value(device.get(primary)) not in (None, current[0]["id"] if current else None):
        raise SyncError(f"Different primary IP for {device['name']!r}. Check the assignment.")
    if current:
        obj = current[0]
        plan.update(path, obj, {"address": address, **target})
    else:
        obj = plan.managed(path, {"address": address, "vrf": None}, target, {"status": "active"})
    plan.update("dcim/devices", device, {primary: obj["id"]})


def hardware(plan, devices, mapping, vlans, prefixes, manage_ips):
    if not devices:
        raise SyncError("UniFi: no adopted devices. Check site and read permissions.")
    manufacturer = plan.reference("dcim/manufacturers", {"slug": "ubiquiti"}, {"name": "Ubiquiti"})
    names, serials, macs = set(), set(), set()
    client_role = plan.find("dcim/device-roles", slug="unifi-client")
    for source in devices:
        model = source["model"]
        mac = source["mac"].upper()
        if not re.fullmatch(r"[0-9A-F]{2}(:[0-9A-F]{2}){5}", mac):
            raise SyncError("UniFi: invalid device MAC address.")
        name = source.get("name") or f"{model}-{mac.replace(':', '')}"
        if not name.isprintable() or not name.strip() or len(name) > 64:
            raise SyncError("UniFi: use a printable device name of 1–64 characters.")
        serial = source.get("serial")
        if name in names or (serial and serial in serials) or mac in macs:
            raise SyncError("UniFi: duplicate name, serial number or MAC address. Check the device list.")
        names.add(name)
        serials.add(serial)
        macs.add(mac)
        slug = re.sub("[^a-z0-9]+", "-", model.lower()).strip("-")
        if not slug:
            raise SyncError("UniFi: missing model code.")
        device_type = plan.reference(
            "dcim/device-types",
            {"manufacturer": manufacturer, "model": model},
            {},
            {"slug": "unifi-" + slug, "u_height": 0},
        )
        role_name = ROLES.get(source.get("type"), "Network Device")
        role = plan.reference(
            "dcim/device-roles",
            {"slug": "unifi-" + role_name.lower().replace(" ", "-")},
            {"name": "UniFi " + role_name},
            {"color": "607d8b"},
        )
        fields = {"role": role, "device_type": device_type, "name": name}
        if serial:
            fields["serial"] = serial
        if source.get("version"):
            fields["description"] = f"UniFi {model}, Firmware {source['version']}"[:200]
        key = {"site": plan.site, "name": name}
        existing = plan.find("dcim/devices", **key)
        if existing and client_role and value(existing.get("role")) == client_role["id"]:
            raise SyncError(f"Device name {name!r} belongs to a network client. Check the UniFi name.")
        if serial:
            identity = {"site": plan.site, "serial": serial}
            by_serial = plan.find("dcim/devices", **identity)
            if existing and existing.get("serial") not in (serial, "", None):
                raise SyncError(f"Serial number mismatch for {name!r}. Check for replaced hardware.")
            if by_serial:
                if existing and by_serial["id"] != existing["id"]:
                    raise SyncError(f"Another device already uses the name {name!r}.")
                key = identity
        known = plan.find("dcim/mac-addresses", mac_address=mac)
        if known and known.get("assigned_object_type") == "dcim.interface":
            owner = plan.find("dcim/interfaces", id=known.get("assigned_object_id"), name="Mgmt")
            if owner:
                current = plan.find("dcim/devices", id=value(owner.get("device")), site=plan.site)
                if current:
                    if existing and existing["id"] != current["id"]:
                        raise SyncError(
                            f"UniFi: name and management MAC point to different devices for {name!r}."
                        )
                    if serial and (
                        current.get("serial") not in (None, "", serial)
                        or (by_serial and by_serial["id"] != current["id"])
                    ):
                        raise SyncError(
                            f"UniFi: verify the serial number and MAC of {name!r} before replacing hardware."
                        )
                    key = {"id": current["id"]}
        if device_type > 0 and not plan.find("dcim/devices", **key):
            # NetBox creates components from the device type during the device POST.
            names_to_create = {"Mgmt"} | {
                f"Port {p['port_idx']}"
                for p in source.get("port_table") or []
                if p.get("port_idx") is not None
            }
            for template in plan.rows("dcim/interface-templates"):
                if (
                    value(template.get("device_type")) == device_type
                    and template["name"] in names_to_create
                ):
                    raise SyncError(
                        f"NetBox would create {template['name']!r} on {name!r} from a template. "
                        "Resolve the device type's interface names before importing."
                    )
        device = plan.managed("dcim/devices", key, fields, {"status": "active"})
        plan.observed_devices.add(device["id"])
        iface = plan.managed(
            "dcim/interfaces",
            {"device": device["id"], "name": "Mgmt"},
            {},
            {"type": "virtual", "mgmt_only": True},
        )
        target = {"assigned_object_type": "dcim.interface", "assigned_object_id": iface["id"]}
        if known and not matches(known, target):
            raise SyncError(f"MAC already assigned elsewhere for {name!r}. Check the interface.")
        if value(iface.get("primary_mac_address")) not in (None, known["id"] if known else None):
            raise SyncError(f"Different primary MAC for {name!r}. Check for replaced hardware.")
        obj = plan.managed("dcim/mac-addresses", {"mac_address": mac}, target)
        plan.update("dcim/interfaces", iface, {"primary_mac_address": obj["id"]})
        if manage_ips and source.get("ip"):
            management_ip(plan, device, iface, source["ip"], prefixes, mac)
        indices = set()
        for port in source.get("port_table") or []:
            idx = port.get("port_idx")
            if idx is None:
                continue
            if type(idx) is not int or idx < 0 or idx in indices:
                raise SyncError(f"Invalid or duplicate port index for {name!r}.")
            indices.add(idx)
            plan.managed(
                "dcim/interfaces",
                {"device": device["id"], "name": f"Port {idx}"},
                port_fields(port, mapping, vlans),
                {"type": "other"},
            )


def local_prefixes(plan, rows, mapping, vlans, enabled):
    result = set()
    for row in rows:
        if row.get("purpose") == "wan" or is_vpn(row):
            continue
        for key in ("ip_subnet", "ipv6_subnet"):
            if not row.get(key):
                continue
            network = ipaddress.ip_network(row[key], strict=False)
            if network.prefixlen == 0 or network in result:
                raise SyncError("Duplicate or default local subnet. Check the selected UniFi site.")
            result.add(network)
            if not enabled:
                continue
            fields = {"vlan": vlans.get(mapping[row["_id"]]), "description": row["name"][:200]}
            scope = {"scope_type": "dcim.site", "scope_id": plan.site}
            keys = {"prefix": str(network), "vrf": None}
            existing = plan.find("ipam/prefixes", **keys)
            if existing and not matches(existing, scope):
                raise SyncError(f"Global prefix {network} has another scope. Check IPAM.")
            plan.managed("ipam/prefixes", {**keys, **scope}, fields, {"status": "active"})
    return list(result)


def import_unifi(plan, source, options):
    rows = source.networks()
    mapping, vlans = networks(plan, rows)
    prefixes = []
    if any(options.get(key, True) for key in ("prefixes", "management_ips", "clients", "dhcp")):
        prefixes = local_prefixes(plan, rows, mapping, vlans, options.get("prefixes", True))
    devices = source.devices()
    hardware(plan, devices, mapping, vlans, prefixes, options.get("management_ips", True))
    import_topology(plan, devices, options)
    if options.get("wlans", True):
        wireless(plan, source.wlans(), mapping, vlans)
    import_clients(plan, source, options, prefixes, devices)
    if options.get("firewall", True):
        import_firewall(plan, source, options.get("firewall_api", "auto"))
    if options.get("vpn", True):
        import_vpns(plan, rows)
    cleanup(plan, options)
