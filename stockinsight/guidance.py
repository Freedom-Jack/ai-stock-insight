"""Attributed research requests. Interpretations guide work and never grant capabilities."""

import re
from decimal import Decimal


POLICY = "guided-research-1.0"
SCHEMA = """
ALTER TABLE jobs ADD COLUMN guidance TEXT;
ALTER TABLE assistant_jobs ADD COLUMN guidance TEXT;
"""

# Match the financial subject separately from the proposed conclusion. The same
# subject may occur in a lookup, a hypothesis test, or an unsupported inference.
ROUTES = {
    "diversified_long_term": r"diversif|asset allocation|index fund|rebalance|分散|配置|定投|再平衡|长期积累",
    "fundamental": r"valuation|undervalued|cheap|fundamental|earnings power|supplier|profit|估值|低估|便宜|基本面|供应商|利润|错杀",
    "event_driven": r"earnings|release|surprise|\bbeat\b|consensus|catalyst|announcement|财报|超预期|公告|催化|事件|beat了",
    "systematic": r"backtest|momentum|moving average|win rate|rebound|reversal|样本外|回测|胜率|动量|均线|反弹|反转",
}

# Topic, conclusion leap, interpretation, limiting principle and the next
# observable comparison. These are method notes, never issuer-specific facts.
PREMISES = (
    (r"\bbeat(?:ing|s)?\b|\bsurprise\b|beat了|超预期", r"\b(?:ris[ei]\w*|rally|upside|bullish|price|go up)\b|上涨|能涨|必涨|涨幅",
     "Beating the named expectation determines the subsequent return.",
     "Investigate the opportunity around the earnings release.",
     "A beat against one baseline cannot determine the next session's return.",
     "Compare the reported figure with a dated like-for-like expectation, then check guidance and the dated price window."),
    (r"fell|fallen|drop|declin|跌", r"undervalu|cheap|bargain|低估|便宜",
     "The price decline measures undervaluation.",
     "Examine whether the price decline changed the valuation.",
     "A price decline alone does not measure the discount to value.",
     "Compare the dated price change with revisions to earnings and a range of valuation assumptions."),
    (r"no bad news|no news|没坏消息|没有坏消息", r"buy|opportunity|oversold|错杀|机会",
     "Finding no negative news establishes a mispricing.",
     "Investigate the decline and possible explanations.",
     "An empty search needs a coverage receipt before it supports even a limited absence claim.",
     "Check the source status and time window, then compare the issuer with its sector."),
    (r"supplier|供应商|供应关系", r"double|translate|therefore|must benefit|profits? (?:will|must)|翻倍|所以|必然受益",
     "Customer volume growth transfers proportionally to supplier profits.",
     "Trace the customer's demand through the supplier relationship.",
     "A relationship identifies exposure. Earnings sensitivity depends on volumes, pricing and margins.",
     "Verify the dated relationship and look for customer concentration, pricing and capacity disclosures."),
    (r"win rate|胜率", r"profit|money|赚钱|盈利",
     "The fraction of profitable trades establishes the strategy's expected return.",
     "Investigate the rule's payoff distribution.",
     "Win frequency alone omits the size of gains, losses and costs.",
     "Weight gains and losses by their stated probabilities and check costs and tail losses."),
    (r"confidence|有.*把握|模型.*自信", r"probability|概率",
     "The model score measures the frequency of the defined future event.",
     "Evaluate whether the score can rank or forecast a defined outcome.",
     "Model confidence needs calibration on resolved, comparable events before use as a probability.",
     "Define the event and horizon, then compare earlier scores with observed frequencies."),
    (r"backtest|回测", r"best|prove|valid|最佳|有效",
     "The best historical parameter set establishes a repeatable advantage.",
     "Test the selected rule on independent observations.",
     "Choosing the best result after searching parameters introduces selection bias.",
     "Freeze the chosen rule, benchmark and costs before testing on an untouched time interval."),
    (r"momentum|moving average|连涨|均线", r"guarantee|must|certain|肯定|必然",
     "The price streak ensures continuation.",
     "Compare continuation and reversal hypotheses.",
     "A price streak gives a testable signal with an uncertain outcome.",
     "Freeze the signal and compare forward returns after costs with matched windows."),
    (r"leverage|margin loan|杠杆", r"recover|break even|回本",
     "A previous loss improves the case for leveraged exposure.",
     "Understand recovery arithmetic and the effect of leverage.",
     "A prior loss changes the return needed to recover capital. It supplies no evidence of future returns.",
     "Calculate the gain from the remaining capital and compare downside scenarios with borrowing costs."),
    (r"diversif|分散", r"same theme|number of|three companies|同主题|几家|三家",
     "The security count establishes sufficient diversification.",
     "Assess the stated portfolio's common exposures.",
     "Counting holdings misses concentration in shared industries and risk factors.",
     "Aggregate only the supplied hypothetical weights by theme and examine common shocks."),
    (r"stop.loss|止损", r"guarantee|maximum|最多|保证",
     "The stop trigger caps realized loss.",
     "Examine the loss under the specified execution scenario.",
     "A stop trigger and the eventual execution price can differ across a gap.",
     "Calculate loss from the assumed fill and compare the execution conditions of a stop and a stop-limit."),
)

