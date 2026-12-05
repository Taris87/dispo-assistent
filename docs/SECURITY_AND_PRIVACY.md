# SECURITY_AND_PRIVACY – dispo-assistent

**Stand:** 03.12.2026 · **Version:** 2.2 (Stand nach Stufe 1, Entscheidungen J58 bis J67) · **Status:** freigegeben als gemeinsames Verständnis
**Grundlage:** Projektauftrag v1.0, Entscheidungen vom 01.12.2026 · **Siehe auch:** [ARCHITECTURE.md](ARCHITECTURE.md), [DATA_MODEL.md](DATA_MODEL.md), [OPEN_QUESTIONS.md](OPEN_QUESTIONS.md), Abschnitte G und H

## Zusammenfassung

- Schützenswert sind: Angebotsdaten Dritter aus der Frachtbörse (vertraglich gebunden), Touren, Standorte und Fahrzeugdaten des Auftraggebers (Geschäftsgeheimnis, indirekter Personenbezug zu Fahrern) und Aktionen der Telegram-Nutzer (personenbezogen).
- **Angriffsfläche klein:** Eingehend SSH und ab Stufe 2 HTTPS für die Web-App, nur über einen Reverse Proxy mit Anmeldung (J51); Telegram per Long Polling; Datenbank und interne API ohne veröffentlichten Port. Größte Risiken: Bot-Token, unberechtigte Aktionen in Telegram, Datenabfluss über die Gruppe, zu breite Zugänge für Entwicklungswerkzeuge.
- **Neu in Version 2:** VPS auf dem Konto des Auftraggebers (Rechenzentrum in Deutschland); Zugänge für die Entwicklung (SSH, Lesezugriff auf die Datenbank); OpenRouteService als Empfänger von PLZ-Koordinaten; Forum-Gruppe mit Bot-Recht „Themen verwalten“; nur der Admin darf handeln; Angebotsinhalte werden spätestens am Ladetag gelöscht, Telegram-Nachrichten bleiben stehen.
- **Neu in Version 2.1 (03.12.2026):** Web-App mit Anmeldung ohne Rollen (J51, J52); Bedrohungen T19 bis T22, Maßnahmen §4.12, Prüfpunkte S16 und S17.
- **Neu in Version 2.2 (03.12.2026):** Archiv übernommener Aufträge statt Löschung (J58); IP-Adressen nur im Proxy-Log für Fail2ban (J63); ab Stufe 2 keine Telegram-Meldungen mehr (J65); Fahrer-Zugänge als spätere Stufe mit eigenen Datenschutz-Voraussetzungen (J66); Bedrohung T23, Prüfpunkt S18; Betrieb in [OPERATIONS.md](OPERATIONS.md).
- Rechtliche Rollen, Auftragsverarbeitung und Zulässigkeit der Telegram-Weitergabe sind **nicht geklärt**. Dieses Dokument behauptet keine Konformität.

## 1. Schutzziele

| Schutzziel | Bedeutung hier |
|---|---|
| Vertraulichkeit | Angebotsdaten, Touren, Fahrzeugstandorte und Secrets bleiben beim Auftraggeber und den berechtigten Personen |
| Integrität | Keine Entscheidung ohne Admin; Audit lückenlos und unveränderbar; Bewertungen mit Einstellungs-Version reproduzierbar |
| Verfügbarkeit | Ein Ausfall blockiert die Disposition nicht; sie arbeitet dann manuell in der Frachtbörse weiter |
| Nachvollziehbarkeit | Wer hat wann was entschieden, auf welcher Datenbasis und mit welchen Einstellungen |
| Datenminimierung | Nur nötige und freigegebene Felder verlassen die Datenbank; PLZ statt Adressen; Löschung am Ladetag |

Geltungsbereich: Anwendung, Datenbank, Container, VPS, Telegram-Gruppe und Bot, Entwicklungsumgebung und Entwicklungszugänge. Nicht im Geltungsbereich: die Frachtbörse selbst, Endgeräte der Nutzer, Telegram-Infrastruktur.

