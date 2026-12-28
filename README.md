# Mijn bots

| Map | Wat | Automatische taak |
| --- | --- | --- |
| `fietsbot/` | Sportfietsen onder marktwaarde | `.github/workflows/bot.yml`, elke 10 minuten |
| `cadeaubonbot/` | Cadeaubonnen (Marktplaats en 2dehands) met winst via wissel.nl | `.github/workflows/cadeaubonbot.yml`, elke 30 minuten |

Beide sturen meldingen naar de ntfy-naam in de secret `NTFY_TOPIC`.
De taken staan in `.github/workflows`, omdat GitHub ze alleen daar uitvoert.

Cadeaubonbot: percentages en minimale winst staan bovenin `cadeaubon_bot.py`.
Proefmelding: Actions > cadeaubon-bot > Run workflow, met het vinkje aan.
