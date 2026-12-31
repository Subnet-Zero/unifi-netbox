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

    def _create(self, path, fields):
        self.new_id -= 1
        row = dict(fields, id=self.new_id)
        self.rows(path).append(row)
        self.changes.append(Change(path, self.new_id, True, fields, self.label(row)))
        return row

    @staticmethod
    def label(row):
        return str(
            row.get("name")
            or row.get("ssid")
            or row.get("model")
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

    def update(self, path, row, fields):
        if self.tag not in value(row.get("tags", [])):
            raise SyncError(
                f"{path}: {self.label(row)!r} is not managed by {self.slug}. "
                "Resolve the name conflict before importing."
            )
        diff = {k: v for k, v in fields.items() if value(row.get(k)) != value(v)}
        if diff:
            before = {key: value(row.get(key)) for key in diff}
            self.changes.append(Change(path, row["id"], False, diff, self.label(row), before))
            row.update(diff)

    def run(self, apply=False):
        ids = {}

        def resolve(v):
            if isinstance(v, list):
                return [resolve(item) for item in v]
            if isinstance(v, int) and v < 0:
                return ids[v]
            return v

        planned = {c.object_id: c.label for c in self.changes if c.create}

        def describe(v):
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
                if change.create and key in ("tags", "color", "name", "mac_address", "ssid", "address"):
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
            body = {k: resolve(v) for k, v in change.fields.items()}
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
