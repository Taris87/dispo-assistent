# Mock der Frachtbörse: Fixtures

Erfundene Frachtangebote für `MockFreightSearch` (`src/dispo_assistent/exchange/mock.py`). Alle Werte sind Testdaten (RULES.md Regel 5): Angebots-IDs `MOCK-0001` usw., Anbieter `TEST-Anbieter 01` usw., Orte sind PLZ großer deutscher Städte. Kein Angebot, Kunde oder Ort vom Auftraggeber.

## Quelle der Struktur

Grundlage ist die öffentliche Dokumentation der Such-Schnittstelle der Frachtbörse (REST/JSON, Version 3) im Entwicklerportal des Betreibers, gelesen am 01.12.2026. Die ältere Dokumentation (Version 2.6.0, SOAP) ist seit dem 01.12.2026 nicht mehr abrufbar; die Fixtures sind deshalb aus Version 3 abgeleitet (OPEN_QUESTIONS I23).

Genutzte Abschnitte:

| Abschnitt im Portal | Genutzt für |
|---|---|
| Integration Guide „Search for Freight Offers“ | Zweistufige Suche, Beispiele für Umkreis- und PLZ-Suche, höchstens 30 Treffer je Seite, keine Kontaktperson in Suchtreffern, generische Suchen nur mit Erlaubnis |
| Integration Guide „Lookup Freight Offer“ | Einzelabruf über `ids` (bis 30), gleicher Objekttyp wie die Suche |
| API „Find Freight Offers“ (`POST /freight-exchange/3/freight-offers/search`) | Anfrage (`startLocation`, `destinationLocation`, `loadingDate`, `inclusiveRightUpperBoundDateTime`, `firstResult`, `maxResults`, `weightRange_t`, `lengthRange_m`, `vehicleProperties`, `sortings`) und Antwort (`meta`, `payload` als Liste von Freight Offers) |
| API „Lookup Freight Offers“ (`GET /freight-exchange/3/freight-offers?ids=…`) | Antwortformat des Einzelabrufs |
| Schemas „Address“, „Loading Place“, „Money“, „Vehicle Body“, „Vehicle Type“, „Vehicle Equipment“ | Feldnamen, Grenzen und Wertelisten (Länder, Währungen, Aufbauten, Fahrzeugtypen, Ausstattung) |
| API „Publish Freight Offer“ | nur als Feldbeschreibung des gemeinsamen Freight-Offer-Schemas; das System ruft diesen Endpunkt nie auf (RULES.md Regel 1) |

## Aufbau

Jede Datei in `freight-offers/` ist **ein** Freight Offer genau so, wie es im `payload`-Array einer Antwort von „Find Freight Offers“ steht. Der Dateiname beginnt mit der Angebots-ID, danach folgt das Szenario.

| Feld (API) | Inhalt im Mock | Normalisierung (`offers`) |
|---|---|---|
| `id` | `MOCK-0001` … | `public_id`, SHA-256 als `public_id_hash` |
| `deeplink` | `https://mock.exchange.test/freight/<id>` | `deep_link`, nur `https` und Host aus der Freigabeliste des Adapters |
| `creationDateTime` | Vortag des Referenztags, UTC | nicht übernommen |
| `customer` | `id`, `name`, `taxId` erfunden | nicht übernommen; bleibt nur in den Rohdaten (A12, A17) |
| `vehicleProperties.body`, `.type`, `.equipment` | Werte aus den Wertelisten der Doku | `required_body_types`, `required_equipment`, `dangerous_goods` |
| `freightDescription`, `publicRemark` | Freitext, beginnt mit `TEST` | `free_text` |
| `weight_t` | Tonnen, zwei Nachkommastellen | `weight_kg` |
| `length_m` | Meter, zwei Nachkommastellen | `loading_meters` |
| `loadingPlaces[]` | erste Stelle `LOADING`, letzte `UNLOADING`; `address` mit `country`, `postalCode`, `city`; `earliestLoadingDate`, `latestLoadingDate`, `startTime`, `endTime` | Lade- und Entladeort, Zeitfenster, Ladetag für `retention_until` |
| `price` | `amount`, `currency` | `price_amount`, `price_currency` |
| `trackable`, `acceptQuotes` | `false` | nicht übernommen |

