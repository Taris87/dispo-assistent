# PLZ-Tabellen je Land

Offline-Quelle für `postal_codes` (DATA_MODEL §3.14). Es finden keine externen Geocoding-Abrufe statt; jede PLZ wird über diese Tabelle auf einen Punkt (WGS 84) abgebildet.

## Deutschland: `DE.txt`

| | |
|---|---|
| Quelle | GeoNames Postal Codes, https://download.geonames.org/export/zip/ (Datei `DE.zip`, darin `DE.txt`) |
| Lizenz | Creative Commons Attribution 4.0 (CC BY 4.0), https://creativecommons.org/licenses/by/4.0/ |
| Namensnennung | „Postleitzahlen: GeoNames (https://www.geonames.org), CC BY 4.0“ |
| Stand | noch nicht geladen; Datum des Downloads hier eintragen |
| Format | tab-getrennt, 12 Spalten: Land, PLZ, Ort, Verwaltungsebene 1 bis 3 (Name und Code), Breite, Länge, Genauigkeit |
| Umfang | eine Zeile je PLZ und Ort; dieselbe PLZ kann mehrere Orte haben (Primärschlüssel `country, postal_code, city`) |

Laden:

```powershell
uv run python -m dispo_assistent.geo.load --download DE --source-date 2026-12-01
uv run python -m dispo_assistent.geo.load data/postal_codes/DE.txt --source-date 2026-12-01
```

Der erste Befehl lädt `DE.zip` herunter und legt `DE.txt` hier ab; der zweite lädt eine vorhandene Datei in die Datenbank (idempotent, `ON CONFLICT DO UPDATE`). Tests verwenden eine Stichprobe großer Städte in `tests/fixtures/postal_codes/DE_sample.txt` im selben Format.
