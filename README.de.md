# UniFi nach NetBox

[English guide](README.md) · [MIT-Lizenz](LICENSE)

Das Skript übernimmt UniFi-Geräte, Verkabelung, Portdaten, Netze, WLANs, Clients, DHCP-Reservierungen, Firewall-Regeln und VPN-Tunnel in NetBox. Proxmox VE und Docker kannst du einzeln zuschalten.

**Der erste Lauf zeigt nur eine Vorschau.** Erst `--apply` schreibt in NetBox. Das Werkzeug löscht keine Objekte und ändert nichts an den Quellsystemen.

## Ohne Zugangsdaten ausprobieren

Du brauchst Python ab 3.11 unter Linux, macOS oder WSL. Die Python-Standardbibliothek reicht. Speichere `unifi-netbox.pyz` in einem Arbeitsordner und starte das Beispiel.

```sh
python3 unifi-netbox.pyz --demo
```

Die Demo zeigt unter anderem einen verkabelten Access Point, einen Drucker mit DHCP-Reservierung, eine Firewall-Regel und einen VPN-Tunnel. Sie baut keine Verbindung auf.

Wenn du das **Quellcode-ZIP** hast, entpacke es und starte im Ordner dieser Anleitung `python3 -m unifi_netbox --demo`. Ersetze in allen weiteren Befehlen `python3 unifi-netbox.pyz` durch `python3 -m unifi_netbox`. Ein **Wheel** installierst du in einer virtuellen Umgebung mit `python3 -m pip install ./unifi_netbox-*.whl`. Danach genügt der Befehl `unifi-netbox`.

## Eigenen Standort verbinden

1. Lege in UniFi einen lokalen Benutzer mit Leserechten in Network für den gewünschten Standort an. Der Benutzer muss sich ohne interaktive Bestätigung anmelden können. Für NetBox 4.7 brauchst du einen API-Token der Version 2. Zum Ausprobieren reichen Leserechte.
2. Führe `python3 unifi-netbox.pyz --init` in einem privaten Arbeitsordner aus. Der Befehl legt [die Vorlage](unifi_netbox/config.example.toml) als `config.toml` an. Bestehende Dateien bleiben erhalten.
3. Trage beide HTTPS-Adressen ohne `/api`, den Namen und Slug des NetBox-Standorts und den lokalen UniFi-Benutzernamen ein. Bei einem vorhandenen NetBox-Standort müssen Name und Slug stimmen. In UniFi ist `site` der interne Schlüssel, meist `default`. Lass die optionalen Abschnitte zunächst auskommentiert.
4. Nur beim klassischen, selbst gehosteten Network Server setzt du unter `[unifi]` die Option `controller = "classic"`. Er läuft oft auf Port 8443. Die Voreinstellung ist UniFi OS. Bei einer eigenen Zertifizierungsstelle gib im jeweiligen Abschnitt mit `ca_file` das vertrauenswürdige PEM-Zertifikat an. Der Hostname muss im Zertifikat stehen.
5. Richte die Zugänge ein und prüfe die Vorschau.

```sh
python3 unifi-netbox.pyz --setup
python3 unifi-netbox.pyz
```

Gib zuerst den vollständigen NetBox-Token ohne das Wort `Bearer` ein, danach das UniFi-Passwort. Beide Eingaben bleiben verdeckt. Prüfe Standort, Namen, VLANs und primäre Adressen in der Vorschau.

6. Wenn die Vorschau stimmt, verwende einen Token mit Schreibrechten. Übernimm die Änderungen und prüfe das Ergebnis.

```sh
python3 unifi-netbox.pyz --apply
python3 unifi-netbox.pyz --dry-run
```

Bei unveränderten Quellen endet der zweite Lauf mit `Dry run: 0 new, 0 updates, 0 deletions.`

## Was in NetBox ankommt

