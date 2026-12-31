"""Offline example using the same planning path as a real import."""

from .network import import_unifi
from .plan import Plan


class ExampleSite:
    def networks(self):
        return [
            {"_id": "lan", "name": "Office", "ip_subnet": "192.0.2.1/24", "vlan": 10},
            {"_id": "guest", "name": "Guest", "vlan": 20},
            {
                "_id": "branch",
                "name": "Branch",
                "purpose": "site-vpn",
                "vpn_type": "ipsec-vpn",
                "ipsec_peer_ip": "203.0.113.42",
                "enabled": True,
            },
        ]

    def devices(self):
        return [
            {
                "name": "office-switch",
                "model": "USW-Lite-8-PoE",
                "type": "usw",
                "mac": "02:00:00:00:01:01",
                "ip": "192.0.2.10",
                "port_table": [
                    {
                        "port_idx": 1,
                        "enable": True,
                        "up": True,
                        "speed": 1000,
                        "poe_power": "4.20",
                        "tagged_vlan_mgmt": "auto",
                        "native_networkconf_id": "lan",
                    }
                ],
            },
            {
                "name": "office-ap",
                "model": "U6-Pro",
                "type": "uap",
                "mac": "02:00:00:00:01:02",
                "ip": "192.0.2.11",
                "uplink": {
                    "type": "wire",
                    "name": "eth0",
                    "uplink_mac": "02:00:00:00:01:01",
                    "uplink_remote_port": 1,
                    "speed": 1000,
                },
            },
        ]

    def clients(self):
        return [
            {
                "hostname": "printer",
                "mac": "02:00:00:00:02:01",
                "ip": "192.0.2.30",
                "ap_mac": "02:00:00:00:01:02",
                "essid": "Office",
            }
        ]

    def reservations(self):
        return [{"mac": "02:00:00:00:02:01", "fixed_ip": "192.0.2.30", "use_fixedip": True}]

    def firewall(self, mode):
        return {
            "classic": [],
            "zones": [
                {
                    "name": "Guest isolation",
                    "action": "BLOCK",
                    "source": {"zone_id": "guest"},
                    "destination": {"zone_id": "office"},
                    "enabled": True,
                }
            ],
        }

    def wlans(self):
        return [{"name": "Guest Wi-Fi", "enabled": True, "networkconf_id": "guest"}]


class EmptyNetBox:
    def rows(self, path):
        return []


def preview():
    print("Offline demo with sample data. No connections or writes.")
    plan = Plan(EmptyNetBox(), "Lab", "lab")
    import_unifi(plan, ExampleSite(), {})
    plan.run()
