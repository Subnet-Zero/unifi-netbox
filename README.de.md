# UniFi nach NetBox

[English](README.md) · [Downloads](https://github.com/Subnet-Zero/unifi-netbox/releases) · [Einrichtung und Einstellungen](docs/guide.de.md) · [MIT-Lizenz](LICENSE)

UniFi weiß schon, an welchem Port meines Switches der Access Point hängt. Ich hätte das gern auch in NetBox, ohne alles noch mal abzutippen.

Ich bin kein Entwickler. Ich habe beschrieben, was ich brauche, und das Skript mit KI geschrieben. Getestet habe ich es mit meinem eigenen UniFi-OS-Controller und einer separaten NetBox-Instanz (4.7.8).

## Was das Skript macht

Es liest einen Standort aus UniFi Network und zeigt dir, was es in NetBox anlegen oder ändern würde.

- Geräte, Ports, Kabel, Verbindungsgeschwindigkeiten und PoE-Verbrauch
- VLANs, IP-Präfixe, Management-Adressen und WLANs
- Verbundene Clients und DHCP-Reservierungen
- Firewall-Regeln und VPN-Tunnel zur Dokumentation

Wenn du möchtest, übernimmt das Skript auch virtuelle Maschinen und LXC-Container aus Proxmox VE sowie Dienste mit veröffentlichten Ports aus Docker.

**Erst mit `--apply` schreibt das Skript in NetBox.** Es löscht keine Objekte und ändert nichts in UniFi, Proxmox oder Docker. Geräte und Clients, die fehlen, markiert es standardmäßig nach 30 Tagen als offline.

## Ohne Zugangsdaten ausprobieren

Du brauchst Python ab 3.11 unter Linux, macOS oder WSL. Die Python-Standardbibliothek reicht.

Klone das Repo oder wähle auf GitHub **Code → Download ZIP** und entpacke die Datei. Öffne im Ordner dieser README ein Terminal und starte die Demo.

```sh
python3 -m unifi_netbox --demo
```

Die Demo zeigt dir, was das Skript in NetBox anlegen würde, etwa ein Kabel zwischen Switch und Access Point. Sie nutzt Beispieldaten und braucht keine Netzwerkverbindung.

## Im eigenen Netz

Für die erste Vorschau reichen ein lokaler UniFi-Benutzer mit Leserechten in Network und ein API-Token der Version 2 mit Leserechten für NetBox 4.7.

Alle UniFi-Funktionen sind standardmäßig aktiv. Prüfe vor dem Import, wer in NetBox Clientnamen, Adressen und Firewall-Regeln sehen darf.

[Standort verbinden](docs/guide.de.md#eigenen-standort-verbinden) · [Umfang einstellen](docs/guide.de.md#umfang-einstellen) · [Rechte prüfen](docs/guide.de.md#rechte-und-zugangsdaten)

Wenn etwas schiefgeht, öffne gern ein Issue. Gib an, welche Versionen von UniFi Network, NetBox und dem Skript du verwendest. Entferne Zugangsdaten und Angaben zu deinem Netz aus Fehlermeldungen, bevor du sie teilst.
