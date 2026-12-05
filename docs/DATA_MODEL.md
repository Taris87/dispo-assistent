# DATA_MODEL – dispo-assistent

**Stand:** 03.12.2026 · **Version:** 2.2 (Stand nach Stufe 1, Entscheidungen J58 bis J67) · **Status:** freigegeben als gemeinsames Verständnis
**Grundlage:** Projektauftrag v1.0, Entscheidungen vom 01.12.2026 (OPEN_QUESTIONS, Abschnitt J) · **Siehe auch:** [ARCHITECTURE.md](ARCHITECTURE.md)

## Zusammenfassung

- PostgreSQL 16 mit PostGIS, verwaltet mit SQLAlchemy 2, GeoAlchemy2 und Alembic. Geometrien in WGS 84 (SRID 4326); Abstände über `geography`.
- **Neu gegenüber Version 1:** Haupttouren mit Stopps und Routenlinie, abgeleitete Lücken, Suchläufe, Kandidaten (Angebot × Lücke), Ausschlüsse, versionierte Einstellungen, Rechtetabelle, PLZ-Tabelle. Der Angebotsstatus wandert vom Angebot zum Kandidaten.
- **Neu in Version 2.1 (03.12.2026):** Konten und Sitzungen der Web-App (§3.20), Herkunft `source` an `admin_actions`, automatische Lücke `FREIER_TAG` für Fahrzeuge ohne Haupttour (J57), Einstellungen für die Umkreissuche.
- **Neu in Version 2.2 (03.12.2026):** Stand nach Stufe 1 nachgetragen (Abbruch der Suche je Lücke, Anfahrt am Kandidaten, Abschnitte im Route-Cache, Löschjob, neue Aktionen); Archiv übernommener Aufträge (J58, J59); gemeinsame Personen-Tabelle `persons` als Akteur statt `telegram_users` (J61, ab WP 2.1); `FREIER_TAG` ohne Ziel (J62); IP-Adressen nur im Proxy-Log (J63); Meldungen im Dashboard statt in Telegram (J65); Rolle `FAHRER` vorbereitet (J66).
- `NULL` heißt **unbekannt**. Entscheidungsrelevante Felder haben keine Defaults.
- **Keine fachlichen Werte im Schema:** Grenzwerte, Puffer, Takt und Gewichte stehen in `settings`, nicht in Spalten-Defaults oder Code.
- Einheiten fest: Gewicht kg (Integer), Längen cm (Integer), Lademeter Decimal(5,2), Strecken m (Integer), Dauer s, Geld Decimal(12,2) mit ISO-Währung, Zeitstempel `timestamptz` in UTC, Anzeige Europe/Berlin.
- Angebotsinhalte werden spätestens am Ende des Ladetags gelöscht. Audit und Statistik bleiben ohne Angebotsinhalt. Ausnahme: Übernommene Aufträge bleiben mit Inhalt als Archiv (J58).

Alle Beispielwerte in diesem Dokument sind Platzhalter (`TEST-01`, `XX-TS 001`, `00000 Beispielort`).

## 1. Grundsätze

| Thema | Regel |
|---|---|
| Unbekannt | `NULL`; nie durch einen Default ersetzt. Booleans dreiwertig: `true`, `false`, `NULL` |
| Herkunft | Angebotsfelder rückverfolgbar auf `offer_raw_payloads`; Fahrzeugwerte mit `source` und `updated_at` je Feld |
| Fachliche Werte | nur in `settings` (versioniert); Bewertungen speichern `settings_version` |
| IDs | UUIDv7 als Primärschlüssel; fachliche Schlüssel zusätzlich eindeutig |
| Geometrie | Punkte aus der PLZ-Tabelle (`postal_codes`), Linien aus dem Routing; keine Adressen |
| Löschung | Angebotsinhalte per Löschfrist (`retention_until` = Ende Ladetag); sonst deaktivieren statt löschen |
| Personendaten | Personen (`persons`, J61): Anzeigename, Rolle, optional Telegram-Nutzer-ID und Web-Konto. Fahrerdaten erst mit der Fahrer-Stufe (J66), nach Klärung von H4 |
| Enums | Als `text` mit Check-Constraint, definiert einmal in `schemas.py` |

## 2. Übersicht

```
 vehicles --1:n-- tours --1:n-- tour_stops
    |               |
    |               +--1:n-- gaps --1:n-- search_runs
    |                          |
    |                          +--1:n-- candidates --n:1-- offers --1:n-- offer_raw_payloads
    |                                      |
    |                                      +--1:n-- notifications --1:n-- admin_actions --n:1-- persons
    |
    +-- telegram_topic_id (Kennzeichen-Thema)

 exclusions        (Angebot ausgeschlossen: Tour oder alle)
 settings          (fachliche Werte, versioniert, Reichweite global / Fahrzeug / Tour)
 persons           (handelnde Personen, J61; bis WP 2.1 telegram_users)
 web_users         (Web-Konto je Person, ab Stufe 2) --1:n-- web_sessions
 permissions       (Rolle x Aktion)
 postal_codes      (PLZ -> Punkt, je Land)
 route_cache       (Routing-Ergebnisse)
 jobs              (fällige Hintergrundaufgaben)
 rejection_stats   (Ablehnungsgründe ohne Angebotsinhalt)
 audit_events      (append-only)
```

## 3. Entitäten

Notation: `PK` Primärschlüssel, `FK` Fremdschlüssel, `U` eindeutig, `N` nullable (= unbekannt).

### 3.1 `vehicles` – Fahrzeugprofil

Angelegt und geändert vom Admin in der Web-App (J55); in Stufe 1 kommen die erfundenen Testfahrzeuge aus `fixtures/vehicles/`. Echte Fahrzeugwerte trägt nur der Admin in der Produktion ein, nie die Entwicklung und nie in dev oder test (RULES.md Regel 5 und 12). Werte bleiben bis zur nächsten manuellen Änderung und fließen in jedes Suchprofil.

