# ARCHITECTURE – dispo-assistent

**Stand:** 03.12.2026 · **Version:** 2.2 (Stand nach Stufe 1, Entscheidungen J58 bis J67) · **Status:** freigegeben als gemeinsames Verständnis
**Grundlage:** Projektauftrag v1.0 und Entscheidungen vom 01.12.2026 (OPEN_QUESTIONS, Abschnitt J) · **Siehe auch:** [PROJECT_PLAN.md](PROJECT_PLAN.md), [DATA_MODEL.md](DATA_MODEL.md), [SECURITY_AND_PRIVACY.md](SECURITY_AND_PRIVACY.md)

## Zusammenfassung

- Ein Python-Dienst (modularer Monolith, Paket `dispo_assistent`) in einem Container-Image mit vier Rollen: Telegram-Bot (in Stufe 1 Meldungen und Buttons; ab Stufe 2 abgeschaltet, J65), Worker (Suchtakt und Hintergrundjobs), interne API und ab Stufe 2 die Web-App mit Dashboard, in der der Admin alles entscheidet (§24). Daneben PostgreSQL 16 mit PostGIS; vor der Web-App ein Reverse Proxy mit TLS.
- **Kernablauf:** Der Admin legt eine Haupttour an. Daraus entstehen Lücken (Rückfahrt, Zuladung, Anfahrt, zwischen Aufträgen), aus jeder Lücke ein Suchprofil für die Frachtbörse. Die Treffer laufen durch einen zweistufigen Korridorfilter (Abstand zur Routenlinie per PostGIS, dann Umweg und Zeit per OpenRouteService) und durch harte Regeln. Die besten landen in Stufe 1 im Kennzeichen-Thema der Telegram-Forum-Gruppe, ab Stufe 2 nur noch im Dashboard der Web-App (J65). Fahrzeuge ohne Haupttour werden im Umkreis ihres Standorts gesucht, ohne Ziel (J57, J62).
- **Steuerung nur durch den Admin:** „Übernehme ich“, „Ablehnen“ mit Ausschlussfrage, „In Tour übernehmen“, „Weiter suchen“, „Voll“, „Hauptladung suchen“. In Stufe 1 per Button in Telegram, ab Stufe 2 nur in der Web-App (J65, ersetzt J56). Rechte stehen in einer Tabelle Rolle × Aktion; Rollen `ADMIN`, `MITGLIED`, mit der Fahrer-Stufe `FAHRER` (J66).
- **Keine fachlichen Werte im Code:** Grenzwerte, Puffer, Takt, Gewichte, Horizont und Planungsziel liegen versioniert in der Datenbank. Jede Bewertung speichert die verwendete Version.
- **Frachtbörse nur lesend**, ein Client je Schnittstelle. Bis zur Freigabe ein Mock in der Struktur der Such-Schnittstelle der Frachtbörse (REST/JSON, I23). Es gibt im ganzen System keinen Pfad zum Buchen, Kontaktieren oder Einstellen.
- **Neu in Version 2.2 (03.12.2026):** Stand nach Stufe 1 (Abbruch der Suche je Lücke, `/status`, Anfahrt, Löschjob, Betrieb in [OPERATIONS.md](OPERATIONS.md)); Schnittstelle der Frachtbörse als REST statt SOAP (I23); Archiv übernommener Aufträge (J58); Personen-Tabelle (J61); `FREIER_TAG` ohne Ziel (J62); Dashboard statt Telegram-Meldungen ab Stufe 2 (J65); Fahrer-Zugänge als spätere Stufe (J66, §25).

## 1. Architekturprinzipien

| Prinzip | Umsetzung |
|---|---|
| Modularer Monolith | Ein Deployable, klare Modulgrenzen, durchgesetzt mit import-linter |
| Ports und Adapter | Frachtbörse, Routing, Telegram über Protokolle; Mock und echt austauschbar per Konfiguration |
| Determinismus im Fachkern | `tours`, `search`, `matching`, `economics` sind reine Funktionen; Zeit, IDs und Einstellungen kommen als Parameter |
| Keine fachlichen Werte im Code | Alle Werte aus `settings` (Datenbank, versioniert); im Code nur Schlüssel und Validierung |
| Unbekannt bleibt unbekannt | `None` heißt unbekannt; Regeln behandeln `None` ausdrücklich; entscheidungsrelevante Lücken ergeben Prüffälle |
| Nur lesen gegenüber der Frachtbörse | Adapter haben keine schreibenden Methoden; schreibende Operationen der API (z. B. Angebote einstellen) werden nicht eingebunden |
| Admin entscheidet | Jede Aktion prüft die Rechtetabelle serverseitig; das System setzt nie selbst eine Entscheidung. |
| Nachvollziehbarkeit | Reason Codes, Einstellungs-Version, Datenquellen, Audit je Aktion und Statuswechsel |
| Datenminimierung | PLZ statt Adressen; Angebotsinhalte spätestens am Ladetag gelöscht, übernommene Aufträge als Archiv (J58); Fahrerdaten erst mit der Fahrer-Stufe (J66, H4) |
| Portabilität | Docker Compose; Umzug VPS → Kundenserver durch Dump/Restore und `.env` |

## 2. Systemkontext

```
                       nur lesen
 Frachtbörse  <------------------------------+
  Frachtsuche (Find Freight Offers)      |
  Einzelabruf (Lookup Freight Offers)    |      Mock bis zur Freigabe
  später: Transportaufträge (lesen),     |
          Frachtpreis-Insights           |
                                  +------+--------------------------+
 OpenRouteService  <--- PLZ-      |          dispo-assistent              |
 (gehostet, später  Koordinaten   |  Bot . Worker . interne API     |----> PostgreSQL 16 + PostGIS
  eigene Instanz)                 |                                 |      (gleicher VPS, kein offener Port)
                                  +------+--------------------------+
                                         |  Long Polling
                                         v
                              Telegram Bot API
                                         |
                                         v
                   Forum-Gruppe des Auftraggebers: ein Thema je Kennzeichen
                   Admin entscheidet per Button; andere Mitglieder lesen

 Admin ---- fragt manuell in der Frachtbörse an, bucht manuell ---->  Frachtbörse
```

Nicht im System: Buchung, Annahme, Kontaktaufnahme, Preisverhandlung, Einstellen von Angeboten, Scraping, Browser-Automatisierung.

Seit 03.12.2026 (J51) arbeitet der Admin zusätzlich im Browser (PC oder Handy) mit der Web-App: Browser → HTTPS → Reverse Proxy auf dem VPS → `app` (Web-Rolle). Datenbank und interne API bleiben ohne veröffentlichten Port. Ab Stufe 2 meldet Telegram nicht mehr; Treffer und Entscheidungen laufen nur über das Dashboard der Web-App (J65).

## 3. Laufzeitsicht

### 3.1 Prozess

Ein Python-Prozess startet in seiner Lifespan-Phase vier Rollen, einzeln abschaltbar (`BOT_ENABLED`, `WORKER_ENABLED`, `API_ENABLED`, ab Stufe 2 `WEB_ENABLED`):

1. **Bot** (python-telegram-bot, Long Polling): in Stufe 1 Meldungen, Buttons, `/status`, Rechteprüfung; ab Stufe 2 abgeschaltet (`BOT_ENABLED=false`, J65).
2. **Worker** (asyncio-Schleife): holt fällige Aufgaben aus der Datenbank und führt sie aus: Suchläufe, Löschjob am Ladetag, Prüfung des Planungsziels, Cache-Pflege. Mehrere Instanzen sind möglich, weil Aufgaben mit `SELECT … FOR UPDATE SKIP LOCKED` gezogen werden.
3. **Interne API** (FastAPI): `/health`, `/ready`, Admin-Endpunkte für Wartung. Nur `127.0.0.1` bzw. Compose-Netz.
4. **Web-App** (FastAPI mit serverseitigen Seiten, ab Stufe 2): Anmeldung, Verwaltung und Übersicht (§24). Eigene FastAPI-App auf eigenem Port im selben Prozess (`WEB_HOST`, `WEB_PORT`, Standard 8001), als zweiter uvicorn-Server in derselben Event-Loop mit eigenem Verbindungspool (I66); nach außen nur über den Reverse Proxy, der nur diesen Port weiterleitet und die interne API nie erreicht (T8).