| Quelle | Ergebnis |
|---|---|
| Standort | Standort, Hersteller, Gerätetypen, Rollen, Tag und Gruppen. Passende Stammdaten werden wiederverwendet. |
| Adoptierte Geräte | Name, Modell, Rolle, Seriennummer sofern vorhanden, Firmware in der Beschreibung und eine virtuelle Schnittstelle `Mgmt` mit primärer MAC-Adresse. |
| Ports | `Port N`, administrative Freigabe, natives VLAN und erlaubte VLANs bei den Profilen `block_all`, `auto` und `custom`. Ein gezogenes Kabel deaktiviert den Port nicht. Bei unbekannten Profilen bleiben die VLAN-Felder unverändert. |
| Netze | VLANs in einer Gruppe je Standort. Für lokale IPv4- und IPv6-Netze entstehen Präfixe im globalen IPAM mit Standort und zugehörigem VLAN. WAN- und VPN-Netze bleiben dabei außen vor. |
| Management-Adresse | Die gemeldete IPv4- oder IPv6-Adresse wird zur primären Geräteadresse ihrer Familie. Das genaueste passende lokale Netz bestimmt die Präfixlänge. Ohne Treffer gilt /32 oder /128. |
| WLAN | SSID, Status und VLAN in der WLAN-Gruppe des Standorts. Doppelte SSIDs am gleichen Standort stoppen den Lauf. |
| Verkabelung | NetBox-Kabel zwischen adoptierten Geräten, wenn UniFi beide Anschlüsse eindeutig meldet. Bei Funkverbindungen, widersprüchlichen Angaben oder belegten Ports entfällt das Kabel. Beim Umstecken bleibt das bisherige Kabel in NetBox erhalten. |
| Portdaten | Gemeldete Geschwindigkeit in Kbit/s und PoE-Verbrauch in Watt in der Schnittstellenbeschreibung. Eigener Text bleibt erhalten. Fehlt ein Messwert, bleibt der letzte gültige Wert stehen. |
| Verbundene Clients | Ein Gerät namens `client-<mac>` mit der Rolle UniFi Client, MAC-Adresse und der Schnittstelle `Client` mit den gemeldeten IP-Adressen. Die Beschreibung enthält den Clientnamen und, falls bekannt, Switch-Port oder Access Point und SSID. Eine neue zufällige MAC ergibt einen neuen Eintrag. |
| DHCP-Reservierungen | Feste Adressen mit Status Reserviert und MAC in der Beschreibung, auch für getrennte Clients. Stimmen Reservierung und aktuelle Client- oder Management-IP überein, gibt es nur einen Eintrag. Ersetzte Client-Adressen derselben Art erhalten den Status Deprecated. Bei einer Neuvergabe kann das Skript die Adresse einem anderen Client zuordnen. |
| Firewall | Ein inaktiver NetBox-Konfigurationskontext namens `unifi-sync-<site_slug>-firewall` je Standort. Die JSON-Daten enthalten Reihenfolge, Aktion, Protokoll, Bedingungen, Ports und Zeitplan, soweit gemeldet. Gruppen und Zonen erscheinen mit ihrer UniFi-ID. Die Vorschau zeigt die Anzahl der Regeln. |
| VPN | NetBox-Tunnel für konfigurierte IPsec-, WireGuard-, OpenVPN-, GRE-, L2TP- und PPTP-Netze. Standort-Slug und Netz-ID kennzeichnen den Tunnel. Die Beschreibung enthält auf bis zu 200 Zeichen Name, Protokoll, gemeldete Gegenstelle und entfernte Netze. Nur eine ausdrücklich gemeldete Verbindung gilt als aktiv. Sonst lautet der Status Geplant oder Deaktiviert. Bei unbekannten Tunneltypen erscheint ein Hinweis. |

### Umfang einstellen

Alle UniFi-Funktionen sind standardmäßig eingeschaltet. Das gilt auch, wenn eine Option in einer vorhandenen Konfiguration fehlt. Prüfe vor dem Umstellen eines Zeitplans, wer in NetBox und in den Protokollen Clientnamen, MACs, IPs, Firewall-Regeln und VPN-Gegenstellen sehen darf. WLAN-Passwörter, VPN-Schlüssel und vollständige VPN-Konfigurationen bleiben außen vor. Das Skript spielt keine Regeln ein und baut keine Tunnel auf.

Setze die gewünschte Option unter `[unifi]` auf `false`, um sie abzuschalten. In der [Vorlage](unifi_netbox/config.example.toml) steht jeder Schalter genau einmal.

| Option | Funktion |
|---|---|
| `prefixes`, `management_ips`, `wlans` | IPAM-Präfixe, Management-Adressen und WLANs einzeln steuern. Die Masken der IP-Adressen richten sich auch bei abgeschaltetem Präfiximport nach den lokalen Netzen. |
| `topology`, `poe`, `port_speeds` | Kabel, Leistungsaufnahme und Geschwindigkeit einzeln steuern. Bei häufig wechselnden Messwerten kannst du mit `poe = false` die Zahl der Änderungen reduzieren. |
| `clients`, `dhcp` | Verbundene Geräte und feste DHCP-Zuordnungen getrennt steuern. Ist nur DHCP aktiv, erzeugen neue Reservierungen keine Client-Geräte. |
| `firewall`, `vpn` | Firewall-Regeln und konfigurierte VPN-Tunnel getrennt steuern. |
| `cleanup` | Fehlende Geräte erfassen und ihren Status ändern. |

