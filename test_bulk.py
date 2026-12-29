import datetime as dt,hashlib,io,unittest,zipfile
from bulk_news import collect_bulk,manifest,parse_archive,BASE
T=dt.datetime(2026,12,29,5,0,tzinfo=dt.timezone.utc)
def fixture(lang):
    r=[""]*27
    r[0]="20261229044500-1";r[1]="20261229044500";r[2]="1";r[4]="https://news.example.com/nvidia";r[13]="Nvidia";r[25]="srclc:kor;eng:fixture" if lang=="Korean" else "";r[26]="<PAGE_TITLE>Example</PAGE_TITLE>"
    s=r.copy();s[4]="https://news.example.com/samsung";s[13]="Samsung Electronics"
    other=r.copy();other[4]="https://news.example.com/other";other[13]="Other"
    buf=io.BytesIO()
    with zipfile.ZipFile(buf,"w",zipfile.ZIP_DEFLATED) as z:z.writestr("batch.csv","\n".join("\t".join(x) for x in (r,s,other,r)))
    return buf.getvalue()
class TestBulk(unittest.TestCase):
    def test_parse(self):
        for lang in ("English","Korean"):
            x=parse_archive(fixture(lang),lang,T)
            self.assertEqual(set(x),{"NVDA","005930"});self.assertEqual(len(x["005930"]),1)
    def test_full_pipeline(self):
        en=fixture("English");ko=fixture("Korean")
        def fetch(u,n):
            lang="Korean" if "translation" in u else "English";b=ko if lang=="Korean" else en
            name="20261229044500"+(".translation" if lang=="Korean" else "")+".gkg.csv.zip"
            return f"{len(b)} {hashlib.md5(b).hexdigest()} {BASE+name}".encode() if ".txt" in u else b
        data=collect_bulk(fetch,lambda:T)
        self.assertTrue(all(x["observed_count"]==1 and x["status"]=="ok" for x in data["feeds"]))
    def test_bad_manifest(self):
        with self.assertRaises(ValueError):manifest(b"100 deadbeef https://example.com/test.zip","English")
if __name__=="__main__":unittest.main()