| Feld | Typ | Beschreibung |
|---|---|---|
| `id` | uuid PK | |
| `plate` | text U | Kennzeichen, z. B. `XX-TS 001` |
| `label` | text N | interne Kurzbezeichnung, z. B. `TEST-01` |
| `vehicle_class` | text | `VAN`, `TRUCK`, `OTHER` |
| `body_type` | text N | `BOX`, `CURTAIN`, `PANEL_VAN`, `FLATBED`, `OTHER` |
| `tzgm_kg` | int N | technisch zulässige Gesamtmasse, Fahrzeugschein F.1; bestimmt Routingprofil und Mautpflicht |
| `zgg_kg` | int N | zulässiges Gesamtgewicht, F.2 |
| `curb_weight_kg` | int N | Leergewicht fahrbereit inkl. Fahrer und Ausstattung |
| `payload_kg` | int N | Nutzlast; ohne Bestätigung `NULL` |
| `cargo_length_cm`, `cargo_width_cm`, `cargo_height_cm` | int N | Innenmaße |
| `loading_meters` | numeric(5,2) N | Lademeter-Kapazität |
| `pallet_capacity_euro` | int N | |
| `has_tail_lift` | bool N | Hebebühne |
| `tail_lift_capacity_kg` | int N | |
| `side_loading` | bool N | |
| `has_loading_crane` | bool N | eigener Ladekran |
| `adr_equipped` | bool N | |
| `equipment` | text[] | Katalog `Equipment` |
| `home_location` | jsonb `Location` N | Heimatstandort |
| `home_point` | geometry(Point) N | aus PLZ-Tabelle |
| `countries` | text[] | erlaubte Länder für Lade- und Entladeorte; Startwert `{DE}` |
| `working_days` | int[] N | Einsatztage (ISO 1–7); `NULL` = globaler Standard aus `settings` |
| `telegram_topic_id` | bigint N | Forum-Thema des Kennzeichens |
| `is_active` | bool | |
| `data_sources` | jsonb | je Feld `source`, `updated_at`, `updated_by` |
| `created_at`, `updated_at` | timestamptz | |

### 3.2 `tours` – Haupttour

| Feld | Typ | Beschreibung |
|---|---|---|
| `id` | uuid PK | |
| `vehicle_id` | uuid FK | |
| `status` | text | `AKTIV`, `VOLL`, `ABGESCHLOSSEN`, `STORNIERT` (Abschnitt 5.1) |
| `source` | text | `EXCHANGE_LOOKUP`, `DIALOG`, `TRANSPORT_ORDER` |
| `source_ref` | text N | Angebotsnummer bzw. Auftragsnummer aus der Frachtbörse |
| `route_line` | geometry(LineString) N | Routenlinie über alle Stopps; `NULL` bis berechnet |
| `route_provider`, `route_computed_at` | text N, timestamptz N | |
| `gap_types` | text[] N | gewählte Lückentypen; `NULL` = Standard aus `settings` |
| `return_choice` | text N | Rückfahrt-Wahl (J43): `KOMPLETT`, `EIN_AUFTRAG`, `KEIN_AUFTRAG`; `NULL` = nicht gewählt, gesucht wie `KOMPLETT` (Migration 0008, I94) |
| `search_interval_min` | int N | Überschreibung des Takts; `NULL` = Standard |
| `next_search_at` | timestamptz N | Fälligkeit des nächsten Suchlaufs; `NULL` bei `VOLL`, `ABGESCHLOSSEN`, `STORNIERT` |
| `telegram_message_id` | bigint N | Kopfnachricht im Kennzeichen-Thema (Stufe 1; ab Stufe 2 keine Telegram-Meldungen, J65) |
| `created_by`, `confirmed_by` | uuid FK `persons` | nur Admin (J61; in Stufe 1 `telegram_users`) |
| `created_at`, `confirmed_at`, `updated_at` | timestamptz | |

### 3.3 `tour_stops`

| Feld | Typ | Beschreibung |
|---|---|---|
| `id` | uuid PK | |
| `tour_id` | uuid FK | |
| `sequence` | int | Reihenfolge, `U(tour_id, sequence)` |
| `stop_type` | text | `PICKUP`, `DELIVERY` |
| `origin` | text | `HAUPTTOUR`, `ZWISCHENTOUR` |
| `candidate_id` | uuid FK N | bei Zwischentour: Herkunft |
| `location` | jsonb `Location` | |
| `point` | geometry(Point) N | aus PLZ-Tabelle |
| `window_start`, `window_end` | timestamptz N | |
| `load_change_kg` | int N | positiv laden, negativ entladen |
| `load_change_ldm` | numeric(5,2) N | |
| `load_change_pallets` | int N | |

### 3.4 `gaps` – Lücken

Abgeleitet aus Haupttour und Einstellungen. Bei jeder Änderung der Tour werden die Lücken neu berechnet; alte erhalten den Status `ERSETZT`.

| Feld | Typ | Beschreibung |
|---|---|---|
| `id` | uuid PK | |
| `tour_id` | uuid FK N | `NULL` bei `FREIER_TAG` ohne Tour |
| `vehicle_id` | uuid FK | |
| `gap_type` | text | `RUECKFAHRT`, `ZULADUNG`, `ANFAHRT`, `ZWISCHEN_AUFTRAEGEN`, `FREIER_TAG` |
| `status` | text | `OFFEN`, `BELEGT`, `ERSETZT`, `ABGELAUFEN` |
| `start_location` | jsonb `Location` | |
| `end_location` | jsonb `Location` N | Pflicht außer bei `FREIER_TAG`: dort gibt es kein Ziel (J62) |
| `start_point` | geometry(Point) | |
| `end_point` | geometry(Point) N | wie `end_location` |
| `line` | geometry(LineString) N | Routenabschnitt der Lücke; Grundlage des Korridors. Bei `FREIER_TAG` leer: Gesucht wird im Umkreis um den Startpunkt (C19), Ziel beliebig oder Richtung Heimat (C20), mit eigenem Prüfweg (J62, Stufe 3) |
| `earliest_start` | timestamptz N | |
| `latest_end` | timestamptz N | |
| `free_kg` | int N | freie Nutzlast; `NULL` wenn Nutzlast unbekannt |
| `free_ldm` | numeric(5,2) N | |
| `start_choice` | text N | bei `FREIER_TAG`: `LETZTER_ENTLADEORT` oder `HEIMAT` (automatisch, J57) oder `STANDORT` (vom Admin eingegeben) |
| `requested_by` | uuid FK `persons` N | bei `FREIER_TAG`: Admin, der den Startpunkt gewählt hat; `NULL` bei automatischer Anlage (J57) |
| `created_at` | timestamptz | |
| `search_stopped_at` | timestamptz N | Suche für diese Lücke bis zu ihrem Ende abgebrochen (J43, J45, I59); `NULL` = es wird gesucht |
| `search_stopped_by` | uuid FK `persons` N | wer abgebrochen hat |

### 3.5 `search_runs`

