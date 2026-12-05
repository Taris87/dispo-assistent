# PROJECT_PLAN – dispo-assistent

**Stand:** 05.12.2026 · **Status:** Stufe 1 und Stufe 2 abgenommen (J60, J88), Stufe 3 in Arbeit (J89)
**Weitere Dokumente:** [ARCHITECTURE.md](ARCHITECTURE.md) · [DATA_MODEL.md](DATA_MODEL.md) · [OPEN_QUESTIONS.md](OPEN_QUESTIONS.md) · [SECURITY_AND_PRIVACY.md](SECURITY_AND_PRIVACY.md) · [OPERATIONS.md](OPERATIONS.md) · [RULES.md](RULES.md)

## Zusammenfassung

- **Zweck:** Ein Dispositionsassistent für einen kleinen Transportbetrieb. Er liest Frachtangebote aus einer Frachtbörse, sucht für jede angenommene Haupttour eines Fahrzeugs passende Zwischentouren entlang der Route und legt sie dem Disponenten zur Entscheidung vor: in Stufe 1 in einer Telegram-Gruppe, ab Stufe 2 im Dashboard der Web-App (J65). Auch für Fahrzeuge ohne Haupttour wird gesucht, im Umkreis ihres Standorts (J57). Ziel: Jedes Fahrzeug hat einige Tage im Voraus fest geplante Touren (Wert änderbar).
- **Grenze:** Das System liest nur. Es bucht nicht, nimmt nichts an, kontaktiert niemanden und stellt nichts in die Frachtbörse ein. Angefragt und verhandelt wird von Hand.
- **Werkzeuge:** Python 3.12, PostgreSQL 16 mit PostGIS, OpenRouteService für Routen und Fahrzeiten, FastAPI mit serverseitigen Seiten, Docker Compose.
- **Keine fachlichen Werte im Code.** Fahrzeuge, Touren, Grenzwerte, Puffer und Takt sind Daten und zur Laufzeit änderbar. Alle Kennzeichen, Orte und Zahlen in Tests und Doku sind erfunden.
- **Vorgehen in Durchstichen:** zuerst ein dünner Durchstich von den Daten bis zur Meldung, danach Ausbau Stufe für Stufe. Die echte Anbindung an die Frachtbörse folgt erst nach schriftlicher Freigabe durch ihren Betreiber; bis dahin arbeitet das System mit einem Mock.
- **Leitprinzip:** Die Software findet und bewertet Möglichkeiten. Der Disponent entscheidet und handelt.

## 1. Ausgangslage

Der Betrieb plant seine Touren täglich über eine Frachtbörse: Er nimmt Aufträge an und sucht danach von Hand Rückladungen und Zuladungen, damit die Fahrzeuge möglichst wenig leer fahren. Das kostet Zeit und hängt davon ab, wer gerade sucht. Die Frachtbörse bietet eine lesende Such-Schnittstelle an, deren Nutzung eine Freigabe ihres Betreibers braucht. Daraus entsteht dieses Projekt: Das System übernimmt das Suchen und Vorprüfen, die Entscheidung bleibt beim Menschen.

## 2. Glossar

| Begriff | Bedeutung |
|---|---|
| Haupttour | Vom Admin angelegte und bestätigte Tour eines Fahrzeugs: Stoppfolge mit Ort, Zeitfenster und Ladung |
| Zwischentour | Angebot aus der Frachtbörse, das in eine Lücke einer Haupttour passt und per „In Tour übernehmen“ eingeplant wurde |
| Lücke | Abschnitt einer Haupttour, in dem gesucht wird: Rückfahrt, Zuladung unterwegs, leere Anfahrt, zwischen zwei Aufträgen |
| Freier Tag | Einsatztag eines Fahrzeugs innerhalb des Planungsziels ohne Haupttour; dafür sucht das System automatisch im Umkreis des Standorts (J57) |
| Suchprofil | Aus Fahrzeug und Lücke abgeleitete Frachtsuche (Start- und Zielgebiet, Datum, Gewicht, Lademeter, Aufbau) |
| Kandidat | Ein Angebot im Bezug auf genau eine Lücke, mit Bewertung und Status |
| Prüffall | Kandidat, bei dem entscheidungsrelevante Daten fehlen oder unklar sind; der Disponent entscheidet |
| Person | Wer im System handelt; mit Telegram-ID, Web-Konto oder beidem (J61) |
| Admin | Rolle mit Entscheidungsrecht; legt Fahrzeuge und Haupttouren an |
| Fahrer | Rolle mit Zugang nur zur eigenen Tour (J66, eigene Stufe) |
| Dashboard | Startseite der Web-App mit den neuen Treffern und offenen Entscheidungen; ab Stufe 2 der einzige Ort dafür (J65) |

