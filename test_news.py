import unittest
from datetime import datetime,timezone
from collect_news import collect,validate,normalize
T=datetime(2026,12,29,4,0,tzinfo=timezone.utc)
def fake(endpoint, params):
    lang="Korean" if "korean" in params["query"] else "English"
    a={"url":"https://news.example.com/a?utm_source=x","seendate":"20261229T030000Z","language":lang,"title":"test only"}
    return {"articles":[a,dict(a,url="https://news.example.com/a?utm_source=y"),dict(a,url="javascript:alert(1)")]}
class Tests(unittest.TestCase):
    def test_dedup_and_scope(self):
        d=validate(collect(fake,lambda:T,lambda _:None))
        self.assertEqual(len(d["feeds"]),4)
        self.assertTrue(all(f["observed_count"]==1 for f in d["feeds"]))
        self.assertNotIn("title",d["feeds"][0]["articles"][0])
    def test_bad_timestamp(self):
        self.assertIsNone(normalize({"url":"https://news.example.com/a","seendate":"20201229T030000Z","language":"English"},T,"English"))
    def test_failure_retains_prior(self):
        d=collect(fake,lambda:T,lambda _:None)
        def fail(*a): raise OSError("unavailable")
        x=validate(collect(fail,lambda:T,lambda _:None,d))
        self.assertTrue(all(f["status"]=="stale" for f in x["feeds"]))
        y=validate(collect(fail,lambda:T,lambda _:None))
        self.assertTrue(all(f["status"]=="unavailable" and not f["articles"] for f in y["feeds"]))
    def test_empty_valid(self):
        d=validate(collect(lambda *_:{"articles":[]},lambda:T,lambda _:None))
        self.assertTrue(all(f["status"]=="ok" and not f["articles"] for f in d["feeds"]))
if __name__=="__main__":unittest.main()
