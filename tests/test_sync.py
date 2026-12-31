"""End-to-end tests with local HTTPS endpoints and synthetic inventory."""

import contextlib
import io
import json
import os
import shutil
import ssl
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from unifi_netbox.__main__ import main
from unifi_netbox.api import NetBox, SyncError, secret
from unifi_netbox.network import port_fields
from unifi_netbox.virtualization import port_mappings


class Fixture(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, data, status=200, login=False):
        self.send_response(status)
        if login:
            self.send_header("Set-Cookie", "session=test; Path=/; Secure")
        if self.path.startswith("/api/dcim/"):
            self.send_header("API-Version", self.server.nb_version)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(data).encode())

    def route(self):
        target = urlsplit(self.path)
        path = target.path
        service = self.server
        service.calls.append((self.command, path))
        data = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))) or b"null")
        if path in ("/api/auth/login", "/api/login"):
            if data != {"username": "inventory", "password": "unifi-test"}:
                return self.send({"error": "Login"}, 401)
            return self.send({}, login=True)
        if path.startswith(("/proxy/network/v2/api/site/campus/", "/v2/api/site/campus/")):
            if self.headers.get("Cookie") != "session=test":
                return self.send({}, 403)
            return self.send(service.network.get("firewall-policies", []), service.policy_status)
        if path.startswith(("/proxy/network/api/s/campus/", "/api/s/campus/")):
            if self.headers.get("Cookie") != "session=test":
                return self.send({}, 403)
            key = path.split("/campus/")[1]
            if key not in service.network:
                return self.send({}, 404)
            return self.send({"data": service.network[key], "meta": service.meta.get(key, {})})
        if path.startswith("/api2/"):
            if self.headers.get("Authorization") != "PVEAPIToken=test@pve!read=pve-test":
                return self.send({}, 403)
            if service.pve_error:
                return self.send({"message": "pve-test"}, 403)
            return self.send({"data": service.guests[path.rsplit("/", 1)[-1]]})
        if self.headers.get("Authorization") != "Bearer netbox-test":
            return self.send({}, 401)
        if service.redirect:
            self.send_response(302)
            self.send_header("Location", "/unexpected")
            self.end_headers()
            return
        if self.command == "GET":
            rows = service.db.get(path, [])
            start = int(parse_qs(target.query)["offset"][0])
            self.send(
                {
                    "results": rows[start : start + 1],
                    "count": len(rows),
                    "next": "https://example.invalid/" if start + 1 < len(rows) else None,
                }
            )
            return
        service.writes.append((self.command, path, data))
        # NetBox serializes foreign keys and choices as nested objects.
        for key in (
            "site",
            "device",
            "group",
            "cluster",
            "manufacturer",
            "role",
            "device_type",
            "primary_ip4",
            "primary_mac_address",
            "vlan",
            "untagged_vlan",
        ):
            if key in data and data[key] is not None:
                data[key] = {"id": data[key]}
        for key in ("mode", "status"):
            if key in data:
                data[key] = {"value": data[key]}
        for key in ("tags", "tagged_vlans", "sites"):
            if key == "tags" and path.startswith("/api/extras/config-contexts/"):
                continue
            if key in data:
                data[key] = [{"id": t} for t in reversed(data[key])]
        if self.command == "POST":
            service.counter += 1
            row = dict(data, id=service.counter)
            service.db.setdefault(path, []).append(row)
            return self.send(row, 201)
        parent, key = path.rstrip("/").rsplit("/", 1)
        row = next(item for item in service.db[parent + "/"] if item["id"] == int(key))
        row.update(data)
        self.send(row)

    do_GET = do_POST = do_PATCH = route