## 3. Umfang

### 3.1 Im Projekt

- Anbindung an die Frachtbörse (nur lesen): Frachtsuche und Einzelabruf.
- Fahrzeugverwaltung in der Web-App mit Unbekannt-Semantik, Länderliste, Einsatztagen und technisch zulässiger Gesamtmasse.
- Haupttouren mit Stoppfolge und Ladung; Anlage in der Web-App per Angebotsnummer oder Formular.
- Ableitung von Lücken und Suchprofilen, auch für Fahrzeuge ohne Haupttour (J57); Suche im Takt; Korridorfilter mit PostGIS und Routing; harte Regeln; Rangfolge.
- Telegram-Forum mit einem Thema je Fahrzeug, Treffern und Buttons (Stufe 1; ab Stufe 2 abgeschaltet, J65).
- Web-App mit Anmeldung und Dashboard für Verwaltung, Übersicht und alle Entscheidungen, auch am Handy.
- Fahrer-Zugänge zur Web-App mit Rolle `FAHRER`, jeder sieht nur seine Tour (J66; Stufe 6).
- Audit, Rechtetabelle, versionierte Einstellungen, Löschung der Angebotsinhalte am Ladetag, Archiv übernommener Aufträge (J58).
- Betrieb auf einem VPS mit Docker Compose, Backups, Deploy-Skript und CI.

### 3.2 Nicht im Projekt

- Jede Buchungs-, Annahme-, Kontakt- oder Einstellfunktion gegenüber der Frachtbörse.
- Eigene Fahrer-App, Dokumente, Abrechnung, Live-Ortung.
- Desktop-Programm; die interne Wartungs-API bleibt intern.

### 3.3 Später entscheiden

Anbieter sperren, Zeitpunkt einer eigenen ORS-Instanz, Feiertage im Planungsziel, weitere Rollen und Zwei-Faktor-Anmeldung, Handy-Ansicht weiterer Seiten, Live-Verkehr, Übergabe der Route an eine Navigations-App. Liste in OPEN_QUESTIONS, Abschnitt K.

## 4. Ausbaustufen

Jedes Arbeitspaket (WP) endet mit grünem Prüfbefehl (`uv run python scripts/check.py`) und einem kurzen Bericht.

### Stufe 1 – Fundament und Durchstich · abgenommen (J60)

Ein erfundenes Fahrzeug mit einer erfundenen Haupttour erzeugt über die Mock-Suche, den Korridorfilter und das echte Routing einen Treffer im Fahrzeug-Thema der Test-Gruppe.

| WP | Inhalt |
|---|---|
| 1.1 | Repository, `pyproject.toml`, uv-Lockdatei, Ruff, mypy strict, pytest, import-linter, gitleaks, pre-commit, CI |
| 1.2 | Docker Compose: `app`, `db` (PostgreSQL 16 + PostGIS), `migrate`; Health und Ready; JSON-Logging |
| 1.3 | Datenmodell Kern: Fahrzeuge, Haupttouren, Stopps, Lücken, Angebote, Kandidaten, Einstellungen, Audit, PLZ-Tabelle |
| 1.4 | Mock der Frachtbörse mit Fixtures in der veröffentlichten Struktur; Normalisierung |
| 1.5 | Lücke „Rückfahrt“ und Suchprofil „Umkreis-Paar“; Worker-Takt über Fälligkeiten |
| 1.6 | Korridorfilter: PostGIS-Vorfilter, Umweg und Zeitprüfung mit Puffer; harte Regeln für Gewicht, Lademeter, Aufbau |
| 1.7 | Telegram: Thema je Fahrzeug, Tour-Kopfnachricht, Treffer mit „Übernehme ich“ und „Ablehnen“; Rechteprüfung; Audit |
| 1.8 | Löschjob am Ladetag |
| 1.9 | Deploy-Skript für den Test-VPS (Ausrollen folgt, sobald der VPS bereitsteht) |

