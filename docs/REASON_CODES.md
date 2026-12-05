# Reason Codes

Generiert aus `src/dispo_assistent/matching/reasons.py` mit `uv run python scripts/generate_reason_codes.py`. Nicht von Hand ändern.

Schwere: `exclusion` → verworfen, `review` → Prüffall, `info` → Hinweis. Prüfstufen nach ARCHITECTURE §8; Stufe 3 umfasst 3u (Fahrzeugwert unbekannt).

| Code | Schwere | Wirkung | Prüfstufe | Bedeutung |
|---|---|---|---|---|
| `EXCLUDED_BY_ADMIN` | exclusion | verworfen | 0 Ausschluss | Vom Admin ausgeschlossen (diese Tour oder alle Fahrzeuge) |
| `ALREADY_NOTIFIED_UNCHANGED` | exclusion | verworfen | 0 Ausschluss | Bereits bewertet oder gemeldet, Angebot unverändert |
| `ALREADY_TAKEN` | exclusion | verworfen | 0 Ausschluss | An ein anderes Kennzeichen vergeben |
| `CORRIDOR_DISTANCE_EXCEEDED` | exclusion | verworfen | 2 Korridor (PostGIS) | Lade- oder Entladeort zu weit von der Lückenlinie |
| `CORRIDOR_WRONG_DIRECTION` | exclusion | verworfen | 2 Korridor (PostGIS) | Entladeort liegt in Fahrtrichtung nicht hinter dem Ladeort |
| `VEH_PAYLOAD_EXCEEDED` | exclusion | verworfen | 3 Hart ohne Routing | Gewicht über der freien Nutzlast |
| `VEH_TOTAL_WEIGHT_EXCEEDED` | exclusion | verworfen | 3 Hart ohne Routing | Gesamtgewicht mit der weiteren Ladung über F.1 (Ampel rot) |
| `VEH_LOADING_METERS_EXCEEDED` | exclusion | verworfen | 3 Hart ohne Routing | Lademeter über der freien Kapazität |
| `VEH_LENGTH_EXCEEDED` | exclusion | verworfen | 3 Hart ohne Routing | Länge über dem Innenmaß |
| `VEH_WIDTH_EXCEEDED` | exclusion | verworfen | 3 Hart ohne Routing | Breite über dem Innenmaß |
| `VEH_HEIGHT_EXCEEDED` | exclusion | verworfen | 3 Hart ohne Routing | Höhe über dem Innenmaß |
| `VEH_BODY_TYPE_MISMATCH` | exclusion | verworfen | 3 Hart ohne Routing | Aufbau passt nicht |
| `VEH_EQUIPMENT_MISSING` | exclusion | verworfen | 3 Hart ohne Routing | Geforderte Ausstattung fehlt am Fahrzeug |
| `VEH_LOADING_METHOD_UNSUPPORTED` | exclusion | verworfen | 3 Hart ohne Routing | Verladeart nicht möglich (z. B. Kran übers Dach, seitlich ohne geeigneten Aufbau) |
| `VEH_COUNTRY_NOT_ALLOWED` | exclusion | verworfen | 3 Hart ohne Routing | Land nicht in der Länderliste des Fahrzeugs |
| `OFFER_EXPIRED` | exclusion | verworfen | 3 Hart ohne Routing | Angebot abgelaufen: Ladefenster vorbei |
| `OFFER_EXCLUDED_BY_RULE` | exclusion | verworfen | 3 Hart ohne Routing | Durch Einstellung ausgeschlossen (z. B. Gefahrgut) |
| `DETOUR_EXCEEDED` | exclusion | verworfen | 4 Routing (ORS) | Umweg über der Grenze |
| `TIME_PICKUP_UNREACHABLE` | exclusion | verworfen | 4 Routing (ORS) | Ladefenster mit Puffer nicht erreichbar |
| `TIME_DELIVERY_UNREACHABLE` | exclusion | verworfen | 4 Routing (ORS) | Lieferfenster mit Puffer nicht erreichbar |
| `TIME_NEXT_STOP_UNREACHABLE` | exclusion | verworfen | 4 Routing (ORS) | Nächster fester Stopp der Haupttour mit Puffer nicht erreichbar |
| `DATA_MISSING_WEIGHT` | review | Prüffall | 1 Vollständigkeit | Gewicht im Angebot fehlt |
| `DATA_MISSING_LOADING_METERS` | review | Prüffall | 1 Vollständigkeit | Lademeter im Angebot fehlen |
| `DATA_MISSING_DIMENSIONS` | review | Prüffall | 1 Vollständigkeit | Maße im Angebot fehlen |
| `DATA_MISSING_LOCATION` | review | Prüffall | 1 Vollständigkeit | Lade- oder Entladeort fehlt oder ist für das Routing zu ungenau |
| `DATA_MISSING_DATES` | review | Prüffall | 1 Vollständigkeit | Zeitangabe fehlt (Lade- oder Lieferzeitraum, Beginn der Lücke) |
| `DATA_MISSING_PRICE` | review | Prüffall | 1 Vollständigkeit | Preis im Angebot fehlt |
| `DATA_MISSING_EQUIPMENT_INFO` | review | Prüffall | 1 Vollständigkeit | Angaben zum geforderten Fahrzeug fehlen |
| `DATA_MISSING_VEHICLE_PAYLOAD` | review | Prüffall | 3 Hart ohne Routing | Nutzlast des Fahrzeugs unbekannt |
| `DATA_MISSING_VEHICLE_DIMENSIONS` | review | Prüffall | 3 Hart ohne Routing | Innenmaße oder Lademeter des Fahrzeugs unbekannt |
| `DATA_MISSING_VEHICLE_EQUIPMENT` | review | Prüffall | 3 Hart ohne Routing | Ausstattung oder Aufbau des Fahrzeugs unbekannt |
| `DATA_MISSING_VEHICLE_TZGM` | review | Prüffall | 4 Routing (ORS) | Technisch zulässige Gesamtmasse (F.1) unbekannt, kein Routing |
| `DATA_CONTRADICTORY` | review | Prüffall | 1 Vollständigkeit | Angaben im Angebot widersprechen sich |
| `REQUIREMENT_UNCLEAR` | review | Prüffall | 3 Hart ohne Routing | Kran-, ADR-, Hebebühnen- oder Aufbauanforderung unklar |
| `HEIGHT_REQUIRES_CHECK` | review | Prüffall | 3 Hart ohne Routing | Höhe im Prüfbereich |
| `ROUTE_UNAVAILABLE` | review | Prüffall | 4 Routing (ORS) | Kein Routing-Ergebnis |
| `TIME_TIGHT` | review | Prüffall | 4 Routing (ORS) | Erreichbar, aber innerhalb des Zeitpuffers |
| `TIME_WORKDAY_EXCEEDED` | review | Prüffall | 4 Routing (ORS) | Entladen erst nach Ende des Arbeitstags (Überstunden, Disponent entscheidet) |
| `TIME_WORKDAY_SHORT` | review | Prüffall | 4 Routing (ORS) | Vom Arbeitstag bleibt weniger als die Mindest-Restzeit |
| `PRICE_IMPLAUSIBLE` | review | Prüffall | 5 Rangfolge | Erlös je km außerhalb des Plausibilitätsbands |
| `SYSTEM_ERROR` | review | Prüffall | - | Bewertung mehrfach fehlgeschlagen |