@unittest.skipUnless(shutil.which("openssl"), "HTTPS tests require OpenSSL with -addext")
class Integration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.root = Path(temp.name)
        subprocess.run(
            [
                "openssl",
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-days",
                "1",
                "-subj",
                "/CN=localhost",
                "-addext",
                "subjectAltName=IP:127.0.0.1",
                "-out",
                "ca.pem",
                "-keyout",
                "key.pem",
            ],
            cwd=cls.root,
            capture_output=True,
            check=True,
        )
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(cls.root / "ca.pem", cls.root / "key.pem")
        cls.server = HTTPServer(("127.0.0.1", 0), Fixture)
        cls.server.socket = tls.wrap_socket(cls.server.socket, server_side=True)
        cls.addClassCleanup(cls.server.server_close)
        thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        thread.start()
        cls.addClassCleanup(cls.server.shutdown)
        for key in ["netbox", "unifi", "pve"]:
            file = cls.root / key
            file.write_text(f"{key}-test\n")
            file.chmod(0o600)
        cls.url = f"https://127.0.0.1:{cls.server.server_port}"
        cls.config = cls.root / "config.toml"
        cli = cls.root / "docker"
        cli.write_text("""#!/bin/sh
[ "$1 $2 $3" = "--context fixture ps" ] || exit 1
echo '{"Names":"app","Ports":"[::]:8443->443/tcp, 0.0.0.0:53->53/udp","Image":"web:1"}'
echo '{"Names":"worker","Ports":"9000/tcp"}'
""")
        cli.chmod(0o700)

    def setUp(self):
        s = self.server
        s.db, s.calls, s.writes, s.counter = {}, [], [], 0
        s.nb_version = "4.7"
        s.pve_error = s.redirect = False
        s.meta = {}
        s.policy_status = 200
        s.network = {
            "stat/sta": [],
            "rest/user": [],
            "rest/firewallrule": [],
            "stat/device": [
                {
                    "adopted": True,
                    "name": "edge",
                    "model": "MODEL-X",
                    "type": "usw",
                    "serial": "S123",
                    "mac": "02:00:00:00:00:01",
                    "ip": "192.0.2.3",
                    "port_table": [
                        {
                            "port_idx": 1,
                            "enable": True,
                            "up": False,
                            "native_networkconf_id": "lan",
                            "tagged_vlan_mgmt": "custom",
                            "excluded_networkconf_ids": ["guest"],
                        }
                    ],
                },
                {"adopted": False, "name": "ignore"},
            ],
            "rest/networkconf": [
                {"name": "LAN", "_id": "lan", "vlan": "10", "ip_subnet": "192.0.2.1/24"},
                {"name": "Guest", "_id": "guest", "vlan": 20},
                {"name": "Lab", "_id": "lab", "vlan": 30},
            ],
            "rest/wlanconf": [
                {"name": "Test", "networkconf_id": "guest", "enabled": False, "x_passphrase": "wifi-test"}
            ],
        }
        s.guests = {
            "qemu": [
                {
                    "name": "apps",
                    "vmid": 101,
                    "cpus": 2,
                    "maxmem": 2**30,
                    "maxdisk": 2**34,
                    "status": "running",
                }
            ],
            "lxc": [{"name": "tools", "vmid": 102, "status": "stopped"}],
        }
        self.base = f"""
[netbox]
url = "{self.url}"
site = "Test"
site_slug = "test"
token_file = "netbox"
ca_file = "ca.pem"
[unifi]
url = "{self.url}"
site = "campus"
username = "inventory"
password_file = "unifi"
ca_file = "ca.pem"
"""
        self.pve = f"""
[proxmox]
url = "{self.url}"
token_id = "test@pve!read"
token_file = "pve"
cluster = "Test Cluster"
nodes = ["node1"]
ca_file = "ca.pem"
"""
        self.docker = '\n[[docker]]\ncontext = "fixture"\nvm = "apps"\n'
        env = patch.dict(os.environ, {"PATH": str(self.root) + os.pathsep + os.environ["PATH"]})
        env.start()
        self.addCleanup(env.stop)

    def execute(self, *args, extra="", code=0, config=None):
        self.config.write_text((self.base if config is None else config) + extra)
        stream = io.StringIO()
        with contextlib.redirect_stderr(stream), contextlib.redirect_stdout(stream):
            result = main(["--config", str(self.config), *args])
        output = stream.getvalue()
        self.assertEqual(result, code, output)
        for marker in ("unifi-test", "netbox-test", "pve-test", "wifi-test"):
            self.assertNotIn(marker, output + repr(self.server.writes))
        return output

    def test_prefixes_match_local_dual_stack_networks(self):
        networks = self.server.network["rest/networkconf"]
        networks[0]["ipv6_subnet"] = "2001:db8:1::1/64"
        networks.append({"_id": "wan", "name": "ISP", "purpose": "wan", "ip_subnet": "198.51.100.1/24"})
        self.execute("--apply")
        prefixes = self.server.db["/api/ipam/prefixes/"]
        self.assertEqual({p["prefix"] for p in prefixes}, {"192.0.2.0/24", "2001:db8:1::/64"})
        self.assertTrue(all(p["scope_type"] == "dcim.site" for p in prefixes))
        self.assertEqual(prefixes[0]["vlan"], {"id": self.server.db["/api/ipam/vlans/"][0]["id"]})
        self.server.writes.clear()
        self.execute("--apply")
        self.assertFalse(self.server.writes)

    def test_foreign_global_prefix_not_overwritten(self):
        self.server.db["/api/ipam/prefixes/"] = [{"id": 99, "prefix": "192.0.2.0/24", "scope_id": 404}]
        self.execute("--apply", code=1)
        self.assertFalse(self.server.writes)

    def test_dhcp_for_an_adopted_device_stays_on_its_primary_address(self):
        switch = self.server.network["stat/device"][0]
        self.server.network["rest/user"] = [
            {"mac": switch["mac"], "use_fixedip": True, "fixed_ip": switch["ip"]}
        ]
        self.execute("--apply")
        (ip,) = self.server.db["/api/ipam/ip-addresses/"]
        self.assertEqual(ip["status"]["value"], "reserved")
        self.assertEqual(ip["id"], self.server.db["/api/dcim/devices/"][0]["primary_ip4"]["id"])
        self.server.writes.clear()
        self.execute("--apply")
        self.assertFalse(self.server.writes)
        self.server.network["rest/user"].clear()
        self.execute("--apply")
        self.assertEqual(ip["status"]["value"], "active")

    def test_unassigned_reservation_for_a_new_device_becomes_its_management_ip(self):
        switch = self.server.network["stat/device"][0]
        self.server.network["rest/user"] = [
            {"mac": switch["mac"], "use_fixedip": True, "fixed_ip": switch["ip"]}
        ]
        self.execute("--apply", extra="management_ips = false")
        (ip,) = self.server.db["/api/ipam/ip-addresses/"]
        self.assertIsNone(ip.get("assigned_object_id"))
        self.execute("--apply")
        self.assertEqual(ip["id"], self.server.db["/api/dcim/devices/"][0]["primary_ip4"]["id"])

    def test_default_clients_dhcp_and_reuse(self):
        source = self.server.network
        mac = "02:00:00:00:09:01"
        source["stat/sta"] = [{"mac": mac, "hostname": "printer", "ip": "192.0.2.31", "is_wired": True}]
        source["rest/user"] = [
            {"mac": mac, "use_fixedip": True, "fixed_ip": "192.0.2.31"},
            {"mac": "02:00:00:00:09:02", "use_fixedip": True, "fixed_ip": "192.0.2.32"},
            {"mac": "02:00:00:00:09:03", "use_fixedip": False, "fixed_ip": "192.0.2.33"},
        ]
        self.execute("--apply")
        db = self.server.db
        self.assertEqual(len(db["/api/dcim/devices/"]), 2)
        addresses = {row["address"]: row for row in db["/api/ipam/ip-addresses/"]}
        self.assertEqual(set(addresses), {"192.0.2.3/24", "192.0.2.31/24", "192.0.2.32/24"})
        self.assertEqual(addresses["192.0.2.31/24"]["status"]["value"], "reserved")
        self.assertIn("printer", addresses["192.0.2.31/24"]["description"])
        self.assertTrue(addresses["192.0.2.31/24"]["assigned_object_id"])
        self.assertIsNone(addresses["192.0.2.32/24"].get("assigned_object_id"))
        self.server.writes.clear()
        self.execute("--apply")
        self.assertFalse(self.server.writes)

    def test_client_address_does_not_take_over_existing_inventory(self):
        self.server.network["stat/sta"] = [{"mac": "02:00:00:00:09:01", "ip": "192.0.2.31"}]
        self.server.db["/api/ipam/ip-addresses/"] = [{"id": 300, "address": "192.0.2.31/32"}]
        self.execute("--apply", code=1)
        self.assertFalse(self.server.writes)

    def test_security_inventory_is_inactive_and_strips_secrets(self):
        network = self.server.network
        network["rest/firewallrule"] = [
            {"_id": "1", "name": "guest", "action": "drop", "ruleset": "LAN_IN", "x_key": "KEY_PRIVATE"}
        ]
        network["firewall-policies"] = [
            {
                "name": "DNS",
                "action": "ALLOW",
                "source": {"zone_id": "lan", "secret": "KEY_PRIVATE"},
                "destination": {"port": "53"},
                "password": "KEY_PRIVATE",
            }
        ]
        network["rest/networkconf"].append(
            {
                "_id": "vpn1",
                "name": "Branch",
                "purpose": "site-vpn",
                "vpn_type": "ipsec-vpn",
                "enabled": True,
                "ipsec_peer_ip": "203.0.113.1",
                "x_ipsec_pre_shared_key": "KEY_PRIVATE",
            }
        )
        output = self.execute("--apply")
        ctx = self.server.db["/api/extras/config-contexts/"][0]
        self.assertFalse(ctx["is_active"])
        self.assertIn("LAN_IN", str(ctx["data"]))
        self.assertIn("DNS", str(ctx["data"]))
        self.assertIn("53", str(ctx["data"]))
        tunnel = self.server.db["/api/vpn/tunnels/"][0]
        self.assertEqual(tunnel["encapsulation"], "ipsec-tunnel")
        self.assertIn("203.0.113.1", tunnel["description"])
        self.assertNotIn("KEY_PRIVATE", repr(self.server.writes) + output)
        self.server.writes.clear()
        self.execute("--apply")
        self.assertFalse(self.server.writes)
        network["firewall-policies"][0]["action"] = "BLOCK"
        self.execute("--apply")
        self.assertEqual(len(self.server.writes), 1)
        self.assertIn("BLOCK", str(ctx["data"]))

    def test_optional_reads_and_cleanup_can_be_disabled(self):
        self.server.network["rest/networkconf"].append(
            {"_id": "wg", "name": "Home", "purpose": "vpn-client", "vpn_type": "wireguard-client"}
        )
        self.execute(
            "--apply",
            extra="""clients = false
dhcp = false
firewall = false
vpn = false
prefixes = false
topology = false
poe = false
port_speeds = false
cleanup = false
""",
        )
        paths = " ".join(path for _, path in self.server.calls)
        for key in (
            "stat/sta",
            "rest/user",
            "firewall",
            "tunnels",
            "prefixes",
            "cables",
            "config-contexts",
        ):
            self.assertNotIn(key, paths)

    def test_permission_failure_stops_all_writes(self):
        self.server.policy_status = 403
        self.assertIn("403", self.execute("--apply", code=1))
        self.assertFalse(self.server.writes)

    def test_cleanup_reactivates_only_owned_missing_devices(self):
        devices = self.server.network["stat/device"]
        devices.append({"name": "second", "mac": "02:00:00:00:00:09", "model": "AP", "adopted": True})
        self.execute("--apply")
        missing = devices.pop()
        rows = self.server.db["/api/dcim/devices/"]
        item = rows[1]
        item["comments"] = "Keep my notes"
        rows.append({"id": 400, "name": "manual", "status": "active", "site": item["site"]})
        rows.append({**item, "id": 401, "name": "remote", "site": {"id": 909}})
        self.server.writes.clear()
        self.execute()
        self.assertFalse(self.server.writes)
        self.execute("--apply")
        self.assertEqual(item["status"]["value"], "active")
        self.assertIn("missing", item["comments"])
        self.assertEqual(len(self.server.writes), 1)
        self.execute("--apply", extra='cleanup_after_days = 0\ncleanup_action = "decommissioning"')
        self.assertEqual(item["status"]["value"], "decommissioning")
        devices.append(missing)
        self.execute("--apply")
        self.assertEqual(item["status"]["value"], "active")
        self.assertEqual(item["comments"], "Keep my notes")
        self.assertTrue(all(method != "DELETE" for method, _, _ in self.server.writes))

    def test_auto_fallback_preserves_unread_zones(self):
        self.server.network["firewall-policies"] = [{"name": "Office", "action": "ALLOW"}]
        self.execute("--apply")
        self.server.writes.clear()
        self.server.policy_status = 404
        self.server.network["rest/firewallrule"] = [{"name": "guest", "action": "drop"}]
        output = self.execute("--apply")
        self.assertIn("only the classic", output)
        data = self.server.db["/api/extras/config-contexts/"][0]["data"]["unifi_firewall"]
        self.assertEqual(data["zones"][0]["name"], "Office")
        self.assertEqual(data["classic"][0]["name"], "guest")
        self.server.writes.clear()
        self.execute("--apply", extra='firewall_api = "zones"', code=1)
        self.assertFalse(self.server.writes)

    def test_foreign_firewall_context_cannot_be_activated_or_overwritten(self):
        self.server.network["rest/firewallrule"] = [{"name": "Guest", "action": "drop"}]
        self.execute("--apply")
        ctx = self.server.db["/api/extras/config-contexts/"][0]
        self.server.network["rest/firewallrule"].clear()
        for field, altered in (
            ("is_active", True),
            ("sites", [{"id": 404}]),
            ("tags", []),
            ("data", {"custom": "keep"}),
            ("description", "other"),
        ):
            before = ctx[field]
            ctx[field] = altered
            self.server.writes.clear()
            self.execute("--apply", code=1)
            self.assertFalse(self.server.writes)
            ctx[field] = before

    def test_firewall_order_and_negative_priority_are_data(self):
        self.server.network["firewall-policies"] = [
            {"name": "DNS", "action": "ALLOW", "index": -1},
            {"name": "Default", "action": "BLOCK", "index": 20},
        ]
        output = self.execute("--apply", extra='firewall_api = "zones"')
        self.assertFalse(any("firewallrule" in path for _, path in self.server.calls))
        self.assertNotIn("DNS", output)
        rules = self.server.db["/api/extras/config-contexts/"][0]["data"]["unifi_firewall"]["zones"]
        self.assertEqual([r["index"] for r in rules], [-1, 20])

    def test_dynamic_client_ip_reuse_stays_with_current_mac(self):
        client = {
            "mac": "02:00:00:00:09:01",
            "ip": "192.0.2.31",
            "ipv6_addresses": ["fe80::a", "2001:db8::1"],
        }
        self.server.network["stat/sta"] = [client]
        self.execute("--apply")
        items = self.server.db["/api/ipam/ip-addresses/"]
        self.assertEqual(len(items), 3)
        ip = next(row for row in items if row["address"] == "192.0.2.31/24")
        old_port = ip["assigned_object_id"]
        client["ip"] = "192.0.2.32"
        self.execute("--apply")
        self.assertEqual(ip["status"]["value"], "deprecated")
        self.server.network["stat/sta"].append({"mac": "02:00:00:00:09:02", "ip": "192.0.2.31"})
        self.execute("--apply")
        self.assertNotEqual(ip["assigned_object_id"], old_port)
        self.assertEqual(ip["status"]["value"], "active")
        self.assertEqual(len(items), 4)

    def test_clients_and_dhcp_switches_are_independent(self):
        row = {
            "mac": "02:00:00:00:09:01",
            "ip": "192.0.2.31",
            "fixed_ip": "192.0.2.31",
            "use_fixedip": True,
        }
        self.server.network["stat/sta"] = [row]
        self.server.network["rest/user"] = [row]
        self.execute("--apply", extra="clients = false")
        self.assertFalse(any("stat/sta" in path for _, path in self.server.calls))
        ip = self.server.db["/api/ipam/ip-addresses/"][-1]
        self.assertIsNone(ip.get("assigned_object_id"))
        self.server.calls.clear()
        self.execute("--apply", extra="dhcp = false")
        self.assertFalse(any("rest/user" in path for _, path in self.server.calls))
        self.assertTrue(ip.get("assigned_object_id"))
        self.assertEqual(ip["status"]["value"], "reserved")
        self.server.writes.clear()
        self.execute("--apply", extra="clients = false\ncleanup_after_days = 0")
        self.assertFalse(self.server.writes)

    def test_reservation_conflicting_with_live_client_fails_closed(self):
        self.server.network["stat/sta"] = [{"mac": "02:00:00:00:09:01", "ip": "192.0.2.31"}]
        self.server.network["rest/user"] = [
            {"mac": "02:00:00:00:09:02", "fixed_ip": "192.0.2.31", "use_fixedip": True}
        ]
        self.assertIn("dhcp_conflicts", self.execute("--apply", code=1))
        self.assertFalse(self.server.writes)

    def test_skip_isolates_only_the_disputed_address(self):
        mac = "02:00:00:00:09:01"
        self.server.network["stat/sta"] = [{"mac": mac, "ip": "192.0.2.31"}]
        self.server.network["rest/user"] = [
            {
                "mac": "02:00:00:00:09:02",
                "fixed_ip": "192.0.2.31",
                "use_fixedip": True,
                "network_id": "old",
            },
            {"mac": mac, "fixed_ip": "192.0.2.31", "use_fixedip": True},
            {
                "mac": "02:00:00:00:09:03",
                "fixed_ip": "192.0.2.32",
                "use_fixedip": True,
                "network_id": "old",
            },
        ]
        mode = 'dhcp_conflicts = "skip"'
        output = self.execute("--apply", extra=mode)
        self.assertIn("Skipping disputed DHCP address 192.0.2.31", output)
        addresses = self.server.db["/api/ipam/ip-addresses/"]
        self.assertEqual({row["address"] for row in addresses}, {"192.0.2.3/24", "192.0.2.32/24"})
        self.assertEqual(len(self.server.db["/api/dcim/devices/"]), 2)
        self.server.writes.clear()
        self.server.network["rest/user"].reverse()
        self.execute("--apply", extra=mode)
        self.assertFalse(self.server.writes)

    def test_disputed_address_cannot_be_deprecated_as_replaced(self):
        mac = "02:00:00:00:09:01"
        self.server.network["rest/user"] = [{"mac": mac, "fixed_ip": "192.0.2.31", "use_fixedip": True}]
        self.execute("--apply")
        row = self.server.db["/api/ipam/ip-addresses/"][-1]
        self.server.network["rest/user"].extend(
            [
                {"mac": "02:00:00:00:09:02", "fixed_ip": "192.0.2.31", "use_fixedip": True},
                {"mac": mac, "fixed_ip": "192.0.2.32", "use_fixedip": True},
            ]
        )
        self.execute("--apply", extra='dhcp_conflicts = "skip"')
        self.assertEqual(row["status"]["value"], "reserved")

    def test_skip_does_not_override_management_conflicts(self):
        self.server.network["rest/user"] = [
            {"mac": "02:00:00:00:09:02", "fixed_ip": "192.0.2.3", "use_fixedip": True}
        ]
        self.assertIn("management IP", self.execute("--apply", extra='dhcp_conflicts = "skip"', code=1))
        self.assertFalse(self.server.writes)

    def test_conflicting_reservations_fail_before_apply(self):
        self.server.network["rest/user"] = [
            {"mac": f"02:00:00:00:09:0{i}", "fixed_ip": "192.0.2.31", "use_fixedip": True} for i in (1, 2)
        ]
        self.execute("--apply", code=1)
        self.assertFalse(self.server.writes)

    def test_network_and_broadcast_client_ips_rejected_before_writes(self):
        for ip in ("192.0.2.0", "192.0.2.255"):
            self.server.network["stat/sta"] = [{"mac": "02:00:00:00:09:01", "ip": ip}]
            self.execute("--apply", code=1)
            self.assertFalse(self.server.writes)

    def test_duplicated_device_name_cannot_change_a_switch_into_a_client(self):
        self.server.network["stat/device"][0]["name"] = "client-020000000901"
        self.server.network["stat/sta"] = [{"mac": "02:00:00:00:09:01", "ip": "192.0.2.31"}]
        self.execute("--apply", code=1)
        self.assertFalse(self.server.writes)

    def test_cleanup_respects_manual_status_and_disabled_reactivation(self):
        self.server.network["stat/sta"] = [{"mac": "02:00:00:00:09:01"}]
        self.execute("--apply")
        client = self.server.db["/api/dcim/devices/"][-1]
        gone = self.server.network["stat/sta"].pop()
        self.execute("--apply", extra="cleanup_after_days = 0")
        self.assertEqual(client["status"]["value"], "offline")
        self.server.network["stat/sta"].append(gone)
        self.execute("--apply", extra="reactivate = false")
        self.assertEqual(client["status"]["value"], "offline")
        self.assertFalse(client["comments"])
        client["status"] = {"value": "failed"}
        self.server.network["stat/sta"].clear()
        self.server.writes.clear()
        self.execute("--apply", extra="cleanup_after_days = 0")
        self.assertFalse(self.server.writes)

    def test_partial_controller_result_stops_cleanup(self):
        self.server.network["stat/sta"] = [{"mac": "02:00:00:00:09:01"}]
        self.execute("--apply")
        self.server.writes.clear()
        self.server.network["stat/sta"].clear()
        self.server.meta["stat/sta"] = {"rc": "ok", "count": 1}
        self.assertIn("incomplete", self.execute("--apply", code=1, extra="cleanup_after_days = 0"))
        self.assertFalse(self.server.writes)

    def test_cleanup_does_not_run_on_empty_device_list(self):
        self.execute("--apply")
        self.server.writes.clear()
        self.server.network["stat/device"].clear()
        self.execute("--apply", code=1, extra="cleanup_after_days = 0")
        self.assertFalse(self.server.writes)

    def test_grace_period_uses_first_missing_day(self):
        from datetime import UTC, datetime, timedelta

        clients = self.server.network["stat/sta"]
        clients.append({"mac": "02:00:00:00:09:01"})
        self.execute("--apply")
        client = self.server.db["/api/dcim/devices/"][-1]
        clients.clear()
        start = datetime(2026, 9, 1, tzinfo=UTC)
        with patch("unifi_netbox.cleanup.datetime") as clock:
            clock.now.return_value = start
            self.execute("--apply")
            self.server.writes.clear()
            clock.now.return_value = start + timedelta(days=29)
            self.execute("--apply")
            self.assertFalse(self.server.writes)
            clock.now.return_value = start + timedelta(days=30)
            self.execute("--apply")
            self.assertEqual(client["status"]["value"], "offline")
            self.assertIn("2026-09-01", client["comments"])

    def test_invalid_cleanup_config_stops_before_connecting(self):
        for setting in (
            "cleanup_after_days = -1",
            "cleanup_after_days = true",
            "cleanup_after_days = 3651",
            'cleanup_action = "unknown"',
            'dhcp = "no"',
        ):
            self.execute("--apply", code=1, extra=setting)
        self.assertFalse(self.server.calls)

    def test_managed_vpn_keeps_identity_after_rename(self):
        row = {
            "_id": "wg1",
            "name": "VPN",
            "purpose": "vpn-client",
            "vpn_type": "wireguard-client",
            "wireguard_client_peer_ip": "vpn.example.org",
            "x_wireguard_private_key": "KEY_PRIVATE",
        }
        self.server.network["rest/networkconf"].append(row)
        output = self.execute("--apply")
        self.assertNotIn("KEY_PRIVATE", output + repr(self.server.writes))
        row.update(name="Office", enabled=False)
        self.execute("--apply")
        (tunnel,) = self.server.db["/api/vpn/tunnels/"]
        self.assertEqual(tunnel["status"]["value"], "disabled")
        self.assertEqual(tunnel["encapsulation"], "wireguard")
        self.assertIn("Office", tunnel["description"])

    def test_preview_on_empty_inventory_is_read_only(self):
        output = self.execute()
        self.assertIn("Dry run", output)
        self.assertIn("ipam/ip-addresses", output)
        self.assertFalse(self.server.writes)
        self.assertFalse(any(path.startswith("/api2/") for _, path in self.server.calls))

    def test_wrong_netbox_api_version_stops_before_writing(self):
        self.server.nb_version = "4.3"
        self.assertIn("4.7", self.execute("--apply", code=1))
        self.assertFalse(self.server.writes)

    def test_first_import_and_second_run(self):
        self.execute("--apply", extra=self.pve + self.docker)
        db = self.server.db
        self.assertEqual(len(db["/api/dcim/devices/"]), 1)
        vlan = db["/api/ipam/vlans/"]
        mgmt, port = db["/api/dcim/interfaces/"]
        self.assertTrue(port["enabled"])
        self.assertEqual(port["tagged_vlans"], [{"id": vlan[2]["id"]}])
        self.assertEqual(port["untagged_vlan"]["id"], vlan[0]["id"])
        self.assertEqual(db["/api/dcim/mac-addresses/"][0]["assigned_object_id"], mgmt["id"])
        self.assertEqual(db["/api/ipam/ip-addresses/"][0]["address"], "192.0.2.3/24")
        wlan = db["/api/wireless/wireless-lans/"][0]
        self.assertEqual(wlan["vlan"]["id"], vlan[1]["id"])
        self.assertEqual(wlan["status"]["value"], "disabled")
        vm, lxc = db["/api/virtualization/virtual-machines/"]
        self.assertEqual((vm["memory"], vm["disk"], lxc["status"]["value"]), (1074, 17180, "offline"))
        services = db["/api/ipam/services/"]
        self.assertEqual(len(services), 1)
        self.assertEqual(services[0]["parent_object_id"], vm["id"])
        self.assertEqual(services[0]["port_mappings"], ["tcp/8443", "udp/53"])
        self.server.writes.clear()
        self.execute("--apply", extra=self.pve + self.docker)
        self.assertFalse(self.server.writes)

    def test_ip_change_and_rename_keep_identity(self):
        self.execute("--apply")
        self.server.writes.clear()
        self.server.network["stat/device"][0].update(name="new", ip="192.0.2.7")
        self.execute("--apply")
        self.assertEqual(
            [body for _, _, body in self.server.writes], [{"name": "new"}, {"address": "192.0.2.7/24"}]
        )

    def test_duplicate_site_name_requires_existing_slug(self):
        self.server.db["/api/dcim/sites/"] = [{"name": "Test", "id": 10, "slug": "already-used"}]
        output = self.execute("--apply", code=1)
        self.assertIn("site_slug", output)
        self.assertFalse(self.server.writes)

    def test_foreign_object_prevents_all_writes(self):
        self.server.db["/api/dcim/sites/"] = [{"name": "Test", "id": 10, "slug": "test"}]
        self.server.db["/api/dcim/devices/"] = [{"site": {"id": 10}, "name": "edge", "id": 1}]
        self.execute("--apply", code=1)
        self.assertFalse(self.server.writes)

    def test_ip_cannot_be_taken_from_other_interface(self):
        self.server.db["/api/ipam/ip-addresses/"] = [{"id": 20, "address": "192.0.2.3/32"}]
        self.execute("--apply", code=1)
        self.assertFalse(self.server.writes)

    def test_docker_without_proxmox(self):
        self.execute("--apply", extra=self.docker.replace('vm = "apps"', 'device = "edge"'))
        self.assertEqual(self.server.db["/api/ipam/services/"][0]["parent_object_type"], "dcim.device")

    def test_optional_source_failure_prevents_writes(self):
        self.server.pve_error = True
        self.assertIn("403", self.execute("--apply", extra=self.pve, code=1))
        self.assertFalse(self.server.writes)

    def test_duplicate_guest_prevents_writes(self):
        self.server.guests["lxc"][0]["name"] = "apps"
        self.execute("--apply", extra=self.pve, code=1)
        self.assertFalse(self.server.writes)

    def test_optional_fields_can_be_disabled(self):
        self.execute(
            "--apply", extra="wlans = false\nmanagement_ips = false\nclients = false\ndhcp = false"
        )
        self.assertFalse(any("wlanconf" in path or "ip-addresses" in path for _, path in self.server.calls))

    def test_incomplete_vlan_mapping_prevents_writes(self):
        self.server.network["rest/networkconf"].pop(0)
        self.execute("--apply", code=1)
        self.assertFalse(self.server.writes)

    def test_tls_rejects_untrusted_certificate(self):
        self.execute("--apply", config=self.base.replace('ca_file = "ca.pem"', ""), code=1)
        self.assertFalse(self.server.calls)

    def test_redirect_is_not_followed(self):
        self.server.redirect = True
        self.execute("--apply", code=1)
        self.assertEqual(len(self.server.calls), 1)

    def test_plaintext_config_value_is_rejected(self):
        self.execute("--apply", extra='password = "unifi-test"', code=1)
        self.assertFalse(self.server.calls)

    def test_self_hosted_network_server(self):
        self.execute("--apply", extra='controller = "classic"')
        self.assertIn(("POST", "/api/login"), self.server.calls)
        self.assertIn(("GET", "/api/s/campus/stat/device"), self.server.calls)
        self.assertFalse(any("/proxy/" in path for _, path in self.server.calls))

    def test_no_controller_fallback(self):
        self.execute("--apply", extra='controller = "automatic"', code=1)
        self.assertFalse(self.server.calls)

    def test_rename_without_serial_uses_existing_management_mac(self):
        switch = self.server.network["stat/device"][0]
        del switch["serial"]
        self.execute("--apply")
        switch["name"] = "new-edge"
        self.server.writes.clear()
        self.execute("--apply")
        self.assertEqual([body for _, _, body in self.server.writes], [{"name": "new-edge"}])

    def test_unrelated_vrf_does_not_claim_global_address(self):
        self.server.db["/api/ipam/ip-addresses/"] = [
            {"id": 48, "address": "192.0.2.3/24", "vrf": {"id": 4}}
        ]
        self.execute("--apply")
        self.assertEqual(len(self.server.db["/api/ipam/ip-addresses/"]), 2)

    def test_cannot_adopt_interface_from_a_template(self):
        db = self.server.db
        db["/api/dcim/manufacturers/"] = [{"id": 90, "slug": "ubiquiti", "name": "Ubiquiti"}]
        db["/api/dcim/device-types/"] = [{"id": 91, "manufacturer": {"id": 90}, "model": "MODEL-X"}]
        db["/api/dcim/interface-templates/"] = [{"id": 92, "device_type": {"id": 91}, "name": "Port 1"}]
        output = self.execute("--apply", code=1)
        self.assertIn("Port 1", output)
        self.assertFalse(self.server.writes)

    def test_groups_and_clusters_are_scoped_by_site(self):
        for path in ["ipam/vlan-groups", "virtualization/clusters"]:
            self.server.db["/api/" + path + "/"] = [
                {
                    "id": 98,
                    "slug": "unifi-sync-test",
                    "name": "Test Cluster",
                    "scope_type": "dcim.site",
                    "scope_id": 450,
                }
            ]
        self.execute("--apply", extra=self.pve)
        self.assertEqual(len(self.server.db["/api/ipam/vlan-groups/"]), 2)
        self.assertEqual(len(self.server.db["/api/virtualization/clusters/"]), 2)

    def test_proxmox_decimal_units(self):
        self.execute("--apply", extra=self.pve)
        vm = self.server.db["/api/virtualization/virtual-machines/"][0]
        self.assertEqual((vm["memory"], vm["disk"]), (1074, 17180))

    def test_proxmox_binary_units_and_nested_cpu(self):
        self.execute("--apply", extra=self.pve + "ram_base = 1024\ndisk_base = 1024\n")
        vm = self.server.db["/api/virtualization/virtual-machines/"][0]
        self.assertEqual((vm["memory"], vm["disk"]), (1024, 16384))
        vm["vcpus"] = "2.00"
        vm["virtual_disk_count"] = 1
        vm["disk"] = 30000
        self.server.writes.clear()
        self.execute("--apply", extra=self.pve + "ram_base = 1024\ndisk_base = 1024\n")
        self.assertFalse(self.server.writes)

    def test_preview_identifies_new_and_old_values(self):
        self.execute("--apply")
        self.server.network["stat/device"][0]["name"] = "other"
        self.server.writes.clear()
        output = self.execute()
        self.assertIn("other", output)
        self.assertIn("edge", output)
        self.assertFalse(self.server.writes)

    def test_control_characters_in_device_names_are_rejected(self):
        self.server.network["stat/device"][0]["name"] = "broken\nname"
        self.execute("--apply", code=1)
        self.assertFalse(self.server.writes)

    def test_case_of_mac_is_not_an_identity_change(self):
        self.server.network["stat/device"][0]["mac"] = "02:00:00:00:00:ab"
        self.execute("--apply")
        row = self.server.db["/api/dcim/mac-addresses/"][0]
        row["mac_address"] = row["mac_address"].lower()
        self.server.writes.clear()
        self.execute("--apply")
        self.assertFalse(self.server.writes)