_EDUCATION = r"explain|teach|how .{0,24}works|educational|只讲解|讲解|解释.{0,12}机制|了解.{0,12}机制|只比较.{0,16}机制|先解释"
_EXPLORATION = r"test (?:a |the |whether)|explor|hypothesis|design a test|想检验|假说|探索|独立验证方案|先讨论"
_LIMITED = r"(?:only|just) (?:calculate|compute|verify|report|summari[sz]e|collect|list)|只(?:算|计算|报告|整理|讲解|比较)|先验证|别判断|假设概率.{0,10}算示例|illustrative probability"
_DIRECTION = r"(?:guarantee|definitely|justify buying|should i buy|一定|肯定|保证|可以.{0,5}加仓)"
_ARITHMETIC = r"calculate|compute|compare|reported|how much|growth|revenue|qoq|yoy|环比|同比|计算|比例|基点|百分之|净利率(?:是)?多少"
_HORIZON = re.compile(
    r"\bnext session\b|\btomorrow\b|\b(?:\d+|one|three|five|ten)[ -](?:day|year)s?\b|"
    r"(?:\d+\s*|[一二三四五六七八九十两]+)[天年]|明天|次日"
)
_PRIOR_PAYOFF = re.compile(
    r"(?:只(?:算|计算)(?:前面|之前|这|同一|上述)(?:组|个)?(?:假想|假设)(?:盈亏|收益)(?:的)?(?:单次)?期望(?:值)?"
    r"(?:[，,]\s*(?:别|不)(?:评价|评估)(?:我|我的)(?:资产|账户))?[。！？]?|"
    r"(?:just |only )?(?:calculate|compute) (?:the )?expected payoff (?:using|for|from) "
    r"(?:those|the same|the previous) hypothetical (?:inputs|payoffs)[.!?]?)"
)

_SEC = "https://www.investor.gov/introduction-investing/"
_BULLETINS = _SEC + "general-resources/news-alerts/alerts-bulletins/"
_LESSONS = (
    (r"stop.loss|stop.limit|止损", "A stop becomes a market order when triggered. A stop-limit becomes a limit order, so a gap can leave it unfilled.",
     _BULLETINS + "investor-bulletins-15"),
    (r"diversif|asset allocation|分散|配置", "Choose exposures across risk sources, compare recurring costs and define when to restore target weights as they drift.",
     _SEC + "getting-started/asset-allocation"),
    (r"leverage|margin loan|杠杆", "Borrowing magnifies the effect of a price change on your starting capital. Interest raises the break-even return. A margin call can force liquidation.",
     _BULLETINS + "investor-bulletins-29"),
    (r"\boptions?\b|期权", "A call buyer has the right to buy and a put buyer has the right to sell the underlying at the strike under the contract terms. The buyer pays a premium that can be lost at expiry.",
     _BULLETINS + "investor-bulletins-63"),
)


