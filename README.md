# UniFi to NetBox

[Deutsche Anleitung](README.de.md) · [MIT license](LICENSE)

Preview a UniFi Network site in NetBox and keep its inventory up to date. The tool reads adopted devices, cabling, port measurements, networks, Wi-Fi, clients, DHCP reservations, firewall rules and VPN tunnels. Proxmox VE and Docker are optional.

**The default run only reads inventory.** Only `--apply` writes to NetBox. The tool never deletes objects or changes the source systems.

## Try it offline

Use Python 3.11 or later on Linux, macOS or WSL. The app needs no third-party Python packages. Save `unifi-netbox.pyz` in a working directory and run the sample site.

```sh
python3 unifi-netbox.pyz --demo
```

The demo includes a wired access point, a printer with a DHCP reservation, a firewall rule and a VPN tunnel. It uses no credentials or network connections.

If you have the **source ZIP**, extract it and run `python3 -m unifi_netbox --demo` from the directory containing this README. Substitute `python3 -m unifi_netbox` for `python3 unifi-netbox.pyz` throughout. For a **wheel**, install it in a virtual environment with `python3 -m pip install ./unifi_netbox-*.whl` and use the command `unifi-netbox`.

## Connect your site

1. Create a local UniFi account with read access to Network for the selected site. The account must be able to sign in without an interactive challenge. Use a NetBox 4.7 installation and a v2 API token. A read-only token is enough for the preview.
2. Run `python3 unifi-netbox.pyz --init` in a private working directory. This writes [the template](unifi_netbox/config.example.toml) to `config.toml` without replacing an existing file.
3. Edit both HTTPS URLs, the NetBox site name and slug, and the UniFi username. Use the base URL without `/api`. An existing NetBox site's name and slug must match. In UniFi, `site` is the internal key, often `default`. Keep the optional sections commented out.
4. Set `controller = "classic"` under `[unifi]` only for a standalone Network Server, typically at `https://network.example.org:8443`. UniFi OS is the default. For a private CA, set `ca_file` in the relevant section to a trusted PEM certificate. Check the hostname on the certificate.
5. Store the credentials and inspect the preview.

```sh
python3 unifi-netbox.pyz --setup
python3 unifi-netbox.pyz
```

Enter the entire NetBox v2 token without the word `Bearer`, then the local UniFi password. The prompt hides both values. Check the site, VLAN assignments, names and primary addresses in the preview.

6. When the plan matches your inventory, use a write-enabled token with the permissions below. Run the import once and verify it.

```sh
python3 unifi-netbox.pyz --apply
python3 unifi-netbox.pyz --dry-run
```

With unchanged sources, the second run should end with `Dry run: 0 new, 0 updates, 0 deletions.`

## What goes into NetBox

| Source | NetBox result |
|---|---|
| Site | Reuse or create the site, manufacturer, device types, roles, tag and groups. |
| Adopted hardware | Name, model, role, serial if supplied, firmware in the description, and a virtual `Mgmt` interface with its primary MAC. |
| Ports | `Port N`, administrative state, native VLAN and tagged VLANs for `block_all`, `auto` and `custom` profiles. A disconnected cable does not disable a port. Unknown profiles leave VLAN fields untouched. |
| Networks | The sync groups VLANs by site and creates IPv4 and IPv6 prefixes in global IPAM with the matching site and VLAN. It skips WAN and VPN subnets. |
| Management address | The reported IPv4 or IPv6 address becomes the primary address for its family on the device. The most specific local subnet determines the mask. Without a match, the sync uses /32 or /128. |
| Wi-Fi | SSID, status and VLAN in the site's wireless group. Duplicate SSIDs within a site stop the import. |
| Cabling | Physical connections between adopted devices as NetBox cables. Both ports must be identifiable. The sync skips wireless uplinks, ambiguous reports and occupied ports. It leaves existing cables in place when a connection moves. |
| Port readings | Reported link speed in Kbit/s and a PoE reading in watts in the interface description. The sync keeps other text and the last valid reading when a measurement is missing. |
| Connected clients | A device named `client-<mac>` with the role UniFi Client, a MAC address and a `Client` interface with its reported addresses. The description includes the client name and, when available, the switch port or access point and SSID. A new randomized MAC produces a new record. |
| DHCP reservations | Fixed addresses with status Reserved and a MAC in the description, even for offline clients. A matching live or management address uses the same IP record. When a client changes address, replaced records of the same kind are marked Deprecated. The sync can reassign a former client address when DHCP reuses it. |
| Firewall | An inactive, site-specific NetBox config context named `unifi-sync-<site_slug>-firewall`. Its JSON records rule order, action, protocol, criteria, ports and schedule when reported. Group and zone references use controller IDs. The preview shows rule counts. |
| VPN | NetBox tunnels for configured IPsec, WireGuard, OpenVPN, GRE, L2TP and PPTP networks. The site slug and network ID identify the tunnel. The description shows the name, protocol, reported peer and remote networks within 200 characters. Only an explicit connection report sets Active. Otherwise the status is Planned or Disabled. Unknown tunnel types produce a note. |