| Feld | Typ | Beschreibung |
|---|---|---|
| `id` | uuid PK | |
| `gap_id` | uuid FK | |
| `trigger` | text | `TAKT`, `WEITER_SUCHEN`, `HAUPTLADUNG`, `TOUR_GEAENDERT` |
| `profile_type` | text | `UMKREIS_PAAR`, `PLZ_LEITREGIONEN` |
| `filter` | jsonb | abgesetztes Filterobjekt der Frachtbörse |
| `settings_version` | int | |
| `provider` | text | `mock`, `exchange` |
| `started_at`, `finished_at` | timestamptz | |
| `pages`, `offers_found`, `candidates_new`, `notified` | int | |
| `counts_by_stage` | jsonb | je Prüfstufe verworfen |
| `error` | text N | |

### 3.6 `offers` – normalisiertes Angebot

Inhalt wird spätestens am Ende des Ladetags gelöscht (`retention_until`, Löschjob I62). Danach bleibt nur die Zeile mit `id`, `source`, `public_id_hash`, `deleted_at` und Verwaltungsspalten ohne Angebotsinhalt (I63), damit Verweise aus dem Audit auflösbar bleiben. Ausnahme: Ein Angebot mit einem Kandidaten in `UEBERNOMMEN` oder `IN_TOUR` ist ein Auftrag und bleibt mit Inhalt und Rohdaten im Archiv (J58). Schlüssel für Speicherung, Archiv und Löschnachweis ist die Angebotsnummer bzw. ihr Hash (J59).

| Feld | Typ | Beschreibung |
|---|---|---|
| `id` | uuid PK | |
| `source` | text | `mock`, `exchange` |
| `public_id` | text N | Angebots-ID der Quelle; nach Löschung `NULL` |
| `public_id_hash` | text | SHA-256, bleibt; `U(source, public_id_hash)` |
| `deep_link` | text N | Link zum Angebot; nur Hosts aus Freigabeliste |
| `content_hash` | text | Hash der entscheidungsrelevanten Felder; Änderung → erneute Meldung möglich |
| `pickup_location`, `delivery_location` | jsonb `Location` N | |
| `pickup_point`, `delivery_point` | geometry(Point) N | |
| `pickup_window_start`, `pickup_window_end` | timestamptz N | |
| `delivery_window_start`, `delivery_window_end` | timestamptz N | |
| `weight_kg` | int N | aus Tonnen umgerechnet |
| `loading_meters` | numeric(5,2) N | |
| `length_cm`, `width_cm`, `height_cm` | int N | |
| `pallets`, `pieces` | int N | |
| `required_body_types` | text[] | |
| `required_equipment` | text[] | |
| `dangerous_goods` | bool N | |
| `price_amount` | numeric(12,2) N | |
| `price_currency` | char(3) N | |
| `provider_company_ref` | text N | Firmen-ID des Anbieters in der Frachtbörse, nur falls zulässig (A12); für „Anbieter sperren“ später |
| `free_text` | text N | nur intern, escaped |
| `data_quality` | jsonb | Liste `DataQualityFlag` |
| `first_seen_at`, `last_seen_at` | timestamptz | |
| `retention_until` | timestamptz | Ende des Ladetags (Europe/Berlin), spätestens |
| `deleted_at` | timestamptz N | |
| `normalizer_version` | text | |

### 3.7 `offer_raw_payloads`

| Feld | Typ | Beschreibung |
|---|---|---|
| `id` | uuid PK | |
| `offer_id` | uuid FK | |
| `fetched_at` | timestamptz | |
| `payload` | jsonb | unveränderte Antwort |
| `payload_hash` | text | |
| `retention_until` | timestamptz | wie Angebot |

### 3.8 `candidates` – Angebot × Lücke

| Feld | Typ | Beschreibung |
|---|---|---|
| `id` | uuid PK | |
| `offer_id` | uuid FK | |
| `gap_id` | uuid FK | `U(offer_id, gap_id)` |
| `vehicle_id` | uuid FK | redundant für schnelle Abfragen je Kennzeichen |
| `status` | text | Abschnitt 5.2 |
| `outcome` | text | `TREFFER`, `PRUEFFALL`, `VERWORFEN` |
| `reason_codes` | jsonb | Liste `{code, severity, message_de, values}` |
| `corridor_distance_m` | int N | größter Abstand von Lade- oder Entladeort zur Lückenlinie |
| `detour_m`, `detour_s` | int N | Umweg |
| `approach_m`, `approach_s` | int N | Anfahrt vom Beginn der Lücke (Abladestelle der Haupttour) zur Beladestelle, aus dem ersten Routenabschnitt (J47) |
| `loaded_m` | int N | Fahrstrecke Ladeort → Entladeort |
| `revenue_per_km_eur` | numeric(8,3) N | Preis / `loaded_m` |
| `time_slack_s` | int N | knappste Reserve gegenüber den Zeitfenstern |
| `rank_score` | numeric(6,4) N | nur bei `TREFFER`; Reihenfolge, keine Klasse |
| `routing_provider` | text N | |
| `settings_version` | int | |
| `offer_content_hash` | text | Stand des Angebots bei Bewertung |
| `evaluated_at` | timestamptz | |
| `engine_version` | text | |

### 3.9 `exclusions`

Seit WP 2.6 (Migration 0009). „Nur diese Tour“ gilt für alle Lücken der Haupttour, auch für später neu berechnete; „Alle Fahrzeuge“ für jede Lücke (J75). Ein Ausschluss gilt, solange ein Angebot mit seinem Hash Inhalt hat und seine Frist nicht vorbei ist; der Löschjob entfernt ihn danach (I100). Ein ausgeschlossenes Angebot wird in Stufe 0 mit `EXCLUDED_BY_ADMIN` verworfen, schon angezeigte Treffer desselben Angebots im Geltungsbereich sofort (J77).

| Feld | Typ | Beschreibung |
|---|---|---|
| `id` | uuid PK | |
| `offer_public_id_hash` | text | |
| `scope` | text | `TOUR`, `ALLE` |
| `tour_id` | uuid FK N | bei `TOUR` |
| `created_by` | uuid FK `persons` | Admin |
| `created_at` | timestamptz | |
| `expires_at` | timestamptz | = Löschfrist des Angebots beim Anlegen (I100) |

### 3.10 `persons` (bis WP 2.1 `telegram_users`), `permissions`

Beide Tabellen gehören zum Modul `persons` (ARCHITECTURE §4.1, I67).