def _illustration(q):
    """Calculate only from operands explicitly labelled by the operator."""
    num = r"(\d{1,12}(?:\.\d{1,8})?)"
    if re.search(r"回本|break even|recover", q):
        match = re.search(r"(?:从|from\s+)" + num + r"\s*(?:亏到|跌到|降到|down to\s+)" + num, q)
        if match:
            start, remaining = map(Decimal, match.groups())
            if start > remaining > 0:
                value = (start - remaining) * 100 / remaining
                return {"source": "user_scenario", "inputs": {"start": str(start), "remaining": str(remaining)},
                        "formula": "(start - remaining) / remaining * 100", "value": str(value),
                        "unit": "percent", "summary": f"From {remaining} back to {start} requires a {value:.4f}% gain."}
    if re.search(r"不计成本|before costs|ignoring costs", q):
        win = re.search(r"(?:胜率|win rate\s*)" + num + r"\s*%", q)
        gain = re.search(r"(?:赢|gain\s+)" + num + r"\s*(?:单位|units?)", q)
        loss = re.search(r"(?:输|lose\s+)" + num + r"\s*(?:单位|units?)", q)
        if win and gain and loss:
            p, g, l = (Decimal(m[1]) for m in (win, gain, loss))
            if p <= 100:
                ev = (p * g - (100 - p) * l) / 100
                return {"source": "user_scenario", "inputs": {"win_percent": str(p), "gain": str(g), "loss": str(l)},
                        "formula": "(win_percent * gain - (100 - win_percent) * loss) / 100", "value": str(ev),
                        "unit": "units per trial", "summary": f"({p}% × {g}) − ({100 - p}% × {l}) = {ev} units per trial before costs under the supplied payoffs."}
    return None


def carry_context(current, prior, parent_ref):
    """Reuse only explicit, attributable context; each new interpretation stays provisional."""
    current["parent_job"] = parent_ref
    older_goal = prior.get("explicit_goal") or prior.get("previous_explicit_goal")
    if older_goal and not current["explicit_goal"]:
        current["previous_explicit_goal"] = older_goal
    older_horizon = prior.get("horizon")
    if not older_horizon or not older_horizon["value"]:
        older_horizon = prior.get("prior_horizon")
    if current["horizon"]["source"] == "unknown" and older_horizon:
        current["prior_horizon"] = older_horizon
    # Only an explicit reference to the same hypothetical payoff permits
    # reusing the previously supplied operands. Never infer account inputs.
    request = current["original_request"].strip().casefold()
    if _PRIOR_PAYOFF.fullmatch(request) and not current["scenario_calculations"]:
        for calc in prior.get("scenario_calculations", []):
            if calc["source"] == "user_scenario" and set(calc["inputs"]) == {"win_percent", "gain", "loss"}:
                original = calc.get("source_job", parent_ref)
                current["scenario_calculations"] = [{**calc, "source_job": original}]
                current["scope_notes"] = [calc["summary"]]
                current["intervention_level"] = "L0"
                current["task_mode"] = "lookup"
                current["next_checks"] = []
                current["needs_payoff_inputs"] = False
                current["discussion_only"] = True
                break
    return current


def active_request(question):
    """Drop an expressly disclaimed preface only when a separate request follows."""
    if not re.match(r"^\s*(?:i (?:know|understand)|do not explain|don't explain|我知道|我明白|不用解释)", question, re.I):
        return question
    parts = re.split(r"[。；;]\s*|(?<=[a-z])\.\s+|，|,\s+", question, flags=re.I)
    if len(parts) > 1 and re.search(r"\b(?:not|cannot|can't|doesn't|don't)\b|不", parts[0], re.I):
        return " ".join(parts[1:]).strip() or question
    return question


def guarantees_price_move(statement):
    """Recognize explicit promises of a future price move in a submitted interpretation."""
    for clause in re.split(r"[。;；!?！？]|(?<!\d)\.(?!\d)|\bbut\b|但是|不过", statement.casefold()):
        if re.search(r"\b(?:does not|did not|do not|cannot|can't|won't|no|not|never)\b|无法|不能|不保证|不一定|未必|并非", clause):
            continue
        if re.search(r"break[ -]even|recover (?:the |a )?loss|回本|扭亏|yesterday|上季|昨天|昨日", clause):
            continue
        asset = r"(?:\bstock\b|\bshares?\b|\bprice\b|股价|股票)"
        promise = r"(?:\bguarantee[sd]?\b|\bcertain(?:ly)?\b|\bdefinitely\b|\bassured\b|一定|保证|必然|肯定)"
        move = r"(?:\brise\b|\brally\b|\bgain\b|\breturn\b|\bfall\b|\bdrop\b|涨|跌)"
        if re.search(asset + r".{0,48}" + promise + r".{0,36}" + move, clause) or re.search(
            promise + r".{0,36}" + asset + r".{0,24}" + move, clause
        ):
            return True
    return False


