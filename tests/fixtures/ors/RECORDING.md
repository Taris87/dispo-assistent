# Aufgezeichnete ORS-Antworten

Erzeugt von `tests/integration/test_matching_scenarios_db.py` mit `ORS_RECORD=1` gegen das gehostete OpenRouteService. Gesendet wurden nur PLZ-Koordinaten.

- Aufgezeichnet am: 2026-12-01
- ORS-Abrufe insgesamt: 10
- Dateien: 10

| Tour | Abrufe im Suchlauf | Cache-Treffer | Kandidaten neu |
|---|---|---|---|
| T-01 | 4 | 3 | 14 |
| T-02 | 2 | 1 | 14 |

| Datei | Profil | Wegpunkte | Status | Strecke km |
|---|---|---|---|---|
| 0b58fe149ca1f0d0.json | driving-car | 4 | 200 | 450.7 |
| 21c6f1978c1a1061.json | driving-car | 2 | 200 | 424.8 |
| 2710a264363ec51a.json | driving-car | 4 | 200 | 459.8 |
| 3497c3a54af5f338.json | driving-car | 4 | 200 | 452.5 |
| 4a9eb7e92068e303.json | driving-car | 2 | 200 | 588.0 |
| 5c2d9c3e4bd341e2.json | driving-car | 2 | 200 | 426.5 |
| a247e8b78089f697.json | driving-car | 2 | 200 | 588.8 |
| ad3e547e709ebd7d.json | driving-car | 4 | 200 | 623.0 |
| c31bbe71f55b939e.json | driving-car | 4 | 200 | 453.5 |
| ec1b948ce7de60fe.json | driving-car | 4 | 200 | 653.7 |

## Ergebnisse je Seed-Tour

Suchlauf am D0 (Montag 07.12.2026) um 06:00 Uhr mit den Platzhaltern aus `config/defaults.yaml`. Abstand = größerer Abstand von Lade- oder Entladeort zur Lückenlinie; Reserve = knappste Zeitreserve gegenüber den Zeitfenstern.

### T-01

| Angebot | Ergebnis | Gründe | Abstand km | Umweg km | Ladestrecke km | EUR/km | Reserve h | Rang |
|---|---|---|---|---|---|---|---|---|
| MOCK-0001 | TREFFER | - | 8.8 | 35.0 | 238.0 | 1.597 | 7.9 | 0.0278 |
| MOCK-0002 | VERWORFEN | CORRIDOR_DISTANCE_EXCEEDED, CORRIDOR_WRONG_DIRECTION | 333.2 | - | - | - | - | - |
| MOCK-0003 | PRUEFFALL | DATA_MISSING_WEIGHT | 5.8 | 25.9 | 173.9 | 1.783 | 8.4 | - |
| MOCK-0004 | PRUEFFALL | DATA_MISSING_LOADING_METERS | 8.8 | 28.6 | 129.4 | 2.241 | 8.7 | - |
| MOCK-0005 | PRUEFFALL | DATA_MISSING_PRICE | 5.8 | 27.6 | 271.9 | - | 7.6 | - |
| MOCK-0006 | VERWORFEN | VEH_LOADING_METERS_EXCEEDED | 8.8 | - | - | - | - | - |
| MOCK-0007 | VERWORFEN | CORRIDOR_DISTANCE_EXCEEDED, CORRIDOR_WRONG_DIRECTION | 398.3 | - | - | - | - | - |
| MOCK-0008 | VERWORFEN | VEH_EQUIPMENT_MISSING, OFFER_EXCLUDED_BY_RULE | 6.8 | - | - | - | - | - |
| MOCK-0009 | VERWORFEN | TIME_PICKUP_UNREACHABLE, TIME_DELIVERY_UNREACHABLE | 8.8 | 35.0 | 238.0 | 1.597 | -8.7 | - |
| MOCK-0010 | PRUEFFALL | DATA_CONTRADICTORY | 8.8 | 35.0 | 238.0 | 1.597 | - | - |
| MOCK-0011 | VERWORFEN | CORRIDOR_DISTANCE_EXCEEDED | 128.5 | - | - | - | - | - |
| MOCK-0012 | VERWORFEN | CORRIDOR_WRONG_DIRECTION | 8.8 | - | - | - | - | - |
| MOCK-0013 | VERWORFEN | VEH_PAYLOAD_EXCEEDED | 8.8 | - | - | - | - | - |
| MOCK-0014 | VERWORFEN | VEH_BODY_TYPE_MISMATCH | 5.8 | - | - | - | - | - |

### T-02

| Angebot | Ergebnis | Gründe | Abstand km | Umweg km | Ladestrecke km | EUR/km | Reserve h | Rang |
|---|---|---|---|---|---|---|---|---|
| MOCK-0001 | VERWORFEN | CORRIDOR_DISTANCE_EXCEEDED, CORRIDOR_WRONG_DIRECTION | 311.5 | - | - | - | - | - |
| MOCK-0002 | PRUEFFALL | DATA_MISSING_VEHICLE_PAYLOAD | 13.0 | 65.7 | 291.7 | 1.440 | 7.3 | - |
| MOCK-0003 | VERWORFEN | DATA_MISSING_WEIGHT, CORRIDOR_DISTANCE_EXCEEDED, CORRIDOR_WRONG_DIRECTION | 313.5 | - | - | - | - | - |
| MOCK-0004 | VERWORFEN | DATA_MISSING_LOADING_METERS, CORRIDOR_DISTANCE_EXCEEDED, CORRIDOR_WRONG_DIRECTION | 311.5 | - | - | - | - | - |
| MOCK-0005 | VERWORFEN | DATA_MISSING_PRICE, CORRIDOR_DISTANCE_EXCEEDED, CORRIDOR_WRONG_DIRECTION | 329.8 | - | - | - | - | - |
| MOCK-0006 | VERWORFEN | CORRIDOR_DISTANCE_EXCEEDED, CORRIDOR_WRONG_DIRECTION | 311.5 | - | - | - | - | - |
| MOCK-0007 | PRUEFFALL | DATA_MISSING_VEHICLE_PAYLOAD, DATA_MISSING_VEHICLE_EQUIPMENT | 16.2 | 35.1 | 364.3 | 1.235 | 6.8 | - |
| MOCK-0008 | VERWORFEN | CORRIDOR_DISTANCE_EXCEEDED, CORRIDOR_WRONG_DIRECTION | 313.5 | - | - | - | - | - |
| MOCK-0009 | VERWORFEN | CORRIDOR_DISTANCE_EXCEEDED, CORRIDOR_WRONG_DIRECTION | 311.5 | - | - | - | - | - |
| MOCK-0010 | VERWORFEN | DATA_CONTRADICTORY, CORRIDOR_DISTANCE_EXCEEDED, CORRIDOR_WRONG_DIRECTION | 311.5 | - | - | - | - | - |
| MOCK-0011 | VERWORFEN | CORRIDOR_DISTANCE_EXCEEDED, CORRIDOR_WRONG_DIRECTION | 184.2 | - | - | - | - | - |
| MOCK-0012 | VERWORFEN | CORRIDOR_DISTANCE_EXCEEDED | 311.5 | - | - | - | - | - |
| MOCK-0013 | VERWORFEN | CORRIDOR_DISTANCE_EXCEEDED, CORRIDOR_WRONG_DIRECTION | 311.5 | - | - | - | - | - |
| MOCK-0014 | VERWORFEN | CORRIDOR_DISTANCE_EXCEEDED, CORRIDOR_WRONG_DIRECTION | 313.5 | - | - | - | - | - |
