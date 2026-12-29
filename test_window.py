import hashlib,unittest
from test_bulk import fixture,T
from window_news import collect_window,BASE,MAX_BACKFILL
class TestWindow(unittest.TestCase):
    def test_backfill_then_increment(self):
        en=fixture("English");ko=fixture("Korean")
        calls=[]
        def get(u,n):
            calls.append(u);lang="Korean" if "translation" in u else "English";b=ko if lang=="Korean" else en
            name="20261229044500"+(".translation" if lang=="Korean" else "")+".gkg.csv.zip"
            return f"{len(b)} {hashlib.md5(b).hexdigest()} {BASE+name}".encode() if ".txt" in u else b
        d=collect_window(get,lambda:T);self.assertEqual(len(calls),2*(1+MAX_BACKFILL));self.assertTrue(all(f["observed_count"]==1 for f in d["feeds"]))
        calls.clear();e=collect_window(get,lambda:T,d);self.assertEqual(len(calls),2);self.assertTrue(all(f["observed_count"]==1 and f["batches_read"]==0 for f in e["feeds"]))
if __name__=="__main__":unittest.main()