### 3.2 Container (Docker Compose)

| Dienst | Image | Aufgabe |
|---|---|---|
| `app` | `dispo-assistent:<version>` (eigenes Dockerfile, non-root) | Bot, Worker, interne API |
| `db` | `postgis/postgis:16-<version>` (gepinnt) | Datenbank mit PostGIS |
| `migrate` | wie `app`, Befehl `alembic upgrade head` | läuft vor `app` |
| Sicherung | kein eigener Dienst: `ops/backup.sh` (Entwurf) auf dem Host, täglich per Timer | `pg_dump` im `db`-Container, verschlüsselt, extern kopiert ([OPERATIONS.md](OPERATIONS.md) §7) |
| `proxy` | Reverse Proxy, Vorschlag Caddy (gepinnt), ab Stufe 2 | TLS und Weiterleitung an die Web-App; einziger Dienst mit Port 443 (und 80 für das Zertifikat) |

Test- und Produktionsumgebung laufen als getrennte Compose-Projekte auf demselben VPS, mit eigener Datenbank, eigenem Bot und eigenen Secrets.

## 4. Module und Abhängigkeiten

### 4.1 Module (Paket `dispo_assistent`)

| Modul | Verantwortung | Tabellen |
|---|---|---|
| `core` | Konfiguration (Umgebung), Logging, Fehler, `Clock`, IDs, Einheiten | – |
| `db` | Engine, Session, Basis, Registrierung für Alembic | – |
| `settings` | Fachliche Einstellungen: lesen, versionieren, validieren, Hash je Version | `settings`, `settings_versions` |
| `geo` | PLZ-Tabelle, PostGIS-Hilfen (Punkt, Linie, Abstand, Lage auf der Linie) | `postal_codes` |
| `exchange` | Protokolle je Schnittstelle der Frachtbörse, Mock-Client, REST-Client (Stufe 4, I23), Abbildung Rohdaten | – |
| `vehicles` | Fahrzeugprofile, Länderliste, Einsatztage, Kennzeichen-Thema | `vehicles` |
| `tours` | Haupttouren, Stopps, Lücken-Ableitung, Planungsziel, Restkapazität | `tours`, `tour_stops`, `gaps` |
| `search` | Suchprofile aus Lücken, Abbildung auf Filter der Frachtbörse, Suchläufe | `search_runs` |
| `offers` | Normalisiertes Angebot, Rohdaten, Normalisierung, Löschung am Ladetag | `offers`, `offer_raw_payloads` |
| `matching` | Reason-Code-Katalog, Korridorfilter, harte Regeln, Rangfolge, Kandidaten-Status | `candidates` |
| `routing` | `RoutingProvider`, ORS-Client, Profilwahl, Cache | `route_cache` |
| `economics` | Erlös je km, Umweg; später Kosten und Deckungsbeitrag | – (Werte am Kandidaten) |
| `persons` | Personen, die handeln (über Telegram, Web-Konto oder beides, J61), Rollen, Aktionskatalog und Rechteprüfung über Telegram-ID oder Person-ID; in der Schicht der Services (I67) | `persons` (bis WP 2.1 `telegram_users`), `permissions` |
| `telegram` | Bot, Nachrichten, Buttons, `/status`, Forum-Themen, Idempotenz (Meldungen nur Stufe 1, J65); die Rechteprüfung liegt in `persons` | `notifications`, `admin_actions` (bleiben vorerst hier, I67), `exclusions` |
| `audit` | Ereignisprotokoll, append-only | `audit_events` |
| `worker` | Aufgabenschleife, Suchlauf-Orchestrierung, Hintergrundjobs; einzige Stelle, die Adapter, Fachkern und DB zusammenführt | `jobs` |
| `api` | FastAPI-Router (Health, Admin) | – |
| `web` | Web-App mit Dashboard: Seiten, Formulare, Anmeldung, Sitzungen, Rechteprüfung, alle Entscheidungen (J65); ruft dieselben Anwendungsfälle wie `telegram` (ab Stufe 2, §24) | `web_users`, `web_sessions` |

### 4.2 Erlaubte Importrichtungen

```
api, web, telegram(handlers)  -->  worker (Anwendungsfälle)  -->  { exchange, routing }        (Adapter)
                                                   -->  { vehicles, tours, search, offers, matching, economics, settings, geo, audit }
                                                   -->  db

tours, search, matching, economics  -->  core, *.schemas
                                    -X-  keine DB-Session, kein telegram, kein exchange, kein worker

alle  -->  core          core -X- importiert kein anderes Modul
```

## 5. Kernablauf

```
Admin: Haupttour anlegen (Angebotsnummer -> Einzelabruf -> Fahrzeug -> bestätigen)
   |
   v
tours: Stopps speichern, Route bei ORS holen (Linie in PostGIS), Lücken ableiten
   |
   v
search: je aktiver Lücke ein Suchprofil  ->  Filter der Frachtbörse (Umkreis-Paar / PLZ-Leitregionen)
   |
   v     Worker im Takt (sofort, dann alle X min, bis Admin "Voll")
exchange: Frachtsuche, Seiten zu je höchstens 30 Treffern
   |
   v
offers: Rohdaten speichern (Löschfrist = Ende Ladetag), normalisieren, PLZ -> Punkt
   |
   v
matching:  1 Ausschlüsse und bereits gemeldete (ohne Änderung) entfernen
           2 Vorfilter PostGIS: Abstand Lade-/Entladeort zur Lückenlinie, Fahrtrichtung
           3 harte Regeln ohne Routing: Restkapazität, Maße, Aufbau, Ausstattung, Land, Gültigkeit
           4 ORS: Umweg und Zeitplan mit Puffer
           5 Prüffälle kennzeichnen, Rangfolge, beste N je Kennzeichen
   |
   v
Meldung: Stufe 1 Telegram (Antwort auf die Tour-Kopfnachricht im Kennzeichen-Thema),
         ab Stufe 2 Dashboard der Web-App (J65)
   |
   v
Admin: Übernehme ich -> Link -> manuell anfragen/buchen -> In Tour übernehmen
       Ablehnen -> Ausschließen? (Tour / alle / nein) -> Grund (optional)
   |
   v
tours: neue Stopps -> Lücken und Suchprofile neu berechnen -> weiter im Takt
```

Jeder Schritt ist idempotent. Ein erneuter Lauf mit unveränderten Daten erzeugt keine neuen Kandidaten und keine neuen Nachrichten.

## 6. Lücken

Eine Lücke ist ein Abschnitt mit Start (Ort, frühester Zeitpunkt), Ziel (Ort, spätester Zeitpunkt) und freier Kapazität. Welche Lückentypen gesucht werden, ist ein Standard in `settings` und je Haupttour änderbar.

Grundlage ist der feste Planungsstand des Fahrzeugs: die Haupttouren und die in die Tour übernommenen Aufträge. Ein angefragter Auftrag („Übernehme ich“) ändert ihn nicht; erst „In Tour übernehmen“ ergänzt Stopps und berechnet die Lücken neu (E17, ab WP 3.0a; bis dahin plant „Übernehme ich“ vorläufig ein, J44). Je Strecke entsteht genau eine Lücke, und keine Strecke wird doppelt gesucht (WP 3.1).

