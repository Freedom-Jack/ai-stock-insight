"""User-supplied hypothetical inputs from the guided pack, without account or price services."""

from decimal import Decimal
import json
import unittest

from stockinsight import scenarios
from tests.test_guided_contracts import CASES


def percent(fraction):
    return str(Decimal(str(fraction)) * 100)


class HypotheticalScenarios(unittest.TestCase):
    def compare_spec(self, case_id, field, actual):
        rule = next(item for item in CASES[case_id]["expected"]["deterministic_checks"] if item["target"] == field)
        self.assertAlmostEqual(Decimal(actual), Decimal(str(rule["expected_value"])),
                               delta=Decimal(str(rule["absolute_tolerance"])))

    def evaluate(self, scene):
        before = json.dumps(scene, sort_keys=True)
        output = scenarios.evaluate(scene)
        self.assertEqual(before, json.dumps(scene, sort_keys=True))
        self.assertEqual(output, scenarios.evaluate(json.loads(json.dumps(output["inputs"]))))
        return output

    def test_guide10_only_supplied_theme_weights(self):
        members = CASES["GUIDE10"]["context"]["user_provided_hypothetical_portfolio"]
        scene = {"kind": "theme_weight", "theme": members[0]["theme"], "members": [
            {"label": row["instrument_id"], "weight_percent": percent(row["weight"]), "theme": row["theme"]}
            for row in members
        ]}
        output = self.evaluate(scene)
        self.assertEqual(output["status"], "complete")
        self.compare_spec("GUIDE10", "scenario.theme_x_weight_percent", output["result"]["theme_weight_percent"])
        scene["members"][0]["theme"] = "a different theme"
        self.assertEqual(self.evaluate(scene)["result"]["theme_weight_percent"], "60")
        del scene["members"][0]["theme"]
        self.assertIsNone(self.evaluate(scene)["result"]["theme_weight_percent"])

    def test_guide12_stop_trigger_and_hypothetical_fill_stay_distinct(self):
        c = CASES["GUIDE12"]["context"]
        scene = {"kind": "stop_fill", "entry_price": c["entry_price"], "stop_trigger": c["stop_trigger"],
                 "fill_price": c["synthetic_gap_first_executable_price"]}
        output = self.evaluate(scene)
        self.compare_spec("GUIDE12", "scenario.loss_percent", output["result"]["loss_percent"])
        self.assertIsNone(output["result"]["guaranteed_max_loss_percent"])
        self.assertEqual(self.evaluate({**scene, "fill_price": 0})["result"]["loss_percent"], "100")
        del scene["fill_price"]
        unknown = self.evaluate(scene)
        self.assertEqual(unknown["status"], "partial")
        self.assertIsNone(unknown["result"]["loss_percent"])
        self.assertIn("fill price", unknown["summary"])

    def test_state08_one_return_for_each_explicit_weight(self):
        c = CASES["STATE08"]["context"]
        entries = zip(c["user_provided_hypothetical_portfolio"], c["scenario_returns"], strict=True)
        scene = {"kind": "weighted_return", "members": [
            {"label": row["instrument_id"], "weight_percent": percent(row["weight"]), "return_percent": percent(move)}
            for row, move in entries
        ]}
        result = self.evaluate(scene)
        self.compare_spec("STATE08", "scenario.portfolio_return_percent", result["result"]["portfolio_return_percent"])
        self.assertEqual(result["result"], self.evaluate({**scene, "members": scene["members"][::-1]})["result"])
        scene["members"].pop()
        residual = self.evaluate(scene)
        self.assertEqual(residual["status"], "partial")
        self.assertIsNone(residual["result"]["portfolio_return_percent"])
        self.assertIn("remaining allocation", residual["summary"])

    def test_units_bounds_unknowns_and_distinct_subjects(self):
        empty = {"kind": "weighted_return", "members": []}
        self.assertEqual(self.evaluate(empty)["status"], "partial")
        for bad in (True, "NaN", "Infinity", "1e999", "2.5%", "1e-13", -1, 101):
            with self.subTest(weight=bad), self.assertRaises(ValueError):
                scenarios.evaluate({**empty, "members": [{"label": "A", "weight_percent": bad}]})
        a = {"label": "A", "weight_percent": 50, "return_percent": 0}
        for invalid in (
            {**empty, "account_id": "unused"},
            {**empty, "members": [a, {**a, "label": "a"}]},
            {**empty, "members": [a, {**a, "label": "B", "weight_percent": 51}]},
            {**empty, "members": [{**a, "return_percent": -101}]},
            {**empty, "members": [{**a, "real_position": 1}]},
            {"kind": "stop_fill", "entry_price": 0},
            {"kind": "stop_fill", "entry_price": 100, "stop_trigger": 95, "fill_price": 98},
            {"kind": "stop_fill", "entry_price": 100, "currency": ["USD", "EUR"]},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                scenarios.evaluate(invalid)
        zero = {**empty, "members": [dict(a, weight_percent=100), {"label": "B", "weight_percent": 0}]}
        self.assertEqual(self.evaluate(zero)["result"]["portfolio_return_percent"], "0")
