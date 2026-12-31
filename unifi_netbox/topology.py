"""Import reported physical UniFi links and port measurements."""

import re
from collections import Counter
from decimal import Decimal

from .api import SyncError
from .plan import value

POE_SEGMENT = re.compile(r"\[UniFi PoE: [0-9]+(?:\.[0-9]+)? W\]")


def _number(raw):
    # Limit the size and precision before formatting untrusted controller values.
    if re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,12})?", str(raw)):
        return Decimal(str(raw))
    return None


def _metrics(plan, device, interface, port, options):
    fields = {}
    speed = _number(port.get("speed")) if options.get("port_speeds", True) else None
    if port.get("up") is not False and speed and speed * 1000 == int(speed * 1000):
        fields["speed"] = int(speed * 1000)

    power = _number(port.get("poe_power")) if options.get("poe", True) else None
    if power is not None:
        text = interface.get("description") or ""
        segment = f"[UniFi PoE: {power.normalize():f} W]"
        updated = None
        if "[UniFi PoE:" not in text:
            updated = f"{text} {segment}" if text else segment
        elif text.count("[UniFi PoE:") == 1 and POE_SEGMENT.search(text):
            updated = POE_SEGMENT.sub(segment, text)
        if updated is not None and len(updated) <= 200:
            fields["description"] = updated
        else:
            plan.notes.append(
                f"Skipping PoE on {device['name']} {interface['name']}. "
                "Check the UniFi PoE marker and the 200-character description limit."
            )
    if fields:
        if "description" in fields and fields["description"] != interface.get("description"):
            plan.notes.append(f"{device['name']} {interface['name']}: {segment}")
        plan.update("dcim/interfaces", interface, fields)


def _index(raw):
    if re.fullmatch(r"[0-9]{1,9}", str(raw)):
        return int(raw)
    return None


def _local_port(source, uplink):
    ports = source.get("port_table") or []
    marked = [p.get("port_idx") for p in ports if p.get("is_uplink") is True]
    idx = _index(uplink.get("port_idx"))
    if uplink.get("port_idx") is not None and idx is None:
        return None
    if idx is None and len(marked) == 1:
        idx = marked[0]
    if marked and marked != [idx]:
        return None
    if not ports and source.get("type") != "uap":
        return None
    if idx is not None:
        return f"Port {idx}"
    # APs without a port table can report their physical Ethernet interface by name.
    name = uplink.get("name")
    if not ports and re.fullmatch(r"eth[0-9]{1,9}", str(name)):
        return name
    return None


def _cables(plan):
    occupied = set()
    existing = set()
    for cable in plan.rows("dcim/cables"):
        a = cable.get("a_terminations") or []
        b = cable.get("b_terminations") or []
        ends = [
            end.get("object_id") or value(end.get("object"))
            for end in a + b
            if end.get("object_type") == "dcim.interface"
        ]
        occupied.update(ends)
        if len(a) == len(b) == 1 and len(ends) == 2:
            existing.add(frozenset(ends))
    return occupied, existing


def _unavailable(interface, occupied):
    kind = value(interface.get("type")) or ""
    return (
        interface["id"] in occupied
        or interface.get("cable") is not None
        or interface.get("_occupied")
        or interface.get("mark_connected")
        or interface.get("wireless_link")
        or kind in ("virtual", "lag", "bridge", "channel", "other-wireless")
        or kind in ("gsm", "cdma", "lte", "4g", "5g")
        or kind.startswith("ieee802.")
    )


def _contradicts_downlink(parent, mac, port):
    for row in parent.get("downlink_table") or []:
        if not isinstance(row, dict):
            continue
        peer = str(row.get("mac") or "").upper()
        idx = _index(row.get("port_idx"))
        if peer and idx is not None and (peer == mac) != (idx == port):
            return True
    return False


