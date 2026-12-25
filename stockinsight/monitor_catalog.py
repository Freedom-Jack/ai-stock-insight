"""Publisher contracts and the public feeds selected by a personal focus profile."""

import os
import re
from dataclasses import dataclass, field
from urllib.parse import urlencode


@dataclass(frozen=True)
class EventPolicy:
    lane: str
    timeout_tier: int | None


HARD = EventPolicy("fast", 1)
SCHEDULED = EventPolicy("batch", 2)
REVIEW = EventPolicy("batch", None)


@dataclass(frozen=True)
class Source:
    id: str
    url: str
    kind: str
    interval: int
    cik: str | None = None
    symbol: str | None = None
    general: bool = False
    policy: EventPolicy = HARD
    format: str | None = None
    timezone: str | None = None
    byte_limit: int = 4_000_000
    rolling_feed: bool = False


@dataclass(frozen=True)
class Pack:
    id: str
    label: str
    feeds: tuple[Source, ...]
    regions: tuple[str, ...] = ()
    interests: tuple[str, ...] = ()
    limitations: tuple[str, ...] = ()
    general_discovery: bool = False


FR_AGENCIES = ("industry-and-security-bureau", "trade-representative-office-of-united-states")
FR_URL = "https://www.federalregister.gov/api/v1/documents.json?" + urlencode(
    {"conditions[agencies][]": FR_AGENCIES, "order": "newest", "per_page": 100}, doseq=True)
TECH = ("ai", "artificial intelligence", "semiconductor", "semiconductors", "compute infrastructure",
        "technology", "人工智能", "半导体", "科技", "算力")
TRADE = ("policy", "trade", "export controls", "supply chain", "政策", "贸易", "出口管制", "产业链", "供应链")
MACRO = ("macro", "monetary policy", "interest rates", "inflation", "宏观", "货币政策", "利率", "通胀")

PACKS = (
    Pack("us_macro", "美国货币政策、经济发布与日程", (
        Source("fed_monetary", "https://www.federalreserve.gov/feeds/press_monetary.xml", "macro", 60),
        Source("fed_calendar", "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm",
               "calendar", 21600, policy=REVIEW, format="fomc"),
        Source("bls_latest", "https://www.bls.gov/feed/bls_latest.rss", "macro", 120),
        Source("bls_series", "https://api.bls.gov/publicAPI/v1/timeseries/data/", "macro", 21600),
        Source("nyfed_schedule", "https://www.newyorkfed.org/research/calendars", "calendar", 21600, policy=SCHEDULED),
        Source("bea_release", "https://apps.bea.gov/rss/rss.xml", "macro", 120),
        Source("bls_calendar", "https://www.bls.gov/schedule/news_release/bls.ics", "calendar", 21600, policy=SCHEDULED),
        Source("bea_calendar", "https://www.bea.gov/news/schedule/ics/online-calendar-subscription.ics",
               "calendar", 21600, policy=SCHEDULED),
    ), ("US", "GLOBAL"), MACRO),
    Pack("us_market", "美国停复牌、市场披露与新闻", (
        Source("nasdaq_halts", "https://www.nasdaqtrader.com/rss.aspx?feed=tradehalts", "halt", 60),
        Source("cnbc", "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=100003114",
               "news", 90, general=True),
        *(Source("edgar_" + name, "https://www.sec.gov/cgi-bin/browse-edgar?" + urlencode(dict(
            action="getcurrent", type=form, owner="only" if form=="4" else "include", count=100, output="atom")),
            "edgar", 60) for name, form in (("8k","8-K"), ("form4","4"), ("13d","SCHEDULE 13D"))),
    ), ("US",), limitations=("SEC 覆盖申报；公司仅在 IR 发布的新闻与财报预告可能遗漏。",)),
    Pack("trade_policy", "美国贸易政策与出口管制 · BIS / USTR", (
        Source("federal_register", FR_URL, "regulation", 600, policy=SCHEDULED),
    ), ("US",), TECH + TRADE),
    Pack("us_executive", "美国白宫 · 签署公告、行政行动与说明", (
        Source("wh_statements", "https://www.whitehouse.gov/briefings-statements/feed/",
               "regulation", 300, policy=REVIEW, format="rss", rolling_feed=True),
        Source("wh_actions", "https://www.whitehouse.gov/presidential-actions/feed/",
               "regulation", 300, policy=REVIEW, format="rss", rolling_feed=True),
        Source("wh_facts", "https://www.whitehouse.gov/fact-sheets/feed/",
               "regulation", 600, policy=REVIEW, format="rss", rolling_feed=True),
    ), ("US",), limitations=("白宫公告仅核对原文所述措施和日期，法律全文、例外及实际生效另查。",)),
    Pack("world_news", "全球综合新闻", (
        Source("bbc_world", "https://feeds.bbci.co.uk/news/world/rss.xml", "news", 90, general=True),
    ), ("GLOBAL",), general_discovery=True),
    Pack("technology", "科技与产业线索", (
        Source("bbc_technology", "https://feeds.bbci.co.uk/news/technology/rss.xml", "news", 90, general=True),
    ), interests=TECH, limitations=("科技新闻与贸易政策只覆盖部分产业线索，供应商和客户关系仍需原件核实。",)),
    Pack("china_macro", "中国内地经济统计", (
        Source("nbs_releases", "https://www.stats.gov.cn/sj/zxfb/rss.xml", "macro", 900,
               policy=REVIEW, timezone="Asia/Shanghai", byte_limit=8_000_000, rolling_feed=True),
    ), ("CN", "GLOBAL"), TECH + MACRO,
         ("国家统计局覆盖经济数据，内地产业政策和 A 股交易所公告仍有缺口。",)),
    Pack("euro_macro", "欧元区央行发布与讲话", (
        Source("ecb_press", "https://www.ecb.europa.eu/rss/press.html", "macro", 600, policy=REVIEW, rolling_feed=True),
    ), ("EU", "GLOBAL"), MACRO, ("欧洲公司和交易所披露尚未接入。",)),
    Pack("hk_policy", "香港金融管理局公告", (
        Source("hkma_releases", "https://api.hkma.gov.hk/public/press-releases?lang=en", "macro", 900,
               policy=REVIEW, format="hkma", timezone="Asia/Hong_Kong", rolling_feed=True),
    ), ("HK", "CN"), limitations=("金管局只提供发布日期，香港上市公司披露尚未接入。",)),
)
SOURCES = {source.id: source for pack in PACKS for source in pack.feeds}