`persons` (J61, seit WP 2.1): `id`, `display_name`, `role` (`ADMIN`, `MITGLIED`; mit der Fahrer-Stufe `FAHRER`, J66), `telegram_user_id` (bigint U N), `is_active`, `created_at`, `deactivated_at`. Eine Person handelt über Telegram, über ihr Web-Konto (`web_users.person_id`) oder über beides. Alle Felder „wer hat gehandelt“ und `audit_events.actor_id` zeigen auf sie; so kann auch eine Person ohne Telegram handeln (J55) oder Zugang bekommen (z. B. Buchhaltung, J58). In Stufe 1 hieß die Tabelle `telegram_users`, und die Telegram-Nutzer-ID war Pflicht; WP 2.1 hat sie umbenannt, alle IDs und Fremdschlüssel blieben (J69).

`permissions`: `role`, `action`, `allowed` (bool), `changed_by` (Person), `changed_at`; Primärschlüssel `(role, action)`.

Startbelegung: `ADMIN` darf alle Aktionen; `MITGLIED` keine. `FAHRER` sieht später nur die eigene Tour (J66, Inhalt B15). Änderungen sind Einstellungen, kein Code.

### 3.11 `notifications`

Telegram-Meldungen gibt es nur in Stufe 1. Ab der Web-App erscheinen Treffer und Prüffälle im Dashboard, entschieden wird dort (J65); die Tabelle bleibt als Nachweis der Meldungen aus Stufe 1.

| Feld | Typ | Beschreibung |
|---|---|---|
| `id` | uuid PK | |
| `kind` | text | `TOUR_KOPF`, `TREFFER`, `PRUEFFALL`, `FREIER_TAG`, `WOCHE` |
| `candidate_id` | uuid FK N | |
| `tour_id` | uuid FK N | |
| `vehicle_id` | uuid FK | |
| `chat_id` | bigint | |
| `topic_id` | bigint N | Kennzeichen-Thema |
| `message_id` | bigint N | |
| `reply_to_message_id` | bigint N | Kopfnachricht |
| `status` | text | `PENDING`, `SENT`, `EDITED`, `FAILED` |
| `offer_content_hash` | text N | gemeldeter Stand |
| `fields_sent` | text[] | Nachweis Datenminimierung |
| `sent_at` | timestamptz N | |
| `error` | text N | |

### 3.12 `admin_actions`

| Feld | Typ | Beschreibung |
|---|---|---|
| `id` | uuid PK | |
| `callback_id` | text U N | Telegram `callback_query.id` bzw. im Web `web:<Nonce>` des einmaligen Aktions-Tokens (I85); die Eindeutigkeit macht jede Aktion einmalig (Idempotenz) |
| `source` | text | `TELEGRAM` (Stufe 1) oder `WEB` (ab Stufe 2, J65) |
| `telegram_user_id` | bigint N | genau bei `source = TELEGRAM` (Prüfregel der Tabelle); auch bei unbekannten Absendern, damit Abweisungen nachweisbar sind |
| `person_id` | uuid N | handelnde Person (J61), soweit bekannt; wie alle IDs dieser Tabelle ohne FK (I21) |
| `action` | text | Katalog `AdminAction` (4.5) |
| `candidate_id`, `tour_id`, `vehicle_id` | uuid N | |
| `payload` | jsonb | z. B. Reichweite, Grund, Startpunkt |
| `result` | text | `APPLIED`, `DUPLICATE`, `DENIED`, `INVALID_STATE` |
| `received_at` | timestamptz | |

Die Tabelle bleibt vorerst im Modul `telegram` (I67). Jede Zeile hat ihr `ACTION_*`-Ereignis in `audit_events` aus derselben Transaktion; eine zweite Verwendung desselben Schlüssels schreibt nur `ACTION_DUPLICATE` (I85, I86).

### 3.13 `settings`

| Feld | Typ | Beschreibung |
|---|---|---|
| `key` | text | z. B. `search.interval_min` |
| `scope` | text | `GLOBAL`, `VEHICLE`, `TOUR` |
| `scope_id` | uuid N | |
| `value` | jsonb | |
| `version` | int | global fortlaufend |
| `valid_from` | timestamptz | |
| `changed_by` | uuid FK `persons` N | `NULL` = Startwert aus `defaults.yaml` |
| `comment` | text N | |

Primärschlüssel `(key, scope, scope_id, version)`. Gültig ist je Schlüssel und Reichweite die höchste Version; die speziellere Reichweite gewinnt. Welche Reichweiten ein Schlüssel haben kann, legt seine Definition fest; eine Fahrzeug- oder Tourabweichung hebt eine neue Version ohne Wert (JSON `null`) wieder auf (WP 2.8, I113). Geändert werden die Werte in der Web-App (J82); eine geänderte Regel bewertet offene Kandidaten neu (J86), Puffer nach Entladung, Standard-Lückentypen und Puffer vor Ladeschluss berechnen die Lücken sofort neu (J87).

**Schlüssel (Startwerte):**

| Schlüssel | Bedeutung | Startwert |
|---|---|---|
| `search.interval_min` | Takt der Suche je Haupttour | offen (C11) |
| `search.horizon_days` | Suchhorizont | 7 |
| `planning.target_days` | Planungsziel: Tage im Voraus fest geplant | 3 |
| `planning.working_days` | Einsatztage | Mo–Fr |
| `planning.workday_min` | Länge des Arbeitstags ab dem ersten Stopp des Tages, in Minuten (J48, J73) | offen (C17), Platzhalter 480 |
| `planning.min_remaining_min` | Mindest-Restzeit am Tag für eine weitere Tour, in Minuten; darunter Prüffall (J48, J73) | offen (C18), Platzhalter 240 |
| `gaps.default_types` | Standard-Lückentypen | offen (C12) |
| `search.area_radius_km` | Radius Umkreis-Paar | offen (C13) |
| `corridor.max_distance_km` | Abstand zur Lückenlinie | offen (C14) |
| `detour.max_km`, `detour.max_percent` | Umweg-Grenzen | offen (C9) |
| `time.pickup_buffer_min`, `time.delivery_buffer_min` | Zeitpuffer | offen (C1) |
| `notify.results_per_run` | N Treffer je Kennzeichen und Lauf | offen (C15) |
| `rank.weights` | Gewichte Umweg / Erlös je km | offen (C7) |
| `rules.exclude_dangerous_goods` | Gefahrgut ausschließen | ja, bis B6 geklärt |
| `rules.height_check_cm` | Höhe, ab der geprüft wird | offen (C3) |
| `telegram.fields` | freigegebene Felder in Nachrichten (Stufe 1; mit J65 ohne Wirkung) | offen (A11) |
| `telegram.after_loading_day` | Nachricht nach Ladetag: `STEHEN_LASSEN`, `KUERZEN` (Stufe 1) | `STEHEN_LASSEN` (J35) |
| `gaps.free_day_auto` | Fahrzeuge ohne Haupttour automatisch suchen (J57) | ja |
| `search.free_vehicle_radius_km` | Umkreis um den Startpunkt bei Fahrzeugen ohne Haupttour | offen (C19) |
| `search.free_vehicle_prefer_home` | Ziel bei Fahrzeugen ohne Haupttour Richtung Heimat bevorzugen | offen (C20) |