| Typ | Start | Ziel | Kapazität |
|---|---|---|---|
| `RUECKFAHRT` | letzter Entladestopp des festen Planungsstands, ab Ende Entladefenster + Puffer, wenn keine Folgetour des Fahrzeugs folgt; entfällt bei Rückfahrt-Wahl „kein Auftrag“ bzw. nach dem ersten Auftrag bei „nur ein Auftrag“ (J43) | Heimatstandort | volle Kapazität |
| `ZULADUNG` | jeder beladene Abschnitt zwischen zwei Stopps | nächster Stopp | Fahrzeugkapazität minus Ladung auf diesem Abschnitt (kg, Lademeter); ist Ladung oder Kapazität unbekannt, bleibt der Wert `None`, und der Kandidat wird ein Prüffall |
| `ANFAHRT` | nur vor einer Tour ohne Vortour: Standort des Fahrzeugs (E16) | erster Ladestopp, spätestens Beginn Ladefenster − Puffer | volle Kapazität |
| `ZWISCHEN_AUFTRAEGEN` | Entladestopp einer Tour, ab Ende Entladefenster + Puffer | Ladestopp der Folgetour des Fahrzeugs | volle Kapazität |
| `FREIER_TAG` | Standort des Fahrzeugs (E16): laut Plan der letzte Entladeort des festen Plans, sonst die Heimat (J57); vom Admin auf „Heimat“ oder einen Ort aus der PLZ-Tabelle stellbar | kein Ziel (J62): Zielgebiet ist die Länderliste des Fahrzeugs oder ein vom Admin vorgegebener Ort mit Radius (E3) | volle Kapazität |

Die Rückfahrt-Wahl (J43) gilt für die Strecke nach dem letzten Entladen, ob sie `RUECKFAHRT` oder `ZWISCHEN_AUFTRAEGEN` heißt. Bis Stufe 2 leitet `tours.gaps.derive_gaps` nur `RUECKFAHRT` ab (auch mit Folgetour, dann mit deren Ladeort als Ziel); die übrigen Typen kommen mit WP 3.1, freie Tage und Anschluss-Suche mit WP 3.2.

`FREIER_TAG` entsteht seit J57 automatisch für jeden Einsatztag im Planungsziel ohne Haupttour, genau eine Lücke je Tag. Sie gilt für den ganzen Einsatztag (Berliner Kalendertag); frühester Start ist der Tagesbeginn, am heutigen Tag der aktuelle Zeitpunkt (E4). Gesucht wird im Umkreis des Standorts (`search.free_vehicle_radius_km`, C19), ohne Korridor. Die Lücke hat kein Ziel und keine Linie (`end_point`, `line` leer); sie braucht statt des Korridors einen eigenen Prüfweg (J62, WP 3.2). Die Anfahrt zum Ladeort ist Leerfahrt und zählt in Bewertung und Anzeige (J47); „Richtung Heimat bevorzugen“ (C20) verwirft nichts, sondern bringt den Heimweg in den geschätzten Überschuss (E2, E13). Der Standort des Fahrzeugs ersetzt die getrennte Eingabe des Startpunkts bei „Hauptladung suchen“. „Übernehme ich“ ändert am Plan nichts, der freie Tag sucht weiter; erst „In Tour übernehmen“ macht die Fracht zur Haupttour, mit dem vereinbarten Preis als Frachtpreis (E5, E17). Danach entstehen ihre Lücken wie gewohnt. Alle anderen Lücken entstehen automatisch aus der Haupttour.

**Anschluss-Suche (E18, WP 3.2):** Nach jedem „In Tour übernehmen“ sucht das System vom neuen Entladeort aus doppelt: Richtung Heimat über `RUECKFAHRT` und ohne festes Ziel im Umkreis als Anschlusstour, wahlweise mit Zielgebiet, ab dem Ende des Entladefensters plus Puffer, auch über die folgenden Tage. So lassen sich Touren als Kette planen, auch kurze. „Zurück zur Heimat planen“ beendet die Anschluss-Suche des Fahrzeugs, danach wird nur noch Richtung Heimat gesucht; „Anschluss wieder suchen“ nimmt es zurück. Die Anschluss-Suche deckt die Zeit nach der letzten festen Tour, freie Tage decken Einsatztage ohne jede Tour. Ob die Anschlusstour ein eigener Lückentyp wird, legt WP 3.2 als Annahme fest.

## 7. Suchprofile und Filter der Frachtbörse

### 7.1 Was die Frachtsuche kann

Laut der Such-Schnittstelle der Frachtbörse (REST/JSON, Entwicklerportal des Betreibers, gelesen am 01.12.2026; I23). Die frühere SOAP-Doku 2.6.0 ist nicht mehr erreichbar; ob Version 3 für den Auftraggeber gilt, bestätigt der Betreiber mit dem Testzugang (A18):

- Start- und Zielort (`startLocation`, `destinationLocation`) sind Pflicht, jeweils entweder **Umkreis** um einen Punkt in km oder **Land mit PLZ-Bereichen** (Grenzen laut 2.6.0: bis 5 Zeilen, je bis 3 PLZ-Fragmente; vor Stufe 4 prüfen).
- Ladedatum (`loadingDate`) als Einzeltag oder Intervall; Gewicht in Tonnen (`weightRange_t`); Länge in Metern (`lengthRange_m`), die als Lademeter gilt (I24); Fahrzeugeigenschaften (`vehicleProperties`: Aufbau, Fahrzeugtyp, Ausstattung).
- Keine Routen- oder Korridorsuche. Höchstens 30 Treffer je Seite, Blättern über `firstResult` und `maxResults`. Abfragezeitpunkt `inclusiveRightUpperBoundDateTime` Pflicht, höchstens 8 Stunden alt.
- Generische Suchen (z. B. ganzes Land) brauchen vorherige Erlaubnis vom Betreiber der Frachtbörse.

### 7.2 Abbildung

| Suchprofil | Startgebiet | Zielgebiet | Stufe |
|---|---|---|---|
| Umkreis-Paar | Umkreis um den Lückenstart, Radius aus `settings` | Umkreis um das Lückenziel | 1 |
| PLZ-Leitregionen | zweistellige PLZ-Regionen am Anfang der Lückenlinie (bis 15) | Regionen am Ende bzw. weiter vorne (bis 15) | 3 |

Weitere Filter aus Fahrzeug und Lücke: Datum = Zeitfenster der Lücke innerhalb des Horizonts; Gewicht bis = freie Nutzlast; Lademeter bis = freie Lademeter; Aufbau und Ausstattung aus dem Fahrzeugprofil. Ist ein Fahrzeugwert unbekannt, wird der Filter nicht gesetzt und der Kandidat später zum Prüffall. Länder außerhalb der Länderliste des Fahrzeugs werden nicht gesucht.

Jeder Suchlauf speichert das abgesetzte Filterobjekt (`search_runs.filter`) und die Einstellungs-Version.

## 8. Korridorfilter und harte Regeln

| Stufe | Prüfung | Ergebnis bei Verletzung |
|---|---|---|
| 0 Ausschluss | Angebot für diese Tour (alle ihre Lücken, J75) oder alle Fahrzeuge ausgeschlossen; bereits bewertet oder gemeldet und unverändert („Nein“ nach „Ablehnen“ merkt sich nur die Lücke, J76) | wird verworfen (`EXCLUDED_BY_ADMIN`), ohne Nachricht |
| 1 Vollständigkeit | Pflichtangaben (Orte, Datum, Gewicht, Lademeter, Preis) | Prüffall mit `DATA_MISSING_*` |
| 2 Korridor (PostGIS) | Lade- und Entladeort höchstens `corridor_max_distance_km` von der Lückenlinie; Ladeort liegt vor dem Entladeort in Fahrtrichtung | `CORRIDOR_*`, verworfen |
| 3 Hart ohne Routing | Restkapazität (kg, Lademeter), Maße, Aufbau, Ausstattung, Gefahrgut, Land, Gültigkeit | `VEH_*`, `OFFER_*`, verworfen |
| 3u Unbekannt am Fahrzeug | Fahrzeugwert unbekannt, aber vom Angebot gefordert | Prüffall mit `DATA_MISSING_VEHICLE_*` |
| 4 Routing (ORS) | Umweg in km und % unter Grenze; Ladefenster erreichbar mit Puffer; Lieferfenster und nächster fester Stopp der Haupttour erreichbar mit Puffer | `DETOUR_EXCEEDED`, `TIME_*`, verworfen; knapp innerhalb Puffer: Prüffall `TIME_TIGHT` |
| 5 Rangfolge | Gewichtete Kombination aus Umweg und Erlös je km (Gewichte in `settings`) | Reihenfolge, keine Wirkung auf die Klasse |

