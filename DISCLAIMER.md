# Third-Party Services and Data Disclaimer

Version 1.0, 7 December 2026

Copyright © 2026 Arrissa (Pty) Ltd. All rights reserved.

EntryStation connects to websites and services that belong to other people. This
disclaimer says how it does that, why it does it, and who is responsible for
what it does. It applies to the hosted service and to every self-hosted
(Community) instance, and it is part of the Software Licence and the Terms of
Use.

## For educational purposes

The features that read third-party websites are provided **for educational and
research purposes**: to learn how markets, market data and automated analysis
work. They are not a licensed data feed, they come with no right to the data
they read, and they are not offered as a production data service.

## How the software gets its data

Each feature below runs on the machine the instance runs on and contacts the
site named, from that machine's internet address:

- **Market news** reads the public headline pages and feeds of TradingView and
  FXStreet.
- **Economic calendar** reads calendar data published by TradingView and
  Investing.com.
- **Fed Watch** reads CME Group's FedWatch rate probabilities.
- **Bond yields** reads yield data published by Investing.com, Yahoo Finance,
  the US Treasury and TradingView.
- **Retail sentiment** reads Myfxbook's community outlook, through its API with
  an account and from its public pages.
- **Truth Social** reads public posts on truthsocial.com.
- **MetaTrader 5 gateways** connect to a broker's own MT5 web terminal server,
  using the protocol that broker's web terminal uses in a browser, and log in
  with the account details you give them.
- **Exness** (hosted service) signs in to your Exness account through a real web
  browser, the way you would, and uses the session that sign-in gives.
- **TradeLocker** and **Telegram** use the official APIs those services offer.

Most of these sources do **not** offer the software an official API. The
software requests the same pages and data addresses that the site's own pages
request in a web browser and reads the data out of the answers, which is
commonly called web scraping. Some requests present themselves the way a web
browser does (the same headers and connection fingerprint), because some sites
only answer browsers.

The software keeps what it reads for a while and spaces its requests out, so its
load on any one site stays small. If the operator of an instance adds a proxy,
that instance's requests leave through the proxy's address instead of its own.

## Respect those websites

- Those websites and services, their data and their trademarks belong to their
  owners. Unless we say otherwise, EntryStation is not affiliated with,
  endorsed by or sponsored by any of them.
- Every one of them has its own terms of use, which may limit or forbid
  automated access, scraping, storing or passing on their data. **Those terms
  apply to you whenever your instance or your account contacts that site.**
  Read them. If a site's terms forbid what a feature does, switch that feature
  (its module) off.
- Do not use the software in a way that harms a site's integrity or
  availability: no heavy or rapid requests, no switching off the software's own
  pacing, no getting round a site's access controls, and no republishing,
  selling or redistributing its data.
- If a site blocks or limits your address, account or login, getting round that
  block, for example through a proxy, is your decision and your
  responsibility.
- If a site's owner asks you to stop, stop.

## Production use needs another source

If you rely on this data for anything beyond learning, such as trading real
money at any meaningful size, running a business, building a product, or
serving other people, **do not rely on these features**. Get the data properly:
subscribe to a licensed market data provider, or to the source's own official
API or data licence, under terms that allow the use you have in mind. Your
broker's own data feed is another such source for prices.

## Each instance is responsible for its own actions

Every EntryStation instance makes its own requests, from its own address, under
its own operator's settings.

- On a **self-hosted instance you are the operator**. Everything your instance
  sends to a third-party site is your action, exactly as if you had sent it
  yourself. We do not run, see or control your instance, and we cannot answer
  for what it does.
- On the **hosted service**, the features you switch on and the agents,
  schedules and automations you build run at your direction.

## At your own risk

Everything you do with the software, and with the data it fetches, is **at your
own risk**. Third-party data can be wrong, late or incomplete, and it can stop
arriving at any moment when a site changes or blocks the software. A site or a
broker may limit, suspend or ban an address, an account or a login the software
uses. You accept those risks, including every consequence with a third party:
an account closed at that site or broker, a block on your address, or a claim
from that site's owner.

## No liability, and your indemnity

As far as the law allows, Arrissa (Pty) Ltd is not liable for any loss, damage
or claim arising from the software's access to third-party websites or services,
or from your use of their data. You agree to indemnify Arrissa (Pty) Ltd against
any claim by the owner of a third-party website or service that arises from what
your instance or your account did.

## For site owners

If you own one of these websites and want the software to stop reading it, or to
read it differently, write to arrissa.ai@gmail.com. We will review it promptly.

---

*This disclaimer describes how the software works, accurately and in good faith.
It is not legal advice.*