### 3.14 `postal_codes`

`country` (char 2), `postal_code` (text), `city` (text), `point` (geometry Point), `source` (text), `source_date` (date); Primärschlüssel `(country, postal_code, city)`. Zusätzlich Index auf `(country, left(postal_code, 2))` für PLZ-Leitregionen.

### 3.15 `route_cache`

`id`, `waypoints_hash` (U mit `profile_hash`, `provider`), `waypoints` (jsonb), `profile_hash`, `provider`, `distance_m`, `duration_s`, `legs` (jsonb N: Strecke und Dauer je Abschnitt, damit ein Abruf Umweg, Anfahrt und alle Zeitfenster liefert; I45, Migration 0002), `line` (geometry LineString), `profile_supported` (bool), `computed_at`, `expires_at`.

### 3.16 `jobs`

`id`, `job_type` (`SUCHLAUF`, `LOESCHUNG`, `PLANUNGSZIEL`, `CACHE`), `due_at`, `payload` (jsonb), `status` (`OFFEN`, `LAEUFT`, `ERLEDIGT`, `FEHLER`), `attempts`, `last_error`, `locked_by`, `locked_at`. Abruf mit `FOR UPDATE SKIP LOCKED`. Suchläufe je Haupttour laufen über `tours.next_search_at`; `jobs` nimmt einmalige und periodische Aufgaben auf: „Weiter suchen“ ist ein Eintrag `SUCHLAUF` mit der Tour im Payload, den der Worker beim nächsten Durchlauf ausführt, auch bei `VOLL`, und danach löscht (WP 2.7, I105). Der Löschjob ist genau ein Eintrag (`LOESCHUNG`, feste ID), fällig zum Ende jedes Berliner Tages und sofort, wenn Inhalt seine Frist schon vorher überschritten hat; ein Fehler zählt `attempts` und hält den Job fällig (I62).

### 3.17 `rejection_stats`

`id`, `day` (date), `vehicle_id`, `gap_type`, `reason` (`PREIS`, `ZEIT`, `STRECKE`, `ANBIETER`, `SONSTIGES`, `OHNE`), `scope` (`TOUR`, `ALLE`, `KEIN_AUSSCHLUSS`). Keine Angebotsinhalte, keine Angebots-ID, keine Kandidaten-ID. Seit WP 2.6 (Migration 0009): eine Zeile je „Ablehnen“, sofort mit `KEIN_AUSSCHLUSS` und `OHNE`; die Antworten auf „Ausschließen?“ und „Grund“ ergänzen sie (J78, I102). `day` ist der Berliner Tag der Ablehnung.

### 3.18 `audit_events` – append-only

`id`, `occurred_at`, `event_type` (4.6), `actor_type` (`SYSTEM`, `ADMIN`, `MITGLIED`; ab Stufe 2 `WEB`, J61; mit der Fahrer-Stufe `FAHRER`), `actor_id` (Person, J61), `vehicle_id`, `tour_id`, `gap_id`, `candidate_id`, `offer_id` (ohne FK-Zwang), `status_before`, `status_after`, `reason_codes`, `details` (ohne Angebotsfreitext, ohne Secrets). Die Anwendungsrolle hat nur `INSERT` und `SELECT`.

### 3.19 Später (Stufe 5)

`vehicle_cost_profiles` (versioniert): Verbrauch, Dieselpreis, variable Kosten je km, Fahrerkosten, Spesen, Übernachtung, Maut je Land, Fixkosten. Grundlage für Deckungsbeitrag.

### 3.20 `web_users`, `web_sessions` (ab Stufe 2)

Konten der Web-App (J51, J52, J61). Jedes Konto gehört zu genau einer Person; es handelt mit den Rechten ihrer Rolle aus `permissions`. In Stufe 2 bekommen nur Admins ein Konto (J52); Fahrer-Konten mit Rolle `FAHRER` folgen in eigener Stufe (J66).

`web_users`:

| Feld | Typ | Beschreibung |
|---|---|---|
| `id` | uuid PK | |
| `username` | text U | Anmeldename |
| `person_id` | uuid FK U | Person (J61); Anzeigename und Rolle stehen dort. Ersetzt die optionale Verknüpfung mit Telegram (M7) |
| `password_hash` | text | Argon2; nie im Klartext, nie im Log |
| `is_active` | bool | |
| `failed_logins` | int | Zähler für die Sperre |
| `locked_until` | timestamptz N | |
| `last_login_at` | timestamptz N | |
| `created_at`, `created_by` (Person), `deactivated_at` | | |

`web_sessions`:

| Feld | Typ | Beschreibung |
|---|---|---|
| `id_hash` | text PK | Hash der Sitzungs-ID; die ID selbst steht nur im Cookie |
| `web_user_id` | uuid FK | |
| `created_at`, `last_seen_at`, `expires_at` | timestamptz | |
| `revoked_at` | timestamptz N | Abmelden, Deaktivierung des Kontos |

Keine IP-Adressen und keine Geräteangaben in der Datenbank (M8). IP-Adressen stehen nur im Log des Reverse Proxy, nur für Fail2ban, und werden nach 7 Tagen gelöscht (J63).

## 4. Aufzählungen

### 4.1 Wertobjekt `Location` (jsonb)

```json
{ "country": "DE", "postal_code": "00000", "city": "Beispielort", "precision": "POSTAL_CODE" }
```

`precision`: `POSTAL_CODE`, `POSTAL_AREA` (nur Bereich wie `00xxx`), `CITY`. Keine Straße, keine Hausnummer. `POSTAL_AREA` ist für Routing zu grob und ergibt `ROUTE_UNAVAILABLE` oder einen Prüffall.

### 4.2 `GapType`

`RUECKFAHRT`, `ZULADUNG`, `ANFAHRT`, `ZWISCHEN_AUFTRAEGEN`, `FREIER_TAG`.