PostGIS-Vorfilter (vereinfacht):

```sql
SELECT o.id
FROM offers o JOIN gaps g ON g.id = :gap_id
WHERE ST_DWithin(g.line::geography, o.pickup_point::geography,   :corridor_m)
  AND ST_DWithin(g.line::geography, o.delivery_point::geography, :corridor_m)
  AND ST_LineLocatePoint(g.line, o.pickup_point) < ST_LineLocatePoint(g.line, o.delivery_point);
```

Umweg = Fahrstrecke der Lücke mit Zwischentour (Start → Ladeort → Entladeort → Ziel) minus Fahrstrecke ohne Zwischentour. Bei `ZULADUNG` wird die Zwischentour in die bestehende Stoppfolge eingefügt.

Luftlinie dient nur als Vorfilter, nie als Kilometerangabe. Ohne Routing-Ergebnis entsteht der Prüffall `ROUTE_UNAVAILABLE`.

## 9. Rangfolge und Benachrichtigung

Die Auswahl gilt für beide Meldewege: In Stufe 1 meldet Telegram, ab Stufe 2 zeigt das Dashboard der Web-App dieselbe Auswahl, und Telegram meldet nicht mehr (J65).

**Rangfolge nach geschätztem Überschuss (E13, WP 3.5):** Alle Treffer stehen, bei allen Lückentypen, nach „Überschuss (geschätzt)“ = Preis − Kosten je km × Mehrkilometer. Mehrkilometer sind die Kilometer mit dem Auftrag minus die Kilometer ohne ihn, bis zum Ziel der Lücke: bei Zwischentouren der Umweg, bei der Suche ohne festes Ziel Anfahrt + Laststrecke + Heimweg nach dem Auftrag minus Heimweg vor dem Auftrag (ohne `search.free_vehicle_prefer_home` ohne die Heimwege). Kosten je km = Dieselpreis netto × Verbrauch des Fahrzeugs ÷ 100 + sonstige laufende Kosten je km (D3, D6, D7); alle Kilometer kommen vom `RoutingProvider`. Vor „In Tour übernehmen“ zählt der Preis laut Angebot, danach der vereinbarte Preis (E17). Bei der Suche ohne festes Ziel wird der Überschuss in feste Stufen eingeteilt (Breite als Einstellung, Platzhalter 25 €); innerhalb einer Stufe steht das Angebot mit dem größeren Zuladungs-Potenzial oben (freie Lademeter nach der Fracht × Länge der Laststrecke), damit ein neues Angebot die Reihenfolge der übrigen nicht verschiebt; die Tour muss nicht lang sein, weil sich auf der bezahlten Strecke Teilladungen dazuplanen lassen. Kandidaten ohne berechenbaren Überschuss (Preis, Verbrauch oder Route unbekannt) stehen danach, nach Preis, und nennen, was fehlt. Die Rangfolge bestimmt nur die Reihenfolge, nie die Klasse (Treffer, Prüffall, verworfen). Die Gewichte aus Umweg und Erlös je km (`rank.weights`) entfallen; beide Zahlen stehen weiter am Angebot. Bis WP 3.5 ordnet `rank_score` nur nach dem Umweg.

- Je Kennzeichen und Suchlauf gehen die besten N Treffer raus (N in `settings`), Prüffälle zusätzlich und gekennzeichnet. Weitere über „Mehr anzeigen“: je Haupttour die nächsten N nach Rang (J79).
- Passt ein Angebot in mehrere Lücken desselben Fahrzeugs, steht es dort einmal, bei der Lücke mit dem besten Rang, mit dem Hinweis „passt auch für …“; im Detail lässt sich die andere Lücke wählen, bevor man anfragt (WP 3.1).
- Passt ein Angebot zu Lücken mehrerer Fahrzeuge, erscheint es in jedem passenden Kennzeichen-Thema (ab Stufe 2 bei jedem passenden Fahrzeug). „Übernehme ich“ sperrt es übergreifend, ab E17 als Anfrage; die anderen Nachrichten (ab Stufe 2 Angebots- und Tourenseite) zeigen „vergeben an <Kennzeichen>“. Wird der Auftrag bzw. die Anfrage zurückgezogen, bewertet der nächste Suchlauf, der das Angebot findet, die vergebenen Treffer neu (J80).
- Wiederkehr: Ein Kandidat wird erneut gemeldet, wenn sich der Inhalts-Hash des Angebots ändert (Preis, Zeitfenster, Maße) und er nicht ausgeschlossen ist.
- Nachricht enthält: Lückentyp, Lade- und Entladeort (PLZ-Bereich und Ort), Zeitfenster, Gewicht, Lademeter, Aufbau, Preis laut Angebot, Erlös je km, Umweg in km, Routing-Quelle, Prüfhinweise, Angebotsreferenz. Felder nur gemäß freigegebener Feldliste (Einstellung `telegram.fields`). Dazu die Anfahrt vom Beginn der Lücke zur Beladestelle mit km und Fahrzeit (J47).

## 10. Takt, Planungsziel und Hintergrundjobs

| Aufgabe | Auslöser | Wirkung |
|---|---|---|
| Suchlauf je Haupttour | `tours.next_search_at <= jetzt` und Status `AKTIV` | Alle aktiven Lücken suchen; danach `next_search_at = jetzt + Takt` |
| Weiter suchen | Aktion des Admins (ab Stufe 2 in der Web-App) | Einmaliger Suchlauf sofort, auch bei Status `VOLL`; ab Stufe 2 als Eintrag in `jobs`, den der Worker beim nächsten Durchlauf ausführt (I105) |
| Voll | Aktion des Admins (ab Stufe 2 in der Web-App) | Status `VOLL`; kein automatischer Takt mehr; „Wieder im Takt suchen“ nimmt es zurück (J81) |
| Suche abbrechen bzw. fortsetzen | Aktion des Admins je offener Lücke (J43, J45) | Lücke wird bis zu ihrem Ende nicht mehr gesucht (`gaps.search_stopped_at`); Fortsetzen hebt das auf |
| Planungsziel | periodisch (Job `PLANUNGSZIEL`, WP 3.2) | Je aktivem Fahrzeug Einsatztage der nächsten `planning.target_days` ohne Haupttour → genau eine Lücke `FREIER_TAG` je Tag (J57), ein erneuter Lauf legt nichts doppelt an; entsteht für den Tag eine Haupttour, wird die Lücke `ERSETZT`, ist der Tag vorbei, `ABGELAUFEN`; `gaps.free_day_auto` schaltet das ab. Suchlauf sofort, danach Takt; Hinweis im Dashboard (J65) |
| Anschluss-Suche | nach jedem „In Tour übernehmen“ (E18) | vom neuen Entladeort aus ohne festes Ziel im Umkreis, neben der Rückfahrt, auch über die folgenden Tage (§6); „Zurück zur Heimat planen“ beendet sie, „Anschluss wieder suchen“ nimmt das zurück (Web-App, Audit) |
| Standort des Fahrzeugs | Web-App: „laut Plan“, „Heimat“ oder Ort aus der PLZ-Tabelle (E16) | Startpunkt jeder Suche ohne festes Ziel und Markierung auf der Karte; ersetzt die Startpunkt-Auswahl bei „Hauptladung suchen“. Ohne bekannten Standort wird nicht gesucht |
| Zielgebiet vorgeben | Web-App, je Fahrzeug und Tag (E3) | Ort aus der PLZ-Tabelle mit Radius (höchstens 200 km) als Zielgebiet der Suche ohne festes Ziel; geleert gilt wieder die Länderliste des Fahrzeugs. Suchlauf sofort, danach Takt |
| Löschung | täglich zum Ende des Berliner Tages und bei Ablauf | ein Eintrag in `jobs` (I62): Angebotsinhalte nach Ende des Ladetags löschen, offene Kandidaten auf `ABGELAUFEN`; übernommene Aufträge bleiben im Archiv (J58) |
| Cache-Pflege | täglich (noch nicht umgesetzt) | `route_cache` nach TTL; abgelaufene Einträge werden bis dahin ignoriert und überschrieben |

