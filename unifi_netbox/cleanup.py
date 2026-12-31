"""Track the first complete import missing a device, without a local state file."""

import re
from datetime import UTC, date, datetime

from .plan import value

MARKER = re.compile(
    r"(?:\n\n|^)<!-- (unifi-sync-[a-z0-9_-]+) missing (\d{4}-\d{2}-\d{2}) (pending|offline|decommissioning) -->\Z"
)


def cleanup(plan, options, today=None):
    if not options.get("cleanup", True):
        return
    today = today or datetime.now(UTC).date()
    delay = options.get("cleanup_after_days", 30)
    action = options.get("cleanup_action", "offline")
    client_role = plan.find("dcim/device-roles", slug="unifi-client")
    roles = {
        row["id"]
        for row in plan.rows("dcim/device-roles")
        if row.get("slug")
        in {
            "unifi-gateway",
            "unifi-switch",
            "unifi-access-point",
            "unifi-ups",
            "unifi-network-device",
            "unifi-client",
        }
    }
    for device in plan.rows("dcim/devices"):
        if value(device.get("site")) != plan.site or not plan.is_managed(device):
            continue
        role = value(device.get("role"))
        if role not in roles or (
            client_role and role == client_role["id"] and not options.get("clients", True)
        ):
            continue
        comments = device.get("comments") or ""
        match = MARKER.search(comments)
        status = value(device.get("status"))
        marker = "pending"
        first = today
        if match:
            slug, day, marker = match.groups()
            if slug != plan.slug:
                continue
            first = date.fromisoformat(day)
            comments = comments[: match.start()]
        if device["id"] in plan.observed_devices:
            if match:
                fields = {"comments": comments}
                if marker != "pending" and marker == status and options.get("reactivate", True):
                    fields["status"] = "active"
                plan.update("dcim/devices", device, fields)
            continue
        # A manual change of status always wins. Never adopt pre-existing offline records.
        if status != ("active" if marker == "pending" else marker):
            continue
        fields = {}
        if (today - first).days >= delay and marker != action:
            marker = action
            fields["status"] = action
        elif not match:
            plan.notes.append(f"{device['name']!r} missing. Wait {delay} days before marking {action}.")
        comment = f"<!-- {plan.slug} missing {first.isoformat()} {marker} -->"
        fields["comments"] = comments + ("\n\n" if comments else "") + comment
        plan.update("dcim/devices", device, fields)