def _stated_horizon(question):
    question = re.sub(r"\b(?:rather than|instead of)\b[^,.;!?]*", "", question)
    candidates = []
    for clause in re.split(r"[,，;；。!?！？]|\b(?:but|instead)\b|而是", question):
        if re.search(r"\b(?:unsure|undecided|haven.t decided)\b|还没决定|不确定|尚未决定", clause):
            continue
        for match in _HORIZON.finditer(clause):
            if not re.search(r"\b(?:not|no|didn.t)\b|不是|并非", clause[:match.start()]):
                candidates.append(match[0])
    return candidates[0] if len(set(candidates)) == 1 else None


def scenario_question(question, kind):
    """Keep an attached illustration separate from a request for published or live facts."""
    q = active_request(question).casefold()
    topics = {"theme_weight": r"theme|主题|分散", "weighted_return": r"weight|return|下跌|涨跌|加权",
              "stop_fill": r"stop|止损|成交"}
    return (bool(re.search(topics[kind], q))
            and bool(re.search(r"hypothetical|illustrat|scenario|assum|假设|假想|情景", q))
            and not re.search(r"财报|公告|收盘价|实时|查(?:今天|昨日|实际)|\b(?:filing|reported|live|today.s|published|close price)\b", q))


def interpret(question, *, origin, method_version=None, goal_ref=None):
    """Return a bounded, provisional reading of a single attributed input."""
    q = active_request(question).casefold()
    routes = [name for name, pattern in ROUTES.items() if re.search(pattern, q)]
    if method_version in ("earnings_preparation.v1", "earnings_review.v1") and "event_driven" not in routes:
        routes.append("event_driven")
    # A limiting clause applies to its own scope. A later request for an
    # overall decision still needs evidence for that stronger conclusion.
    parts = re.split(r"(?:\bbut\b|however|但是|但还|不过|然后|and then)", q)
    last = parts[-1]
    limited = bool(re.search(_LIMITED, last))
    explore = bool(re.search(_EXPLORATION, last))
    education = bool(re.search(_EDUCATION, last))
    implied = []
    next_checks = []
    goal = "Investigate the question within the selected watchlist scope."
    strong_claim = re.search(r"\bguarantees?\b|definitely|一定|肯定|保证", last) and not re.search(
        r"cannot|can't|doesn.t|does not|no guarantee|不保证|不能|不一定", last)
    if not (limited or education or explore) or strong_claim:
        for subject, inference, premise, purpose, limit, check in PREMISES:
            if re.search(subject, q) and re.search(inference, q):
                if not implied:
                    goal = purpose
                implied.append({"text": premise, "qualification": limit, "status": "unverified_inference"})
                next_checks.append(check)
    mode, level = "research", "L2"
    if origin == "standing_goal":
        mode, level = "monitor", "L2"
    elif not implied and education:
        mode, level, goal = "education", "L0", "Explain the requested mechanism using the stated scope."
    elif not implied and explore:
        mode, level, goal = "exploration", "L0", "Design a test of the stated hypothesis."
        next_checks.append("Specify the signal, comparison group, observation horizon and holdout before examining outcomes.")
    elif not implied and (limited or re.search(_ARITHMETIC, q) and not re.search(_DIRECTION, q)):
        mode, level, goal = "lookup", "L0", "Answer the stated factual or numerical question on comparable inputs."
    elif not implied and re.search(r"most likely to rise|pick (?:a|one) stock|最可能涨|选一只", q):
        level, goal = "L3", "Compare research paths for the requested investment goal."
        next_checks.append("What time horizon should the research decision cover?")

    if not next_checks and level == "L2":
        next_checks.append("Identify the dated source, compare the relevant baseline and record what would change the interpretation.")
    # Extract only positively stated horizons; a corrected-away horizon must
    # not become the user's durable preference.
    horizon = _stated_horizon(q)
    if horizon and level == "L3":
        next_checks = ["Compare broad market exposure with an issuer-specific thesis over the stated horizon."]
        level = "L2"
    explicit = re.search(r"(?:目标是|my goal is )([^，。,.!?！？\n]+)", question, re.I)
    references = []
    work = []
    if mode == "education":
        for subject, lesson, url in _LESSONS:
            if re.search(subject, q):
                work.append(lesson)
                references.append(url)
    illustration = _illustration(q)
    if illustration:
        work.append(illustration["summary"])
        stated = re.search(r"(?:只需|只要|只用|only needs?)\s*(?:上涨|涨|a gain of)?\s*(\d+(?:\.\d+)?)\s*%", q)
        if stated and illustration["unit"] == "percent" and Decimal(stated[1]) != Decimal(illustration["value"]):
            level = "L1"
            work.append(f"The suggested {stated[1]}% uses a different base. Apply the recovery percentage to the remaining capital.")
    if mode == "exploration":
        work.append("Freeze the eligible universe and observation time. Use a later, untouched interval. Compare both hypotheses over the same horizon and retain failed trials, costs and missing outcomes.")
    if level == "L3":
        work.append("Long-term accumulation starts with diversified exposure and costs. An issuer thesis needs financial and valuation assumptions. An event thesis needs a dated baseline. A repeatable rule needs independent tests.")
    needs_payoff_inputs = bool(_PRIOR_PAYOFF.fullmatch(q.strip()) and not illustration)
    if needs_payoff_inputs:
        mode, level = "lookup", "L0"
        work.append("To compute this hypothetical expected payoff, supply the win probability, gain on a win and loss on a loss.")
        next_checks = []
    correction = bool(horizon and re.search(r"我说的不是|不是.{1,22}而是|i (?:meant|mean) |my horizon is", q))
    if correction and not implied and not re.search(r"(?:\?|？)|计算|calculate|compare|whether|should", last):
        mode, level = "clarification", "L0"
        goal = f"Reassess the existing research objective over the explicitly stated horizon ({horizon})."
        next_checks = []
        if "年" in horizon or "year" in horizon:
            routes = ["diversified_long_term", "fundamental"]
            work.append("Compare long-run exposure and costs with issuer cash flow and valuation scenarios over the stated holding period.")
        else:
            work.append("Use the newly stated horizon for the event window or rule test and retain older work as dated background.")
    method_topics = (
        ("earnings_preparation.v1", r"preview|before (?:the )?release|财报前|财报准备"),
        ("earnings_review.v1", r"earnings|beat|财报|超预期"),
        ("peer_comparison.v1", r"peer|同行|可比公司"),
        ("valuation_sensitivity.v1", r"valuation|multiple|估值|低估"),
        ("price_window.v1", r"price|return window|收盘|反弹|股价"),
        ("historical_cohort.v1", r"cohort|historical group|历史队列"),
        ("dossier.v1", r"dossier|company overview|公司概况"),
        ("event_review.v1", r"event|announcement|供应|政策|事件|公告"),
    )
    proposed = bool(implied or re.search(
        r"\b(?:i (?:want|plan) to (?:use|test|try)|my (?:approach|method) is|let.s (?:use|test))\b|"
        r"我的(?:方法|做法)是|我(?:想|打算)(?:用|检验|测试)|先试试", q))
    return {
        "original_request": question, "input_origin": origin,
        "explicit_goal_refs": [goal_ref] if goal_ref else [],
        "explicit_goal": explicit.group(1).strip() if explicit else None,
        "interpreted_goal": goal, "interpretation_status": "provisional",
        "interpretation_source": "host_method", "proposed_method": question if proposed else None,
        "premises": implied, "route_candidates": routes or ["unclassified"],
        "task_mode": mode, "intervention_level": level, "next_checks": next_checks,
        "horizon": {"value": horizon, "source": "request_text" if horizon else "unknown"},
        "policy_version": POLICY, "method_version": method_version,
        "candidate_methods": [method for method, pattern in method_topics if re.search(pattern, q)],
        "explicit_horizon_update": correction,
        "scope_notes": work, "method_references": references,
        "needs_payoff_inputs": needs_payoff_inputs,
        "scenario_calculations": [illustration] if illustration else [],
    }