### Stufe 2 – Bedienung: Web-App mit Dashboard · abgenommen (J88)

Der Admin pflegt Fahrzeuge, Haupttouren und Einstellungen in der Web-App und entscheidet über alle Treffer im Dashboard. Die Telegram-Meldungen aus Stufe 1 sind abgeschaltet.

| WP | Inhalt |
|---|---|
| 2.1 | Personen-Tabelle als Akteur (J61); Web-App-Grundgerüst: serverseitige Seiten, Anmeldung, Sitzung, CSRF-Schutz, Sperre nach Fehlversuchen, Audit, responsives Layout |
| 2.2 | Fahrzeuge in der Web-App: anlegen, ändern, aktiv/inaktiv, Aufbau, Ausstattung, Länderliste, Einsatztage |
| 2.3 | Haupttouren: Angebotsnummer → Einzelabruf (Mock) → Fahrzeug wählen → bestätigen; Formular als Ausweg; Lückenauswahl; Karte mit Route, Suchkorridor und Treffern |
| 2.4 | Dashboard „Übersicht“ und Seite „Angebote“ mit Liste, Detail, Prüfung, Reason Codes, Anfahrt und Erlös je km |
| 2.5 | Nach „Übernehme ich“: „In Tour übernehmen“, Zurückziehen, Rückfahrt-Wahl, Tag auffüllen gegen den bestätigten Stand |
| 2.6 | Nach „Ablehnen“: „Ausschließen?“ mit „Nur diese Tour“, „Alle Fahrzeuge“, „Nein“, danach optional der Grund |
| 2.7 | Steuerung an der Haupttour: „Weiter suchen“, „Voll“, Suche je Lücke abbrechen und fortsetzen, „Mehr anzeigen“, Mehrfachtreffer mit „vergeben an“ |
| 2.8 | Einstellungen in der Web-App (versioniert, Audit) mit Vorschau der Folgen; Benutzerkonten |
| 2.9 | Handy-Ansicht für Anmeldung, Übersicht und Angebote |

### Stufe 3 – Abdeckung, Suche ohne Haupttour, Übersicht und Planung · in Arbeit (J89)

| WP | Inhalt | Stand |
|---|---|---|
| 3.0 | Nachtrag aus der Abnahme der Stufe 2: Test über alle Routen der Web-App (Sitzung, CSRF), fehlende Tests, Doku-Nachzug | fertig |
| 3.0a | „Übernehme ich“ heißt nur „angefragt“; fest wird ein Auftrag erst mit „In Tour übernehmen“ und dem vereinbarten Preis; Frachtpreis an der Haupttour | offen |
| 3.1 | Lücken „Zuladung unterwegs“, „leere Anfahrt“, „zwischen zwei Aufträgen“; Fahrzeit je Abschnitt, Ankunft je Stopp, Verkehrszuschlag | offen |
| 3.2 | Planungsziel: freie Einsatztage automatisch im Umkreis des Standorts suchen; Standort je Fahrzeug wählbar; Zielgebiet; Anschluss-Suche nach jeder festen Tour | offen |
| 3.3 | Suchprofil „PLZ-Leitregionen“ aus der Routengeometrie, umschaltbar | offen |
| 3.4 | Seite „Planung“ als Liste je Fahrzeug und neue Seite „Fahrzeug-Übersicht“ | offen |
| 3.5 | Rangfolge nach geschätztem Überschuss aus Dieselpreis, Verbrauch, sonstigen Kosten je km und Mehrkilometern | offen |
| 3.5a | Dieselpreis wöchentlich über eine offizielle Preisdatenquelle abrufen, nur wenn deren Bedingungen es erlauben | offen |
| 3.6 | Kacheln „Umsatz“ und „Touren“ mit umschaltbarem Zeitraum, „Überschuss je Fahrzeug“; Planung als Zeitleiste | offen |
| 3.7 | Systemprotokoll: Suchläufe, Status von Frachtbörse, Routing und Datenbank, Ereignisse aus dem Audit | offen |
| 3.8 | Auswertungen: Treffer, Ausgänge mit Quoten, Ablehnungsgründe, Erlös je km, Überschuss, Anteil Leerkilometer | offen |
| 3.9 | Routen und Fahrzeiten auf der Karte an fünf Stellen, nur echte Routen | offen |
| 3.10 | Eigene Karte mit Straßen aus OpenStreetMap-Daten auf dem eigenen Server als zweite Ansicht | offen |

