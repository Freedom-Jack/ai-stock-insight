"""A human-readable export of the same private calculation served through MCP."""

def displayed_loss(value, capital, percent):
    """Round in the reader's units, including a neutral sign at displayed zero."""
    value = round(100 * value / capital, 3) if percent else round(value, 2)
    return value if value else 0.0


def format_loss(value, currency, capital, percent, signed=False):
    if value is None:
        return "Unavailable"
    value = displayed_loss(value, capital, percent)
    sign = "−" if value < 0 else "+" if signed and value > 0 else ""
    if percent:
        return f"{sign}{abs(value):,.3f}%"
    prefix = "$" if currency == "USD" else currency + " "
    return f"{sign}{prefix}{abs(value):,.2f}"


def fmt(value, digits=2):
    return "—" if value is None else f"{round(value,digits) or 0:,.{digits}f}"


def pct(value):
    return "—" if value is None else f"{value:.2%}"


def markdown(packet, result):
    capital = result["capital"]
    weight_only = result["unit"] == "weight"
    amount = pct if weight_only else fmt
    unit = "组合权重" if weight_only else result["currency"]
    kind = "等权观察名单" if result["kind"] == "equal_weight_watchlist" else "持仓快照"
    scenario = result["scenario"]
    evidence = result.get("relationships", [])
    lines = [f"# {kind}风险分析", "", f"估值截止 {result['as_of']}。共 {result['position_count']} 项，"
             f"合计 {amount(capital)} {unit}。", "", f"仓位来源为 {result['position_source']}。"
             f" 行情口径为 {result['return_basis']}。"]
    if result["kind"] == "equal_weight_watchlist":
        lines += ["", f"每项分配 {pct(1 / result['position_count'])}。名单读取于 {packet.get('membership_as_of', '未记录')}。"
                  "这份报告将该名单和假设权重应用到过去的行情，衡量风险敞口。"]
    manifest = packet.get("acquisition", {}).get("market_archive")
    if manifest:
        lines += ["", f"市场档案于 {manifest['retrieved_at']} 下载，版本为 `{manifest['revision']}`。"
                  f" [行情档案]({manifest['data_url']}) · [上市代码目录]({manifest['directory_url']})"]
    lines += ["", "## 情景比较", ""]
    if scenario["kind"] == "historical_worst":
        lines += [f"按 {scenario['benchmark']} 日收益从低到高选样。各方案都把同一份起始市值独立应用到每一天。"
                  "正损失表示亏损，正增量表示方案扩大亏损。现金收益、费用和滑点按零计算。", ""]
        base = result["baseline"]
        if base is None:
            lines += ["基准缺少以下日期的日收益，无法选出完整窗口的最差日。", "", "、".join(result["benchmark_missing"])]
        else:
            lines += [f"样本含 {len(result['selected_dates'])} 个交易日。", "",
                      f"| 方案 | 完整平均损失（{unit}） | 已覆盖部分损失（{unit}） | 已覆盖权重 | 增量损失（{unit}） |",
                      "|---|---:|---:|---:|---:|"]
            for name, row, delta in [("原组合", base, 0)] + [
                (a["name"], a["after"], a["incremental"]["loss"]) for a in result["alternatives"]]:
                lines.append(f"| {name} | {amount(row['loss'])} | {amount(row['covered_loss'])} |"
                             f" {pct(row['covered_amount'] / capital)} | {amount(delta)} |")
            lines += ["", "完整指标缺失时，已覆盖部分保留原始仓位金额。增量只需要交易涉及证券在同一组日期的行情。",
                      "", "### 对样本平均损失贡献最大的持仓", "",
                      "| 证券 | 平均损失贡献 | 占模型资本 |", "|---|---:|---:|"]
            for s, v in sorted(base["contributions"].items(), key=lambda item: -item[1])[:10]:
                lines.append(f"| {s} | {amount(v)} | {pct(v / capital)} |")
            lines += ["", "### 样本交易日", "", "、".join(
                f"{d} ({pct(result['benchmark_returns'][d])})" for d in result["selected_dates"])]
        for risk in result["risk"]:
            lines += ["", f"## {risk['sessions']} 日风险", "",
                      f"{risk['first']} 至 {risk['last']}。连续收益完整的 {len(risk['covered_symbols'])} 项占模型资金 "
                      f"{pct(risk['covered_fraction'])}。按这部分自身资金计算，年化波动率为 "
                      f"{pct(risk.get('covered_annualized_volatility'))}，对 {scenario['benchmark']} 的 beta 为 "
                      f"{fmt(risk.get('covered_benchmark_beta'))}。整份模型的年化波动率为 {pct(risk.get('annualized_volatility'))}。"]
            if risk.get("focus_pairs"):
                lines += ["", f"| 证券组合 | 日收益 Pearson 相关系数 | 扣除 {scenario['benchmark']} 线性影响后的相关系数 |",
                          "|---|---:|---:|"]
                for pair in risk["focus_pairs"]:
                    lines.append(f"| {pair['a']} / {pair['b']} | {fmt(pair['pearson'], 3)} | "
                                 f"{fmt(pair.get('benchmark_residual_pearson'), 3)} |")
            if risk.get("strongest_pairs"):
                lines += ["", "相关性最高的五对持仓为 " + "、".join(
                    f"{p['a']}/{p['b']} ({fmt(p['pearson'], 3)})" for p in risk["strongest_pairs"][:5]) + "。"]
            basket = risk.get("focus_basket")
            if basket:
                lines += ["", f"按模型中原有的相对权重，{' / '.join(basket['symbols'])} 合计 {amount(basket['amount'])} {unit}。"
                          f"该组年化波动率为 {pct(basket['annualized_volatility'])}，基准为 {pct(basket['benchmark_volatility'])}，"
                          f"两者的日收益相关系数为 {fmt(basket['benchmark_correlation'], 3)}，"
                          f"年化跟踪误差为 {pct(basket['annualized_tracking_error'])}。"]
            shares = sorted(risk.get("variance_shares", {}).items(), key=lambda item: -item[1])
            if shares:
                lines += ["", "对已覆盖部分方差贡献最大的五项为 " + "、".join(f"{s} ({pct(v)})" for s, v in shares[:5]) +
                          "。方差份额按各仓位与组合日收益的协方差计算。"]
            if risk["excluded"]:
                lines += ["", "此窗口连续收益有缺口的仓位为 " + "、".join(risk["excluded"]) + "。"]
    else:
        lines += [f"冲击期限为 {scenario['horizon']}。假设或来源为 {scenario['assumption']}。", "",
                  f"| 方案 | 损失区间（{unit}） | 增量损失区间（{unit}） | 缺少冲击值的持仓 |", "|---|---:|---:|---|"]
        def interval(value):
            return "—" if value is None else " 至 ".join(map(amount, value))
        for name, row, delta in [("原组合", result["baseline"], [0, 0])] + [
            (a["name"], a["after"], a["incremental"]["loss_range"]) for a in result["alternatives"]]:
            lines.append(f"| {name} | {interval(row['loss_range'])} | {interval(delta)} | {', '.join(row['missing'])} |")
    lines += ["", "## 业务关系", ""]
    if evidence:
        for r in evidence:
            lines.append(f"- {r['symbol']} · {r['relation']} · {r['entity']} · 审核于 {r['approved_at']}。"
                         f" [证据]({r['source_url']})")
    else:
        lines += ["这份快照没有关联到经审核的业务关系。价格联动可作为调查线索。供货依赖、持股比例及 ETF 底层权重需要对应日期的披露。"]
    if result.get("source_notes"):
        lines += ["", "### 本次分析附带的披露", ""]
        for note in result["source_notes"]:
            lines.append(f"- {note['published']} · {' / '.join(note['symbols'])}。{note['observation']} [原文]({note['url']})")
    lines += ["", "## 每项持仓与行情覆盖", "", "| 标的 | 名单 | 模型权重 | 有价交易日 | 首日 | 末日 | 行情身份或缺口 |",
              "|---|---|---:|---:|---|---|---|"]
    for s, v in sorted(packet["positions"].items()):
        prices = sorted(packet["series"].get(s, {}))
        meta = packet.get("sources", {}).get(s, {})
        membership = ", ".join(m["name"] for m in packet.get("memberships", {}).get(s, []))
        description = ("报告币种现金，回放日收益为零" if s == "CASH" else
                       meta.get("gap") or meta.get("name") or meta.get("exchange_mic") or "")
        lines.append(f"| {s} | {membership} | {pct(v / capital)} | {len(prices)} | {prices[0] if prices else '—'} |"
                     f" {prices[-1] if prices else '—'} | {description.replace('|', '/')} |")
    lines += ["", f"方法版本 `{result['method']}`。冻结快照 `{result['snapshot_ref']}`。"
              f" 计算回执 `{result['report_ref']}`。", ""]
    return "\n".join(lines)