Nicht enthalten, wie in echten Suchtreffern: `contactPerson`. Ebenfalls weggelassen: `geoCoordinate` (Punkte kommen aus der PLZ-Tabelle), `distance_km`, `closedFreightExchangeSetting`, `internalRemark`, `excludedCustomers`.

## Was angenommen ist

Einzelheiten und Begründung stehen in `docs/OPEN_QUESTIONS.md`, Abschnitt I.1.

- **Lademeter (I24):** Die API kennt kein eigenes Lademeter-Feld. `length_m` (Länge in Metern; laut Leitfaden der freie Laderaum) gilt als Lademeter. Breite, Höhe, Paletten und Stückzahl liefert die API nicht; sie bleiben unbekannt.
- **Gefahrgut (I25):** Die API hat kein Gefahrgut-Feld. Ein Angebot gilt als Gefahrgut, wenn es die Ausstattung `ADR_EQUIPMENT_SET` fordert; sonst ist Gefahrgut unbekannt.
- **Aufbau und Ausstattung (I26):** Die Werte der API werden auf den eigenen Katalog abgebildet; die Tabelle steht in I26.
- **Zeitfenster (I27):** Datum und Uhrzeit gelten als Ortszeit des Landes. Ohne Uhrzeit gilt der ganze Tag. Fehlt eines der beiden Daten einer Stelle, gilt das andere (Empfehlung der Doku).
- **Mock-Verhalten (I29):** Der Mock wertet nur Ladedatum, Grenzen der Erstellzeit, Sortierung und Paging aus. Start- und Zielgebiet, Gewicht, Länge und Fahrzeugeigenschaften filtert er nicht, damit jedes Szenario den Korridorfilter und die harten Regeln erreicht.
- **Datumsverschiebung:** Die Fixtures sind für die Referenzwoche ab Montag, **07.12.2026** („D0“) geschrieben. `build_freight_search` verschiebt alle Ladedaten und Erstellzeiten so, dass D0 der heutige Tag (Europe/Berlin) ist. Tests mit `FixedClock` am 07.12.2026 sehen die Daten unverändert.

## Bezugstouren

Die Szenarien passen zu den zwei Seed-Haupttouren in `fixtures/tours/` (OPEN_QUESTIONS I34, I42). Gesucht wird jeweils in der Lücke `RUECKFAHRT` zurück zur Heimat.

| Tour | Fahrzeug | Ladestelle | Entladestelle | Lücke `RUECKFAHRT` |
|---|---|---|---|---|
| T-01 | `TEST-01` (`XX-TS 001`, Koffer, Nutzlast 1.100 kg, 4,20 Lademeter, Hebebühne ja, ADR nein) | 20095 Hamburg, D0 06:00–08:00 | 50667 Köln, D0 13:00–15:00 | Köln → Hamburg (A1) |
| T-02 | `TEST-02` (`XX-TS 002`, Plane, Nutzlast unbekannt, 4,00 Lademeter, Hebebühne unbekannt) | 80331 München, D0 06:00–08:00 | 10115 Berlin, D0 15:00–17:00 | Berlin → München (A9) |

## Szenarien

D0 = Montag 07.12.2026, D1 = Dienstag 08.12.2026. Die erwarteten Ergebnisse gelten für die Platzhalter in `config/defaults.yaml` (Korridor 30 km, C14) und werden von `tests/integration/test_matching_scenarios_db.py` geprüft: Suchlauf am D0 um 06:00 Uhr, Routen aus aufgezeichneten ORS-Antworten (`tests/fixtures/ors/`). MOCK-0009 ist zu dieser Zeit noch nicht abgelaufen und scheitert an `TIME_PICKUP_UNREACHABLE`; die Zeitfenster von MOCK-0010 werden als widersprüchlich nicht geprüft (OPEN_QUESTIONS I47). Weil der Mock nicht nach Gebiet filtert, sieht jede Lücke jedes Angebot. Die Angebote der einen Tour liegen weit außerhalb des Korridors der anderen.