Der Takt ist eine Einstellung (Standard global, Überschreibung je Haupttour). Der Worker ist neustartfest, weil alle Fälligkeiten in der Datenbank stehen.

## 11. Telegram

Dieser Abschnitt beschreibt Stufe 1. Ab Stufe 2 entfallen Meldungen und Buttons in Telegram; Treffer und Entscheidungen laufen im Dashboard der Web-App (J65). In diesem Projekt bleibt Telegram danach abgeschaltet.

### 11.1 Gruppe und Rechte des Bots

- Eine Gruppe des Auftraggebers als **Forum**. Je Fahrzeug ein Thema, das der Bot bei der ersten Meldung zum Fahrzeug anlegt (`vehicles.telegram_topic_id`).
- Bot-Rechte: Nachrichten senden, eigene Nachrichten bearbeiten, Themen verwalten. Keine weiteren Admin-Rechte (Einrichtung in [OPERATIONS.md](OPERATIONS.md) §2.6).
- Nur `TELEGRAM_CHAT_ID` wird verarbeitet; alles andere wird ignoriert und einmal protokolliert.
- Dialoge zum Anlegen von Fahrzeugen und Haupttouren gibt es nicht (J55, F9 entfällt): Fahrzeuge, Haupttouren und Einstellungen pflegt der Admin in der Web-App.

### 11.2 Nachrichten und Buttons

| Nachricht | Ort | Buttons (nur Admin) |
|---|---|---|
| Tour-Kopfnachricht | Kennzeichen-Thema | je offener Lücke „Suche bis zum nächsten Endpunkt abbrechen“ bzw. „wieder aufnehmen“ (J45); geplant waren Weiter suchen · Voll |
| Treffer / Prüffall | Antwort auf die Kopfnachricht, mit Anfahrt in km und Fahrzeit (J47) | Übernehme ich · Ablehnen |
| nach „Übernehme ich“ | gleiche Nachricht, bearbeitet | Link zum Angebot in der Frachtbörse · In Tour übernehmen |
| nach „Ablehnen“ | gleiche Nachricht, bearbeitet | Ausschließen? Nur diese Tour · Alle Fahrzeuge · Nein → Grund: Preis · Zeit · Strecke · Anbieter · Sonstiges · Überspringen |
| Freier Tag | Kennzeichen-Thema | Hauptladung suchen → Letzter Entladeort · Heimat · Standort angeben |
| `/status` | im Kennzeichen-Thema: Touren, Lücken, Suchstand, nächste Suche, übernommene Aufträge mit verketteter Anfahrt; im allgemeinen Thema eine Zeile je Fahrzeug (J45 bis J47) | – |
| `/woche` | Antwort im aufrufenden Chat (nicht umgesetzt) | – |

„Mehr anzeigen“ hängt an der Kopfnachricht, sobald weitere Treffer vorliegen.

### 11.3 Ablauf einer Aktion

1. Callback aus fremdem Chat: ignorieren.
2. Nutzer ohne Recht für diese Aktion (`permissions`): Antwort „Nicht berechtigt“, Audit.
3. Idempotenz: `callback_query.id` eindeutig; Zustandsprüfung am Kandidaten bzw. an der Tour mit Zeilensperre.
4. Statuswechsel und Audit in derselben Transaktion; danach Nachricht bearbeiten.

Der Button-Payload enthält nur Aktionskürzel und IDs. Alle Rechte entscheidet der Server.

### 11.4 Übergang zur Web-App (ab Stufe 2)

Der Abgleich zwischen Telegram und Web-App (J56) entfällt: Ab Stufe 2 entscheidet der Admin nur in der Web-App, Telegram meldet nicht mehr (J65). Die Anwendungsfälle mit Rechteprüfung, Zeilensperre und Idempotenz bleiben dieselben; `admin_actions.source` und das Audit halten die Herkunft fest (`TELEGRAM` in Stufe 1, `WEB` ab Stufe 2).

## 12. Anbindung an die Frachtbörse

```python
class FreightSearch(Protocol):
    async def find_offers(self, profile: SearchProfile, page: int) -> OfferPage: ...
    async def lookup_offer(self, public_id: str) -> RawOffer | None: ...

class TransportOrders(Protocol):          # Stufe 4, nur lesen, falls freigegeben
    async def list_orders(self, since: datetime) -> list[RawOrder]: ...
```

- `MockFreightSearch` liest Fixtures aus `fixtures/exchange/*.json` in der Struktur der Such-Schnittstelle der Frachtbörse (I23) (Angebots-ID mit Präfix `MOCK-`, Deep-Link, Gewicht in Tonnen, Lademeter). Szenarien: vollständig, Gewicht fehlt, Lademeter fehlt, Preis fehlt, Übergröße, Hebebühne gefordert, Gefahrgut, abgelaufen, widersprüchlich, außerhalb Korridor, falsche Richtung.
- Der echte Client (Stufe 4) spricht REST/JSON über httpx2 gegen das Zertifizierungs-Testsystem, dann Produktion (I23; zeep entfällt, sofern der Betreiber Version 3 der Schnittstelle bestätigt, A18). Er startet nur mit `EXCHANGE_PROVIDER=official` und vorhandener Freigabe; sonst `NotConfiguredError`.
- Schreibende Operationen der API (Angebote einstellen, ändern, löschen, Preisvorschläge) werden nicht eingebunden.
- Zugangsdaten nur als Secret auf dem VPS des Auftraggebers.

## 13. Routing und Geodaten

- `RoutingProvider` mit `OrsProvider` (gehostet, Standardtarif) und später eigener Instanz; Mock für Tests.
- **Fahrzeit und Verkehrszuschlag (E15, WP 3.1):** Gerechnet wird mit der Straßenroute und Fahrzeit des Anbieters, ohne Verkehrslage. Die Einstellung „Verkehrszuschlag“ legt einen Prozentsatz auf jede Fahrzeit, global und je Fahrzeug, Startwert 0 % als Platzhalter (C22). Alle Zeitprüfungen rechnen mit der Fahrzeit einschließlich Zuschlag, damit die Be- und Entladefenster sicher erreicht werden. Eine reine Funktion im Fachkern liefert für den Planungsstand je Abschnitt die Fahrzeit und je Stopp die Ankunft mit dem Spielraum zum Zeitfenster in drei Stufen (genügend, knapp innerhalb des Puffers, nicht erreichbar); ohne Zeitfenster oder ohne Route ist der Wert unbekannt. Live-Verkehr ist eine spätere Entscheidung (K12): Der Anbieter ist austauschbar; Kosten, Nutzungsbedingungen und Datenschutz eines Anbieters mit Verkehrsdaten werden vorher geprüft.
- Profilwahl nach technisch zulässiger Gesamtmasse (F.1): bis 3,5 t Transporterprofil; darüber LKW-Profil mit Gewicht und Maßen. F.1 unbekannt → Prüffall.
- An ORS gehen nur Koordinaten von PLZ-Mittelpunkten, keine Adressen.
- `route_cache` mit Schlüssel (Start, Ziel, Zwischenpunkte, Profil-Hash, Anbieter) und TTL.
- PLZ-Koordinaten aus einer Offline-Tabelle je Land (`postal_codes`), Quelle und Stand in der Tabelle. Keine externen Geocoding-Abrufe.
- Maut: In Deutschland mautpflichtig sind Fahrzeuge im Güterkraftverkehr mit technisch zulässiger Gesamtmasse über 3,5 t. Mautkosten werden erst mit dem Deckungsbeitrag (Stufe 5) berechnet.

