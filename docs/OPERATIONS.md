# OPERATIONS – dispo-assistent

**Stand:** 03.12.2026 · **Arbeitspaket:** WP 1.9 · **Geltung:** Testumgebung auf dem VPS (Stufe 1); Produktion folgt in Stufe 4 nach denselben Schritten.
**Grundlage:** SECURITY_AND_PRIVACY §4.1–4.11, ARCHITECTURE §3.2 und §19, OPEN_QUESTIONS G3, J14, J39, I62–I64.

Dieses Dokument beschreibt, wie der VPS eingerichtet, wie dispo-assistent ausgerollt und betrieben wird und wie Secrets gewechselt werden. Werte aus `.env` stehen hier nie; Beispiele nennen nur Platzhalter.

## 1. Überblick

Ein VPS auf dem Konto des Auftraggebers (Rechenzentrum in Deutschland, J14). Test und Produktion laufen als getrennte Compose-Projekte mit eigener Datenbank, eigenem Bot und eigener `.env` (SECURITY §4.5).

| Umgebung | Verzeichnis | Compose-Projekt | API und Web-App auf dem VPS | Bot und Gruppe | Daten |
|---|---|---|---|---|---|
| `test` | `/opt/dispo-assistent/test` | `dispo-assistent-test` | `127.0.0.1:18001`, `127.0.0.1:18101` | Test-Bot, Test-Gruppe (bis zum Prüfpunkt der Stufe 2, danach `BOT_ENABLED=false`) | Mock der Frachtbörse, erfundene Fahrzeuge und Touren |
| `prod` | `/opt/dispo-assistent/prod` | `dispo-assistent-prod` | `127.0.0.1:18002`, `127.0.0.1:18102` | Produktiv-Bot auf dem Konto des Auftraggebers (F3), Produktivgruppe (F1) | echte Angebote erst nach Freigabe der Frachtbörse (Stufe 4) |

| Datei | Zweck |
|---|---|
| `ops/deploy.sh` | Ausrollen: `.env` prüfen, `git pull` (nur Fast-Forward), Image bauen, Migration, App neu starten, auf `/ready` warten |
| `ops/compose.server.yaml` | Server-Ergänzung zu `compose.yaml`: bindet die interne API an `127.0.0.1:<API_HOST_PORT>` und die Web-App an `127.0.0.1:<WEB_HOST_PORT>` für den SSH-Tunnel (I64, I66) |
| `ops/backup.sh` | Entwurf der täglichen Sicherung (§7); vor Stufe 4 nicht in Betrieb |

`compose.override.yaml` ist nur für den Entwicklungsrechner. Auf dem Server wird sie nie geladen; `ops/deploy.sh` nennt die Compose-Dateien ausdrücklich.

## 2. VPS einrichten (einmalig, die Projektleitung)

Annahme: Ubuntu 24.04 LTS, wie es der VPS-Anbieter anbietet. Alle Befehle als `admin` mit `sudo`.

### 2.1 Nutzer und SSH

| Nutzer | Zweck | Rechte |
|---|---|---|
| `admin` | Administration | eigener SSH-Schlüssel, `sudo` |
| `dispodeploy` | besitzt die Checkouts und `.env`, führt `ops/deploy.sh` aus | Gruppe `docker`, kein `sudo`, kein SSH-Login |
| `dev` | Entwicklung in `test` (SECURITY §4.11) | eigener SSH-Schlüssel; darf nur `ops/deploy.sh test` als `dispodeploy` ausführen |

Mitglieder der Gruppe `docker` haben faktisch Root-Rechte. Deshalb ist nur `dispodeploy` in der Gruppe; `dev` bekommt eine enge `sudo`-Regel. Die endgültige Rechteliste aller Konten gehört zu S4 (Stufe 4).

```bash
sudo adduser --disabled-password --gecos "" dispodeploy
sudo adduser --disabled-password --gecos "" dev             # SSH-Schlüssel der Entwicklung in ~dev/.ssh/authorized_keys
echo 'dev ALL=(dispodeploy) NOPASSWD: /opt/dispo-assistent/test/ops/deploy.sh test' | sudo tee /etc/sudoers.d/dispo-assistent-dev
sudo chmod 440 /etc/sudoers.d/dispo-assistent-dev && sudo visudo -c
```

