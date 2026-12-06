"""Fetch CME FedWatch Tool data (market-implied Fed rate probabilities).

The FedWatch Tool on cmegroup.com is an embedded QuikStrike (ASP.NET) view at
cmegroup-tools.quikstrike.net. Reverse-engineered from www.cmegroup.com.har, the
data flow is:

  1. GET QuikStrikeTools.aspx (with a cmegroup.com Referer, which passes
     QuikStrike's access control) -> a "Loading View..." shim page that mints a
     session (qsid + insid) via a forms-auth redirect round-trip.
  2. GET QuikStrikeView.aspx?...&insid=<insid>&qsid=<qsid> -> the rendered page
     whose HTML contains the probability table for the *next* FOMC meeting.

Requests go through curl_cffi (Chrome impersonation) to satisfy TLS/bot checks.

Note: the page renders only the nearest meeting's full table. Other meetings in
the selector require ASP.NET __doPostBack round-trips (VIEWSTATE) and are not
fetched here; their dates are still listed under `meetings`.

Usage:
    python fedwatch.py
    python fedwatch.py --out fedwatch.json
"""

import argparse
import html
import json
import re
import time

from curl_cffi import requests

TOOLS_URL = (
    "https://cmegroup-tools.quikstrike.net/User/QuikStrikeTools.aspx"
    "?viewitemid=IntegratedFedWatchTool&userId=lwolf&jobRole=&company=&companyType="
)
VIEW_URL = (
    "https://cmegroup-tools.quikstrike.net/User/QuikStrikeView.aspx"
    "?viewitemid=IntegratedFedWatchTool&userId=lwolf&insid={insid}&qsid={qsid}"
)
# A cmegroup.com Referer is required, QuikStrike denies access otherwise.
REFERER = "https://www.cmegroup.com/markets/interest-rates/cme-fedwatch-tool.html"

TAG_RE = re.compile(r"<[^>]+>")


def _clean(fragment: str) -> str:
    return html.unescape(re.sub(r"\s+", " ", TAG_RE.sub(" ", fragment))).strip()


def fetch_view_html(retries: int = 4) -> str:
    """Bootstrap a QuikStrike session and return the FedWatch view HTML.

    QuikStrike occasionally returns a transient error before the session is
    ready, so the whole bootstrap is retried.
    """
    last_error: Exception | None = None
    for attempt in range(retries):
        try:
            session = requests.Session(impersonate="chrome")
            tools = session.get(TOOLS_URL, headers={"Referer": REFERER,
                                                    "Sec-Fetch-Site": "cross-site"}, timeout=30)
            tools.raise_for_status()
            qsid = re.search(r"qsid[=%3d]+([A-Za-z0-9\-]+)", tools.text, re.I)
            insid = re.search(r"insid[=%3d]+([0-9]+)", tools.text, re.I)
            if not (qsid and insid):
                raise RuntimeError("no QuikStrike session (qsid/insid), access denied?")

            url = VIEW_URL.format(insid=insid.group(1), qsid=qsid.group(1))
            view = session.get(url, headers={"Referer": TOOLS_URL}, timeout=30)
            view.raise_for_status()
            if "Probability(%)" in view.text:
                return view.text
            raise RuntimeError("FedWatch view returned no probability table")
        except Exception as exc:  # transient network/session error: retry
            last_error = exc
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"failed to fetch FedWatch view after {retries} attempts: {last_error}")


def parse_fedwatch(page: str) -> dict:
    """Parse the FedWatch view HTML into structured probability data."""
    text_only = _clean(page)

    # As-of timestamp and current target rate.
    as_of = re.search(r"Data as of ([0-9]{1,2} [A-Za-z]{3} [0-9]{4} [0-9:]+)", text_only)
    current = re.search(r"([0-9]{3}-[0-9]{3}) \(Current\)", text_only)

    # Meeting selector (nearest meeting is the one the table describes).
    meetings = re.findall(r"lbMeeting[^>]*>([^<]+)<", page)
    meetings = [_clean(m) for m in meetings]

    # Summary: Ease / No Change / Hike for the nearest meeting.
    summary = {}
    sm = re.search(r"Ease.*?Hike(.*?)</table>", page, re.S)
    if sm:
        pcts = re.findall(r"([\d.]+)\s*%", sm.group(1))
        if len(pcts) >= 3:
            summary = {"ease": float(pcts[0]), "no_change": float(pcts[1]), "hike": float(pcts[2])}

    # Probability distribution table.
    # Column dates from the header: Now, 1 Day, 1 Week, 1 Month.
    col_dates = re.findall(r"1 (?:Day|Week|Month)<br\s*/?>([0-9]{1,2} [A-Za-z]{3} [0-9]{4})", page)
    columns = ["now"] + [f"{lbl}|{d}" for lbl, d in
                         zip(["1_day", "1_week", "1_month"], col_dates)]

    distribution = []
    # Each data row: a "center" cell (rate label) followed by four number cells.
    row_re = re.compile(
        r'<td class="center">\s*([\d]{3}-[\d]{3})[^<]*</td>\s*'
        r'((?:<td class="number[^"]*">[^<]*</td>\s*){4})',
        re.S,
    )
    for m in row_re.finditer(page):
        rate = m.group(1)
        vals = [float(v) for v in re.findall(r"([\d.]+)\s*%", m.group(2))]
        # Skip buckets with no probability mass in any snapshot, they're just
        # the empty tails of the rate ladder and add nothing but noise.
        if not any(vals):
            continue
        row = {"target_rate_bps": rate,
               "is_current": bool(current and current.group(1) == rate)}
        for col, val in zip(columns, vals):
            row[col] = val
        distribution.append(row)

    return {
        "source": "cme_fedwatch",
        "as_of": as_of.group(1) if as_of else None,
        "current_target_rate_bps": current.group(1) if current else None,
        "next_meeting": meetings[0] if meetings else None,
        "meetings": meetings,
        "probability_columns": columns,
        "summary": summary,
        "distribution": distribution,
    }


def get_fedwatch() -> dict:
    return parse_fedwatch(fetch_view_html())


def main() -> None:
    parser = argparse.ArgumentParser(description="Fetch CME FedWatch Tool data")
    parser.add_argument("--out", help="write results to a JSON file")
    args = parser.parse_args()

    data = get_fedwatch()

    print(f"CME FedWatch: data as of {data['as_of']} CT")
    print(f"Current target rate: {data['current_target_rate_bps']} bps")
    print(f"Next FOMC meeting: {data['next_meeting']}")
    if data["summary"]:
        s = data["summary"]
        print(f"  Ease {s['ease']}%  |  No Change {s['no_change']}%  |  Hike {s['hike']}%")
    print("\nProbability distribution (next meeting):")
    cols = data["probability_columns"]
    print("  Target Rate   " + "  ".join(c.replace("|", " ") for c in cols))
    for row in data["distribution"]:
        if any(row.get(c, 0) for c in cols):  # skip all-zero rows
            marker = " (current)" if row["is_current"] else ""
            vals = "  ".join(f"{row.get(c, 0):5.1f}%" for c in cols)
            print(f"  {row['target_rate_bps']}{marker:10}  {vals}")

    print(f"\nUpcoming meetings: {', '.join(data['meetings'])}")

    if args.out:
        with open(args.out, "w") as f:
            json.dump(data, f, indent=2)
        print(f"\nSaved to {args.out}")


if __name__ == "__main__":
    main()
