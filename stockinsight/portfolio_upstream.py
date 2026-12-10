"""Private snapshot projection for the explicitly configured Wealthfolio ledger."""

import math
import os
import time

from . import downstream_mcp
from .portfolio_market import SYMBOL, digest, sessions, utc_stamp


async def wallet_packet(read, *, days, as_of, quote_source, basis, candidates, account_id=None):
    if not quote_source or basis not in ("split-adjusted-price", "total-return"):
        raise ValueError("Select one stored quote source and its verified adjustment basis.")
    scope = {"accountId": account_id} if account_id else {}
    count = 0
    receipts = []
    started = time.monotonic()
    async def get(name, args):
        nonlocal count
        count += 1
        result = await read(name, args)
        if not isinstance(result, dict):
            raise ValueError(f"Wealthfolio returned an invalid object for {name}.")
        receipts.append(dict(tool=name, request_hash=digest(args), version_hash=digest(result), received_at=utc_stamp()))
        return result
    holdings = await get("get_holdings", {**scope, "viewMode": "table"})
    cash = await get("get_cash_balances", scope)
    base = holdings["currency"]
    if (holdings.get("truncated") or cash["baseCurrency"] != base or cash.get("grandTotalBase") is None
        or any(a.get("status") != "ready" or a.get("balances") is None or a.get("totalBaseCurrency") is None for a in cash["accounts"])):
        raise ValueError("Wealthfolio returned incomplete positions, cash or incompatible currencies.")
    symbols, positions, sources, series = {}, {}, {}, {}
    for h in holdings["holdings"]:
        s, aid = h["symbol"], h.get("assetId")
        if (not aid or not SYMBOL.fullmatch(s) or s == "CASH" or h.get("currency") != base or
            h.get("marketValueBase") is None or h.get("holdingType", "").lower() != "security" or
            (h.get("instrumentType") and h["instrumentType"].lower() not in ("equity", "stock", "etf")) or
            (s in symbols and symbols[s] != aid)):
            raise ValueError("Resolve missing values, unsupported positions or duplicate listing identities in the ledger.")
        symbols[s] = aid
        positions[s] = positions.get(s, 0) + float(h["marketValueBase"])
        sources[s] = {"asset_id": aid, "exchange_mic": h.get("exchangeMic"), "name": h.get("name")}
    if holdings.get("totalValue") is None or not math.isclose(sum(positions.values()), float(holdings["totalValue"]), abs_tol=.02):
        raise ValueError("Wealthfolio security positions do not reconcile to its total.")
    fx_cache = {}
    async def fx(currency):
        if currency not in fx_cache:
            values = {}
            if currency == base:
                values = dict.fromkeys(days, 1.0)
            else:
                for i in range(0, len(days), 31):
                    chunk = days[i:i+31]
                    data = await get("get_exchange_rates", {"currencies": [currency], "to": base, "dates": chunk})
                    for r in data["rates"]:
                        if r["from"] == currency and r["to"] == base and r.get("date") in chunk and r.get("rate"):
                            values[r["date"]] = float(r["rate"])
            fx_cache[currency] = values
        return fx_cache[currency]
    cash_total = 0.0
    for account in cash["accounts"]:
        for line in account["balances"]:
            currency, amount = line["currency"], float(line["amount"])
            if not amount:
                continue
            rates = await fx(currency)
            if days[-1] not in rates:
                raise ValueError("The cash balance cannot be valued in the reporting currency.")
            cash_symbol = "CASH" if currency == base else "CASH." + currency
            if cash_symbol in symbols:
                raise ValueError("Cash currency identifier collides with a listed security.")
            value = amount * rates[days[-1]]
            positions[cash_symbol] = positions.get(cash_symbol, 0) + value
            cash_total += value
            if currency != base:
                series[cash_symbol] = rates
    if not math.isclose(cash_total, float(cash["grandTotalBase"]), abs_tol=.02, rel_tol=1e-6):
        raise ValueError("Cash balances do not reconcile to the ledger's base-currency value.")
    for s in candidates:
        if not SYMBOL.fullmatch(s) or s == "CASH":
            raise ValueError("Invalid comparison candidate.")
        if s not in symbols:
            try:
                detail = (await get("get_asset", {"query": s})).get("asset")
            except ValueError:
                sources[s] = {"gap": "Candidate identity unavailable from the ledger."}
                continue
            if not detail or detail.get("symbol") != s:
                sources[s] = {"gap": "No exact, unique asset in the configured ledger."}
                continue
            symbols[s] = detail["assetId"]
            sources[s] = {"asset_id": detail["assetId"], "exchange_mic": detail.get("exchangeMic")}
    allowed = set(days)
    for s, aid in symbols.items():
        try:
            hist = await get("get_quote_history", {"assetId": aid, "startDate": days[0], "endDate": days[-1],
                                                  "source": quote_source, "limit": len(days)})
        except ValueError:
            sources[s]["gap"] = "Quote history unavailable from the selected ledger source."
            continue
        cur = hist["quoteCurrency"]
        if hist.get("truncated") or hist["assetId"] != aid:
            sources[s]["gap"] = "Truncated or mismatched quote history."
            continue
        prices = {}
        try:
            rates = await fx(cur)
        except ValueError:
            sources[s]["gap"] = "Ledger valuation exchange rates unavailable for this quote currency."
            continue
        for q in hist["quotes"]:
            d = q["date"]
            if d in prices:
                raise ValueError("Duplicate observations for one listing, quote source and day.")
            if d in allowed and d in rates and q["currency"] == cur and q["source"] == quote_source and q.get("close") is not None:
                prices[d] = float(q["close"]) * rates[d]
        series[s] = prices
        sources[s].update(quote_currency=cur, source=quote_source)
    return {"version": 1, "kind": "ledger_holdings", "as_of": utc_stamp(), "currency": base, "calendar": days,
            "calendar_name": "XNYS", "positions": positions, "series": series, "sources": sources,
            "return_basis": f"{quote_source} {basis}; base-currency conversion uses Wealthfolio valuation FX for each requested date",
            "position_source": "Current read-only Wealthfolio holdings and cash balances; valuation marks as supplied by the ledger",
            "acquisition": {"provider": "wealthfolio", "started_at": as_of, "receipts": receipts,
                            "requests": count, "elapsed_seconds": round(time.monotonic() - started, 3)}}


async def freeze_wallet(window, quote_source, basis, candidates, account_id):
    as_of = utc_stamp()
    async with downstream_mcp.connect("portfolio", "wealthfolio", os.getenv("WEALTHFOLIO_MCP_URL", ""),
                                      os.getenv("WEALTHFOLIO_TOKEN")) as read:
        try:
            return await wallet_packet(read, days=sessions(as_of, window), as_of=as_of, quote_source=quote_source,
                                       basis=basis, candidates=candidates, account_id=account_id)
        except (KeyError, TypeError, OverflowError) as exc:
            raise ValueError("Incomplete or invalid fields in the configured Wealthfolio response.") from exc