_REGIONS = {
    "US": ("美国", "美股", "usa", "united states"), "GLOBAL": ("全球", "world", "worldwide"),
    "CN": ("中国", "内地", "中国内地", "a股", "china"), "HK": ("香港", "港股", "hong kong"),
    "EU": ("欧洲", "欧元区", "europe", "euro area"), "CA": ("加拿大", "canada"),
}
REGION_ALIASES = {alias.casefold(): code for code, aliases in _REGIONS.items() for alias in (code, *aliases)}
VENUE_REGION = {venue: region for region, venues in {
    "US": ("NASDAQ", "NYSE", "ARCA", "AMEX", "BATS", "IEX", "XNAS", "XNYS"),
    "HK": ("SEHK", "HKEX", "XHKG"), "CN": ("SSE", "SZSE", "XSHG", "XSHE"),
    "CA": ("TSE", "TSX", "TSXV", "XTSE", "XTSX"), "EU": ("XETRA", "IBIS", "XETR", "XPAR", "SBF"),
}.items() for venue in venues}


def source_for_issuer(cik):
    if not isinstance(cik, str) or not re.fullmatch(r"[0-9]{10}", cik):
        raise ValueError("Invalid SEC CIK.")
    return Source("sec:" + cik, f"https://data.sec.gov/submissions/CIK{cik}.json", "filing", 60, cik)


def us_listing(row):
    return (row.get("ticker") and row.get("currency") == "USD" and
            VENUE_REGION.get(row.get("listing_exchange")) == "US" and
            row.get("resolution_status") in ("resolved", "identified_listing"))


def issuer_source_ids(row, sources):
    from . import funds, session_prices

    ids = []
    if row.get("cik") and "sec:" + row["cik"] in sources:
        ids.append("sec:" + row["cik"])
    if us_listing(row) and "finnhub_company:" + row["ticker"] in sources:
        ids.append("finnhub_company:" + row["ticker"])
    if session_prices.eligible(row) and session_prices.enabled():
        ids.append(session_prices.KEY)
    if funds.eligible(row) and funds.enabled():
        ids.extend([funds.DIRECTORY_KEY,funds.key(row)])
    return ids


