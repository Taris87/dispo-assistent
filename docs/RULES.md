# RULES – dispo-assistent

Dauerhafte Regeln des Projekts. Die Planungsdokumente in `docs/` sind die einzige Quelle der Wahrheit für Inhalte; dieses Dokument ist die einzige Quelle der dauerhaften Regeln. Code, Tests und Doku verweisen auf die Nummern („RULES.md rule 13“ bzw. „Regel 13“).

## Arbeitsweise

- Gearbeitet wird in Arbeitspaketen nach [PROJECT_PLAN.md](PROJECT_PLAN.md) §4, eins nach dem anderen. Je Arbeitspaket ein Branch `wp/<stufe>.x-<kurzname>`, kleine Commits (Conventional Commits, Englisch), rot-grün für Fachlogik: zuerst der Test, dann der Code.
- Einziger Prüfbefehl, lokal und in CI gleich: `uv run python scripts/check.py`. Er muss grün sein, bevor ein Arbeitspaket als fertig gilt (Definition of Done: PROJECT_PLAN §6).
- Technische, leicht umkehrbare Fragen: kleinste Annahme treffen und in [OPEN_QUESTIONS.md](OPEN_QUESTIONS.md) eintragen (I…). Fachliche oder schwer umkehrbare Fragen entscheidet die Projektleitung; die Entscheidung wird ein Eintrag J….
- Planungsregeln, die nur bequemer machen, verwerfen keinen Treffer, sondern ergeben einen Prüffall; der Disponent entscheidet. Harte Ausschlüsse gibt es nur für echte Unmöglichkeit.

## Dauerhafte Regeln

1. **Nur lesen gegenüber der Frachtbörse.** Der Code enthält ausschließlich Such- und Abrufoperationen. Buchen, Annehmen, Einstellen, Ändern und Kontaktieren gibt es im ganzen System nicht.
2. **Fachliche Werte kommen aus `settings`.** Im Code stehen nur Schlüssel, Typen und Validierung. Startwerte liegen in `config/defaults.yaml`. Jeder Startwert zu einer offenen Frage trägt `platzhalter: true` und die Fragennummer.
3. **`None` heißt unbekannt.** Jede Regel behandelt `None` ausdrücklich. Ein entscheidungsrelevanter unbekannter Wert ergibt einen Prüffall; eine Kennzahl ohne Daten ist „unbekannt“, nie 0.
4. **Kilometer und Fahrzeiten kommen nur vom `RoutingProvider`.** Ohne Ergebnis entsteht der Prüffall `ROUTE_UNAVAILABLE`. Luftlinie dient nur dem PostGIS-Vorfilter.
5. **Testdaten sind erfunden:** Kennzeichen `XX-TS 001` usw., Bezeichnungen `TEST-01` usw. Als Orte dienen PLZ großer deutscher Städte, damit das Routing funktioniert. Orte, Kunden und Fahrzeuge des Auftraggebers kommen nicht vor.
6. **Secrets stehen nur in der lokalen `.env` bzw. auf dem Server.** `.env.example` enthält Platzhalter; gitleaks prüft Historie und Arbeitskopie.
7. **Der Fachkern bleibt rein:** `tours`, `search`, `matching` und `economics` arbeiten ohne Datenbank, Netz oder Uhr. Zeit, IDs und Einstellungen kommen als Parameter. import-linter erzwingt die Grenzen.
8. **Statuswechsel laufen nur über den zuständigen Service.** Er schreibt das Audit-Ereignis in derselben Transaktion.
9. **Telegram:** Verarbeitet wird nur der konfigurierte Chat (`TELEGRAM_CHAT_ID`). Jede Aktion prüft die Rechtetabelle serverseitig. Angebotsfreitext wird immer escaped. Seit Stufe 2 ist der Bot abgeschaltet.
10. **Abhängigkeiten:** Bibliotheken für Browser-Automatisierung oder HTML-Scraping bleiben draußen. Das Prüfskript prüft das gegen eine Sperrliste.
11. **Sprache:** Code, Bezeichner und Commits auf Englisch. Doku, Oberflächentexte und Erklärungen der Reason Codes auf Deutsch.
12. **Umgebungen:** Entwickelt und getestet wird in `dev` und `test`. Produktionsdaten bleiben unberührt, solange OPEN_QUESTIONS H9 offen ist.
13. **Web-App:** Jede Seite außer der Anmeldung verlangt eine gültige Sitzung. Jede Aktion prüft die Rechtetabelle serverseitig, jedes Formular trägt ein CSRF-Token. Angebotstexte werden immer escaped. Seiten laden nichts von fremden Quellen (kein CDN, keine fremden Kartenkacheln).
14. **Anmeldedaten:** Passwörter nur als Argon2-Hash, nie im Klartext, in Argumenten oder im Log. Keine IP-Adressen oder Geräteangaben in der Datenbank oder in Logs der Anwendung (J63).