### 4.3 `Equipment`

`TAIL_LIFT`, `LOADING_CRANE`, `ADR`, `STRAPS`, `HAND_TRUCK`, `RAMP`, `FIRE_EXTINGUISHER`, `PALLET_JACK` (erweiterbar).

### 4.4 `ReasonCode` (Katalog)

Schwere: `exclusion` → verworfen; `review` → Prüffall; `info` → Hinweis.

| Code | Schwere | Bedeutung |
|---|---|---|
| `EXCLUDED_BY_ADMIN` | exclusion | vom Admin ausgeschlossen (Tour oder alle) |
| `ALREADY_NOTIFIED_UNCHANGED` | exclusion | bereits gemeldet, Angebot unverändert |
| `ALREADY_TAKEN` | exclusion | an anderes Kennzeichen vergeben |
| `CORRIDOR_DISTANCE_EXCEEDED` | exclusion | Lade- oder Entladeort zu weit von der Lückenlinie |
| `CORRIDOR_WRONG_DIRECTION` | exclusion | Entladeort liegt vor dem Ladeort |
| `VEH_PAYLOAD_EXCEEDED` | exclusion | Gewicht über freier Nutzlast |
| `VEH_TOTAL_WEIGHT_EXCEEDED` | exclusion | Gesamtgewicht (Leergewicht, Ladung auf dem Abschnitt, weitere Ladung) über F.1: Ampel rot (J49, J74) |
| `VEH_LOADING_METERS_EXCEEDED` | exclusion | Lademeter über freier Kapazität |
| `VEH_LENGTH_EXCEEDED`, `VEH_WIDTH_EXCEEDED`, `VEH_HEIGHT_EXCEEDED` | exclusion | Maß über Innenmaß |
| `VEH_BODY_TYPE_MISMATCH` | exclusion | Aufbau passt nicht |
| `VEH_EQUIPMENT_MISSING` | exclusion | geforderte Ausstattung fehlt (Fahrzeugwert `false`) |
| `VEH_LOADING_METHOD_UNSUPPORTED` | exclusion | z. B. Kran übers Dach, seitlich ohne geeigneten Aufbau |
| `VEH_COUNTRY_NOT_ALLOWED` | exclusion | Land nicht in der Länderliste |
| `OFFER_EXPIRED` | exclusion | Gültigkeit oder Ladefenster vorbei |
| `OFFER_EXCLUDED_BY_RULE` | exclusion | konfigurierter Ausschluss (z. B. Gefahrgut) |
| `DETOUR_EXCEEDED` | exclusion | Umweg über Grenze |
| `TIME_PICKUP_UNREACHABLE`, `TIME_DELIVERY_UNREACHABLE`, `TIME_NEXT_STOP_UNREACHABLE` | exclusion | Zeitfenster mit Puffer nicht erreichbar |
| `DATA_MISSING_WEIGHT`, `DATA_MISSING_LOADING_METERS`, `DATA_MISSING_DIMENSIONS`, `DATA_MISSING_LOCATION`, `DATA_MISSING_DATES`, `DATA_MISSING_PRICE`, `DATA_MISSING_EQUIPMENT_INFO` | review | Angabe im Angebot fehlt |
| `DATA_MISSING_VEHICLE_PAYLOAD`, `DATA_MISSING_VEHICLE_DIMENSIONS`, `DATA_MISSING_VEHICLE_EQUIPMENT`, `DATA_MISSING_VEHICLE_TZGM` | review | Fahrzeugwert unbekannt, aber entscheidungsrelevant |
| `DATA_CONTRADICTORY` | review | Angaben widersprechen sich |
| `REQUIREMENT_UNCLEAR` | review | Kran-, ADR- oder Hebebühnenanforderung unklar |
| `HEIGHT_REQUIRES_CHECK` | review | Höhe im Prüfbereich |
| `ROUTE_UNAVAILABLE` | review | kein Routing-Ergebnis |
| `TIME_TIGHT` | review | erreichbar, aber innerhalb des Puffers |
| `TIME_WORKDAY_EXCEEDED`, `TIME_WORKDAY_SHORT` | review | Entladen nach Ende des Arbeitstags (C17) bzw. Rest des Tages unter der Mindest-Restzeit (C18); Überstunden sind möglich, der Disponent entscheidet (J48, J49, J73) |
| `PRICE_IMPLAUSIBLE` | review | Erlös je km außerhalb Plausibilitätsband (Stufe 5 mit Frachtpreis-Insights) |
| `SYSTEM_ERROR` | review | Bewertung mehrfach fehlgeschlagen |

Der Katalog ist Code (Enum mit Metadaten) und wird nach `docs/REASON_CODES.md` generiert.

### 4.5 `AdminAction`

`UEBERNEHMEN`, `ABLEHNEN`, `AUSSCHLIESSEN_TOUR`, `AUSSCHLIESSEN_ALLE`, `NICHT_AUSSCHLIESSEN`, `GRUND`, `IN_TOUR_UEBERNEHMEN`, `MEHR_ANZEIGEN`, `WEITER_SUCHEN`, `VOLL`, `HAUPTLADUNG_SUCHEN`, `TOUR_ANLEGEN`, `TOUR_AENDERN`, `TOUR_STORNIEREN`, `FAHRZEUG_ANLEGEN`, `FAHRZEUG_AENDERN`, `EINSTELLUNG_AENDERN`, `NUTZER_VERWALTEN`, `WOCHE_ABRUFEN`, `SUCHE_ABBRECHEN`, `SUCHE_FORTSETZEN`, `STATUS_ABRUFEN` (die letzten drei seit WP 1.7, J45), `ZURUECKZIEHEN`, `RUECKFAHRT_WAEHLEN` (seit WP 2.5, J43, J44), `TAKT_FORTSETZEN` („Wieder im Takt suchen“, seit WP 2.7, J81). Ab Stufe 2 außerdem `KONTO_ANLEGEN`, `KONTO_DEAKTIVIEREN`, `PASSWORT_ZURUECKSETZEN` (seit WP 2.8, Migration 0011; `KONTO_ANLEGEN` auch für „Wieder aktivieren“, J83 bis J85), `STARTPUNKT_AENDERN`.

### 4.6 `AuditEventType`

