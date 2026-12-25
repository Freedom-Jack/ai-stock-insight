import unittest
from datetime import date
from decimal import Decimal

from stockinsight import event_studies as events


def example():
    calendar = events._sessions(date(2025,4,17),date(2025,4,20))
    days = list(calendar)
    expected = days[days.index("2025-04-17"):][:12]
    event = dict(ticker="NVDA",day=expected[0],date=expected[0],accepted_at="2025-04-17T20:10:00.000000Z",
        estimate=dict(day="2025-04-10",url="https://www.zacks.com/stock/news/123/preview",quote="expected $2.00",value="2.00"),
        actual=dict(day=expected[0],url="https://www.zacks.com/stock/news/124/result",quote="reported $2.01",value="2.01"))
    prices = {t:{d:dict(open="100",close="100",dividends="0") for d in expected} for t in ["NVDA","SPY"]}
    prices["NVDA"][expected[1]].update(close="90",open="71")
    prices["NVDA"][expected[2]].update(open="100",dividends="10")
    prices["NVDA"][expected[4]].update(open="80",dividends="2")
    return event,days,calendar,prices,calendar[expected[-1]]


class EventStudy(unittest.TestCase):
    def test_entry_after_reaction_and_holiday_and_ex_dates(self):
        value = events._observation(*example())
        self.assertEqual([value[k] for k in ("reaction","early","late","exit")],
                         ["2025-04-21","2025-04-22","2025-04-24","2025-05-05"])
        self.assertEqual(value["reaction_pct"],"-10.0000")
        self.assertEqual(value["early_pct"],events._pct(Decimal("1.02")*999/1001-1))
        self.assertEqual(value["late_pct"],events._pct(Decimal("1.25")*999/1001-1))
        self.assertEqual(value["relative_pp"],value["advantage_pp"])
        self.assertEqual(events._summary([value])["late_positive"],1)

    def test_missing_and_negative_outcomes_are_retained(self):
        row,days,cal,prices,cutoff = example()
        def outcome(row=row,cutoff=cutoff):
            return events._observation(row,days,cal,prices,cutoff)["status"]
        self.assertEqual(outcome(cutoff=cal["2025-04-30"]),"not_mature")
        self.assertEqual(outcome(dict(row,accepted_at=cal[row["day"]])),"not_after_close")
        self.assertEqual(outcome({k:v for k,v in row.items() if k!="estimate"}),"eps_gap")
        self.assertEqual(outcome(dict(row,actual=dict(row["actual"],value="1.00",quote="reported $1.00"))),"not_beat")
        prices["NVDA"]["2025-04-21"]["close"]="100"
        self.assertEqual(outcome(),"not_down")
        del prices["SPY"]["2025-04-24"]
        self.assertEqual(outcome(),"price_gap")

    def test_pre_release_and_quote_boundaries(self):
        row = example()[0]
        for change in (dict(day=row["day"]),dict(quote="reported $2.001"),dict(quote="reported -$2.00"),
                       dict(url="https://www.zacks.com.foo/stock/news/1/some")):
            with self.assertRaises(ValueError):
                events.Event.model_validate({k:row[k] for k in ("ticker","date","actual")}|dict(estimate=row["estimate"]|change))

    def test_aggregate_before_rounding_and_quarter_resampling(self):
        values = []
        for i in range(4):
            n = Decimal("-0.04000045" if i==3 else "0.01000049")
            values.append(dict(day=f"2025-{1+3*i:02}-01",_exact=(0,n,n,n)))
        self.assertEqual(events._summary(values)["mean_pp"],"-0.2500")
        ranges = events._uncertainty(values)
        self.assertEqual((ranges["quarters"],ranges["draws"]),(4,256))
        self.assertLess(Decimal(ranges["range_pp"][0]),0)
        self.assertGreater(Decimal(ranges["range_pp"][1]),0)