| ID | Szenario (ARCHITECTURE §12) | Strecke | Besonderheit | Erwartung für T-01 | Erwartung für T-02 |
|---|---|---|---|---|---|
| MOCK-0001 | vollständig | 44135 Dortmund → 28195 Bremen, D1 | 0,8 t, 3,2 m, Koffer/Plane, 380 EUR | Treffer | verworfen, Korridor |
| MOCK-0002 | vollständig | 04109 Leipzig → 90402 Nürnberg, D1 | 0,6 t, 2,4 m, Plane, 420 EUR | verworfen, Korridor | Prüffall, Nutzlast des Fahrzeugs unbekannt |
| MOCK-0003 | Gewicht fehlt | 48143 Münster → 28195 Bremen, D1 | kein `weight_t` | Prüffall `DATA_MISSING_WEIGHT` | verworfen, Korridor |
| MOCK-0004 | Lademeter fehlt | 44135 Dortmund → 49074 Osnabrück, D1 | kein `length_m` | Prüffall `DATA_MISSING_LOADING_METERS` | verworfen, Korridor |
| MOCK-0005 | Preis fehlt | 42103 Wuppertal → 28195 Bremen, D1 | kein `price`; Freitext mit Markdown für den Escape-Test (WP 1.7) | Prüffall `DATA_MISSING_PRICE` | verworfen, Korridor |
| MOCK-0006 | Übergröße | 44135 Dortmund → 28195 Bremen, D1 | 6,8 m | verworfen `VEH_LOADING_METERS_EXCEEDED` | verworfen, Korridor |
| MOCK-0007 | Hebebühne gefordert | 06108 Halle (Saale) → 85049 Ingolstadt, D1 | Ausstattung `TAIL_LIFT` | verworfen, Korridor | Prüffall `DATA_MISSING_VEHICLE_EQUIPMENT` |
| MOCK-0008 | Gefahrgut | 48143 Münster → 49074 Osnabrück, D1 | Ausstattung `ADR_EQUIPMENT_SET` | verworfen `OFFER_EXCLUDED_BY_RULE` | verworfen, Korridor |
| MOCK-0009 | abgelaufen | 44135 Dortmund → 28195 Bremen, D0 | Ladefenster D0 06:00–08:00, vor Beginn der Lücke | verworfen `OFFER_EXPIRED` bzw. `TIME_PICKUP_UNREACHABLE` | verworfen, Korridor |
| MOCK-0010 | widersprüchlich | 44135 Dortmund → 28195 Bremen | Laden D1, Entladen D0 | Prüffall `DATA_CONTRADICTORY` | verworfen, Korridor |
| MOCK-0011 | außerhalb Korridor | 34117 Kassel → 30159 Hannover, D1 | beide Orte weit von der A1 | verworfen `CORRIDOR_DISTANCE_EXCEEDED` | verworfen, Korridor |
| MOCK-0012 | falsche Richtung | 28195 Bremen → 44135 Dortmund, D1 | beide Orte im Korridor, Richtung entgegen | verworfen `CORRIDOR_WRONG_DIRECTION` | verworfen, Korridor |
| MOCK-0013 | weitere harte Regel: Gewicht | 44135 Dortmund → 28195 Bremen, D1 | 2,4 t | verworfen `VEH_PAYLOAD_EXCEEDED` | verworfen, Korridor |
| MOCK-0014 | weitere harte Regel: Aufbau | 48143 Münster → 28195 Bremen, D1 | Aufbau `REFRIGERATOR` | verworfen `VEH_BODY_TYPE_MISMATCH` | verworfen, Korridor |

Mit dem Suchprofil „Umkreis-Paar“ würde die echte Suche die Szenarien „außerhalb Korridor“ und „falsche Richtung“ meist gar nicht liefern. Der Mock liefert sie trotzdem, damit der Korridorfilter an den Seed-Touren geprüft werden kann (STOPP 3). Mit dem Suchprofil „PLZ-Leitregionen“ (Stufe 3) sind beide Fälle auch beim Betreiber der Frachtbörse möglich.
