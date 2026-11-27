# The Stack MTG

Strumenti per un agente specializzato in Magic: The Gathering, esposti come **server MCP**.
Il ragionamento lo fa l'LLM (Claude o, in futuro, un modello locale); il server fornisce dati
verificati e calcoli che non devono essere lasciati all'intuito del modello.

| Strumento | Cosa fa | Fonte |
| --- | --- | --- |
| `search_cards` | Ricerca con sintassi Scryfall, privilegia le stampe italiane | Scryfall (live) |
| `get_card` | Dettagli carta da nome inglese o italiano, `name_it`, ruling opzionali | Scryfall (live) |
| `get_rule` | Regola per numero (`702.19`, `702.19b`, `903`) o termine del glossario | Wizards (aggiornamento automatico), riserva `docs/rules.txt` |
| `search_rules` | Ricerca per parole chiave (BM25) in regole e glossario | Wizards (aggiornamento automatico), riserva `docs/rules.txt` |
| `validate_deck` | Legalità, copie, dimensione, color identity, comandanti, composizione, power level | Scryfall + `src/game_engine.py` |

Il server non usa embedding né dataset locali: occupa poche decine di MB di RAM.

## Avvio locale

```powershell
python -m venv .venv
.venv\Scripts\pip install -r requirements-mcp.txt
.venv\Scripts\python -m src.mcp_server
```

Il server ascolta su `http://127.0.0.1:8080/mcp`. L'health check su `/health` mostra anche la data e la fonte delle regole in uso.

Variabili d'ambiente:

| Variabile | Default | Note |
| --- | --- | --- |
| `PORT` | `8080` | |
| `HOST` | `0.0.0.0` | |
| `MCP_PATH` | `/mcp` | Usa un percorso difficile da indovinare (es. `/mcp-<stringa-casuale>`) se l'endpoint è pubblico |
| `ALLOWED_HOSTS` | vuoto | Hostname pubblici separati da virgola, es. `mtg.geniuscrafters.it`. Senza, le richieste con un altro `Host` vengono rifiutate (421) |
| `MCP_API_KEY` | vuoto | **Obbligatoria in produzione.** Chiave richiesta su ogni chiamata MCP come `Authorization: Bearer <chiave>` o `X-API-Key: <chiave>` (`/health` resta libero). Se vuota il server avvisa e accetta tutto |
| `RULES_AUTO_UPDATE` | `1` | All'avvio e ogni 24 ore scarica da magic.wizards.com/rules l'ultima versione TXT delle Comprehensive Rules e la usa se più recente di `docs/rules.txt` (che resta come riserva). `0` per disattivare |
| `SCRYFALL_USER_AGENT` | `TheStackMTG/0.2 (...)` | Scryfall richiede uno User-Agent identificabile |

## Deploy su Coolify

1. Nuova risorsa da repository GitHub `gigliofr/the-stack-ai`, build pack **Dockerfile**.
2. Porta esposta `8080`, dominio per esempio `https://mtg.geniuscrafters.it`.
3. Variabili: `ALLOWED_HOSTS=mtg.geniuscrafters.it`, `MCP_PATH=/mcp-<stringa-casuale>`, `MCP_API_KEY=<chiave-casuale>`.
4. Verifica: `https://mtg.geniuscrafters.it/health`.

L'immagine (`python:3.12-slim`) è multi-arch e gira anche su Raspberry Pi.

## Collegamento a Claude

Su claude.ai: **Customize > Connectors > Add > Custom > Web**, poi incolla l'URL completo,
per esempio `https://mtg.geniuscrafters.it/mcp-<stringa-casuale>`, autenticazione **Nessun accesso**
e, in **Intestazioni della richiesta**, `Authorization` = `Bearer <chiave>`. Il piano Free consente un
connettore personalizzato.

Se Cloudflare applica un geo-block, serve un'eccezione per gli IP in uscita di Anthropic
(`160.79.104.0/21`) limitata a questo hostname.

Claude si collega dal cloud di Anthropic, quindi il server deve essere raggiungibile da internet
(non funziona con `localhost`).

## Test

```powershell
.venv\Scripts\pip install pytest
.venv\Scripts\python -m pytest tests
```

I test sono offline: Scryfall è simulato.

## Pipeline storica (embedding + Streamlit)

La pipeline originale con embedding e UI Streamlit è ancora presente (`requirements.txt`,
`docs/pipeline.md`) ma non serve al server MCP.