Wenn eine DHCP-Reservierung und ein verbundener Client oder zwei Reservierungen für dieselbe IP unterschiedliche MACs melden, stoppt der Lauf vor dem Schreiben. Prüfe die Zuordnung in UniFi. Mit `dhcp_conflicts = "skip"` lässt du nur die strittige Adresse aus. Das Skript meldet sie in der Vorschau und lässt ihren vorhandenen IPAM-Eintrag unverändert. Die Client-Geräte bleiben im Import. Konflikte mit Management-Adressen oder fremden NetBox-Einträgen stoppen den Lauf weiterhin. Mit `dhcp_conflicts = "stop"` gilt wieder die Voreinstellung.

Mit `firewall_api = "auto"` liest das Skript klassische Regeln und Zonenregeln. Meldet eine Schnittstelle HTTP 404 oder 405, nutzt das Skript die andere. Bereits erfasste Regeln der fehlenden Schnittstelle bleiben erhalten. Mit `"classic"` oder `"zones"` fragst du nur eine Variante ab. Fehlende Leserechte stoppen den Lauf vor dem ersten Schreibzugriff. Hat der Controller keine Firewall-API, setze `firewall = false`.

### Verschwundene Geräte

Fehlt ein verwaltetes Gerät oder ein Client beim Abgleich mit `--apply`, vermerkt das Skript den ersten Fehltag in UTC am Ende des NetBox-Kommentars. Eigene Notizen bleiben erhalten. Nach 30 Tagen setzt der nächste Schreibdurchlauf den Status auf Offline. Kehrt das Gerät zurück, setzt das Skript selbst geänderte Statuswerte wieder auf Aktiv. Ein ausgeschaltetes, weiterhin adoptiertes Gerät bleibt im Bestand.

Ändere die vorhandenen Zeilen unter `[unifi]`, um das Verhalten anzupassen.

```toml
cleanup = true
cleanup_after_days = 30
cleanup_action = "offline"
reactivate = true
```

Du kannst 0 für sofortiges Markieren oder bis zu 3650 Tage wählen. Mit `"decommissioning"` markierst du Geräte zur Ausmusterung. Bei `reactivate = false` bleibt der Status bei der Rückkehr unverändert. Ist der Clientimport abgeschaltet, bleiben Clients von der Bereinigung ausgenommen. Eine leere Liste adoptierter Geräte oder eine abweichende gemeldete Gesamtzahl stoppt den Lauf. Das Skript löscht keine Objekte. Prüfe alte Adressen, Kabel, Dienste und Tunnel von Hand.

### Schnittstellen des Controllers

UniFi OS verwendet `/api/auth/login` und das Präfix `/proxy/network`. Der klassische Server nutzt `/api/login` ohne Präfix. Unter `/api/s/{site}/` liest das Skript `stat/device`, `rest/networkconf` und je nach Auswahl `rest/wlanconf`, `stat/sta`, `rest/user` und `rest/firewallrule`. Zonenregeln kommen aus `/v2/api/site/{site}/firewall-policies`. Die lokalen Schnittstellen können sich ändern. Prüfe die Vorschau nach einem Network-Update.

### Vorhandener Bestand

Verwende je UniFi-Standort einen eigenen NetBox-Standort und behalte den Slug bei. Der Tag `unifi-sync-<site_slug>` markiert verwaltete Objekte. Wer ihn manuell vergibt, erlaubt dem Werkzeug, die betroffenen Felder zu ändern. Bei Konflikten mit unmarkierten Objekten, belegten Adressen oder mehrdeutigen Treffern stoppt der Lauf. Prüfe bei vorhandenen Gerätetypen die Schnittstellenvorlagen. Bei Namen wie `Mgmt` oder `Port 1` würde NetBox dieselben Ports schon beim Anlegen des Geräts erzeugen.

