# UniFi to NetBox

[Deutsch](README.de.md) · [Downloads](https://github.com/Subnet-Zero/unifi-netbox/releases) · [Setup and configuration](docs/guide.md) · [MIT license](LICENSE)

UniFi already knows which switch port my access point is plugged into. I wanted NetBox to know too, without having to type it all in again.

I’m not a developer. I described what I wanted and used AI to write the script. I tested it with my own UniFi OS controller and a separate instance of NetBox 4.7.8.

## What it does

The script reads one UniFi Network site and shows you what it would add or update in NetBox.

- Devices, ports, cables, link speeds and PoE readings
- VLANs, IP prefixes, management addresses and Wi-Fi networks
- Connected clients and DHCP reservations
- Firewall rules and VPN tunnels for documentation

You can also import VMs and LXC containers from Proxmox VE and published services from Docker.

**Only `--apply` writes to NetBox.** The script never deletes objects or changes anything in UniFi, Proxmox or Docker. By default, it marks missing devices and clients offline after 30 days.

## Try it offline

You need Python 3.11 or later on Linux, macOS or WSL. No extra Python packages are required.

Clone this repository or choose **Code → Download ZIP** on GitHub and extract the ZIP. Open a terminal in the folder containing this README and run the demo.

```sh
python3 -m unifi_netbox --demo
```

The demo shows what the script would add to NetBox, including a cable between a switch and an access point. It uses sample data and needs no credentials or network connection.

## Use your own network

For the first preview, use a local UniFi account with read access to Network and a read-only v2 API token for NetBox 4.7.

All UniFi features are on by default. Check who can see client names, addresses and firewall rules in NetBox before you import them.

[Connect your site](docs/guide.md#connect-your-site) · [Choose what to import](docs/guide.md#choose-what-to-import) · [Check permissions](docs/guide.md#permissions-and-credentials)

If something goes wrong, please open an issue with your UniFi Network, NetBox and script versions. Remove credentials and network details from any error messages you share.
