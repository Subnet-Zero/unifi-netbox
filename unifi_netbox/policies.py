"""Read-only firewall inventories and configured VPN tunnels."""

import ipaddress
import re

from .api import SyncError

# Use positive field lists. Controller records can also hold credentials or full VPN configurations.
RULE = [
    "_id",
    "name",
    "action",
    "enabled",
    "ruleset",
    "rule_index",
    "index",
    "logging",
    "protocol",
    "protocol_v6",
    "protocol_match_excepted",
    "ip_version",
    "ipsec",
    "match_ip_sec",
    "match_ip_sec_type",
    "match_opposite_protocol",
    "predefined",
    "create_allow_respond",
    "src_address",
    "src_address_ipv6",
    "src_mac_address",
    "src_port",
    "src_firewallgroup_ids",
    "src_networkconf_id",
    "src_networkconf_type",
    "dst_address",
    "dst_address_ipv6",
    "dst_port",
    "dst_firewallgroup_ids",
    "dst_networkconf_id",
    "dst_networkconf_type",
    "state_established",
    "state_invalid",
    "state_new",
    "state_related",
    "connection_state_type",
    "connection_states",
    "icmp_typename",
    "icmpv6_typename",
]
ENDPOINT = [
    "zone_id",
    "matching_target",
    "matching_target_type",
    "network_ids",
    "ip_group_id",
    "ips",
    "port",
    "port_group_id",
    "port_matching_type",
    "match_opposite_ips",
    "match_opposite_networks",
    "match_opposite_ports",
    "client_macs",
    "mac",
    "macs",
    "match_mac",
    "app_category_ids",
    "app_ids",
    "regions",
    "web_domains",
]
SCHEDULE = [
    "mode",
    "repeat_on_days",
    "date",
    "date_start",
    "date_end",
    "time_all_day",
    "time_range_start",
    "time_range_end",
]


def select_fields(row, keys):
    result = {}
    for key in keys:
        v = row.get(key)
        if v is None:
            continue
        if not all(type(item) in (str, bool, int) for item in (v if isinstance(v, list) else [v])):
            raise SyncError("Unexpected UniFi policy field. Check the controller version.")
        result[key] = v
    return result


def import_firewall(plan, source, mode):
    snapshot = {}
    for family, rows in source.firewall(mode).items():
        rules = []
        for row in rows:
            rule = select_fields(row, RULE)
            if not rule.get("action"):
                raise SyncError("UniFi firewall rule has no action. Check the API and read permissions.")
            for key, fields in (("source", ENDPOINT), ("destination", ENDPOINT), ("schedule", SCHEDULE)):
                if row.get(key):
                    rule[key] = select_fields(row[key], fields)
            rules.append(rule)
        # Preserve controller order for rules without an explicit priority.
        snapshot[family] = rules
    if mode == "auto" and len(snapshot) == 1:
        plan.notes.append(f"UniFi reports only the {next(iter(snapshot))} firewall API.")
    plan.firewall_snapshot(snapshot)


def is_vpn(row):
    return row.get("purpose") in {"vpn-client", "vpn-server", "site-vpn", "remote-user-vpn"} or bool(
        row.get("vpn_type")
    )


def import_vpns(plan, networks):
    seen = set()
    for row in networks:
        if not is_vpn(row):
            continue
        kind = (row.get("vpn_type") or "").lower()
        if kind == "uid-server":
            kind = row.get("uid_vpn_type", "")
        encapsulation = {
            "ipsec": "ipsec-tunnel",
            "wireguard": "wireguard",
            "openvpn": "openvpn",
            "pptp": "pptp",
            "l2tp": "l2tp",
            "gre": "gre",
        }.get(kind.partition("-")[0])
        if not encapsulation:
            plan.notes.append(f"Skipping VPN {row.get('name')!r}: no supported tunnel type reported.")
            continue
        key = str(row["_id"])
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", key):
            raise SyncError("UniFi VPN has an invalid network ID.")
        # Controller IDs survive a rename. Keep the readable label and endpoint in the description.
        name = f"{plan.slug}/{key}"
        if len(name) > 100 or name in seen:
            raise SyncError("VPN name collision or too long. Check site slug and network IDs.")
        seen.add(name)
        parts = [row["name"], kind]
        peer = (
            row.get("ipsec_peer_ip")
            or row.get("wireguard_client_peer_ip")
            or row.get("openvpn_remote_host")
        )
        if peer and re.fullmatch(r"[a-zA-Z0-9.:-]+", peer):
            parts.append(f"peer {peer}")
        for subnet in row.get("remote_vpn_subnets") or row.get("remote_site_subnets") or []:
            parts.append(str(ipaddress.ip_network(subnet, strict=False)))
        # A configured tunnel is not proof of connectivity.
        status = "disabled" if row.get("enabled") is False else "planned"
        if status != "disabled" and row.get("connected") is True:
            status = "active"
        fields = {"status": status, "encapsulation": encapsulation, "description": " / ".join(parts)[:200]}
        plan.managed("vpn/tunnels", {"name": name}, fields)