## 2. Datenklassifikation

| Datenart | Beispiele | Klasse | Personenbezug | Bindung / Frist |
|---|---|---|---|---|
| Angebotsrohdaten | `offer_raw_payloads.payload` | vertraulich, fremd | möglich (Anbieterkontakte) | Frachtbörse; Löschung spätestens Ende Ladetag; nie an Telegram |
| Normalisierte Angebote | Orte, Zeiten, Gewicht, Preis, Deep-Link | vertraulich, fremd | gering | Frachtbörse; Löschung spätestens Ende Ladetag |
| Archivierte Aufträge (J58) | Angebotsinhalt und Rohdaten übernommener Aufträge, auch Auftraggeber und Ansprechpartner | vertraulich | ja (Ansprechpartner) | Buchhaltung des Auftraggebers; Frist offen (H10, A12) |
| Haupttouren und Stopps | Orte, Zeitfenster, Ladung, Routenlinie | vertraulich, intern | indirekt (Rückschluss auf Fahrer) | Auftraggeber; nur PLZ-genau |
| Fahrzeugprofile | Nutzlast, Maße, Ausstattung, Heimatstandort | intern | nein | Auftraggeber |
| Einstellungen | Grenzwerte, Gewichte, Takt | intern | nein | Auftraggeber |
| Kandidaten und Kennzahlen | Umweg, Erlös je km, Reason Codes | intern | nein | Auftraggeber |
| Personen und Aktionen (J61) | Anzeigename, Rolle, Telegram-Nutzer-ID, Web-Konto, Anmeldezeiten, Aktionen mit Zeit | personenbezogen | ja | Auftraggeber als Verantwortlicher; Information der Mitglieder (H7) |
| Secrets | Bot-Token, DB-Passwörter, ORS-Schlüssel, später Zugang der Frachtbörse | streng vertraulich | nein | nur Umgebung auf dem VPS; nie Repo, Log, Chat |
| Logs | JSON-Ereignisse mit IDs | intern | nein | 14 Tage |
| Log des Reverse Proxy (ab Stufe 2) | IP-Adressen von Anmeldeversuchen | personenbezogen | ja | nur für Fail2ban, 7 Tage (J63) |
| Fahrerdaten | Konto, Anzeigename, Zuordnung zur Tour (J66) | personenbezogen | ja | **bis zur Fahrer-Stufe nicht verarbeitet**; vorher H1, H4 klären |

## 3. Bedrohungen und Gegenmaßnahmen