## 14. Wirtschaftlichkeit

- Stufe 1–3: **Erlös je km** = Angebotspreis netto / Fahrstrecke Ladeort → Entladeort; **Umweg** in km. Fehlt der Preis: Prüffall `DATA_MISSING_PRICE`, keine Kennzahl.
- Stufe 5: Kostenprofile je Fahrzeug, Deckungsbeitrag, Maut je Land, offen ausgewiesene Annahmen.

## 15. Konfiguration

| Art | Ort | Beispiele |
|---|---|---|
| Technisch | Umgebungsvariablen / Docker Secrets | `DATABASE_URL`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `ORS_API_KEY`, `EXCHANGE_PROVIDER`, `WORKER_TICK_SECONDS`, `APP_ENV`, `LOG_LEVEL` |
| Fachlich | Tabelle `settings`, versioniert, änderbar in der Web-App (Seite „Einstellungen“, J82), Audit | Takt, Horizont, Planungsziel, Lückentypen-Standard, Korridorbreite, Umweg-Grenzen, Puffer, Umkreis-Radius, N, Rangfolge-Gewichte, Gefahrgut-Ausschluss, Feldliste Telegram, Umgang mit Nachrichten nach dem Ladetag |
| Startwerte | `config/defaults.yaml` im Repo | werden beim ersten Start in `settings` geschrieben, danach nicht mehr gelesen |

Einstellungen haben eine Reichweite: global, je Fahrzeug, je Haupttour. Die speziellere gewinnt. Jede Bewertung speichert die Versionsnummer der verwendeten Einstellungen.

## 16. Fehlerbehandlung

- Adapterfehler werden typisiert (`ProviderUnavailable`, `RateLimited`, `InvalidResponse`), protokolliert und beim nächsten Takt erneut versucht. Kein Angebot wird durch einen Adapterfehler verworfen.
- Wiederholung mit exponentiellem Backoff nur für lesende Abrufe.
- Telegram-Nachrichten werden vor dem Versand als `PENDING` gespeichert und nach Erfolg auf `SENT` gesetzt; nach einem Absturz wird geprüft statt doppelt gesendet.
- Eine Transaktion je Suchlauf und Lücke; ein fehlerhaftes Angebot blockiert nicht den Lauf.
- `/health` (Prozess lebt), `/ready` (DB erreichbar, Migration aktuell, Worker-Lauf nicht älter als Schwelle).

## 17. Logging und Beobachtbarkeit

Strukturierte JSON-Logs mit `job_id`, `tour_id`, `gap_id`, `offer_id`. Keine Angebotsfreitexte, keine Namen, keine Tokens, keine Adressen. Je Suchlauf eine Zusammenfassung: Abrufe, Treffer, je Prüfstufe verworfen, gemeldet, Fehler, Dauer, ORS-Abrufe.

## 18. Teststrategie

| Ebene | Umfang |
|---|---|
| Unit | Lücken-Ableitung, Suchprofil-Abbildung, harte Regeln, Rangfolge, Rechteprüfung, Nachrichtenformat; `FixedClock`; hypothesis für Grenzwerte |
| Geo | Korridor-Abfragen gegen echte PostGIS-Instanz mit festen Linien und Punkten (Richtung, Abstand, Grenzfälle) |
| Contract | Mock- und REST-Client gegen dieselbe Testsuite; ORS-Client gegen aufgezeichnete Antworten |
| Integration | Haupttour → Suchlauf → Telegram (Fake-Transport) gegen echte PostgreSQL |
| Migration | up/down jeder Revision |
| Sicherheit | fremder Chat, Nicht-Admin, doppelter Callback, manipulierter Payload, Markdown-Injection |

## 19. Technikstack

Versionen bei Projektstart auf aktuelle stabile Releases festlegen und in der Lockdatei fixieren.

| Bereich | Wahl |
|---|---|
| Sprache, Abhängigkeiten | Python 3.12+, uv mit Lockdatei |
| Datenbank | PostgreSQL 16 + PostGIS |
| Datenzugriff | SQLAlchemy 2, GeoAlchemy2, Alembic, psycopg 3 |
| Frachtbörse | REST/JSON über httpx2 (Such-Schnittstelle der Frachtbörse, I23; zeep entfällt) |
| Routing | httpx2 → OpenRouteService |
| Telegram | python-telegram-bot (async); ab Stufe 2 ohne Meldungen (J65) |
| Interne API | FastAPI, pydantic, pydantic-settings |
| Web-App (ab Stufe 2, J68) | FastAPI mit Jinja2-Vorlagen, ohne Build-Schritt und ohne CDN; HTMX nur bei Bedarf als Datei im Repository; Schriften im Image; Passwort-Hash mit Argon2 (argon2-cffi) |
| Logging | structlog |
| Qualität | Ruff, mypy strict, pytest, pytest-asyncio, hypothesis, import-linter, gitleaks, pre-commit |
| Betrieb | Docker Compose, GitHub Actions (Prüfungen), Deploy-Skript |

## 20. Betrieb und Zugänge

- VPS auf dem Konto des Auftraggebers, Rechenzentrum in Deutschland. Die Projektleitung mit eigenem SSH-Schlüssel.
- Eingehend SSH und ab Stufe 2 HTTPS über den Reverse Proxy für die Web-App (Domain G4, Erreichbarkeit G8). Datenbank und interne API ohne veröffentlichten Port.
- Deploy-Skript auf dem Server (`ops/deploy.sh`, [OPERATIONS.md](OPERATIONS.md)): `git pull` mit Read-only-Deploy-Key, Build, Migration, Neustart, Warten auf `/ready`. Prüfungen in GitHub Actions bei jedem Push.
- Entwicklung: eigener Nutzer mit eigenem SSH-Schlüssel, Datenbankzugriff über SSH-Tunnel; in der Testumgebung mit Schreibrechten, in der Produktion nur lesend.
- Backups täglich, verschlüsselt, außerhalb des VPS (Entwurf `ops/backup.sh`); Restore-Test vor Produktivbetrieb und danach regelmäßig.

## 21. Verzeichnisstruktur

```
dispo-assistent/
+-- README.md                          Überblick, Ist-Stand und Ziel
+-- docs/          RULES.md (dauerhafte Projektregeln)  PROJECT_PLAN.md  ARCHITECTURE.md  DATA_MODEL.md
|                  OPEN_QUESTIONS.md  SECURITY_AND_PRIVACY.md  OPERATIONS.md  REASON_CODES.md (generiert)
+-- pyproject.toml  uv.lock  .env.example  .pre-commit-config.yaml  .gitignore  .gitattributes  alembic.ini
+-- scripts/check.py                     einziger Prüfbefehl (lokal unter Windows und in CI)
+-- .github/workflows/check.yml
+-- migrations/versions/
+-- config/defaults.yaml                 Startwerte für settings (Platzhalter)
+-- data/postal_codes/                   PLZ-Tabellen je Land mit Quelle und Stand
+-- fixtures/exchange/                 Mock-Antworten, Präfix MOCK-
+-- fixtures/vehicles/  fixtures/tours/  erfundene Testdaten (TEST-01, XX-TS 001, 00000 Beispielort)
+-- docker/Dockerfile                   compose.yaml und compose.override.yaml liegen im Root
+-- ops/     deploy.sh  compose.server.yaml  backup.sh (Entwurf); Wiederherstellung in OPERATIONS.md §7
+-- src/dispo_assistent/
|   +-- main.py
|   +-- core/  db/  settings/  geo/  exchange/ vehicles/  tours/  search/  offers/
|   +-- matching/  routing/  economics/  telegram/  audit/  worker/  api/  web/
+-- tests/  unit/  contract/  integration/   (Geo- und Sicherheitstests liegen in integration/)
```