Bei einer Umbenennung findet das Werkzeug das Gerät über die Seriennummer oder die bekannte Management-MAC wieder. Prüfe einen Gerätetausch von Hand. Eine geänderte Management-IP aktualisiert es am bestehenden Eintrag. Für fehlende Geräte gelten die [Einstellungen zur Bereinigung](#verschwundene-geräte).

### Rechte und Zugangsdaten

Der NetBox-Benutzer braucht Leserechte für die betroffenen Bestände inklusive fremder Objekte am Standort. Mit `--apply` muss er fehlende Objekte anlegen und verwaltete Objekte ändern dürfen. Löschrechte sind überflüssig.

| Funktion | NetBox-Modelle |
|---|---|
| Grundbestand | Standort, Tag, Hersteller, Gerätetyp, Geräterolle, Gerät, Schnittstelle, MAC-Adresse, VLAN-Gruppe, VLAN. Zum Wiederverwenden von Gerätetypen braucht er Lesezugriff auf Schnittstellenvorlagen. |
| Management-IPs und WLANs | IP-Adresse, WLAN-Gruppe, WLAN |
| Verkabelung und IPAM | Kabel, Präfix und IP-Adresse. Clients nutzen zusätzlich die Modelle des Grundbestands. |
| Firewall und VPN | Konfigurationskontext und Tunnel |
| Proxmox VE | Cluster-Typ, Cluster, virtuelle Maschine |
| Docker | Dienst und Lesezugriff auf das Zielgerät oder die Ziel-VM |

Jeder Zugang steht in einer eigenen UTF-8-Datei mit einer Zeile. Die Datei muss dem ausführenden Benutzer gehören und die Rechte `600` oder `400` haben. Symlinks und Zugangsdaten in der TOML-Datei werden abgewiesen. `--setup` legt fehlende Dateien an. Für einen Wechsel ersetzt du den Inhalt der geschützten Datei. Halte Konfiguration, Zugänge und Protokolle privat. Die Ausgabe enthält Inventardaten und IP-Adressen. Die TLS-Prüfung bleibt aktiv. Das Werkzeug folgt keinen Weiterleitungen.

## Optionale Quellen

**Proxmox VE.** Aktiviere den Abschnitt `[proxmox]` und trage Cluster und Knoten ein. Benutzer und Token mit getrennten Rechten benötigen `VM.Audit` für die gewünschten Gäste. Die Token-ID hat die Form `benutzer@pve!name`. Bei `--setup` gibst du nur den geheimen Teil ein. Der Import liest QEMU- und LXC-Gäste je Knoten, ordnet sie über Cluster und VMID zu und aktualisiert Name, Status, vCPUs, Arbeitsspeicher und Plattengröße. Setze `ram_base` und `disk_base` wie in NetBox, jeweils 1000 als Standard oder 1024 für binäre Einheiten. Bei einzeln erfassten virtuellen Platten berechnet NetBox die Gesamtkapazität selbst. Eine leere Gästeliste über alle Knoten stoppt den Lauf.

**Docker.** Aktiviere je Ziel einen Abschnitt `[[docker]]` mit Docker-Kontext und entweder `vm` oder `device`. Das Ziel muss am Standort eindeutig sein. Es kann bereits existieren oder im selben Lauf entstehen. Prüfe den Zugriff mit `docker --context default ps`. Der Docker-Socket gibt in der Regel weitreichende Rechte auf dem Host. Verwende einen entsprechend eingeschränkten Kontext. Jeder laufende Container mit veröffentlichten Ports wird zu einem Dienst. Bei `8443->443/tcp` steht in NetBox `tcp/8443`. Reine Container-Ports und Container im Hostnetz ohne Portfreigaben entfallen.

## Betrieb und Updates

Mit `--config /pfad/config.toml` verwendest du eine andere Konfiguration. Relative Dateipfade gelten ab der TOML-Datei. Nutze im Zeitplan absolute Pfade für Python, Programm und Konfiguration. Verhindere gleichzeitige Läufe für denselben Standort.

Der Import berechnet alle Änderungen vor dem ersten Schreibzugriff. NetBox verarbeitet sie einzeln. Bei einem Fehler bleiben erfolgreiche Änderungen erhalten. Behebe die Ursache und starte mit einer Vorschau. Rückgabewert 0 bedeutet Erfolg, 1 einen Konfigurations- oder Abgleichfehler, 2 ungültige Argumente und 130 einen Abbruch während des Abgleichs.

Bei einem Update behältst du Programm und Konfiguration. Teste die neue Datei mit derselben `--config` und stelle den Zeitplan nach erfolgreicher Vorschau um. Die Version zeigt `--version`.

## Entwicklung

Starte im Quellordner `python3 -m unittest discover -s tests`. Die HTTPS-Tests verwenden OpenSSL mit `-addext` und erfundene Daten. Mit `python3 tools/package.py --out dist` erzeugst du Programm und ZIP. Nutze für jeden Bau einen neuen Ausgabeordner. Für ein Wheel dient `python3 -m pip wheel --no-deps . --wheel-dir dist`.