| Nr. | Bedrohung | Gegenmaßnahme | Nachweis |
|---|---|---|---|
| T1 | Bot-Token gelangt in Repo, Log oder Chat | Nur als Secret auf dem VPS; Secret-Scan; Log-Filter; Rotation dokumentiert | Secret-Scan in CI |
| T2 | Fremder Chat sendet Updates | Chat-ID-Vergleich vor jeder Verarbeitung; einmal protokolliert | Test fremde Chat-ID |
| T3 | Gruppenmitglied ohne Recht klickt einen Button | Rechtetabelle Rolle × Aktion je Klick serverseitig; Standard: nur Admin; „Nicht berechtigt“, Audit | Test je Aktion und Rolle |
| T4 | Doppelter oder wiederholter Callback | Eindeutige `callback_id`; Zustandsprüfung mit Zeilensperre | Idempotenztest |
| T5 | Manipulierter Callback-Payload | Nur Aktionskürzel und IDs; Server prüft Existenz, Zuordnung zur Nachricht und erlaubten Übergang | Security-Test |
| T6 | Freitext aus Angeboten enthält Markdown, Links oder Anweisungen | Escaping über eine Funktion; keine Links aus Freitext; Deep-Link nur von freigegebenen Hosts | Snapshot- und Security-Tests |
| T7 | Datenabfluss über die Gruppe (Weiterleiten, Screenshots, Telegram) | Feldliste in `settings`; keine Rohdaten, Kontakte, Kostenparameter; Gruppe nur auf Einladung, Weiterleitung aus (Auftraggeber); rechtliche Freigabe A11/H3 | `notifications.fields_sent` |
| T8 | Unberechtigter Zugriff auf die interne API | Nur `127.0.0.1` bzw. Compose-Netz; Bearer-Token für Admin-Endpunkte | Test ohne Token ergibt 401; Portscan |
| T9 | Kompromittierter VPS | SSH nur mit Schlüssel, kein Root-Login, Firewall „deny“ außer SSH (ab Stufe 2 auch HTTPS am Reverse Proxy), automatische Sicherheitsupdates, Fail2ban, Container non-root, kein Docker-Socket im Container | Checkliste Abschnitt 9 |
| T10 | Supply-Chain-Angriff | Lockdatei mit Hashes, gepinnte Images, Audit der Abhängigkeiten, Sperrliste für Scraping- und Browser-Bibliotheken | Qualitätsskript |
| T11 | Datenbankverlust | Tägliches verschlüsseltes Backup außerhalb des VPS, Restore-Test | Restore-Protokoll |
| T12 | Manipulation des Audits | Anwendungsrolle nur `INSERT`/`SELECT` auf `audit_events` | DB-Rollen-Test |
| T13 | Zugang der Frachtbörse gegen Bedingungen genutzt | Nur lesende Operationen eingebunden; Client startet nur mit Freigabe; Abrufgrenzen erzwungen; gezielte Suchen statt Landessuche | Freigabedokument, Code-Review |
| T14 | Entwickler-Arbeitsplatz kompromittiert | Keine Produktiv-Secrets auf dem PC; eigener SSH-Schlüssel mit Passphrase; Testdaten lokal | Umgebungstrennung |
| T15 | Bot erhält zu viele Gruppenrechte | Nur: Nachrichten senden, eigene bearbeiten, Themen verwalten; kein Löschen fremder Nachrichten, kein Mitglieder-Management | Rechteliste in OPERATIONS.md |
| T16 | Ein Entwicklungszugang richtet Schaden an oder gibt Daten weiter | Eigener SSH-Schlüssel nur für die Entwicklung, eigener Nutzer ohne Root; Datenbankzugriff über SSH-Tunnel; Produktion nur mit Nur-Lese-Rolle `dispo_assistent_ro`; Änderungen an Produktion nur über Code, Migration und Deploy-Skript; kein Zugriff auf das Konto beim VPS-Anbieter | Rollen- und Schlüsselliste; H9 |
| T17 | Routing-Anbieter erhält Bewegungsprofile | Nur PLZ-Koordinaten, keine Adressen, keine Kennzeichen; später eigene Instanz | Code-Review; H8 |
| T18 | Admin-Konto in Telegram übernommen | Zwei-Faktor-Anmeldung für Admin-Konten empfehlen; Audit aller Aktionen; Deaktivieren über Rechtetabelle | Information an Admins |
| T19 | Passwort-Raten oder gestohlene Zugangsdaten an der Anmeldung der Web-App | Argon2-Hash; Sperre nach Fehlversuchen; keine Auskunft, ob ein Konto existiert; Audit `WEB_LOGIN_FAILED`; Zwei-Faktor später (K9); Erreichbarkeit einschränkbar (G8) | Test der Sperre; Audit |
| T20 | Cross-Site-Request-Forgery oder eingeschleustes Skript über Angebotstexte in der Web-App | CSRF-Token je Formular, `SameSite=Strict`, Autoescape der Vorlagen, Content-Security-Policy ohne fremde Quellen | Security-Tests |
| T21 | Übernommene Sitzung | Sitzungs-ID nur im Cookie (`HttpOnly`, `Secure`), serverseitig widerrufbar, Ablauf nach Inaktivität, neue ID nach der Anmeldung | Test Abmelden und Ablauf |
| T22 | Web-App von außen gescannt oder angegriffen | Nur Port 443 (und 80 für das Zertifikat) am Reverse Proxy; Security-Header; Updates; Fail2ban auch für die Anmeldung über IP-Adressen, die nur im Proxy-Log und nur 7 Tage stehen (J63); Datenbank und interne API weiter ohne Port | Portscan; Header-Prüfung |
| T23 | Fahrer sieht fremde Touren oder Daten (Stufe 6, J66) | Rolle `FAHRER` mit Rechten nur für die eigene Tour; Prüfung je Seite und Datensatz serverseitig; keine Preise oder Kontakte ohne Entscheidung des Auftraggebers (B15) | Test je Seite mit fremder Tour |