SSH nur mit Schlüssel, ohne Root (`/etc/ssh/sshd_config.d/10-dispo-assistent.conf`):

```
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin no
AllowUsers admin dev
```

Danach `sudo sshd -t && sudo systemctl reload ssh`. Eine zweite SSH-Sitzung offen lassen, bis die Anmeldung mit Schlüssel geklappt hat.

### 2.2 Firewall, Updates, Fail2ban, Zeit

```bash
sudo apt update && sudo apt full-upgrade
sudo apt install ufw fail2ban unattended-upgrades
sudo ufw default deny incoming && sudo ufw default allow outgoing
sudo ufw allow OpenSSH && sudo ufw enable
sudo dpkg-reconfigure --priority=low unattended-upgrades      # automatische Sicherheitsupdates: ja
sudo systemctl enable --now fail2ban                         # Jail sshd ist unter Ubuntu aktiv
timedatectl                                                  # "System clock synchronized: yes"
```

Docker trägt veröffentlichte Ports an `ufw` vorbei ein. Deshalb veröffentlicht `compose.yaml` keinen Port, und `ops/compose.server.yaml` bindet die API nur an `127.0.0.1`. Ab Stufe 2 kommt HTTPS am Reverse Proxy dazu (SECURITY §4.6).

### 2.3 Docker und Logs

Docker Engine mit Compose-Plugin aus dem Docker-Repository installieren (docs.docker.com, „Install Docker Engine on Ubuntu“), dann `sudo usermod -aG docker dispodeploy`.

Logs 14 Tage (SECURITY §4.7) über journald:

```bash
echo '{ "log-driver": "journald" }' | sudo tee /etc/docker/daemon.json
sudo mkdir -p /etc/systemd/journald.conf.d
printf '[Journal]\nMaxRetentionSec=14day\n' | sudo tee /etc/systemd/journald.conf.d/dispo-assistent.conf
sudo systemctl restart systemd-journald docker
```

### 2.4 Deploy-Key (nur lesen)

Als `dispodeploy` (`sudo -iu dispodeploy`):

```bash
ssh-keygen -t ed25519 -N "" -C "dispo-assistent deploy (VPS)" -f ~/.ssh/dispo_assistent_deploy
cat >> ~/.ssh/config <<'EOF'
Host github-dispo-assistent
    HostName github.com
    User git
    IdentityFile ~/.ssh/dispo_assistent_deploy
    IdentitiesOnly yes
EOF
chmod 600 ~/.ssh/config
cat ~/.ssh/dispo_assistent_deploy.pub
```

Die Projektleitung trägt den öffentlichen Schlüssel in GitHub ein: Repository `<owner>/dispo-assistent` → Settings → Deploy keys → Add deploy key, **ohne** „Allow write access“. Danach `ssh -T github-dispo-assistent` und den angezeigten Host-Fingerprint mit den von GitHub veröffentlichten Fingerprints vergleichen.

### 2.5 Checkout und `.env` (test)

```bash
sudo mkdir -p /opt/dispo-assistent && sudo chown dispodeploy: /opt/dispo-assistent
sudo -iu dispodeploy
git clone git@github-dispo-assistent:<owner>/dispo-assistent.git /opt/dispo-assistent/test
cd /opt/dispo-assistent/test
cp .env.example .env && chmod 600 .env
openssl rand -hex 32        # je Passwort einmal; hex, damit die Datenbank-URL in compose.yaml gültig bleibt
```

Dann `.env` mit einem Editor füllen (Werte nach §5). Die Zeilen `DATABASE_URL` und `MIGRATE_DATABASE_URL` löschen: Unter Docker setzt `compose.yaml` beide selbst. `ops/deploy.sh` bricht ab, solange noch `CHANGE_ME` in der Datei steht oder ihre Rechte nicht `600` sind.

Für die Befehle in §3 und §4 in `~dispodeploy/.bashrc`:

```bash
alias dc-test='docker compose --project-name dispo-assistent-test --env-file /opt/dispo-assistent/test/.env --file /opt/dispo-assistent/test/compose.yaml --file /opt/dispo-assistent/test/ops/compose.server.yaml'
```

### 2.6 Telegram: Bot und Gruppe (T15)

Gilt für Stufe 1. Ab Stufe 2 meldet Telegram nicht mehr; Treffer und Entscheidungen laufen im Dashboard der Web-App (J65). Abschalten über `BOT_ENABLED=false` in `.env` (E4): in dev sofort, in test nachdem die Projektleitung das Dashboard geprüft hat (Prüfpunkt der Stufe 2), danach `dc-test up -d app`. Mit abgeschaltetem Bot sendet der Worker nichts und zeigt die Auswahl je Fahrzeug im Dashboard an; `TELEGRAM_BOT_TOKEN` und `TELEGRAM_CHAT_ID` dürfen dann leer bleiben.

- Ein eigener Bot je Umgebung: in `test` der Test-Bot, in `prod` ein Bot auf dem Konto des Auftraggebers (F3).
- Ein Token darf nur in **einem** laufenden Prozess stehen: Long Polling erlaubt je Token nur einen Abrufer (sonst „409 Conflict“). Sobald der Test-Bot auf dem VPS läuft, lokal `BOT_ENABLED=false` setzen.
- Gruppe als Forum (Themen an). Der Bot ist Administrator mit genau einem Recht: **Themen verwalten** (er legt je Kennzeichen ein Thema an). Alle anderen Admin-Rechte aus: keine fremden Nachrichten löschen, niemanden sperren oder einladen, keine Admins hinzufügen. Senden und eigene Nachrichten bearbeiten braucht kein Admin-Recht.
- Als Administrator bekommt der Bot technisch alle Gruppennachrichten, auch im Privacy Mode. dispo-assistent verarbeitet davon nur `/status` und Button-Klicks aus `TELEGRAM_CHAT_ID` und speichert keine anderen Nachrichten.
- `TELEGRAM_CHAT_ID`: Chat-ID der Gruppe (beginnt mit `-100`). `SEED_ADMIN_TELEGRAM_ID`: Telegram-Nutzer-ID des ersten Admins.

## 3. Ausrollen

### 3.1 Erstes Ausrollen (test)

Als `dispodeploy` in `/opt/dispo-assistent/test`:

```bash
ops/deploy.sh test
```

Danach einmalig die PLZ-Tabelle und die Testdaten (beide Befehle sind idempotent):

```bash
dc-test run --rm --no-deps --workdir /tmp app python -m dispo_assistent.geo.load --download --country DE --source-date "$(date +%F)"
dc-test run --rm --no-deps app python -m dispo_assistent.seed
```

Der erste Befehl lädt die PLZ-Datei von GeoNames (CC BY 4.0) in ein temporäres Verzeichnis des Containers und schreibt sie in die Datenbank. Der zweite legt die erfundenen Fahrzeuge und Touren aus `fixtures/` an und den ersten Admin aus `SEED_ADMIN_TELEGRAM_ID`. **Seed nur in `test`, nie in `prod`** (RULES.md Regel 5). Mock und Seed verschieben ihre Daten auf die laufende Woche; Seed und Worker-Start sollten am selben Tag liegen.

### 3.2 Prüfen über den SSH-Tunnel

Auf dem Entwicklungsrechner:

```powershell
ssh -N -L 18001:127.0.0.1:18001 admin@<VPS>
```

In einem zweiten Fenster:

```powershell
Invoke-RestMethod http://127.0.0.1:18001/health
Invoke-RestMethod http://127.0.0.1:18001/ready
```

`/ready` meldet Datenbank, Migrationsstand und Worker. Lokal ist `18001` frei; `8000` belegt der lokale Docker-Stack.

### 3.3 Web-App über den SSH-Tunnel (ab Stufe 2)

Bis Domain und Reverse Proxy stehen (G4, G8), ist die Web-App nur über den SSH-Tunnel erreichbar. Sie läuft im selben Prozess auf eigenem Port (I66); der Tunnel geht nur auf diesen Port, nie auf die interne API. Auf dem Entwicklungsrechner:

```powershell
ssh -N -L 18101:127.0.0.1:18101 admin@<VPS>
```

Dann im Browser `http://127.0.0.1:18101/anmelden` öffnen. Das Sitzungs-Cookie ist `Secure`; Browser akzeptieren das auf `127.0.0.1` und `localhost` auch ohne HTTPS.

Das erste Konto legt ein Befehl im Container an (I70). Das Passwort wird verdeckt zweimal abgefragt und erscheint weder in der Shell-Historie noch in Logs:

```bash
dc-test exec app python -m dispo_assistent.web.accounts --username admin --display-name "Admin"
```

Mit `--telegram-user-id <ID>` gehört das Konto der vorhandenen Person mit dieser Telegram-ID (z. B. dem Admin aus dem Seed); ohne sie entsteht eine neue Person ohne Telegram (J61). Nach der Anmeldung öffnet sich die „Übersicht“ (Dashboard); dort und unter „Angebote“ entscheidet der Admin über die Treffer (WP 2.4). Weitere Konten legt der Admin seit WP 2.8 in der Web-App unter „Einstellungen“ an; dort deaktiviert er Konten, setzt Passwörter zurück und aktiviert Konten wieder (J83 bis J85). Die Rechte der neuen Aktionen (Migration 0011) schreibt nach einem Update der Dienst `migrate` mit `python -m dispo_assistent.bootstrap`. Lokal (Docker Desktop) ist die Web-App unter `http://127.0.0.1:8001` erreichbar, der Befehl dort `docker compose exec app python -m dispo_assistent.web.accounts …`.

### 3.4 Aktualisieren

`ops/deploy.sh test` holt den neuesten Stand von `main` und rollt ihn aus. Die Entwicklung darf das in `test` über `sudo -u dispodeploy /opt/dispo-assistent/test/ops/deploy.sh test`.

### 3.5 Zurückrollen

Jedes Ausrollen erzeugt das Image `dispo-assistent:<commit>`; ältere bleiben, bis sie gelöscht werden (`docker image ls dispo-assistent`).

- **Ohne Migration dazwischen:** `APP_VERSION=<alter Commit> dc-test up --detach --no-deps app`.
- **Mit Migration dazwischen:** zuerst mit dem neuen Image zurückmigrieren, dann die alte App starten: `dc-test run --rm --no-deps migrate alembic downgrade <Revision>`, danach wie oben. Ein Downgrade kann Daten neuer Spalten verwerfen; vorher sichern. Ab 0006 bricht ein Downgrade ab, statt Daten zu löschen, die das alte Schema nicht fassen kann (Personen ohne Telegram, Web-Konten mit Anmeldungen im Audit; J69); dann bleibt nur die Sicherung (§7).
- Das Zurückrollen gilt nur bis zum nächsten `ops/deploy.sh`, das wieder `main` ausrollt. Den Fehler deshalb auf `main` beheben.

Alte Images aufräumen, die letzten drei behalten: `docker image rm dispo-assistent:<commit>`.

## 4. Betrieb

| Aufgabe | Befehl (als `dispodeploy`) |
|---|---|
| Zustand | `dc-test ps` |
| Logs | `dc-test logs --tail 200 app` |
| Neustart der App | `dc-test restart app` |
| App anhalten (Datenbank läuft weiter) | `dc-test stop app` |
| Datenbank-Konsole | `dc-test exec db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"'` |
| Löschjob prüfen (WP 1.8) | in der Konsole: `SELECT due_at, attempts, last_error FROM jobs WHERE job_type = 'LOESCHUNG';` |

`dc-test down -v` löscht die Datenbank der Umgebung unwiderruflich; nur bewusst und nie in `prod`.

## 5. Umgebungsvariablen

Die vollständige Liste mit Erklärungen steht in `.env.example`. Auf dem Server:

| Variable | Bedeutung | `test` | `prod` | Secret |
|---|---|---|---|---|
| `APP_ENV` | Umgebung; `ops/deploy.sh` prüft sie | `test` | `prod` | nein |
| `LOG_LEVEL` | Log-Stufe | `INFO` | `INFO` | nein |
| `POSTGRES_USER` | Migrationsrolle und Eigentümer der Datenbank | `dispo_assistent_migrate` | `dispo_assistent_migrate` | nein |
| `POSTGRES_PASSWORD` | Passwort der Migrationsrolle | `openssl rand -hex 32` | eigenes | ja |
| `POSTGRES_DB` | Datenbank | `dispo_assistent` | `dispo_assistent` | nein |
| `DISPO_ASSISTENT_APP_PASSWORD` | Passwort der Anwendungsrolle | eigenes | eigenes | ja |
| `DISPO_ASSISTENT_RO_PASSWORD` | Passwort der Leserolle | eigenes | eigenes | ja |
| `TELEGRAM_BOT_TOKEN` | Token des Bots der Umgebung | Test-Bot | Produktiv-Bot (F3) | ja |
| `TELEGRAM_CHAT_ID` | einzige verarbeitete Gruppe | Test-Gruppe | Produktivgruppe (F1) | vertraulich |
| `SEED_ADMIN_TELEGRAM_ID` | erster Admin für den Seed | Projektleitung | Admin des Auftraggebers (F2), Anlage ohne Seed | vertraulich |
| `ORS_API_KEY` | Schlüssel OpenRouteService; ohne Schlüssel keine Routen, Lücken ohne Linie warten, es entstehen keine Treffer (I49) | eigener Schlüssel | eigener Schlüssel | ja |
| `ORS_BASE_URL` | ORS-Adresse (nur https) | Standard | Standard | nein |
| `EXCHANGE_PROVIDER` | Quelle der Angebote | `mock` | `mock` bis zur Freigabe (Stufe 4) | nein |
| `EXCHANGE_MAX_PAGES` | Seiten je Lücke und Suchlauf | `5` | `5` | nein |
| `BOT_ENABLED` | Telegram-Bot; ab Stufe 2 aus, der Worker sendet dann nichts und zeigt die Treffer im Dashboard (E4, J65) | `true` bis zum Prüfpunkt der Stufe 2, danach `false` | `false` | nein |
| `WORKER_ENABLED` | Worker (Suche, Löschung, Auswahl fürs Dashboard) | `true` | `true` | nein |
| `WORKER_TICK_SECONDS`, `WORKER_STALE_SECONDS` | Worker-Takt und Grenze für `/ready` | `30`, `600` | `30`, `600` | nein |
| `API_HOST_PORT` | Port der API auf `127.0.0.1` des VPS (I64) | `18001` | `18002` | nein |
| `WEB_ENABLED` | Web-App an oder aus (I66) | `true` | `true` | nein |
| `WEB_HOST_PORT` | Port der Web-App auf `127.0.0.1` des VPS (I66) | `18101` | `18102` | nein |
| `WEB_SESSION_IDLE_MINUTES`, `WEB_SESSION_MAX_HOURS` | Abmelden nach Inaktivität, Höchstdauer einer Sitzung (I68) | `60`, `12` | `60`, `12` | nein |
| `WEB_LOGIN_MAX_FAILURES`, `WEB_LOGIN_LOCK_MINUTES` | Sperre nach Fehlversuchen und ihre Dauer (T19, I68) | `5`, `15` | `5`, `15` | nein |

Nicht auf dem Server: `DATABASE_URL`, `MIGRATE_DATABASE_URL`, `API_HOST`, `API_PORT`, `API_ENABLED`, `WEB_HOST`, `WEB_PORT` (setzt `compose.yaml`).

## 6. Secrets und Rotation (SECURITY §4.1)

