"""Compute the complete change set before issuing any writes."""

from dataclasses import dataclass, field
from decimal import Decimal

from .api import SyncError


def value(obj):
    if isinstance(obj, dict):
        return obj.get("id", obj.get("value"))
    if isinstance(obj, list):
        return sorted(value(x) for x in obj)
    return obj


def matches(row, fields):
    return all(value(row.get(k)) == value(v) for k, v in fields.items())


@dataclass
class Change:
    path: str
    object_id: int
    create: bool
    fields: dict
    label: str
    before: dict = field(default_factory=dict)


class Plan:
    def __init__(self, client, site, site_slug):
        self.client = client
        self.cache = {}
        self.changes = []
        self.new_id = 0
        self.notes = []
        self.observed_devices = set()
        self.slug = "unifi-sync-" + site_slug
        named_site = self.find("dcim/sites", name=site)
        if named_site and named_site.get("slug") != site_slug:
            raise SyncError("NetBox: site name already exists. Set site_slug to the existing site's slug.")
        self.site = self.reference("dcim/sites", {"slug": site_slug}, {"name": site}, {"status": "active"})
        self.tag = self.reference(
            "extras/tags", {"slug": self.slug}, {"name": self.slug}, {"color": "607d8b"}
        )

    def rows(self, path):
        if path not in self.cache:
            rows = self.client.rows(f"/{path}/")
            for row in rows:
                if path == "dcim/mac-addresses":
                    row["mac_address"] = row["mac_address"].upper()
                if path == "virtualization/virtual-machines" and row.get("vcpus") is not None:
                    row["vcpus"] = Decimal(str(row["vcpus"]))
            self.cache[path] = rows
        return self.cache[path]

    def find(self, path, **keys):
        rows = [row for row in self.rows(path) if matches(row, keys)]
        if len(rows) > 1:
            raise SyncError(
                f"{path}: multiple matches for {', '.join(keys)}. Check for duplicates in NetBox."
            )
        return rows[0] if rows else None

    def _create(self, path, fields, *, label=None):
        self.new_id -= 1
        row = dict(fields, id=self.new_id)
        self.rows(path).append(row)
        self.changes.append(Change(path, self.new_id, True, fields, label or self.label(row)))
        return row

    @staticmethod
    def label(row):
        return str(
            row.get("name")
            or row.get("ssid")
            or row.get("model")
            or row.get("prefix")
            or row.get("address")
            or row.get("mac_address")
            or row["id"]
        )

    def reference(self, path, keys, required, defaults=None):
        """Reuse matching reference data without overwriting existing records."""
        row = self.find(path, **keys)
        if row is None:
            row = self._create(path, {**keys, **required, **(defaults or {})})
        elif not matches(row, required):
            raise SyncError(
                f"{path}: {self.label(row)!r} does not match the configuration. Check the mapping."
            )
        return row["id"]

    def managed(self, path, keys, fields, defaults=None):
        row = self.find(path, **keys)
        if row is None:
            return self._create(path, {**keys, **(defaults or {}), **fields, "tags": [self.tag]})
        self.update(path, row, fields)
        return row

    def is_managed(self, row):
        return self.tag in value(row.get("tags", []))

    def update(self, path, row, fields):
        if not self.is_managed(row):
            raise SyncError(
                f"{path}: {self.label(row)!r} is not managed by {self.slug}. "
                "Resolve the name conflict before importing."
            )
        diff = {k: v for k, v in fields.items() if value(row.get(k)) != value(v)}
        if diff:
            before = {key: value(row.get(key)) for key in diff}
            self.changes.append(Change(path, row["id"], False, diff, self.label(row), before))
            row.update(diff)

    def firewall_snapshot(self, data):
        # Config context tags are filter slugs, not the numeric IDs used by tagged models.
        path = "extras/config-contexts"
        name = self.slug + "-firewall"
        guard = {
            "sites": [self.site],
            "tags": [self.slug],
            "is_active": False,
            "description": "UniFi firewall inventory (read-only snapshot)",
        }
        row = self.find(path, name=name)
        if row is None:
            if any(data.values()):
                self._create(path, {"name": name, **guard, "data": {"unifi_firewall": data}})
            return
        if (
            not matches(row, guard)
            or row.get("data_source")
            or row.get("profile")
            or set(row.get("data", {})) != {"unifi_firewall"}
        ):
            raise SyncError(f"Check ownership, site and inactive status of config context {name!r}.")
        previous = row["data"]["unifi_firewall"]
        if (
            not isinstance(previous, dict)
            or set(previous) - {"classic", "zones"}
            or not all(isinstance(v, list) for v in previous.values())
        ):
            raise SyncError(f"Invalid managed firewall inventory in {name!r}.")
        if previous.keys() - data.keys():
            self.notes.append("Keeping firewall rules for APIs not read on this run.")
        updated = {"unifi_firewall": {**previous, **data}}
        if row["data"] != updated:
            self.changes.append(Change(path, row["id"], False, {"data": updated}, name))
            row["data"] = updated

    def run(self, apply=False):
        ids = {}

        def resolve(v):
            if isinstance(v, dict):
                return {k: resolve(item) for k, item in v.items()}
            if isinstance(v, list):
                return [resolve(item) for item in v]
            if isinstance(v, int) and v < 0:
                return ids[v]
            return v

        planned = {c.object_id: c.label for c in self.changes if c.create}

        def describe(v):
            if isinstance(v, dict):
                return "{" + ", ".join(f"{k}={describe(item)}" for k, item in v.items()) + "}"
            if isinstance(v, list):
                return "[" + ", ".join(describe(item) for item in v) + "]"
            if isinstance(v, int) and v < 0:
                return repr(planned[v])
            return repr(v)

        for note in self.notes:
            print(f"Note: {note}")
        for change in self.changes:
            action = "Create" if change.create else "Update"
            fields = []
            for key, new in change.fields.items():
                if key == "data":
                    counts = [f"{family}={len(rows)}" for family, rows in new["unifi_firewall"].items()]
                    fields.append("rules " + ", ".join(counts))
                    continue
                if key == "comments":
                    fields.append("sync marker updated")
                    continue
                if change.create and key in (
                    "tags",
                    "color",
                    "name",
                    "mac_address",
                    "ssid",
                    "address",
                    "prefix",
                ):
                    continue
                # Do not echo existing free-form descriptions, which may contain private notes.
                if key == "description" and not change.create:
                    fields.append("description from source")
                    continue
                old = f"{change.before[key]!r} -> " if key in change.before else ""
                fields.append(f"{key}={old}{describe(new)}")
            details = f" ({', '.join(fields)})" if fields else ""
            print(f"{action} {change.path} {change.label!r}{details}")
            if not apply:
                continue
            path = f"/{change.path}/"
            body = {k: v if k == "data" else resolve(v) for k, v in change.fields.items()}
            if change.create:
                result = self.client.request("POST", path, body)
                if not isinstance(result, dict) or type(result.get("id")) is not int or result["id"] <= 0:
                    raise SyncError(f"{path}: NetBox returned no valid ID. Check the inventory.")
                ids[change.object_id] = result["id"]
            else:
                self.client.request("PATCH", f"{path}{resolve(change.object_id)}/", body)
        created = sum(c.create for c in self.changes)
        print(
            f"{'Applied' if apply else 'Dry run'}: {created} new, "
            f"{len(self.changes) - created} updates, 0 deletions."
        )