### Stufe 4 – Echte Anbindung an die Frachtbörse und Produktion (nur nach schriftlicher Freigabe)

| WP | Inhalt |
|---|---|
| 4.1 | Aktuelle Doku und Nutzungsvereinbarung prüfen; Abbildung der Originalfelder auf das Angebot |
| 4.2 | REST-Client für die Such-Schnittstelle gegen das Testsystem des Betreibers; Abrufgrenzen, Fehler, Wiederholung |
| 4.3 | Fachliche Freigabe der Umsetzung durch den Betreiber der Frachtbörse |
| 4.4 | Falls freigegeben: Import von Transportaufträgen (lesen) als Quelle für Haupttouren |
| 4.5 | Produktions-Stack auf dem VPS, Backups, Restore-Test; Web-App mit TLS und Fail2ban |
| 4.6 | Pilotbetrieb, Abnahme |

### Stufe 5 – Optional nach dem Pilot

Deckungsbeitrag mit Kostenprofilen, Fahrerkosten, Maut und Fixkosten, Überschuss gegen eine Untergrenze („Mindest-Überschuss“), weitere Rollen und Zwei-Faktor-Anmeldung, eigene ORS-Instanz, Anbieter sperren, Feiertage. Dieselpreis, Verbrauch und sonstige Kosten je km sind in Stufe 3 vorgezogen (E13).

### Stufe 6 – Fahrer-Zugänge (J66)

| WP | Inhalt |
|---|---|
| 6.1 | Klärung: Datenschutz für Fahrerdaten (H1, H4), Inhalt der Fahreransicht, Zuordnung Fahrer zu Fahrzeug bzw. Tour (B15) |
| 6.2 | Rolle `FAHRER` in der Rechtetabelle; Fahrer-Konten anlegen und deaktivieren, mit Audit |
| 6.3 | Fahreransicht: nur die eigene Tour, fürs Handy ausgelegt; Rechteprüfung je Seite und Datensatz |

## 5. Reihenfolge

```
Stufe 1     1.1 -> 1.9         abgenommen
Stufe 2     2.1 -> 2.9         abgenommen
Stufe 3     3.0 -> 3.10        in Arbeit
Stufe 4     nur mit Freigabe durch den Betreiber der Frachtbörse; sonst Pilot mit Mock und manueller Haupttour-Anlage
Stufe 5     nach dem Pilot
Stufe 6     sobald H1, H4 und B15 geklärt sind
```

Der Durchstich prüft früh die riskantesten Annahmen (Korridorfilter, Datenmodell, Bedienung); die Wartezeit auf die Freigabe der Frachtbörse bestimmt nur Stufe 4.

## 6. Definition of Done je Arbeitspaket

- Tests für Regeln, Berechnungen, Rechte, Statusübergänge und Fehlerfälle grün.
- Ruff und mypy strict ohne Befund. Zweigabdeckung 100 % im Fachkern (`tours`, `search`, `matching`, `economics`), in der Rechteprüfung und den Status-Modulen; sonst mindestens 85 %.
- Keine fachlichen Werte im Code; neue Werte als Einstellung mit Startwert.
- Keine Secrets im Repository; `.env.example` aktuell.
- Migrationen up und down geprüft.
- Neue Annahme → Eintrag in OPEN_QUESTIONS.

## 7. Abnahmekriterien