## 4. Maßnahmen je Bereich

### 4.1 Secrets

- Alle Secrets als Umgebungsvariablen oder Docker Secrets auf dem VPS; `.env` mit Rechten `600`.
- `.env.example` nur mit Platzhaltern; `.gitignore` schließt `.env*` außer `.env.example` aus.
- Secret-Scan (gitleaks) als pre-commit und in GitHub Actions.
- Log-Filter für bekannte Muster (Telegram-Token, Verbindungs-URLs mit Passwort, ORS-Schlüssel).
- Rotation dokumentiert in `docs/OPERATIONS.md`.

### 4.2 Interne API und Administration

- Bindung an `127.0.0.1` bzw. Compose-Netz, kein veröffentlichter Port.
- Fachliche Administration läuft ab Stufe 2 über die Web-App mit Anmeldung (J55, bestätigt mit J64; §4.12); Entscheidungen zu Treffern fallen ab Stufe 2 nur in der Web-App (J65). Die interne API dient weiter nur Wartung und Diagnose.
- Jede Änderung an Fahrzeugen, Einstellungen, Rechten und Nutzern erzeugt ein Audit-Ereignis.

### 4.3 Telegram

Gilt für Stufe 1. Ab Stufe 2 ist der Bot abgeschaltet (J65).

- Nur `TELEGRAM_CHAT_ID`; Gruppe als Forum, Thema je Kennzeichen.
- Rechtetabelle je Aktion; Standard: nur Rolle Admin.
- Idempotenz über `callback_id` und Zustandsprüfung.
- Feldliste aus `settings.telegram.fields`; `notifications.fields_sent` dokumentiert, was gesendet wurde.
- Keine Dialoge zum Anlegen und Ändern in Telegram: Das läuft in der Web-App (J55, F9 entfällt).
- Nachrichten bleiben nach dem Ladetag stehen (J35). Umschalten auf Kürzen ist eine Einstellung, falls der Betreiber der Frachtbörse das verlangt.

### 4.4 Datenbank

- Rollen: `dispo_assistent_migrate` (DDL), `dispo_assistent_app` (DML, Audit nur `INSERT`/`SELECT`), `dispo_assistent_ro` (nur lesen, für Auswertungen und Support; Vorschlag H9: nur Sichten ohne Angebotsinhalte und Nutzernamen).
- Keine Superuser-Verbindung aus der Anwendung; kein veröffentlichter Port.
- Löschjob für Angebotsinhalte am Ladetag mit Test, auch über die Zeitumstellung (WP 1.8, I62, I63). Übernommene Aufträge sind ausgenommen und bleiben als Archiv (J58); ihre Frist ist offen (H10).

### 4.5 Container und Host

- VPS auf dem Konto des Auftraggebers, Rechenzentrum in Deutschland, Anbieter in der EU; es gilt die DSGVO. AV-Vertrag mit dem VPS-Anbieter durch den Auftraggeber (H1).
- Zugänge: Die Projektleitung mit eigenem SSH-Schlüssel; die Entwicklung mit eigenem Schlüssel und eingeschränktem Nutzer; Deploy-Key nur lesend für das GitHub-Repository.
- Dockerfile: gepinntes Basis-Image, non-root, Multi-Stage; Compose mit `no-new-privileges` und Ressourcenlimits.
- Host: Firewall „deny“ außer SSH (ab Stufe 2 auch HTTPS am Reverse Proxy), automatische Sicherheitsupdates, Fail2ban, Zeitsynchronisation.
- Test- und Produktionsumgebung als getrennte Compose-Projekte mit getrennten Datenbanken, Bots und Secrets.

