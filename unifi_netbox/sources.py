"""Read inventory from each source."""

import json
import os
import re
import subprocess
from urllib.parse import quote

from .api import API, APIError, SyncError


def records(response, label):
    data = response.get("data") if isinstance(response, dict) else None
    if not isinstance(data, list) or not all(isinstance(item, dict) for item in data):
        raise SyncError(f"{label}: invalid list. Check API permissions.")
    meta = response.get("meta", {})
    for count in (meta.get("count"), meta.get("total"), response.get("totalCount")):
        if count is not None and (not str(count).isdecimal() or int(count) != len(data)):
            raise SyncError(f"{label}: incomplete inventory. Check pagination and read permissions.")
    return data


class UniFiClient:
    def __init__(self, url, username, password, site="default", ca_file=None, *, controller="unifi-os"):
        self.api = API("UniFi", url, ca_file)
        if controller == "classic":
            login, prefix = "/api/login", ""
        else:
            login, prefix = "/api/auth/login", "/proxy/network"
        self.base = prefix + "/api/s/" + quote(site, safe="") + "/"
        self.zones = prefix + "/v2/api/site/" + quote(site, safe="") + "/firewall-policies"
        response = self.api.request("POST", login, {"username": username, "password": password})
        if isinstance(response, dict) and response.get("meta", {}).get("rc") == "error":
            raise SyncError("UniFi: login failed. Check the local Network account.")

    def _read(self, path):
        response = self.api.request("GET", self.base + path)
        if isinstance(response, dict) and response.get("meta", {}).get("rc", "ok") != "ok":
            raise SyncError(f"UniFi {path}: request failed. Check site and read permissions.")
        return records(response, "UniFi")

    def devices(self):
        return [d for d in self._read("stat/device") if d.get("adopted") is True]

    def networks(self):
        return self._read("rest/networkconf")

    def clients(self):
        return self._read("stat/sta")

    def reservations(self):
        return [r for r in self._read("rest/user") if r.get("use_fixedip") is True]

    def firewall(self, mode):
        results = {}
        for api in ("classic", "zones") if mode == "auto" else (mode,):
            try:
                if api == "classic":
                    results[api] = self._read("rest/firewallrule")
                else:
                    rows = self.api.request("GET", self.zones)
                    if isinstance(rows, list):
                        rows = {"data": rows}
                    if isinstance(rows, dict) and rows.get("meta", {}).get("rc", "ok") != "ok":
                        raise SyncError("UniFi: cannot read firewall policies. Check Network permissions.")
                    results[api] = records(rows, "UniFi firewall")
            except APIError as exc:
                if mode != "auto" or exc.status not in (404, 405):
                    raise
        if not results:
            raise SyncError(
                "No supported UniFi firewall API. Check the controller or set firewall = false."
            )
        return results

    def wlans(self):
        # Discard wireless credentials and unrelated configuration.
        keys = ("name", "enabled", "networkconf_id", "vlan", "vlan_enabled")
        return [{k: row[k] for k in keys if k in row} for row in self._read("rest/wlanconf")]


class ProxmoxClient:
    def __init__(self, url, token_id, token, ca_file=None):
        if not re.fullmatch(r"[^!\s@=]+@[^!\s@=]+![A-Za-z0-9._-]+", token_id):
            raise SyncError("Proxmox: use a token ID in the form user@realm!name.")
        self.api = API("Proxmox", url, ca_file)
        self.api.headers["Authorization"] = f"PVEAPIToken={token_id}={token}"

    def guests(self, node):
        result = []
        for kind in ("qemu", "lxc"):
            path = f"/api2/json/nodes/{quote(node, safe='')}/{kind}"
            result.extend(records(self.api.request("GET", path), "Proxmox"))
        return result


def docker_containers(*, context="default"):
    return docker_rows(["docker", "--context", context, "ps", "--format", "{{json .}}"])


def docker_rows(cmd):
    env = {
        k: os.environ[k]
        for k in ("PATH", "HOME", "USER", "DOCKER_CONFIG", "SSH_AUTH_SOCK")
        if k in os.environ
    }
    try:
        output = subprocess.run(cmd, check=True, capture_output=True, timeout=30, text=True, env=env)
        rows = [json.loads(line) for line in output.stdout.splitlines() if line.strip()]
        if any(not isinstance(row, dict) or not row.get("Names") for row in rows):
            raise ValueError
        return rows
    except (OSError, subprocess.SubprocessError, ValueError):
        raise SyncError("Docker: docker ps failed. Check the CLI, context and read permissions.") from None
