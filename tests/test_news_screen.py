from contextlib import closing
import unittest
from unittest.mock import patch

from stockinsight import db, monitor_feeds, monitor_stream, news_screen, preferences, routing
from stockinsight.agent_tasks import shift


class NewsScreen(unittest.TestCase):
    def setUp(self):
        self.conn = self.enterContext(closing(db.connect(":memory:")))
        self.at = db.instant("2026-10-14T13:00:00Z")
        self.active = lambda *_: [.5]+[0.0]*9
        self.noise = lambda *_: [0.0]*7+[.6,0.0,0.0]

    def add(self, ident, headline, at=None):
        with db.write(self.conn):
            monitor_stream.record(self.conn,monitor_feeds.SOURCES["bbc_world"],
                dict(external_id=ident,title=headline,text=headline,url="https://example.org/"+ident),
                headline.encode(),at or self.at,[])

    def test_budget_supersession_and_soft_signal_without_a_delivery(self):
        self.add("first","Headline one")
        self.add("first","Updated edition")
        self.add("second","Headline two")
        with patch.object(news_screen,"HOURLY_CAP",2):
            while news_screen.step(self.conn,self.active,at=self.at):
                pass
        counts = news_screen.summary(self.conn,self.at)["counts_24h"]
        self.assertEqual(counts,{"added":2,"capacity":1})
        routing.maintain(self.conn,shift(self.at,360))
        routing.maintain(self.conn,shift(self.at,8000))
        self.assertFalse(routing.inbox(self.conn)["items"])
        self.assertEqual(len(news_screen.audit(self.conn,shift(self.at,8000))),2)

    def test_edited_version_and_expired_window(self):
        self.add("one","First headline")
        news_screen.step(self.conn,self.active,at=self.at)
        self.add("one","Second headline")
        news_screen.step(self.conn,self.active,at=self.at)
        self.assertEqual([v[0] for v in self.conn.execute("SELECT admission_reason FROM event_versions ORDER BY version")],
                         ["newer_news_version","semantic_scope"])
        self.add("expired","Earlier item",at=shift(self.at,-8000))
        news_screen.step(self.conn,self.active,at=self.at)
        self.assertEqual(news_screen.audit(self.conn,self.at)[0]["outcome"],"flagged")
        self.assertIsNone(self.conn.execute("SELECT task_id FROM event_versions WHERE external_id='expired'").fetchone()[0])

    def test_preserve_claims_user_focus_and_explicit_symbol(self):
        self.add("weekend","AI hobby")
        news_screen.step(self.conn,self.noise,at=self.at)
        preferences.update_profile(self.conn,{"priority_symbols":["ABC"]})
        self.add("stock","$ABC listing")
        self.add("topic","AI research")
        news_screen.step(self.conn,self.noise,at=self.at)
        self.add("claimed","AI investment")
        def during_encoding(*args):
            routing.maintain(self.conn,shift(self.at,301))
            return self.noise()
        news_screen.step(self.conn,during_encoding,at=self.at)
        self.assertEqual(dict(self.conn.execute("SELECT external_id,admission_reason FROM event_versions")),
                         {"weekend":"semantic_low","stock":"related_symbol","topic":"focus_topic","claimed":"focus_topic"})
        self.assertEqual(self.conn.execute("SELECT count(*) FROM news_checks").fetchone()[0],2)
        with self.assertRaises(ValueError):
            news_screen.classify([float("nan")]*10)

    def test_idle_review_keeps_first_verdict_and_cannot_consume_reserved_capacity(self):
        uncertain = lambda *_: [.16]+[0.0]*9
        self.add("story","Agency update")
        self.add("story","Agency update, revised")
        self.add("old","Older release",at=shift(self.at,-1801))
        while news_screen.step(self.conn,uncertain,at=self.at):
            pass
        self.add("noise","Soft story")
        news_screen.step(self.conn,self.noise,at=self.at)
        self.conn.execute("INSERT INTO feed_state(source_id,next_due) VALUES('bbc_world',?)",(self.at,))
        self.conn.execute("INSERT INTO subscriptions VALUES('worker','agent.requested','test',?,?)",
                          (shift(self.at,5000),self.at))
        def count(seconds):
            routing.maintain(self.conn,shift(self.at,seconds))
            return self.conn.execute("SELECT count(*) FROM agent_tasks").fetchone()[0]
        self.assertEqual(count(299),0)
        with patch.object(news_screen.agent_tasks,"batch_budget",return_value=1):
            self.assertEqual(count(300),0)
        self.assertEqual(count(301),1)
        hit, = self.conn.execute("""SELECT external_id,e.version,e.admission_reason,n.outcome FROM event_versions e
                   JOIN news_checks n USING(event_id,version) WHERE e.task_id IS NOT NULL""")
        self.assertEqual(hit[:],("story",2,"second_pass","uncertain"))
        self.assertIsNone(self.conn.execute("SELECT 1 FROM assisted_tasks").fetchone())
        self.conn.execute("UPDATE agent_tasks SET state='done'")
        self.add("other","Fiscal update",at=shift(self.at,500))
        news_screen.step(self.conn,uncertain,at=shift(self.at,500))
        self.conn.execute("UPDATE news_checks SET model=?,outcome='retained'",(news_screen.MODEL+"/1",))
        self.assertEqual(count(1200),1)
        with patch.object(news_screen,"HOURLY_CAP",1):
            self.assertEqual(count(1201),1)
        self.assertEqual(count(1202),2)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM assisted_tasks").fetchone()[0],1)
        self.assertFalse(routing.inbox(self.conn)["items"])
