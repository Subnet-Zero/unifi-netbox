"""Synthetic UniFi uplinks and NetBox cable terminations."""

import io
import unittest
from contextlib import redirect_stdout
from copy import deepcopy

from unifi_netbox.demo import EmptyNetBox
from unifi_netbox.network import hardware
from unifi_netbox.plan import Plan
from unifi_netbox.topology import import_topology


class Topology(unittest.TestCase):
    def setUp(self):
        self.port = {"port_idx": 4, "up": True}
        self.switch = {"model": "USW", "mac": "02:00:00:00:00:ab", "port_table": [self.port]}
        self.uplink = {
            "type": "wire",
            "uplink_mac": self.switch["mac"].upper(),
            "uplink_remote_port": "4",
            "port_idx": 0,
        }
        self.ap = {
            "name": "Office",
            "model": "U6",
            "type": "uap",
            "mac": "02:00:00:00:00:02",
            "port_table": [{"port_idx": 0}],
            "uplink": self.uplink,
        }
        self.devices = [self.ap, self.switch]
        self.plan = Plan(EmptyNetBox(), "Lab", "lab")

    def hardware(self):
        hardware(self.plan, self.devices, {}, {}, [], False)
        self.plan.changes.clear()
        self.upstream = self.plan.find("dcim/interfaces", name="Port 4")
        self.downstream = self.plan.find("dcim/interfaces", name="Port 0")

    def sync(self, **options):
        import_topology(self.plan, self.devices, options)
        return self.plan.cache.get("dcim/cables", [])

    def test_wire_uses_reported_ports_including_zero_and_unnamed_device(self):
        self.hardware()
        (cable,) = self.sync()
        self.assertEqual(cable["tags"], [self.plan.tag])
        self.assertEqual(cable["status"], "connected")
        self.assertEqual(
            cable["a_terminations"], [{"object_type": "dcim.interface", "object_id": self.upstream["id"]}]
        )
        self.assertEqual(
            cable["b_terminations"], [{"object_type": "dcim.interface", "object_id": self.downstream["id"]}]
        )
        self.plan.changes.clear()
        self.sync()
        self.assertEqual(self.plan.changes, [])

    def test_apply_resolves_pending_ports_in_nested_terminations(self):
        class Inventory(EmptyNetBox):
            def __init__(self):
                self.created = {}

            def request(self, method, path, body):
                if method == "POST":
                    row = dict(body, id=len(self.created) + 1)
                    self.created[row["id"]] = row
                    return row

        inventory = Inventory()
        plan = Plan(inventory, "Lab", "lab")
        hardware(plan, self.devices, {}, {}, [], False)
        import_topology(plan, self.devices, {})
        with redirect_stdout(io.StringIO()):
            plan.run(apply=True)
        cable = next(row for row in inventory.created.values() if "a_terminations" in row)
        for end, name in (("a_terminations", "Port 4"), ("b_terminations", "Port 0")):
            interface = inventory.created[cable[end][0]["object_id"]]
            self.assertEqual(interface["name"], name)

    def test_single_explicit_uplink_marker_supplies_missing_local_index(self):
        del self.uplink["port_idx"]
        self.ap["port_table"][0]["is_uplink"] = True
        self.hardware()
        self.assertEqual(len(self.sync()), 1)

    def test_ap_without_port_table_reports_ethernet_name_and_speed(self):
        del self.ap["port_table"]
        del self.uplink["port_idx"]
        self.uplink.update(name="eth0", speed=1000)
        self.hardware()
        (cable,) = self.sync()
        interface = self.plan.find("dcim/interfaces", name="eth0")
        self.assertEqual(cable["b_terminations"][0]["object_id"], interface["id"])
        self.assertEqual(interface["speed"], 1_000_000)
        self.uplink["speed"] = 100
        self.sync()
        self.assertEqual(interface["speed"], 100_000)

    def test_unconfirmed_endpoints_never_use_mgmt_or_the_only_port(self):
        self.hardware()
        for change in (
            {"type": "wireless"},
            {"type": None},
            {"up": False},
            {"uplink_mac": self.ap["mac"]},
            {"uplink_mac": "02:00:00:00:00:ff"},
            {"uplink_mac": None, "mac": self.switch["mac"]},
            {"uplink_remote_port": None},
            {"uplink_remote_port": 5},
            {"port_idx": None},
            {"port_idx": False},
            {"port_idx": 7},
        ):
            with self.subTest(change=change):
                self.ap["uplink"] = {**self.uplink, **change}
                self.assertFalse(self.sync())
                self.assertFalse(self.plan.changes)

    def test_contradictory_local_uplink_markers(self):
        self.ap["port_table"].append({"port_idx": 1, "is_uplink": True})
        self.hardware()
        self.assertFalse(self.sync())
        self.ap["port_table"][0]["is_uplink"] = True
        self.assertFalse(self.sync())

    def test_conflicting_switch_downlink_blocks_creation(self):
        self.hardware()
        for mac, idx in ((self.ap["mac"], 1), ("02:00:00:00:00:05", 4)):
            with self.subTest(mac=mac, idx=idx):
                self.switch["downlink_table"] = [{"mac": mac, "port_idx": idx}]
                self.assertFalse(self.sync())
        self.switch["downlink_table"] = [{"mac": self.ap["mac"], "port_idx": 4}]
        self.assertEqual(len(self.sync()), 1)

    def test_competing_claims_skip_both_links(self):
        other = deepcopy(self.ap)
        other.update(name="Lobby", mac="02:00:00:00:00:03")
        self.devices.append(other)
        self.ap["port_table"].append({"port_idx": 1})
        other["port_table"][0]["port_idx"] = other["uplink"]["port_idx"] = 2
        self.hardware()
        self.assertFalse(self.sync())
        self.assertTrue(self.plan.notes)

    def test_down_port_does_not_confirm_a_link(self):
        self.port["up"] = False
        self.hardware()
        self.assertFalse(self.sync())

    def test_foreign_cable_with_reversed_nested_terminations_is_left_alone(self):
        self.hardware()
        cable = {
            "id": 33,
            "a_terminations": [{"object_type": "dcim.interface", "object": {"id": self.downstream["id"]}}],
            "b_terminations": [{"object_type": "dcim.interface", "object_id": self.upstream["id"]}],
            "tags": [],
        }
        self.plan.rows("dcim/cables").append(deepcopy(cable))
        self.assertEqual(self.sync(), [cable])
        self.assertFalse(self.plan.changes)
        self.assertFalse(self.plan.notes)

    def test_any_occupied_end_of_a_breakout_cable_blocks_creation(self):
        self.hardware()
        cable = {
            "id": 34,
            "a_terminations": [{"object_type": "dcim.frontport", "object_id": 8}],
            "b_terminations": [
                {"object_type": "dcim.interface", "object_id": 10},
                {"object_type": "dcim.interface", "object_id": self.downstream["id"]},
            ],
            "tags": [{"id": self.plan.tag}],
        }
        self.plan.rows("dcim/cables").append(deepcopy(cable))
        self.assertEqual(self.sync(), [cable])
        self.assertFalse(self.plan.changes)
        self.assertTrue(self.plan.notes)

    def test_interface_occupancy_and_ownership_block_creation(self):
        self.hardware()
        for change in (
            {"cable": {"id": 7}},
            {"mark_connected": True},
            {"_occupied": True},
            {"type": {"value": "lag"}},
            {"tags": []},
        ):
            with self.subTest(change=change):
                before = self.downstream.copy()
                self.downstream.update(change)
                self.assertFalse(self.sync())
                self.downstream.clear()
                self.downstream.update(before)

    def test_speed_in_kbps_and_watts_preserve_notes_and_ignore_equivalent_readings(self):
        self.hardware()
        self.upstream["description"] = "Desk 5"
        self.port.update(speed="2500", poe_power="4.20")
        self.sync(topology=False)
        self.assertEqual(self.upstream["speed"], 2_500_000)
        self.assertEqual(self.upstream["description"], "Desk 5 [UniFi PoE: 4.2 W]")
        self.plan.changes.clear()
        self.port.update(speed=2500, poe_power=4.2)
        self.sync(topology=False)
        self.assertFalse(self.plan.changes)
        self.assertNotIn("dcim/cables", self.plan.cache)
        self.upstream["description"] += " patch A"
        self.port.update(poe_power=0)
        self.sync(topology=False)
        self.assertEqual(self.plan.changes[0].fields, {"description": "Desk 5 [UniFi PoE: 0 W] patch A"})

    def test_missing_or_invalid_measurements_preserve_previous_values(self):
        self.hardware()
        self.upstream.update(speed=100_000, description="Notes [UniFi PoE: 2 W]")
        for raw in (None, True, -1, "NaN", "Infinity", "", "2 W", "1e9999", []):
            with self.subTest(raw=raw):
                self.port.update(speed=raw, poe_power=raw)
                self.sync(topology=False)
                self.assertFalse(self.plan.changes)
        self.port.update(speed=0, poe_power=None)
        self.sync(topology=False)
        self.assertFalse(self.plan.changes)

    def test_skip_overlong_or_ambiguous_description_without_losing_speed(self):
        self.hardware()
        self.port.update(speed=1000, poe_power="2.3")
        for text in ("x" * 200, "[UniFi PoE: my notes]", "[UniFi PoE: 1 W] [UniFi PoE: 2 W]"):
            with self.subTest(text=text):
                self.upstream["description"] = text
                self.sync(topology=False)
                self.assertEqual(self.upstream["description"], text)
                self.assertEqual(self.upstream["speed"], 1_000_000)
                self.assertNotIn(text, self.plan.notes[-1])

    def test_power_and_speed_have_separate_switches(self):
        self.hardware()
        self.port.update(speed=1000, poe_power="4.3")
        self.sync(poe=False)
        self.assertEqual(self.upstream["speed"], 1_000_000)
        self.assertNotIn("description", self.upstream)
        self.port.update(speed=100)
        self.sync(port_speeds=False)
        self.assertEqual(self.upstream["speed"], 1_000_000)
        self.assertIn("4.3 W", self.upstream["description"])

    def test_metrics_and_topology_can_be_disabled_independently(self):
        self.hardware()
        self.port.update(speed=1000, poe_power="5.10")
        self.sync(poe=False, port_speeds=False, topology=False)
        self.assertFalse(self.plan.changes)
        self.assertNotIn("dcim/cables", self.plan.cache)
        self.assertEqual(len(self.sync(poe=False, port_speeds=False)), 1)
        self.assertNotIn("speed", self.upstream)
        self.assertNotIn("description", self.upstream)