### 4.6 Netzwerk

- Ausgehend: Telegram Bot API, OpenRouteService, später die Frachtbörse; jeweils TLS mit Zertifikatsprüfung.
- Eingehend: SSH; ab Stufe 2 HTTPS (443, und 80 nur für das Zertifikat) am Reverse Proxy für die Web-App.

### 4.7 Logging

- JSON-Logs mit IDs; ohne Angebotsfreitext, Adressen, Namen, Secrets. 14 Tage Aufbewahrung. Kein Versand an Dritte.

### 4.8 Eingabevalidierung

- Alle externen Daten (Antworten der Frachtbörse, Telegram-Updates, Dialogeingaben) durch Pydantic-Schemas mit Typen, Grenzen und Enum-Prüfung.
- PLZ nur, wenn in der PLZ-Tabelle vorhanden; sonst Rückfrage im Dialog bzw. Datenqualitätsflag.
- SQL nur parametrisiert über SQLAlchemy.
- Deep-Link: nur `https`, Host auf Freigabeliste.

### 4.9 Abhängigkeiten

- Lockdatei mit Hashes; Updates bewusst und einzeln.
- Audit bekannter Schwachstellen im Qualitätsskript.
- Sperrliste: Browser-Automatisierung und HTML-Scraping-Bibliotheken dürfen nicht in `pyproject.toml` erscheinen.

### 4.10 Backups

- Tägliches `pg_dump`, verschlüsselt, Kopie außerhalb des VPS; Schlüssel getrennt beim Auftraggeber.
- Restore-Test vor Produktivbetrieb, danach regelmäßig, Ergebnis in `docs/OPERATIONS.md`.
- Backups enthalten Angebotsinhalte höchstens bis zum Ladetag, archivierte Aufträge (J58) bis zu deren Frist; Aufbewahrung der Backups so kurz wählen, dass die Löschfrist nicht dauerhaft unterlaufen wird (mit A12 und H10 abstimmen). Entwurf: `ops/backup.sh`, [OPERATIONS.md](OPERATIONS.md) §7.

### 4.11 Umgebungen und Zugriffe

| Umgebung | Daten | Wer | Entwicklungszugang |
|---|---|---|---|
| `dev` (Entwicklungsrechner) | erfundene Testdaten, Mock | Projektleitung | voll |
| `test` (VPS) | Mock-Daten, Test-Gruppe, Test-Bot | Projektleitung, Pilot-Admins | SSH, Datenbankzugriff mit Schreibrechten |
| `prod` (VPS) | echte Angebote erst nach Freigabe der Frachtbörse | Admins des Auftraggebers; Projektleitung mit minimalen Rechten | SSH eingeschränkt, Datenbankzugriff nur lesend (H9 klären) |

### 4.12 Web-App (ab Stufe 2)

- Erreichbar nur über HTTPS am Reverse Proxy; ob öffentlich oder nur per VPN bzw. IP-Freigabe, entscheidet G8.
- Jede Seite außer der Anmeldung verlangt eine gültige Sitzung; Prüfung je Aktion serverseitig über die Rechtetabelle.
- Konten gehören zu einer Person (J61); die Rechte kommen aus ihrer Rolle. In Stufe 2 bekommen nur Personen mit Entscheidungsrecht ein Konto (J52); nicht mehr benötigte Konten werden sofort deaktiviert. Fahrer-Konten mit Rolle `FAHRER` folgen in Stufe 6 (J66, T23).
- Passwörter als Argon2-Hash; Sperre nach Fehlversuchen; CSRF-Token; sichere Cookies; Security-Header; Angebotstexte immer escaped.
- Konten sind personenbezogen (Name, Anmeldezeiten). Keine IP-Adressen und Geräteangaben in der Datenbank oder in Logs der Anwendung (DATA_MODEL M8); IP-Adressen stehen nur im Log des Reverse Proxy, nur für Fail2ban, und werden nach 7 Tagen gelöscht (J63). Anmeldungen und Änderungen im Audit.