## 22. Architektonisch erzwungene Grenzen

| Vorgabe | Technische Sicherung |
|---|---|
| Keine Buchung, Annahme, Kontakt, Einstellung | Keine schreibenden Operationen der Frachtbörse im Adapter; Review-Checkliste |
| Kein Scraping, keine Browser-Automatisierung | Sperrliste für Abhängigkeiten im Qualitätsskript |
| Keine fachlichen Werte im Code | Werte nur über `settings`; Review-Punkt; Test, dass `defaults.yaml` nur Startwerte liefert |
| Keine erfundenen Kilometer | `RouteUnavailable` ist regulärer Rückgabewert; Luftlinie nur als Vorfilter |
| Unbekannt bleibt unbekannt | `None`-Semantik; mypy strict erzwingt Fallunterscheidung |
| Nur der Admin entscheidet | Rechteprüfung serverseitig je Aktion; Test je Aktion und Rolle |
| Nur eine Telegram-Gruppe | Chat-ID-Vergleich vor jeder Verarbeitung |
| Löschung am Ladetag | Löschjob mit Test, auch über die Zeitumstellung; `retention_until` an jedem Angebot; Archiv nur für Aufträge (J58) |
| Audit vollständig | Statuswechsel nur über Service, der das Ereignis in derselben Transaktion schreibt |
| Web-App nur für angemeldete Konten | Anmeldung vor jeder Seite außer der Anmeldeseite; Sitzung serverseitig; CSRF-Token je Formular; Test je Seite ohne Sitzung ergibt Weiterleitung zur Anmeldung |

## 23. Entscheidungen und verworfene Alternativen

| Entscheidung | Gewählt | Verworfen | Grund |
|---|---|---|---|
| Werkzeug | Python-Dienst | n8n; Python + n8n | Anbindung an die Frachtbörse, Geofilter, Tests, ein System |
| Datenbank | PostgreSQL + PostGIS auf dem VPS | Supabase; SQLite; Postgres ohne Geo | Korridor als Abfrage; Daten an einem Ort |
| Korridor | PostGIS-Vorfilter, dann ORS-Umweg | nur Abstand; nur Umweg | Genauigkeit bei wenigen Routing-Abrufen |
| Suche „entlang der Route“ | Umkreis-Paar, dann PLZ-Leitregionen | Stützpunkte mit Umkreis; Landessuche | Passt zur Frachtsuche, wenige Abrufe, keine generische Suche |
| Routing | ORS gehostet, später eigene Instanz | sofort selbst hosten; kommerziell | Kosten, schneller Start, austauschbar |
| Takt | Fälligkeiten in der DB | APScheduler; Celery + Redis | Neustartfest, Takt je Tour, kein Zusatzdienst |
| Telegram | Forum mit Thema je Kennzeichen | Hashtags; Kopfnachricht je Kennzeichen | Klare Zuordnung je Fahrzeug |
| Buttons | Übernehme ich, Ablehnen (+ In Tour übernehmen) | drei Buttons laut Auftrag | Link kommt mit der Übernahme; Rückfluss in die Tour |
| Einstellungen | versioniert in der DB | YAML im Repo | Änderbar ohne Deployment |
| Aufbewahrung | Löschung am Ladetag | 30/90/365 Tage | Integrationsleitfaden der Frachtbörse |
| Telegram-Transport | Long Polling | Webhook | Kein eingehender Port |
| Oberfläche (03.12.2026) | Telegram für Treffer und Entscheidungen, Web-App für Verwaltung und Übersicht | nur Telegram; Desktop-Programm | Formulare für Touren und Einstellungen, Übersicht und Auswertungen; kein Installieren und Aktualisieren beim Auftraggeber |
| Web-Technik | serverseitige Seiten im selben Dienst (FastAPI, Jinja2, HTMX) | eigene Single-Page-App (z. B. React) | ein Stack, kein Build, gleiche Datenbank und Anwendungsfälle |
| Oberfläche ab Stufe 2 (03.12.2026, J65) | Web-App mit Dashboard für alle Entscheidungen; Telegram ab Stufe 2 abgeschaltet | Telegram und Web gleichwertig (J56) | ein Ort für Entscheidungen |
| Akteure (03.12.2026, J61) | gemeinsame Personen-Tabelle | Web-Konto nur mit Pflicht-Verknüpfung zu Telegram | Zugang auch ohne Telegram (Buchhaltung, Fahrer) |

## 24. Web-App (ab Stufe 2)

Entschieden am 03.12.2026 (J51 bis J55, bestätigt mit J64; J61, J63, J65; J56 ersetzt durch J65). Verbindliche Vorlage für Aufbau und Bedienung ist ein klickbares Mockup (J50, J68); es liegt nicht im Repository.

### 24.1 Zweck und Abgrenzung

- Verwaltung, Übersicht und alle Entscheidungen im Browser, am PC und am Handy. Ab Stufe 2 ist die Web-App der einzige Ort für neue Treffer und Entscheidungen; die Startseite „Übersicht“ ist das Dashboard mit den offenen Entscheidungen (J65, J68). Telegram meldet dann nicht mehr.
- Kein eigenes Fachwissen in der Web-App: Sie ruft dieselben Anwendungsfälle wie der Bot auf und zeigt Daten aus denselben Tabellen.
- „Nur lesen gegenüber der Frachtbörse“ gilt auch hier: keine Buchung, Anfrage oder Kontaktaufnahme in der Frachtbörse; „In Frachtbörse öffnen“ ist nur der Deep-Link.

### 24.2 Seiten