### Choose what to import

All UniFi features default to on, including when a setting is absent. Before updating an existing schedule, consider who can see client names, MACs, IPs, firewall policies and VPN peers in NetBox and your logs. The sync omits Wi-Fi passwords, VPN keys and raw VPN configurations. It never deploys rules or establishes tunnels.

Set any of these options to `false` under `[unifi]` to skip it. The [example configuration](unifi_netbox/config.example.toml) contains each switch once.

| Option | What it controls |
|---|---|
| `prefixes`, `management_ips`, `wlans` | IPAM prefixes, management addresses and wireless LANs, independently. Address masks still use local subnets when prefix creation is off. |
| `topology`, `poe`, `port_speeds` | Physical cables, power readings and link speeds, independently. Turn off PoE to avoid frequent changes from fluctuating readings. |
| `clients`, `dhcp` | Connected devices and fixed DHCP mappings, independently. With only DHCP enabled, new reservations do not create client devices. |
| `firewall`, `vpn` | Firewall inventory and configured VPN tunnels, independently. |
| `cleanup` | Missing-device tracking and status changes. |

If a DHCP reservation disagrees with a connected client or another reservation about the MAC for an IP, the default `dhcp_conflicts = "stop"` stops the run before writing. Check the assignments in UniFi. Set `dhcp_conflicts = "skip"` to omit only disputed addresses. The preview lists each skipped IP. The sync leaves its IPAM record untouched and still imports the client devices. Management IP conflicts and conflicts with unrelated NetBox records still stop the run.

The default `firewall_api = "auto"` reads classic rules and zone policies. If one endpoint returns HTTP 404 or 405, the sync uses the other and retains any previously imported rules from the unavailable API. To query only one API, choose `"classic"` or `"zones"`. Permission failures stop the import before writing. If the controller has no firewall API, set `firewall = false`.

### Missing devices

By default, the first applied run that no longer sees a managed device or client records the UTC date in a marker at the end of its NetBox comments. Existing notes stay intact. After 30 days, a subsequent applied run marks it Offline. A returning device becomes Active again if the sync changed its status. A disconnected but still adopted device remains in the inventory.

Adjust the existing lines under `[unifi]` to change this behavior.

```toml
cleanup = true
cleanup_after_days = 30
cleanup_action = "offline"
reactivate = true
```

Choose 0 for immediate action or up to 3650 days. Choose `"decommissioning"` to mark equipment for retirement. Set `reactivate = false` to leave the status unchanged on return. Disabling client imports also excludes clients from cleanup. An empty list of adopted devices or a mismatched reported total stops the run. The sync never removes objects. Review old addresses, cables, services and tunnels manually.

### Controller APIs

