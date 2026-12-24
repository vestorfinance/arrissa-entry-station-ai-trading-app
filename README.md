# EntryStation

**Self-hosted AI trading platform for MetaTrader 5.** Connect your own broker account at
**Exness** or **TradeLocker** and work four ways: talk to it in plain language, build
market-analysis agents on a canvas, drive everything from a plain-URL API with an API key, or
connect it to any MCP client as a **Model Context Protocol server** — so Claude, Cursor or your own
agent can read your market data and manage your account directly.

It never holds your money. Funds, margin and execution stay at your broker. MT5 has no lasting
login session, so the Exness MT5 Gateway keeps your account password to log in again, encrypted
with a key that exists only on your own machine. EntryStation is the intelligence and control layer
over an account that stays entirely yours.

---

## What it does

- **Trade in plain language.** *"Buy 0.1 gold with a 3000 point stop and a 5000 point target."*
  Margin is checked first and refused with the exact shortfall rather than forced through; volume is
  adjusted to the instrument's minimum and you are told when it was.
- **Build your own analysts.** A visual canvas: pull the news, check the calendar, read rate odds,
  read sentiment, look at structure, give a verdict. Each finished agent becomes a tool the
  assistant can call by name.
- **Schedule anything.** *"Close all gold in 30 minutes."* It runs server-side whether you are
  watching or not.
- **Drive it from code.** Every capability is a plain URL with an API key behind it — trading,
  analysis and scheduling alike.

## Modules

Core boots with nothing. Every capability is a signed module you install or remove on its own.

| Module | What it gives an agent |
|---|---|
| **Exness MT5 Gateway** / **TradeLocker** | Live prices and candles, orders, positions, history: your own account, your own login, no browser. Both free and installed from the start |
| **Economic Calendar** | Scheduled releases with the instruments each one moves, and the actual within seconds of the print |
| **Market News** | TradingView and FXStreet, impact-scored and tagged to instruments |
| **Retail Sentiment** | Myfxbook community positioning: where the crowd actually is, per instrument. Free and installed from the start |
| **Bond Yields** | Government yields mapped onto your instruments: the rate differential that drives an FX pair. Free and installed from the start |
| **Fed Watch** | The market's own odds on the next Fed decision, from CME FedWatch. Free and installed from the start |
| **Truth Social** | Posts from watched accounts, labelled high or low market impact by an AI gate. Free and installed from the start |
| **Telegram** | Message yourself from an agent, and talk to your agent from your phone |
| **Visuals** | Real price charts with the trade drawn on them |
| **MCP Server** | Drive this instance from Claude Desktop, Claude Code or Cursor: every tool, over MCP. Free and installed from the start |

The free modules install themselves on first start. The one paid module, the MT5 Gateway for any other
MT5 broker, is bought from the store and arrives on its own: the instance asks what it owns, proves it is itself, and applies the licence.

## Bring your own model

OpenAI, Anthropic, DeepSeek, Google Gemini, xAI Grok, Groq or OpenRouter. Your key, your bill,
nothing metered. Models are listed live from the provider rather than hardcoded, so a model released
today is selectable today.

## Install

Full guide, from a bare Ubuntu server to a running instance:
**[entrystation.com/install](https://entrystation.com/install)**

```bash
git clone https://github.com/vestorfinance/arrissa-entry-station-ai-trading-app.git /opt/entrystation
cd /opt/entrystation && python3 -m venv .venv && . .venv/bin/activate
pip install -r backend/requirements.txt
```

You will need PostgreSQL, a `FERNET_KEY` and a `JWT_SECRET`, and `ENTRYSTATION_EDITION=community`.
The schema creates itself on first boot. The first account created is the owner, and registration
closes permanently once it exists.

### Install an older version

Every release is tagged with its version, so you can install the app as it was on an earlier day.
Clone the tag instead of the default branch; 1.4.121 is the version of 3 December 2026, and every
version is listed under [Tags](https://github.com/vestorfinance/arrissa-entry-station-ai-trading-app/tags).

```bash
git clone --branch v1.4.121 https://github.com/vestorfinance/arrissa-entry-station-ai-trading-app.git /opt/entrystation
```

**An older version can have bugs.** It is the app as it was then, with every problem fixed since
still in it, and it gets no fixes of its own. Some parts, such as the Module Store or a broker that
has changed since, may no longer work. If something goes wrong, update to the newest version.

Fresh installs only: do not point an older version at a database a newer one has used. To move up
to the newest later: `git checkout main && git pull`, then rebuild.

## Stack

FastAPI · PostgreSQL · React · Vite · Caddy · Playwright

## Licence

[Sustainable Use License](LICENSE.md) — free to use and modify for your own internal business
purposes, including running it for yourself. You may not sell it, host it as a service for others,
or remove the licensing.

---

> **Risk warning.** Trading foreign exchange, indices and commodities on margin carries a high level
> of risk and can result in losses exceeding your deposit. EntryStation is an analysis and control
> tool, not a broker; it does not hold client funds and does not provide financial advice. Nothing
> here is a recommendation to trade, and no figure shown anywhere in this software is a prediction of
> any future result.
