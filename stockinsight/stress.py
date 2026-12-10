"""Normalized, hypothetical cash and collateral paths; no private positions or market quotes."""

from decimal import Decimal as D

from pydantic import BaseModel, ConfigDict, Field, model_validator


METHOD = "cash-margin-put/v1"
CAPABILITY = dict(origin=METHOD, scope="public", provider="local", transport="in_process",
                  coverage="Normalized single-underlying paths with expiry cash settlement and daily maintenance tests.",
                  guarantees=["deterministic_scenario"], cost="No external requests.",
                  limitations="Hypothetical inputs only; no option quotes, broker rules or historical returns.")


class StressInputs(BaseModel):
    """All rates are whole percentages. Each price step is one day. Initial capital and spot are 100."""

    model_config = ConfigDict(strict=True, extra="forbid")
    decline_pct: int = Field(ge=1, le=99)
    gross_exposure_pct: int = Field(ge=101, le=300)
    reduced_exposure_pct: int = Field(ge=100, le=200)
    cash_reserve_pct: int = Field(ge=1, le=100)
    maintenance_pct: int = Field(ge=1, le=99)
    annual_interest_pct: int = Field(ge=0, le=100)
    put_strike: int = Field(ge=1, le=100)
    put_premium: int = Field(ge=1, le=99)
    expiry_day: int = Field(ge=1, le=4)

    @model_validator(mode="after")
    def check_opening(self):
        if self.reduced_exposure_pct >= self.gross_exposure_pct:
            raise ValueError("Reduced exposure must be below the initial gross exposure.")
        if self.gross_exposure_pct * (self.maintenance_pct + self.put_premium) > 10000:
            raise ValueError("The hedged position starts below the assumed maintenance requirement.")
        return self


def _amount(value):
    return format(value.quantize(D("0.0001")), "f")


def _path(prices, exposure, insured, spec):
    units = D(exposure) / 100
    premium = units * spec.put_premium if insured else D(0)
    cash = 100 - units * prices[0] - premium
    daily_rate = D(spec.annual_interest_pct) / 36500
    history = []
    breach = None
    for day, spot in enumerate(prices):
        if day and cash < 0:
            cash *= 1 + daily_rate
        if insured and day == spec.expiry_day:
            cash += units * max(0, spec.put_strike - spot)
        stock = units * spot
        equity = stock + cash
        requirement = stock * spec.maintenance_pct / 100 if cash < 0 else D(0)
        shortfall = max(D(0), requirement - equity)
        history.append(dict(day=day, spot=_amount(spot), cash_less_debt=_amount(cash),
                            collateral_surplus=_amount(equity - requirement), shortfall=_amount(shortfall),
                            put_status=("none" if not insured else "live" if day < spec.expiry_day
                                        else "settled" if day == spec.expiry_day else "expired")))
        if shortfall:
            breach = day
            break
    return dict(initial_exposure=exposure, premium=_amount(premium), days=history, first_shortfall_day=breach,
                terminal_equity=_amount(equity) if breach is None else None)


def calculate(spec):
    start, drop = D(100), D(spec.decline_pct)
    low = start - drop
    paths = dict(gradual=[start - drop * i / 4 for i in range(5)], gap=[start, low, low, low, low],
                 recovery=[start, low, start - drop / 2, start, start + drop / 4])
    strategies = (("leveraged", spec.gross_exposure_pct), ("reduced", spec.reduced_exposure_pct),
                  ("cash", 100 - spec.cash_reserve_pct), ("protective_put", spec.gross_exposure_pct))
    return dict(method=METHOD, capital=100, currency="USD",
                paths={name:{strategy:_path(prices, exposure, strategy == "protective_put", spec)
                             for strategy, exposure in strategies} for name, prices in paths.items()},
                limitations=["假设价格和保费。缺历史可成交报价、逐账户保证金规则及盘中路径。",
                             "每日收盘检查。到期日先现金结算再检查保证金；此前看跌期权无抵押价值。",
                             "借款按实际日数/365逐日计息；现金无息，忽略税费、分红及交易摩擦。",
                             "首次资金缺口即停止；后续成交与期末损益未知。"])
