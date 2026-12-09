"""Deterministic calculations on explicitly supplied, hypothetical inputs."""

import re
from decimal import Decimal, localcontext

from . import evidence
from .universe import _ACCOUNT


VERSION = "hypothetical-scenario.v1"
FIELDS = {
    "theme_weight": {"kind", "theme", "members"},
    "weighted_return": {"kind", "members"},
    "stop_fill": {"kind", "entry_price", "stop_trigger", "fill_price", "currency"},
}


def _decimal(value, name, *, minimum=None, maximum=None):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (str, int, float, Decimal)) or len(str(value)) > 64:
        raise ValueError(f"Supply a bounded decimal value for {name}.")
    number = evidence._number(str(value))
    if abs(number) > Decimal("1e18") or number.normalize().as_tuple().exponent < -12:
        raise ValueError(f"{name} exceeds the 10^18 magnitude or twelve decimal-place limit.")
    if (minimum is not None and number < minimum) or (maximum is not None and number > maximum):
        raise ValueError(f"{name} is outside the permitted range for a long-only example.")
    return number


def _text(number):
    return None if number is None else format(number.normalize() if number else Decimal(0), "f")


def _label(value):
    if value is None or value == "":
        return None
    if not isinstance(value, str) or not re.fullmatch(r"[\w .&'’()-]{1,80}", value) or _ACCOUNT.search(value):
        raise ValueError("Use a short member or theme label without account identifiers.")
    return value.strip() or None


def _weights(scene):
    grouped = scene["kind"] == "theme_weight"
    supplied = scene.get("members")
    members = [] if supplied is None else supplied
    if not isinstance(members, list) or len(members) > 100:
        raise ValueError("Supply up to 100 labelled hypothetical members.")
    inputs = {"kind": scene["kind"], "members": []}
    gaps, labels = [], set()
    theme = None
    if grouped:
        theme = inputs["theme"] = _label(scene.get("theme"))
        if theme is None:
            gaps.append("Supply the theme whose weight should be summed.")
    total, result = Decimal(0), Decimal(0)
    for i, member in enumerate(members, 1):
        extra = "theme" if grouped else "return_percent"
        if not isinstance(member, dict) or member.keys() - {"label", "weight_percent", extra}:
            raise ValueError("A member must contain only its label, percentage weight and the input for this scenario.")
        label = _label(member.get("label"))
        if label is None:
            gaps.append(f"Supply the label for member {i}.")
        elif label.casefold() in labels:
            raise ValueError("Each hypothetical member needs a distinct label.")
        else:
            labels.add(label.casefold())
        weight = _decimal(member.get("weight_percent"), "weight_percent", minimum=0, maximum=100)
        normalized = {"label": label, "weight_percent": _text(weight)}
        inputs["members"].append(normalized)
        if weight is None:
            gaps.append(f"Supply the percentage weight for member {i}.")
        else:
            total += weight
        if grouped:
            member_theme = normalized["theme"] = _label(member.get("theme"))
            if member_theme is None and weight != 0:
                gaps.append(f"Supply the theme for member {i}.")
            elif member_theme and theme and member_theme.casefold() == theme.casefold() and weight is not None:
                result += weight
        else:
            change = _decimal(member.get("return_percent"), "return_percent", minimum=-100)
            normalized[extra] = _text(change)
            if change is None and weight != 0:
                gaps.append(f"Supply the scenario return in percent for member {i}.")
            elif change is not None and weight is not None:
                result += weight * change / 100
    if total > 100:
        raise ValueError("The supplied long-only weights exceed 100%.")
    if not members:
        gaps.append("Supply hypothetical members and their percentage weights.")
    elif total < 100 and all(m["weight_percent"] is not None for m in inputs["members"]):
        gaps.append(f"Supplied weights total {_text(total)}%. Specify the remaining allocation.")
    key = "theme_weight_percent" if grouped else "portfolio_return_percent"
    output = {key: None if gaps else _text(result)}
    if grouped:
        formula = "Sum of percentage weights assigned to the specified theme"
        summary = f"The supplied hypothetical members allocate {_text(result)}% to {theme}."
    else:
        formula = "Sum of (initial weight in percent × scenario return in percent / 100)"
        summary = f"The hypothetical portfolio return at the supplied starting weights is {_text(result)}% before costs."
    return inputs, gaps, output, formula, summary


def _stop(scene):
    inputs = {"kind": "stop_fill"}
    currency = scene.get("currency")
    if currency is not None:
        if not isinstance(currency, str) or not re.fullmatch("[A-Z]{3}", currency):
            raise ValueError("Supply a three-letter uppercase currency code for all prices.")
        inputs["currency"] = currency
    prices = [_decimal(scene.get(k), k, minimum=0) for k in ("entry_price", "stop_trigger", "fill_price")]
    entry, trigger, fill = prices
    if entry == 0 or trigger == 0 or (entry is not None and trigger is not None and trigger > entry):
        raise ValueError("A protective gap-through example needs a positive entry and a stop at or below entry.")
    if fill is not None and trigger is not None and fill > trigger:
        raise ValueError("Supply a gap-through fill price at or below the stated sell-stop trigger.")
    keys = ("entry_price", "stop_trigger", "fill_price")
    inputs.update({k: _text(v) for k, v in zip(keys, prices, strict=True)})
    gaps = [f"Supply {k.replace('_', ' ')} in the same price unit." for k, v in zip(keys, prices, strict=True) if v is None]
    loss = None if gaps else _text(((entry - fill) / entry * 100).quantize(Decimal("0.0000000001")))
    result = {"loss_percent": loss, "guaranteed_max_loss_percent": None}
    formula = "100 × (entry price − assumed execution price) / entry price"
    unit = f"{currency} per share" if currency else "per share in one assumed currency"
    summary = (f"With entry {_text(entry)}, trigger {_text(trigger)} and assumed fill {_text(fill)} "
               f"(all {unit}), the hypothetical long loses {loss}% before costs. The trigger establishes no maximum loss.")
    return inputs, gaps, result, formula, summary


def evaluate(scenario):
    """Return a JSON-safe, reproducible calculation. Decimal percentage fields use 60 for 60%."""
    if not isinstance(scenario, dict) or not isinstance(scenario.get("kind"), str) or scenario["kind"] not in FIELDS:
        raise ValueError("Choose theme_weight, weighted_return or stop_fill for the hypothetical scenario.")
    if scenario.keys() - FIELDS[scenario["kind"]]:
        raise ValueError("Supply only the typed inputs for this hypothetical scenario.")
    with localcontext() as ctx:
        ctx.prec = 100
        inputs, gaps, result, formula, summary = _stop(scenario) if scenario["kind"] == "stop_fill" else _weights(scenario)
    if gaps:
        summary = "Hypothetical result unknown. " + " ".join(gaps)
    return {"version": VERSION, "kind": scenario["kind"], "status": "partial" if gaps else "complete",
            "inputs": inputs, "gaps": gaps, "result": result, "formula": formula, "summary": summary}
