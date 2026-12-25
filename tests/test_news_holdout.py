from datetime import date
import unittest

from tests.news_holdout import partition


class HoldoutTests(unittest.TestCase):
    def test_boundary_exclusion_and_shared_issuer_do_not_backfill(self):
        def item(n,stamp,group):
            return dict(id=n,url=f"https://public.example/news/{n}",published_at=stamp,
                        group=group,category="facts")
        items = [item(1,"2026-11-22T04:59Z",["a","b"]),item(2,"2026-11-22T05:00Z",["b"]),
                 item(3,"2026-12-22T04:59Z",["c"]),item(4,"2026-12-22T05:00Z",["d"]),
                 item(5,"2026-11-01T18:30Z",["old"]),item(6,"2026-10-23T03:59Z",["e"])]
        def run(rows):
            return partition(rows,date(2026,12,22),"seed",["facts"],{"old"})
        groups,reasons,summary=run(items)
        self.assertEqual(groups,run(reversed(items))[0])
        self.assertEqual(reasons,{1:"pilot",2:"overlap",3:"holdout",4:"outside",5:"previously_seen",6:"outside"})
        self.assertEqual(summary["gaps"],{"holdout/facts":3})
        with self.assertRaises(ValueError):
            run(items+items)
        with self.assertRaises(ValueError):
            run([item(7,"2026-11-10T02:30",["e"])])

    def test_same_article_and_private_links_cannot_enter_holdout(self):
        pilot = dict(id=1, url="https://news.example/a", published_at="2026-11-10T18:30Z",
                     group=["first"], category="facts")
        later = dict(pilot, published_at="2026-12-10T18:30Z")
        rows = [pilot, dict(later, id=2, group=["other"], url="https://NEWS.example:443/a#detail"),
                dict(later, id=3, group=["new"], url="https://account@news.example/b"),
                dict(later, id=4, group=["old"], url="https://news.example/c"),
                dict(later, id=5, group=["alias"], url="https://news.example/c")]
        result,reasons,_ = partition(rows,date(2026,12,22),"seed",iter(["facts"]),iter(["old"]))
        self.assertEqual(result,{"pilot":[pilot],"holdout":[]})
        self.assertEqual(reasons,{1:"pilot",2:"overlap",3:"missing_metadata",4:"previously_seen",5:"overlap"})