## 5. Datenschutz (DSGVO): Stand und offene Punkte

Dieses Kapitel beschreibt die technische Vorbereitung. Die rechtliche Bewertung ist offen.

| Thema | Technische Vorbereitung | Offen |
|---|---|---|
| Verantwortlicher | Auftraggeber | Rolle der Projektleitung, AV-Vertrag (H1) |
| Betroffene | Personen mit Telegram- oder Web-Zugang; indirekt Fahrer über Touren und Standorte; mit Stufe 6 Fahrer mit eigenem Konto (J66); Ansprechpartner der Auftraggeber in archivierten Aufträgen (J58) | Information der Mitglieder (H7) und der Fahrer (H4) |
| Auftragsverarbeiter | VPS-Anbieter, ORS-Betreiber (PLZ-Koordinaten), Telegram | AV-Verträge, Drittlandfrage Telegram (H3), H8, H9 |
| Datenminimierung | PLZ statt Adressen; Feldliste; Fahrerdaten erst mit Stufe 6 und nur für die eigene Tour; Löschung am Ladetag, Archiv nur für Aufträge; Statistik ohne Angebotsinhalt | Feldfreigabe durch den Betreiber der Frachtbörse (A11); Umfang der Fahreransicht (B15) |
| Aufbewahrung | DATA_MODEL, Abschnitt 6 | Fristen bestätigen (H2, A12), Archivfrist (H10) |
| Betroffenenrechte | Export aller Aktionen zu einer Person; Deaktivieren; Pseudonymisieren des Anzeigenamens | Prozess beim Auftraggeber |
| Verzeichnis der Verarbeitungstätigkeiten | Dieses Dokument und DATA_MODEL als technische Beschreibung | Erstellung durch den Auftraggeber |

**Keine Aussage dieses Dokuments bedeutet, dass der Betrieb datenschutzkonform ist.**

## 6. Nutzungsbedingungen der Frachtbörse

- Produktive Abrufe nur über die freigegebene Schnittstelle und nach fachlicher Freigabe der Umsetzung durch den Betreiber der Frachtbörse.
- Nur lesende Operationen. Keine Angebote einstellen, ändern, löschen; keine Preisvorschläge; keine Kontaktaufnahme.
- Gezielte Suchen je Lücke; keine generische Landessuche ohne Erlaubnis.
- Angebotsinhalte spätestens am Ende des Ladetags löschen. Nach einem Auftrag erlaubt der Integrationsleitfaden das Speichern (A.0); daher bleiben übernommene Aufträge im Archiv (J58), die Frist klärt A12 bzw. H10.
- Anzeige in Telegram nur im Rahmen der Freigabe (A11); Stehenlassen nach dem Ladetag ist offen (A.2, Frage 9). Ab Stufe 2 keine neuen Telegram-Meldungen (J65).
- Bis zur Freigabe ausschließlich erfundene Mock-Daten ohne echte Firmen- oder Personendaten.

## 7. Integrität des Audits

- `audit_events` ist append-only auf Datenbankebene.
- Jede Aktion und jeder Statuswechsel schreibt sein Ereignis in derselben Transaktion.
- Ereignisse tragen Akteur, Zeit, Fahrzeug, Tour, Lücke, Kandidat, Vor- und Nachzustand, Reason Codes und die Einstellungs-Version.
- Export des Audits ist Teil des Backups.

## 8. Vorfallbehandlung

