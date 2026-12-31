"""Offline example using the same planning path as a real import."""

from .network import import_unifi
from .plan import Plan


class ExampleSite:
    def networks(self):
        return [
            {"_id": "lan", "name": "Office", "ip_subnet": "192.0.2.1/24", "vlan": 10},
            {"_id": "guest", "name": "Guest", "vlan": 20},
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
            },
        ]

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