| Seite | Inhalt | Stufe | Handy |
|---|---|---|---|
| Anmeldung | Benutzername, Passwort, „Angemeldet bleiben“ | 2 | ja |
| Fahrzeuge | Karte je Fahrzeug; anlegen, ändern, aktiv/inaktiv; Kennzeichen-Thema automatisch | 2 | später |
| Haupttouren | Liste; Anlage per Angebotsnummer oder Formular; Karte mit Route, Suchkorridor und Treffern (bis Stufe 2 nur als Zeichnung ohne fremde Kartenkacheln, J68), passt sich der Tour an und ist zoombar (I121); Ablauf mit Puffer; Fahrzeuge ohne Haupttour mit Umkreissuche; Steuerung: „Weiter suchen“, „Voll“ bzw. „Wieder im Takt suchen“, Suche je Lücke abbrechen und fortsetzen, „Mehr anzeigen“ (J45, J79, J81) | 2 | später |
| Angebote | Liste mit Filtern (Status, Fahrzeug); Detail mit Prüfung, Reason Codes, Anfahrt und Erlös je km; Aktionen „Übernehme ich“, „Ablehnen“ mit „Ausschließen?“ und Grund, Zurückziehen (J29, J30, J44, J75 bis J78); Entscheidungen auch direkt in der Übersicht (J65, J68) | 2 | ja |
| Einstellungen | Suchregeln (Puffer, Umweg, Korridor, Takt, N) mit Vorschau und alle übrigen fachlichen Einstellungen, allgemein oder je Fahrzeug bzw. Haupttour (J82); Suchradius ohne Haupttour ab Stufe 3; Umgebung der Frachtbörse nur als Anzeige mit Verbindungstest (Umschalten bleibt Konfiguration auf dem Server); Benutzerkonten anlegen, deaktivieren, Passwort zurücksetzen, wieder aktivieren (J83 bis J85) | 2 | später |
| Übersicht | Dashboard und Startseite: Kacheln „Offene Angebote“ und „Abdeckung“, ab Stufe 3 dazu „Umsatz“ (Frachtpreise der Haupttouren plus vereinbarte Preise der Aufträge in der Tour) und „Touren“ (gefahren gegen geplant), Zeitraum umschaltbar: laufender Tag, Woche, Monat (Standard), Quartal, Jahr; Fahrzeuge heute, „Warten auf Entscheidung“ mit Aktionen, Abdeckung je Fahrzeug, ab Stufe 3 „Überschuss je Fahrzeug“ (geschätzt, E13). Keine Kachel „Annahmequote“ (E14, ändert J68). Jedes Fahrzeug führt zu seiner Fahrzeug-Übersicht | 2, 3 | ja |
| Fahrzeug-Übersicht | eine Seite je Fahrzeug, nicht im Mockup, im Stil der bestehenden Seiten (E14): Kopf mit Kennzeichen, Aufbau, Standort („laut Plan“, „Heimat“ oder Ort) und unbekannten Werten; feste Touren mit Stopps, Zeitfenstern, Ladung, Fahrzeit je Abschnitt und Ankunft je Stopp (E15); offene Lücken, freie Tage und Anschluss-Suche; nur die Angebote, die in die Lücken dieses Fahrzeugs passen, mit allen Entscheidungen direkt auf der Seite; erreichbar über die Fahrzeuge der Übersicht, die Planung und die Seite „Fahrzeuge“ | 3 | ja |
| Planung | zwei Ansichten (E7): Liste je Kennzeichen für die nächsten 7 Tage mit Lücken und besten offenen Angeboten (WP 3.4; die Wochenübersicht) und Zeitleiste je Fahrzeug (WP 3.6) mit Haupttour, Aufträgen in der Tour, angefragten Aufträgen, Vorschlägen, Puffer und Frei, ohne Ruhezeit (E8: der Fahrer macht sie in den Puffern beim Be- und Entladen); Tage des Planungsziels oder Woche; Zeiten mit Fahrzeit einschließlich Verkehrszuschlag (E15) | 3 | später (die Liste ist die Grundlage, K10) |
| Systemprotokoll | Suchläufe, Status vom Betreiber der Frachtbörse, Telegram und Datenbank, Ereignisse aus dem Audit | 3 | später |
| Auswertungen | Treffer, Annahmequote, Ablehnungsgründe, Erlös je km; Überschuss je Fahrzeug erst mit Deckungsbeitrag (Stufe 5) | 3, 5 | später |

**Karte (E16, WP 3.9 und 3.10):** Die Karte steht an fünf Stellen: Haupttouren, Fahrzeug-Übersicht, Detail eines Angebots, Planung und Übersicht. Jede Linie ist eine Route vom `RoutingProvider`; Luftlinie gibt es nur dort, wo Suche und Filter sie nutzen, als Umkreis und Korridorband. Fehlt eine Route, stehen nur die Punkte da. Inhalt: beladene und leere Abschnitte unterschieden, die Route des gewählten Angebots, Fahrzeit je Abschnitt und Ankunft je Stopp (E15), Suchgebiete und freie Ladefläche. Zwei umschaltbare Ansichten: „Schema“, die eigene Zeichnung wie in Stufe 2, und „Karte“ mit Straßen, Orten und Gewässern aus offenen OpenStreetMap-Daten (Ausschnitt der Protomaps-Weltkarte: Deutschland und die neun Nachbarländer in voller Tiefe, rund 19 GB), die auf dem eigenen Server liegen und von der Web-Rolle nur an angemeldete Sitzungen ausgeliefert werden. Das ändert J68 (eigene Karte jetzt statt später); Regel 13 bleibt: Kartendaten, Bibliothek, Stil und Schriften kommen vom eigenen Dienst. Bedienung: erst nach einem Klick reagieren Zoom und Schalter; Liste und Karte sind verbunden; Ebenen lassen sich ein- und ausblenden; vorher und nachher für ein Angebot; Vollbild. Der Standort eines Fahrzeugs ist der Stopp, an dem es laut Plan zuletzt war, oder die vom Admin gewählte Heimat bzw. ein Ort; eine Ortung gibt es nicht, unterwegs wird nichts geschätzt.

### 24.3 Anmeldung und Rechte

- Konten in `web_users` (DATA_MODEL §3.20), je Person ein Konto (J61). Das erste Konto legt ein Befehl auf dem Server an, weitere der Admin in der Web-App.
- Rechte kommen aus der Rolle der Person. In Stufe 2 haben nur Admins ein Konto (J52). Fahrer bekommen in eigener Stufe Konten mit Rolle `FAHRER` und sehen nur ihre Tour (J66, §25). Die Prüfung je Aktion läuft serverseitig über `permissions`.
- Passwörter nur als Argon2-Hash. Sitzung serverseitig in `web_sessions`, Cookie `HttpOnly`, `Secure`, `SameSite=Strict`, neue Sitzungs-ID nach der Anmeldung, Abmelden nach Inaktivität (technischer Wert in der Umgebung). CSRF-Token je Formular. Sperre nach wiederholten Fehlversuchen; dazu Fail2ban am Reverse Proxy über IP-Adressen, die nur dort und nur 7 Tage im Log stehen (J63). Zwei-Faktor später (K9).
- Jede Änderung und Entscheidung im Web schreibt `admin_actions` mit `source = WEB` und ein Audit-Ereignis.

### 24.4 Handy-Ansicht

Ein responsives Layout für alle Größen, keine eigene App (J54). Am Handy: Navigationsleiste unten (Übersicht, Angebote, Mehr), Angebotsdetails als Blatt von unten, Touch-Ziele ab 44 px. Ausgestaltung in WP 2.9: I122 bis I125.

### 24.5 Betrieb

- Die Web-Rolle hat einen eigenen Port im selben Prozess (`WEB_HOST`, `WEB_PORT`, Standard 8001, abschaltbar über `WEB_ENABLED`; I66). Auf dem VPS bindet `ops/compose.server.yaml` ihn an `127.0.0.1:<WEB_HOST_PORT>` (Vorschlag test 18101, prod 18102). Die Server schreiben kein Zugriffslog mit IP-Adressen (J63).
- Ein Reverse Proxy (Vorschlag: Caddy) terminiert TLS und leitet nur an diesen Port weiter, nie an die interne API (T8). Domain und Erreichbarkeit sind offen (G4, G8); bis dahin in der Testumgebung Zugang per SSH-Tunnel.
- Security-Header (Content-Security-Policy ohne fremde Quellen, HSTS, `X-Frame-Options: DENY`); Autoescape der Vorlagen für jeden Angebotstext; CSS und Skripte liegen im Image, kein CDN.

## 25. Spätere Stufe: Fahrer-Zugänge

Entschieden am 03.12.2026 (J66): Die Fahrer-Zugänge sind eine spätere Stufe dieses Projekts.

- Fahrer melden sich mit eigenem Konto an der Web-App an; ihre Person hat die Rolle `FAHRER`. Jeder Fahrer sieht nur seine eigene Tour; was genau, klärt B15.
- Das Personenmodell aus WP 2.1 (J61) ist dafür vorbereitet; die Rechte laufen über `permissions` wie bei allen anderen Rollen.
- Vorher klärt der Auftraggeber den Datenschutz für Fahrerdaten: Rechtsgrundlage, Information der Fahrer, Umfang und Aufbewahrung (H1, H4). Bis dahin verarbeitet das System keine Fahrerdaten.