@dataclass
class Plan:
    sources: dict = field(default_factory=dict)
    packs: list = field(default_factory=list)
    gaps: list = field(default_factory=list)

    def gap(self, source_id, detail):
        self.gaps.append(dict(source_id=source_id, detail=detail))


def resolve(profile, listings, *, review_issuers=()):
    from . import market_feeds

    plan = Plan()
    regions = {REGION_ALIASES.get(s.casefold(), s.upper()) for s in profile["regions"]}
    listings_by_region = {}
    for row in listings:
        venue = row.get("listing_exchange")
        if venue:
            listings_by_region.setdefault(VENUE_REGION.get(venue, venue), []).append(row["ticker"] or row["id"])
    interests = {s.casefold(): s for s in (*profile["topics"], *profile["risks"])}
    contact = bool(os.getenv("STOCKINSIGHT_SEC_CONTACT", "").strip())
    for pack in PACKS:
        reasons = ["关注地区 " + r for r in pack.regions if r in regions]
        reasons.extend("Watchlist · " + r + " · " + ", ".join(listings_by_region[r])
                       for r in pack.regions if r in listings_by_region)
        reasons.extend("关注 " + interests[tag] for tag in pack.interests if tag in interests)
        if pack.general_discovery and (interests or listings or profile["priority_symbols"]):
            reasons.append("按关注词或标的筛选综合新闻")
        if not reasons:
            continue
        selected = []
        for source in pack.feeds:
            if source.id not in SOURCES:
                continue
            if source.kind == "edgar" and not contact:
                plan.gap(source.id, "SEC 公平访问需要 STOCKINSIGHT_SEC_CONTACT。")
                continue
            plan.sources[source.id] = source
            selected.append(source.id)
        plan.packs.append(dict(id=pack.id, label=pack.label, reasons=reasons, sources=selected))
        for detail in pack.limitations:
            plan.gap(pack.id, detail)
    supported_regions = {r for pack in PACKS for r in pack.regions}
    for region in sorted((regions | listings_by_region.keys()) - supported_regions):
        plan.gap("region:" + region, f"{region} 尚无本地市场信源包。")
    mapped = {tag for pack in PACKS for tag in pack.interests}
    for tag in sorted(interests.keys() - mapped):
        plan.gap("topic:" + interests[tag], "尚无专用信源包；已启用的综合新闻仍按关注词筛选。")

    market = next((p for p in plan.packs if p["id"] == "us_market"), None)
    optional = market_feeds.configured(listings)
    for source in optional.values():
        if source.symbol or market:
            plan.sources[source.id] = source
    if market:
        market["sources"].extend(s.id for s in optional.values() if not s.symbol)
        if market_feeds.ALPACA.id not in optional:
            plan.gap("alpaca", "可选的 Alpaca 新闻与 IEX 成交未配置。")
        if market_feeds.FINNHUB.id not in optional:
            plan.gap("finnhub_general", "可选的 Finnhub 新闻未配置。")
    for row in listings:
        ticker = row.get("ticker") or row["id"]
        if row.get("resolution_status") == "issuer_matched":
            plan.gap("listing:" + row["id"], f"{ticker} 已核实发行人，证券类别待核，暂不匹配成交与停牌。")
        if row.get("cik") and not row.get("identity_conflict"):
            source = source_for_issuer(row["cik"])
            if contact:
                plan.sources[source.id] = source
            else:
                plan.gap(source.id, f"{ticker} 的 SEC 披露需要 STOCKINSIGHT_SEC_CONTACT。")
        elif row.get("security_type") != "ETF":
            plan.gap("listing:" + row["id"], f"{ticker} 尚无已核实的发行人披露源。")
        plan.packs.append(dict(id="listing:" + row["id"], label=ticker, reasons=["已接受的 Watchlist 成员"],
                               sources=issuer_source_ids(row, plan.sources)))
    for issuer in review_issuers:
        source = source_for_issuer(issuer)
        if contact:
            plan.sources[source.id] = source
        else:
            plan.gap(source.id, "定期申报复查需要配置 SEC 访问联系方式。")
        plan.packs.append(dict(id="review:" + issuer, label="申报复查 · " + issuer,
                               reasons=["已确认的研究复查条件"], sources=[source.id] if contact else []))
    return plan