| Vorfall | Sofortmaßnahme | Danach |
|---|---|---|
| Bot-Token kompromittiert | Token über BotFather widerrufen, neu setzen, Dienst neu starten | Audit auf fremde Aktionen prüfen; Gruppe informieren |
| Admin-Konto in Telegram oder der Web-App übernommen | Person deaktivieren (`telegram_users`, ab WP 2.1 `persons`), Sitzungen widerrufen | Audit prüfen; Aktionen ggf. rückgängig machen (Tour ändern) |
| Unbekannte Chat-ID sendet Updates | wird ignoriert; Log prüfen | ggf. Token rotieren |
| VPS kompromittiert | Dienst stoppen, isolieren, alle Secrets rotieren, Wiederherstellung auf neuem VPS | Ursache klären |
| Datenbank beschädigt | Restore in Testinstanz, prüfen, dann produktiv | Restore dokumentieren |
| Verdacht auf Verstoß gegen Bedingungen der Frachtbörse | Worker stoppen (`WORKER_ENABLED=false`) | Mit dem Betreiber der Frachtbörse klären |
| Entwicklerschlüssel kompromittiert | Schlüssel auf dem VPS entfernen, DB-Rollenpasswort ändern | Zugriffsprotokolle prüfen |

## 9. Prüfliste vor Produktivbetrieb

| Nr. | Prüfpunkt | Nachweis | Status |
|---|---|---|---|
| S1 | Interne API und Datenbank nicht öffentlich erreichbar; nach außen ab Stufe 2 nur der Reverse Proxy | Portscan | Stufe 1 |
| S2 | Secrets sicher gespeichert | `.env`-Rechte, Secret-Scan | Stufe 1 |
| S3 | TLS für alle ausgehenden Verbindungen | Konfiguration | Stufe 1 |
| S4 | Minimale Rechte für Konten (DB-Rollen, Deploy-Nutzer, Entwicklungsnutzer, Bot-Rechte) | Rollen- und Rechteliste | Stufe 4 |
| S5 | Nur der Admin kann handeln; fremde Chats ohne Wirkung | Security-Tests T2–T6 | Stufe 1 |
| S6 | Logs ohne unnötige personenbezogene oder vertrauliche Daten | Log-Review | Stufe 1 |
| S7 | Löschung am Ladetag aktiv und getestet; Archiv nur für Aufträge (J58) | Test, Stichprobe | Stufe 1 |
| S8 | Datenminimierung bei Telegram | Feldliste, `fields_sent`, Freigabe A11 | offen |
| S9 | Backups und getestete Wiederherstellung | Restore-Protokoll | Stufe 4 |
| S10 | Sicherheitsupdates, getrennte Umgebungen | Host-Konfiguration | Stufe 1 (Test), Stufe 4 (Prod) |
| S11 | Keine Secrets im Repository | Secret-Scan über die gesamte Historie | Stufe 1 |
| S12 | Keine Buchungs-, Kontakt- oder Einstellfunktion | Code-Review | laufend |
| S13 | Frachtbörse nur über die freigegebene Schnittstelle | Freigabedokument | offen |
| S14 | DSGVO-Rollen, AV-Verträge, Information der Mitglieder | Dokumente des Auftraggebers | offen |
| S15 | Regel für Entwicklungszugänge und Produktionsdaten | Entscheidung H9 | offen |
| S16 | Web-App: Anmeldung vor jeder Seite, Sperre nach Fehlversuchen, CSRF-Schutz, sichere Cookies, Security-Header, TLS-Zertifikat | Security-Tests, Header-Prüfung | Stufe 2 (Test), Stufe 4 (Prod) |
| S17 | Erreichbarkeit der Web-App entschieden und umgesetzt (öffentlich mit Anmeldung oder VPN bzw. IP-Freigabe) | Entscheidung G8, Portscan | offen |
| S18 | Fahrer sehen nur ihre eigene Tour; Datenschutz für Fahrerdaten geklärt | Tests T23; Entscheidung H4 | Stufe 6 |

## 10. Offene Punkte

Siehe OPEN_QUESTIONS, Abschnitte A, G und H. Keiner blockiert Stufe 1; alle aus H und A10–A12 blockieren den Produktivbetrieb.