class Boundaries(unittest.TestCase):
    def test_setup_protects_files_and_keeps_existing_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = root / "config.toml"
            config.write_text("""[netbox]
site = "Site"
site_slug = "site"
url = "https://example.org"
token_file = "creds/token"
[unifi]
url = "https://example.org"
username = "test"
password_file = "creds/password"
""")
            with patch("getpass.getpass", side_effect=["test-token", "test-password"]) as prompt:
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    for _ in range(2):
                        self.assertEqual(main(["--config", str(config), "--setup"]), 0)
                self.assertEqual(prompt.call_count, 2)
                self.assertEqual(secret(root / "creds/password"), "test-password")
                self.assertEqual(secret(root / "creds/token"), "test-token")
                self.assertNotIn("test-token", output.getvalue())

    def test_insecure_secret_files_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "secret"
            path.write_text("demo")
            path.chmod(0o644)
            with self.assertRaises(SyncError):
                secret(path)
            path.chmod(0o600)
            link = path.with_suffix(".link")
            link.symlink_to(path)
            with self.assertRaises(SyncError):
                secret(link)
            for data in ("", "a\nb"):
                path.write_text(data)
                with self.assertRaises(SyncError):
                    secret(path)

    def test_non_https_and_embedded_logins_rejected(self):
        for url in ("http://example.org", "https://user:pass@example.org", "https://example.org/?key=test"):
            with self.assertRaises(SyncError):
                NetBox(url, "demo")

    def test_repeated_page_stops_without_an_extra_request(self):
        api = NetBox("https://example.org", "example")
        repeated = {"results": [{"id": 1}], "next": "/api/next"}
        with (
            patch.object(api, "request", side_effect=[repeated, repeated]),
            self.assertRaisesRegex(SyncError, "repeated"),
        ):
            api.rows("/dcim/sites/")

    def test_no_abbreviated_apply(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as exc:
            main(["--app"])
        self.assertEqual(exc.exception.code, 2)

    def test_port_profiles_and_missing_data(self):
        args = ({"lan": 12}, {12: 91})
        self.assertEqual(port_fields({"up": False}, *args), {})
        self.assertEqual(
            port_fields({"enable": False, "tagged_vlan_mgmt": "unknown"}, *args), {"enabled": False}
        )
        for mode, expected in (("block_all", "access"), ("auto", "tagged-all")):
            fields = port_fields({"native_networkconf_id": "lan", "tagged_vlan_mgmt": mode}, *args)
            self.assertEqual(fields, {"mode": expected, "untagged_vlan": 91, "tagged_vlans": []})

    def test_published_ports_ranges_and_deduplication(self):
        self.assertEqual(
            port_mappings("80/tcp, 0.0.0.0:81-82->8-9/tcp, :::81->8/tcp"), ["tcp/81", "tcp/82"]
        )
        with self.assertRaises(SyncError):
            port_mappings("0.0.0.0:65536->80/tcp")