def _links(plan, sources, devices, ports, options):
    links = {}
    claims = Counter()
    for mac, source in sources.items():
        uplink = source.get("uplink")
        if not isinstance(uplink, dict) or uplink.get("type") not in ("wire", "wired"):
            continue
        parent = str(uplink.get("uplink_mac")).upper()
        if parent == mac or parent not in devices or uplink.get("up") is False:
            continue
        remote = _index(uplink.get("uplink_remote_port"))
        local = _local_port(source, uplink)
        a = (parent, f"Port {remote}")
        b = (mac, local)
        if a not in ports:
            plan.notes.append(f"Skipping cable for {devices[mac]['name']}. Check the upstream port.")
            continue
        claims[a] += 1
        if _contradicts_downlink(sources[parent], mac, remote):
            plan.notes.append(f"Skipping cable for {devices[mac]['name']}. Check conflicting downlinks.")
            continue
        if not local or (b not in ports and source.get("port_table")):
            plan.notes.append(f"Skipping cable for {devices[mac]['name']}. Check the local uplink port.")
            continue
        claims[b] += 1
        links[a, b] = uplink

    if not links:
        return
    occupied, existing = _cables(plan)
    for (a, b), uplink in links.items():
        device = devices[b[0]]
        label = f"{devices[a[0]]['name']} {a[1]} to {device['name']} {b[1]}"
        if claims[a] != 1 or claims[b] != 1:
            plan.notes.append(f"Skipping cable {label}. Multiple uplinks claim a port.")
            continue
        upstream = ports[a]
        downstream = ports.get(b)
        if downstream is None:
            downstream = plan.find("dcim/interfaces", device=device["id"], name=b[1])
            if downstream and not plan.is_managed(downstream):
                plan.notes.append(f"Skipping cable {label}. The local interface is unmanaged.")
                continue
        connected = downstream is not None and frozenset((upstream["id"], downstream["id"])) in existing
        if not connected and any(i and _unavailable(i, occupied) for i in (upstream, downstream)):
            plan.notes.append(f"Skipping cable {label}. Check occupied or nonphysical ports in NetBox.")
            continue
        if downstream is None:
            kind = value(device["device_type"])
            if kind > 0 and plan.find("dcim/interface-templates", device_type=kind, name=b[1]):
                raise SyncError(f"Check the device type template before creating {label}.")
            downstream = plan.managed(
                "dcim/interfaces", {"device": device["id"], "name": b[1]}, {}, {"type": "other"}
            )
        if b not in ports:
            _metrics(plan, device, downstream, uplink, options)
        if connected:
            continue
        # Match by both terminations above. A label is neither required nor unique in NetBox.
        plan._create(
            "dcim/cables",
            {
                "a_terminations": [{"object_type": "dcim.interface", "object_id": upstream["id"]}],
                "b_terminations": [{"object_type": "dcim.interface", "object_id": downstream["id"]}],
                "status": "connected",
                "tags": [plan.tag],
            },
            label=label,
        )


def import_topology(plan, devices, options):
    """Run after hardware() so only current, managed devices and ports can be linked."""
    topology = options.get("topology", True)
    metrics = options.get("poe", True) or options.get("port_speeds", True)
    if not topology and not metrics:
        return
    interfaces = {
        (value(row["device"]), row["name"]): row
        for row in plan.rows("dcim/interfaces")
        if plan.is_managed(row)
    }
    sources, managed, ports = {}, {}, {}
    for source in devices:
        mac = source["mac"].upper()
        name = source.get("name") or f"{source['model']}-{mac.replace(':', '')}"
        device = plan.find("dcim/devices", site=plan.site, name=name)
        if not device or not plan.is_managed(device):
            continue
        sources[mac] = source
        managed[mac] = device
        for port in source.get("port_table") or []:
            if port.get("port_idx") is None:
                continue
            name = f"Port {port['port_idx']}"
            interface = interfaces.get((device["id"], name))
            if not interface:
                continue
            if metrics:
                _metrics(plan, device, interface, port, options)
            if port.get("up") is not False:
                ports[mac, name] = interface
    if topology:
        _links(plan, sources, managed, ports, options)