`TOUR_CREATED`, `TOUR_CHANGED`, `TOUR_STATUS_CHANGED`, `GAPS_RECALCULATED`, `SEARCH_RUN`, `SEARCH_FAILED`, `OFFER_SEEN`, `OFFER_DELETED`, `CANDIDATE_STATUS_CHANGED`, `NOTIFICATION_SENT`, `NOTIFICATION_FAILED`, `ACTION_APPLIED`, `ACTION_DUPLICATE`, `ACTION_DENIED`, `ACTION_INVALID_STATE`, `VEHICLE_CHANGED`, `SETTING_CHANGED`, `PERMISSION_CHANGED`, `USER_ADDED`, `USER_DEACTIVATED`, `FOREIGN_CHAT_IGNORED`. Ab Stufe 2 außerdem `WEB_LOGIN`, `WEB_LOGIN_FAILED`, `WEB_LOGOUT`, `WEB_USER_LOCKED`.

### 4.7 `DataQualityFlag`

`COMPLETE`, `MISSING_WEIGHT`, `MISSING_LDM`, `MISSING_DIMENSIONS`, `MISSING_PRICE`, `MISSING_DATES`, `MISSING_LOCATION`, `CONTRADICTORY`, `UNPARSEABLE_FIELD`, `CURRENCY_UNKNOWN`, `POSTAL_CODE_PARTIAL`, `POSTAL_CODE_UNKNOWN` (nicht in der PLZ-Tabelle).

## 5. Statusmaschinen

Übergänge nur über die jeweiligen Services. Jeder Übergang prüft die Tabelle, sperrt die Zeile (`SELECT … FOR UPDATE`) und schreibt das Audit-Ereignis in derselben Transaktion. Ein unerlaubter Übergang wirft `InvalidTransition`; bei Aktionen aus Telegram oder der Web-App wird er als `ACTION_INVALID_STATE` beantwortet.

### 5.1 Haupttour

| Von | Nach | Akteur | Auslöser |
|---|---|---|---|
| – | `AKTIV` | Admin | Tour bestätigt; `next_search_at = jetzt` |
| `AKTIV` | `VOLL` | Admin | Button „Voll“; `next_search_at = NULL` |
| `VOLL` | `AKTIV` | Admin | „Wieder im Takt suchen“; `next_search_at = jetzt` (J81, WP 2.7) |
| `AKTIV`, `VOLL` | `ABGESCHLOSSEN` | System | Ende des letzten Stoppfensters |
| `AKTIV`, `VOLL` | `STORNIERT` | Admin | Tour storniert |

„Weiter suchen“ ändert den Status nicht: Es löst einen einmaligen Suchlauf aus, auch bei `VOLL` (ab Stufe 2 über `jobs`, I105). Angezeigte Treffer einer vollen Tour bleiben entscheidbar; „Zurückziehen“ ändert den Tourstatus nicht (J81).

### 5.2 Kandidat

| Von | Nach | Akteur | Auslöser |
|---|---|---|---|
| – | `VERWORFEN` | System | Verletzung einer `exclusion`-Regel |
| – | `BEREIT` | System | `TREFFER` oder `PRUEFFALL` |
| `BEREIT` | `GEMELDET` | System | unter den besten N bzw. Prüffall; in Stufe 1 Nachricht gesendet, ab Stufe 2 im Dashboard angezeigt (J65) |
| `BEREIT` | `ZURUECKGESTELLT` | System | jenseits der besten N |
| `ZURUECKGESTELLT` | `GEMELDET` | Admin | „Mehr anzeigen“ an der Haupttour: die nächsten N zurückgestellten Treffer ihrer offenen Lücken nach Rang (J79, WP 2.7) |
| `GEMELDET` | `UEBERNOMMEN` | Admin | „Übernehme ich“: angefragt (E17). Der Admin fragt den Auftrag über den Link im Chat der Frachtbörse an und verhandelt den Preis; die Web-App nennt den Status „angefragt“. Alle anderen offenen Kandidaten desselben Angebots (`BEREIT`, `GEMELDET`, `ZURUECKGESTELLT`, auch bei anderen Fahrzeugen) → `VERGEBEN` mit `ALREADY_TAKEN` und dem Kennzeichen („vergeben an …“, I109) |
| `GEMELDET` | `ABGELEHNT` | Admin | „Ablehnen“; danach Ausschluss-Frage und optional Grund (der Status bleibt `ABGELEHNT`; „Nein“ merkt sich nur diese Lücke, J76) |
| `UEBERNOMMEN` | `IN_TOUR` | Admin | „In Tour übernehmen“ nach der Auftragsbestätigung, mit dem vereinbarten Preis (E17); die einzige Aktion, die den Plan ändert: Stopps ergänzt, Lücken neu berechnet (bis WP 3.0a nur der erste vorläufige Auftrag der Tour, I92; danach in beliebiger Reihenfolge) |
| `UEBERNOMMEN` | `ZURUECKGEZOGEN` | Admin | „Zurückziehen“ einer Anfrage; die Sperre für andere Fahrzeuge fällt weg (J80). Bis WP 3.0a nur die letzte Übernahme der Tour; geplant und gesucht wird dann wieder vom vorherigen Punkt aus (J44, J71) |
| `GEMELDET`, `ZURUECKGESTELLT`, `BEREIT` | `ABGELAUFEN` | System | Löschfrist erreicht (Löschjob, I62); „Ladefenster vorbei“ vor der Frist ist noch nicht umgesetzt |
| `ABGELEHNT` (nicht ausgeschlossen) | `BEREIT` | System | Inhalts-Hash des Angebots geändert und Regeln erfüllt |
| `ABGELEHNT` (nicht ausgeschlossen) | `ABGELEHNT` | System | Inhalts-Hash geändert, aber eine Regel verletzt: neu bewertet, bleibt abgelehnt (I99) |
| `GEMELDET`, `ZURUECKGESTELLT`, `BEREIT` | `VERWORFEN` | System | Angebot vom Admin ausgeschlossen („Nur diese Tour“ in der Tour, „Alle Fahrzeuge“ überall; `EXCLUDED_BY_ADMIN`, J77) |
| `VERGEBEN` | `BEREIT`, `VERWORFEN` | System | Der Auftrag, an den das Angebot vergeben war, wurde zurückgezogen; der nächste Suchlauf, der das Angebot findet, bewertet neu (J80, I110) |
| `GEMELDET`, `ZURUECKGESTELLT`, `BEREIT`, `VERWORFEN` | derselbe bzw. `VERWORFEN`, `BEREIT` | System | Eine Regel wurde nach der Bewertung geändert; der nächste Suchlauf, der das Angebot findet, bewertet neu: angezeigte und zurückgestellte bleiben, solange sie passen, sonst `VERWORFEN`; verworfene, die passen, werden `BEREIT` (J86, I115, WP 2.8) |