- `.env` gehört `dispodeploy`, Rechte `600`. Secrets nie in Git, Chat, Tickets oder Logs.
- **Telegram-Token:** bei BotFather `/revoke`, neuen Token in `.env`, dann `dc-test up --detach --no-deps app`. Der alte Token ist sofort ungültig.
- **ORS-Schlüssel:** im ORS-Konto neuen Schlüssel erzeugen, in `.env` eintragen, App neu starten, alten Schlüssel löschen.
- **Datenbank:** Migration 0001 setzt die Passwörter von `dispo_assistent_app` und `dispo_assistent_ro` nur beim ersten Lauf. Zum Wechsel in der Datenbank-Konsole `\password dispo_assistent_app` (bzw. `dispo_assistent_ro`, `dispo_assistent_migrate`), dann denselben Wert in `.env` eintragen und die App neu starten. `\password` überträgt nur den Hash, das Passwort landet in keiner Historie. `POSTGRES_PASSWORD` wirkt im Container nur beim ersten Anlegen des Volumes.
- **Deploy-Key:** neuen Schlüssel nach §2.4 erzeugen und eintragen, alten in GitHub entfernen.
- **Wann:** sofort bei Verdacht (Vorfall, SECURITY §8) und wenn eine Person mit Zugang ausscheidet; sonst jährlich (Vorschlag).

## 7. Sicherung und Wiederherstellung (Entwurf)

`ops/backup.sh <env>` sichert die Datenbank täglich mit `pg_dump`, verschlüsselt mit `age` für den öffentlichen Schlüssel des Auftraggebers, kopiert die Datei mit `rclone` außerhalb des VPS und löscht lokale Kopien nach `BACKUP_KEEP_DAYS` Tagen. Der private Schlüssel liegt nur beim Auftraggeber (SECURITY §4.10).

Wiederherstellen (Entwurf; braucht den privaten Schlüssel des Auftraggebers):

```bash
age --decrypt --identity <Schlüsseldatei> <Sicherung>.dump.age |
  dc-test exec -T db sh -c 'pg_restore --clean --if-exists --no-owner -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
```

Offen vor dem Einsatz: Sicherungsziel und Schlüsselhalter beim Auftraggeber; wie lange Sicherungen Angebotsinhalte über den Ladetag hinaus enthalten dürfen (A12) und wie lange archivierte Aufträge (H10); Aufbewahrung am Ziel; erster Restore-Test mit Protokoll unten (S9, Stufe 4).

## 8. Was zum Ausrollen der Testumgebung fehlt (Stand 03.12.2026)

| Punkt | Wer |
|---|---|
| VPS bestellt, Zugang für die Projektleitung (G3) | Auftraggeber |
| Einrichtung nach §2.1–2.3 | Projektleitung |
| Deploy-Key in GitHub (§2.4) | Projektleitung |
| `.env` für `test` (§2.5), eigene Passwörter | Projektleitung |
| Test-Bot lokal abschalten, sobald er auf dem VPS läuft; Bot-Recht nur „Themen verwalten“ (§2.6, T15) | Projektleitung |
| SSH-Schlüssel und `sudo`-Regel für `dev` (§2.1), dann Ausrollen und `/ready` durch die Entwicklung | Projektleitung, dann Entwicklung |

Noch nicht eingerichtet: Lesezugriff der Entwicklung auf die Datenbank in `test` (SECURITY §4.11). Er braucht einen Datenbankport auf `127.0.0.1` des VPS wie die API und kommt, wenn er gebraucht wird.

## 9. Protokoll

| Datum | Umgebung | Was | Ergebnis |
|---|---|---|---|
| 03.12.2026 | lokal (Probelauf) | `ops/deploy.sh test wp/1.9-ops` in einem Linux-Container (`docker:29-cli`, bash) gegen Docker Desktop; eigenes Compose-Projekt `dispo-assistent-test`, Mock, Bot aus, erfundene Passwörter | `.env`-Prüfungen greifen (fehlt, Rechte 644, falsches `APP_ENV`, `CHANGE_ME`); zweimal ausgerollt, Migration bis 0005, `/ready` über `127.0.0.1:18001` „ready“, Datenbank ohne veröffentlichten Port; PLZ aus Datei und Seed im Container; Löschjob fällig um 23:00 UTC (Mitternacht Berlin); Migration mit falschem Passwort bricht ab, laufende App unberührt; Projekt und Volume danach entfernt. Nicht geprüft: Download der PLZ-Datei, Deploy-Key, Tunnel vom PC zum VPS |