| Nr. | Kriterium | Stufe |
|---|---|---|
| 1 | Start reproduzierbar mit Docker Compose | 1 |
| 2 | Migrationen funktionieren up und down | 1 |
| 3 | Mock-Angebote werden eingelesen und normalisiert | 1 |
| 4 | Korridorfilter und harte Regeln durch Tests abgedeckt, inkl. Unbekannt-Fällen | 1, 3 |
| 5 | Unvollständige Daten führen zu gekennzeichneten Prüffällen | 1 |
| 6 | Fehlende Routing-Daten werden nicht erfunden | 1 |
| 7 | Treffer erscheinen nur beim richtigen Fahrzeug | 1 |
| 8 | Nur der Admin kann entscheiden; andere Nutzer und fremde Chats ohne Wirkung | 1 |
| 9 | Doppelte Klicks ohne doppelte Wirkung | 1 |
| 10 | Alle Admin-Aktionen im Audit | 1, 2 |
| 11 | Ausgeschlossene Angebote erscheinen nicht wieder; nicht ausgeschlossene nur bei Änderung | 2 |
| 12 | „In Tour übernehmen“ ergänzt Stopps und berechnet Lücken neu | 2 |
| 13 | Fahrzeuge ohne Haupttour werden im Planungsziel automatisch gesucht; die Anfahrt ist ausgewiesen (J57) | 3 |
| 14 | Keine fachlichen Werte im Code; Einstellungen zur Laufzeit änderbar und versioniert | alle |
| 15 | Keine Buchungs-, Kontakt- oder Einstellfunktion | alle |
| 16 | Keine Secrets im Repository | 1 |
| 17 | Angebotsinhalte spätestens am Ende des Ladetags gelöscht; übernommene Aufträge bleiben als Archiv (J58) | 1 |
| 18 | Backup und Wiederherstellung getestet | 4 |
| 19 | Produktive Anbindung an die Frachtbörse nur über die freigegebene Schnittstelle | 4 |
| 20 | Web-App nur nach Anmeldung erreichbar; Sperre nach Fehlversuchen; jede Änderung im Audit mit Herkunft `WEB` | 2 |
| 21 | Treffer und Prüffälle erscheinen im Dashboard, Telegram meldet nicht mehr; doppelte Entscheidungen ohne doppelte Wirkung (J65) | 2 |
| 22 | Fahrzeuge, Haupttouren und Einstellungen sind in der Web-App pflegbar | 2 |
| 23 | Anmeldung, Übersicht und Angebote sind am Handy bedienbar | 2 |
| 24 | Ein Fahrer sieht nur seine eigene Tour; Zugriffe auf andere Touren werden abgewiesen | 6 |

## 8. Risiken

| Risiko | Wirkung | Gegenmaßnahme |
|---|---|---|
| Die Frachtbörse gibt keine oder nur eine eingeschränkte Schnittstelle frei | Stufe 4 entfällt oder schrumpft | Mock-Betrieb mit manueller Haupttour-Anlage bleibt nutzbar; keine Umgehung |
| Einzelabruf liefert bereits vereinbarte Angebote nicht mehr | Haupttour-Anlage per Angebotsnummer scheitert | Formular in der Web-App als Ausweg |
| Admin ist einziger Entscheider | Ohne Admin keine Entscheidung | Mehrere Personen mit Rolle Admin möglich; Rechtetabelle änderbar |
| Suche erzeugt zu viele Abrufe | Abrufgrenzen bei Frachtbörse oder Routing | Umkreis-Paar zuerst; Caching; Abrufzahlen messen; eigene ORS-Instanz |
| Fahrzeugdaten bleiben unvollständig | Viele Prüffälle | Unbekannt sichtbar machen; das Fahrzeugformular zeigt fehlende Werte |
| Vertrauen in die Rangfolge | Fehlentscheidungen | Harte Regeln zuerst; Rangfolge bestimmt nur die Reihenfolge; Begründung an jedem Treffer |
| Secrets in Chat oder Repo | Kompromittierung | Nur Umgebungsvariablen, Secret-Scan, Rotation |
| Web-App öffnet einen eingehenden Port | größere Angriffsfläche | HTTPS über Reverse Proxy, Anmeldung mit Sperre, Fail2ban, CSRF-Schutz, Security-Header; Datenbank und interne API ohne Port (SECURITY T19 bis T22) |
| Fahrerdaten ohne geklärten Datenschutz | Verstoß gegen die DSGVO | Stufe 6 erst nach H1 und H4; Fahrer sehen nur ihre Tour; Datenminimierung |