Endzustände: `VERWORFEN`, `IN_TOUR`, `VERGEBEN` (sofern nicht nach einem Zurückziehen neu bewertet, J80), `ABGELAUFEN`, `ABGELEHNT` (sofern nicht wieder aktiviert), `ZURUECKGEZOGEN`. Es gibt keinen Buchungs- oder Kontaktstatus. `UEBERNOMMEN` bleibt über die Löschfrist hinaus bestehen: Der Auftrag ist archiviert (J58), sein Angebot eingefroren (J72). „Übernehme ich“ heißt nur „angefragt“ (E17, ändert J44): Am Plan ändert sich nichts, die Lücke bleibt offen und wird weiter gesucht, andere Treffer bleiben entscheidbar, und für eine Lücke können mehrere Angebote angefragt sein; fest ist ein Auftrag erst mit „In Tour übernehmen“. Umgesetzt wird das mit WP 3.0a; bis dahin plant „Übernehme ich“ den Auftrag vorläufig ein (J44, I90). Nach dem Zurückziehen (`ZURUECKGEZOGEN`, J71) gilt wieder die Löschung am Ladetag. Ab Stufe 2 sind „Übernehme ich“, „Ablehnen“ mit „Ausschließen?“ und „Grund“, „In Tour übernehmen“, „Zurückziehen“ und „Mehr anzeigen“ Aktionen der Web-App (J65).

### 5.3 Lücke

`OFFEN` → `BELEGT` (Auftrag für diese Lücke übernommen: ab „Übernehme ich“ vorläufig, J44, I91) · `OFFEN`/`BELEGT` → `ERSETZT` (Tour geändert, neu berechnet; `BELEGT` → `ERSETZT` auch beim Zurückziehen, J71) · `OFFEN` → `ABGELAUFEN` (Zeitfenster vorbei).

## 6. Aufbewahrung und Löschung

| Daten | Frist | Begründung |
|---|---|---|
| `offers` (Inhalt), `offer_raw_payloads` | spätestens Ende des Ladetags (Löschjob, I62); früher, wenn nicht mehr gelistet und Ladefenster vorbei (noch nicht umgesetzt, I63) | Integrationsleitfaden der Frachtbörse: ohne Auftrag spätestens am Ladetag löschen |
| `offers` und `offer_raw_payloads` mit Kandidat in `UEBERNOMMEN` oder `IN_TOUR` (Auftrag) | Archiv, keine Löschung am Ladetag (J58); Frist offen (H10) | Buchhaltung; Speichern nach Auftrag laut Leitfaden der Frachtbörse erlaubt (A.0), Frist A12 |
| `candidates` | Kennzahlen bleiben, Angebotsbezug nur über `offer_id` (Inhalt gelöscht) | Nachvollziehbarkeit der Entscheidung |
| `exclusions` | solange das Angebot Inhalt hat und seine Frist nicht vorbei ist (Löschjob, I100) | entfällt mit dem Angebot |
| `tours`, `tour_stops`, `gaps` | 12 Monate (Vorschlag, H2) | eigene Planungsdaten des Auftraggebers |
| `notifications`, `admin_actions` | 12 Monate (Vorschlag, H2) | Audit der Aktionen |
| `rejection_stats` | unbegrenzt | ohne Angebotsinhalt |
| `audit_events` | 24 Monate, danach Export und Löschung (Vorschlag, H2) | |
| `route_cache` | TTL aus `settings` | Cache |
| Logs | 14 Tage | ohne Personendaten |
| Log des Reverse Proxy mit IP-Adressen (ab Stufe 2) | 7 Tage | nur für Fail2ban (J63) |
| Telegram-Nachrichten (Stufe 1) | bleiben stehen (J35); umschaltbar auf Kürzen | Zulässigkeit offen (A.2) |

## 7. Schichten

- `*/schemas.py`: Pydantic-Modelle für Fachlogik; der Fachkern arbeitet nur damit.
- `*/models.py`: SQLAlchemy-Modelle mit GeoAlchemy2-Spalten.
- `*/repository.py`: Übersetzung und Session-Zugriff; einzige Stelle mit Datenbankzugriff im Modul.

## 8. Migrationen und Konventionen

- Alembic, `upgrade` und `downgrade` getestet; PostGIS-Erweiterung in der ersten Migration.
- Tabellen und Spalten `snake_case`, Enum-Werte `UPPER_SNAKE`, Zeitstempel auf `_at`, Mengen mit Einheit im Namen.
- Produktive Migration nur nach Dump.
- Datenbankrollen: `dispo_assistent_migrate` (DDL), `dispo_assistent_app` (DML, auf `audit_events` nur `INSERT`/`SELECT`), `dispo_assistent_ro` (nur lesen, für Auswertungen und Support).

## 9. Offene Modellfragen

| Nr. | Frage | Vorschlag | Siehe |
|---|---|---|---|
| M1 | Straßenadressen speichern? | Nein; PLZ und Ort. Vermerk 05.12.2026 (E16, J89): Für die Übergabe der Route an eine Navigations-App in der Fahrer-Stufe braucht es genaue Adressen der Lade- und Entladestellen; vor dieser Stufe neu entscheiden | A12, H2, K11 |
| M2 | Firmen-ID des Anbieters speichern? | Nur falls der Betreiber der Frachtbörse zustimmt; Voraussetzung für „Anbieter sperren“ | A17, K |
| M3 | Längere Frist für Angebote, aus denen eine Tour wurde? | Entschieden: Archiv ab „Übernehme ich“ (J58); Frist offen (H10) | A.2, J58 |
| M4 | Kann „Übernehme ich“ zurückgegeben werden? | Entschieden: Zurückziehen der letzten Annahme, Stufe 2 | F10, J44 |
| M5 | „Nicht mehr gelistet“ erkennen? | Einzelabruf vor Meldung; sonst nach n fehlenden Läufen | A4 |
| M6 | Feiertage im Planungsziel? | Später; Kalender je Land | K |
| M7 | Web-Konto mit Telegram-Nutzer verknüpfen? | Entschieden: gemeinsame Personen-Tabelle; Telegram-ID und Web-Konto hängen optional an der Person | J61 |
| M8 | IP-Adressen oder Geräte in Sitzungen speichern? | Nein; Sperre nach Fehlversuchen nur im Speicher; IP-Adressen nur im Proxy-Log für Fail2ban, 7 Tage | SECURITY T19, J63 |
