# UniFi nach NetBox

[English guide](README.md) · [MIT-Lizenz](LICENSE)

Das Werkzeug übernimmt adoptierte UniFi-Geräte, Ports, VLANs, WLANs und Management-Adressen in NetBox. Proxmox VE und Docker kannst du einzeln zuschalten.

**Der erste Lauf zeigt nur eine Vorschau.** Erst `--apply` schreibt in NetBox. Das Werkzeug löscht keine Objekte und ändert nichts an den Quellsystemen.

## Ohne Zugangsdaten ausprobieren

Du brauchst Python ab 3.11 unter Linux, macOS oder WSL. Die Python-Standardbibliothek reicht. Speichere `unifi-netbox.pyz` in einem Arbeitsordner und starte das Beispiel.

```sh
python3 unifi-netbox.pyz --demo
```

Die Demo plant einen Switch, einen Access Point und ein Gastnetz. Sie baut keine Verbindung auf.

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
| Netze | VLANs in einer standortbezogenen Gruppe. Das genaueste passende Netz bestimmt die Präfixlänge der Management-Adresse. Das Werkzeug legt keine IPAM-Präfixe an. |
| Management-Adresse | Die gemeldete IPv4- oder IPv6-Adresse wird in der globalen Routingtabelle zur primären Geräteadresse ihrer Familie. Ohne passendes Netz gilt /32 oder /128. Mit `management_ips = false` entfällt der Schritt. |
| WLAN | SSID, Status und VLAN in der WLAN-Gruppe des Standorts. Mit `wlans = false` entfällt die Abfrage. Doppelte SSIDs am gleichen Standort stoppen den Lauf. |

WLAN-Passwörter, verbundene Clients, Verkabelung und aus dem Verbindungsstatus geschätzte Portgeschwindigkeiten bleiben außen vor. UniFi OS verwendet `/api/auth/login` und `/proxy/network/api/s/{site}/`, der klassische Server `/api/login` und `/api/s/{site}/`. Die Abfragen heißen `stat/device`, `rest/networkconf` und optional `rest/wlanconf`. Diese lokalen Schnittstellen können sich ändern. Prüfe die Vorschau nach einem Network-Update.

### Vorhandener Bestand

Verwende je UniFi-Standort einen eigenen NetBox-Standort und behalte den Slug bei. Der Tag `unifi-sync-<site_slug>` markiert verwaltete Objekte. Wer ihn manuell vergibt, erlaubt dem Werkzeug, die betroffenen Felder zu ändern. Bei Konflikten mit unmarkierten Objekten, belegten Adressen oder mehrdeutigen Treffern stoppt der Lauf. Prüfe bei vorhandenen Gerätetypen die Schnittstellenvorlagen. Bei Namen wie `Mgmt` oder `Port 1` würde NetBox dieselben Ports schon beim Anlegen des Geräts erzeugen.

Bei einer Umbenennung findet das Werkzeug das Gerät über die Seriennummer oder die bekannte Management-MAC wieder. Prüfe einen Gerätetausch von Hand. Eine geänderte Management-IP aktualisiert es am bestehenden Eintrag. Verschwundene Geräte und alte Dienste bleiben in NetBox.

### Rechte und Zugangsdaten

Der NetBox-Benutzer braucht Leserechte für die betroffenen Bestände inklusive fremder Objekte am Standort. Mit `--apply` muss er fehlende Objekte anlegen und verwaltete Objekte ändern dürfen. Löschrechte sind überflüssig.

| Funktion | NetBox-Modelle |
|---|---|
| Grundbestand | Standort, Tag, Hersteller, Gerätetyp, Geräterolle, Gerät, Schnittstelle, MAC-Adresse, VLAN-Gruppe, VLAN. Zum Wiederverwenden von Gerätetypen braucht er Lesezugriff auf Schnittstellenvorlagen. |
| Management-IPs und WLANs | IP-Adresse, WLAN-Gruppe, WLAN |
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