UniFi OS uses `/api/auth/login` and the prefix `/proxy/network`. The classic server uses `/api/login` and no prefix. Under `/api/s/{site}/`, the sync reads `stat/device`, `rest/networkconf` and, when enabled, `rest/wlanconf`, `stat/sta`, `rest/user` and `rest/firewallrule`. Zone policies use `/v2/api/site/{site}/firewall-policies`. These local endpoints can change. Run the preview after a Network update.

### Existing inventory

Use a distinct NetBox site and a stable slug for each UniFi site. The tag `unifi-sync-<site_slug>` identifies managed objects. Adding it manually authorizes changes to the matching fields. Matching reference data can be shared. The tool stops on untagged inventory conflicts, occupied addresses or ambiguous matches. Check device type interface templates for names such as `Mgmt` and `Port 1` before importing. NetBox creates those interfaces automatically.

A device rename normally follows its serial number or existing management MAC. Check hardware replacements manually. When a managed IP changes, its address is updated in place. The [cleanup settings](#missing-devices) control what happens when devices disappear.

### Permissions and credentials

Give the integration account read access to all relevant objects at the site, including those managed by others. For `--apply`, allow creation of missing objects and changes to managed objects. Delete permission is unnecessary.

| Feature | NetBox models |
|---|---|
| Base inventory | Site, Tag, Manufacturer, Device Type, Device Role, Device, Interface, MAC Address, VLAN Group, VLAN. Read Interface Templates when reusing device types. |
| Management IPs and Wi-Fi | IP Address, Wireless LAN Group, Wireless LAN |
| Cabling and IPAM | Cable, Prefix and IP Address. Clients also use the base inventory models. |
| Firewall and VPN | Config Context and Tunnel |
| Proxmox VE | Cluster Type, Cluster, Virtual Machine |
| Docker | Service and read access to the parent device or VM |

Each credential file must be a regular file owned by the account running the command, mode `600` or `400`. Use a single UTF-8 line. Symlinks and credentials in TOML are rejected. `--setup` creates missing files only. To rotate a token, replace the contents of its protected file. Keep configuration, credentials and logs private. Output contains inventory details and IP addresses. TLS certificate verification stays enabled and redirects are refused.

## Optional sources

**Proxmox VE.** Uncomment the `[proxmox]` block and set the cluster and nodes. Grant the user and a privilege-separated token `VM.Audit` for the selected guests. Supply the token ID as `user@realm!name` and enter only its secret during `--setup`. The sync reads QEMU and LXC guests by node, matches by cluster and VMID and updates name, status, vCPUs, memory and disk. Set `ram_base` and `disk_base` to the corresponding NetBox settings, each 1000 by default or 1024 for binary units. NetBox computes disk totals itself for VMs with individual virtual disks. An empty guest inventory stops the run.

**Docker.** Add a `[[docker]]` block per target with a Docker CLI context and either `vm` or `device`. The parent must be unique at this site. It can already exist or be created in this run. Check access with `docker --context default ps`. Access to a Docker socket can grant full host control. Use a suitably restricted context. Each running container with published ports becomes a service. A mapping of `8443->443/tcp` produces `tcp/8443`. Unpublished ports and host-network containers without port mappings are skipped.

## Operation

Use `--config /absolute/path/config.toml` for a separate configuration. Relative file paths resolve from that file. For scheduled jobs, use absolute paths to Python, the app and the configuration, and prevent overlapping runs for the same site.

The tool builds the whole plan before writing. NetBox applies individual requests, so a failed run may have created or updated some objects. Resolve the reported error and run the preview again. Exit code 0 means success, 1 means a configuration or sync failure, 2 means invalid arguments and 130 means interruption during sync.

For an update, keep the old app and configuration. Run the new file with the same `--config` and review the preview before switching the schedule. `--version` shows the installed version.

## Development

Run `python3 -m unittest discover -s tests` from the source directory. The HTTPS tests use OpenSSL with `-addext` and synthetic data. Use `python3 tools/package.py --out dist` for the portable app and source ZIP. Choose a fresh output directory for each build. Use `python3 -m pip wheel --no-deps . --wheel-dir dist` for a wheel.
