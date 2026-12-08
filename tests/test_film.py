import contextlib
import io
import json
import re
import os
import shutil
import sys
import tempfile
import unittest
import urllib.error
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import filmrss as f  # noqa: E402

_SAVED = {}
_DEFAULTS = dict(VIDEO_MODE="iframe", MIN_OVERVIEW_CHARS=80, CAST_LIMIT=12, FEED_ITEMS=100, MAX_PAGES=3,
                 FILMS_PER_RUN=0, MAX_SKIP_ATTEMPTS=6, RECHECK_DAYS=7, CONTENT_KEEP_DAYS=30, MIN_VOTES=10,
                 REBUILD_PER_RUN=10, AI_REVISIONS=2, AI_MAX_CALLS=40, AI_HOLD_RUNS=2, SEO_TITLE_MAX=60, BUILD_VERSION=7,
                 LISTS=("now_playing", "upcoming"), REGION="TR", REGIONS=("TR",))


def setUpModule():
    """Workflow'daki ortam değişkenleri (VIDEO_MODE, FEED_ITEMS, ...) testlerin sonucunu değiştirmesin."""
    for k, v in _DEFAULTS.items():
        _SAVED[k] = getattr(f, k)
        setattr(f, k, v)


def tearDownModule():
    for k, v in _SAVED.items():
        setattr(f, k, v)


def read_json(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def read_text(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


NS = {"c": "http://purl.org/rss/1.0/modules/content/", "m": "http://search.yahoo.com/mrss/"}
OVERVIEW = ("Ben Sana İnanıyorum, işgüzar avukat Mahsun'un beklediği saygın kariyerin aksine, kendisini bir anda "
            "yeraltı dünyasının karmaşasında bulmasını konu alıyor.\n\nLevent Ülgen tarafından canlandırılan Mümin "
            "karakteri, tüm varlığını kaybetmiş eski bir figürdür.")


def detail(mid, **kw):
    d = {
        "id": mid, "title": f"Film {mid}", "original_title": f"Film {mid}", "overview": OVERVIEW,
        "poster_path": f"/p{mid}.jpg", "release_date": "2026-11-13", "runtime": 103,
        "genres": [{"id": 35, "name": "Komedi"}], "production_countries": [{"iso_3166_1": "TR", "name": "Turkey"}],
        "tagline": "", "adult": False,
        "release_dates": {"results": [{"iso_3166_1": "TR", "release_dates": [{"type": 3, "release_date": "2026-11-13T00:00:00.000Z"}]}]},
        "credits": {"cast": [{"name": "Mahsun Karaca", "character": "Mahsun", "order": 0, "profile_path": "/a.jpg"},
                             {"name": "Levent Ülgen", "character": "Mümin", "order": 1, "profile_path": None}],
                    "crew": [{"name": "Ömer Faruk Sorak", "job": "Director"},
                             {"name": "Cihan Talay", "job": "Screenplay"}, {"name": "Beste Bilir", "job": "Writer"}]},
        "videos": {"results": [{"site": "YouTube", "key": "abcDEF12345", "type": "Trailer", "official": True,
                                "iso_639_1": "tr", "published_at": "2026-10-01T00:00:00.000Z"}]},
    }
    d.update(kw)
    return d


class FakeApi:
    def __init__(self, lists, details, en=None):
        self.lists, self.details, self.detail_calls, self.en = lists, details, [], en or {}

    def movie_overview_en(self, mid):
        return self.en.get(mid, "")

    def movie_list(self, kind, page=1):
        if isinstance(self.lists.get(kind), Exception):
            raise self.lists[kind]
        return {"results": [{"id": i, "adult": False} for i in self.lists.get(kind, [])], "total_pages": 1}

    def movie_detail(self, mid):
        self.detail_calls.append(mid)
        v = self.details[mid]
        if isinstance(v, Exception):
            raise v
        return v


NOW = datetime(2026, 11, 21, 6, 0, 0, tzinfo=timezone.utc)


class Base(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.log = []
        for k in ("AI_API_KEY", "GROQ_API_KEY", "OPENROUTER_API_KEY"):     # ortamdaki anahtarlar testleri etkilemesin
            os.environ.pop(k, None)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def run_it(self, api, now=NOW, **kw):
        return f.run(root=self.root, api=api, now=now, log=self.log.append, **kw)

    def items(self):
        root = ET.parse(os.path.join(self.root, "rss.xml")).getroot()
        return root, root.findall("channel/item")


class TestFormat(unittest.TestCase):
    def test_runtime_and_date(self):
        self.assertEqual(f.tr_runtime(103), "1 saat 43 dakika")
        self.assertEqual(f.tr_runtime(45), "45 dakika")
        self.assertEqual(f.tr_runtime(120), "2 saat")
        self.assertEqual(f.tr_runtime(0), "")
        self.assertEqual(f.tr_runtime(None), "")
        self.assertEqual(f.tr_date("2026-11-13"), "13 Kasım 2026")
        self.assertEqual(f.tr_date(""), "")

    def test_release_date_prefers_turkey(self):
        d = detail(1, release_date="2026-01-01")
        self.assertEqual(f.release_date(d), "2026-11-13")
        self.assertEqual(f.release_date(detail(1, release_dates={}, release_date="2026-05-05")), "2026-05-05")

    def test_trailer_preference(self):
        vids = [{"site": "YouTube", "key": "enTrailer01", "type": "Trailer", "official": True, "iso_639_1": "en"},
                {"site": "YouTube", "key": "trTeaser001", "type": "Teaser", "official": True, "iso_639_1": "tr"},
                {"site": "Vimeo", "key": "vimeoKey001", "type": "Trailer", "iso_639_1": "tr"},
                {"site": "YouTube", "key": "bad key!", "type": "Trailer", "iso_639_1": "tr"}]
        self.assertEqual(f.pick_trailer({"videos": {"results": vids}})["key"], "trTeaser001")
        self.assertIsNone(f.pick_trailer({"videos": {"results": vids[2:]}}))

    def test_shorten(self):
        s = f.shorten("kelime " * 100)
        self.assertLessEqual(len(s), 155)
        self.assertTrue(s.endswith("…"))


class TestArticle(unittest.TestCase):
    def test_sections_and_content(self):
        rec, body = f.build_article(detail(7, title="Av. Mahsun Karaca: Sana İnanıyorum", tagline="Slogan <x>"),
                                    "now_playing", NOW)
        self.assertTrue(body.lstrip().startswith('<div class="separator"'))
        for h in ("Film Bilgileri</h2>", "Konusu</h2>", "Oyuncuları</h2>"):
            self.assertIn(h, body)
        self.assertNotIn("<h1", body.lower())
        self.assertNotIn("Fragmanı</h2>", body)
        self.assertIn("https://www.youtube.com/embed/abcDEF12345", body)
        self.assertNotIn("watch?v=", body)                                                  # video olarak gömülür, bağlantı metni yok
        self.assertNotIn("fragmanını YouTube", body)
        self.assertIn('class="BLOG_video_class"', body)                                     # Blogger'ın kendi video kodu
        self.assertIn('youtube-src-id="abcDEF12345"', body)
        self.assertIn('height="360"', body)                                                 # stil silinse de görünür boyut
        self.assertIn("aspect-ratio: 16 / 9", body)                                         # stil varsa 16:9 duyarlı
        # video, Konusu bölümünün içinde (Oyuncuları başlığından önce, Konusu başlığından sonra)
        self.assertLess(body.index("Konusu</h2>"), body.index("<iframe"))
        self.assertLess(body.index("<iframe"), body.index("Oyuncuları</h2>"))
        self.assertIn("1 saat 43 dakika", body)
        self.assertIn("Türkiye", body)
        self.assertIn("13 Kasım 2026", body)
        self.assertIn("Ömer Faruk Sorak", body)
        self.assertIn("Cihan Talay, Beste Bilir", body)
        self.assertIn("Levent Ülgen", body)
        self.assertEqual(body.count("Ben Sana") + body.count("Levent Ülgen tarafından"), 2)   # iki ayrı paragraf
        self.assertIn("Slogan &lt;x&gt;", body)                                                    # kaçışlı
        for banned in ("Puan Ver", "İzledim", "Favorilerim", "Yorum"):
            self.assertNotIn(banned, body)
        self.assertIn("<blockquote><p><i>Film bilgileri ve görseller The Movie Database (TMDB) verilerinden derlenmiştir.</i></p></blockquote>", body)   # kaynak bildirimi
        self.assertNotIn("yapay zekâ desteğiyle", body)
        self.assertEqual(rec["gaps"], [])
        self.assertEqual(rec["id"], "film-7")
        self.assertEqual(rec["link"], "https://www.themoviedb.org/movie/7")
        self.assertLessEqual(len(rec["description"]), 155)

    def test_rejections(self):
        self.assertEqual(f.build_article(detail(1, overview="kısa"), "now_playing", NOW), (None, "konu_kisa"))
        self.assertEqual(f.build_article(detail(1, poster_path=None), "now_playing", NOW), (None, "afis_yok"))
        self.assertEqual(f.build_article(detail(1, title=" "), "now_playing", NOW), (None, "bos_ad"))

    def test_gaps(self):
        rec, body = f.build_article(detail(1, videos={"results": []}, credits={"cast": [], "crew": []}), "upcoming", NOW)
        self.assertEqual(sorted(rec["gaps"]), ["fragman", "oyuncu"])
        self.assertNotIn("<iframe", body)
        self.assertNotIn("youtube.com", body)

    def test_thumb_mode(self):
        old = f.VIDEO_MODE
        f.VIDEO_MODE = "thumb"
        try:
            _, body = f.build_article(detail(1), "now_playing", NOW)
        finally:
            f.VIDEO_MODE = old
        self.assertNotIn("<iframe", body)
        self.assertIn("https://img.youtube.com/vi/abcDEF12345/hqdefault.jpg", body)
        self.assertIn("https://www.youtube.com/watch?v=abcDEF12345", body)

    def test_cast_without_photo_and_limit(self):
        cast = [{"name": f"Oyuncu {i}", "character": "", "order": i, "profile_path": None} for i in range(30)]
        _, body = f.build_article(detail(1, credits={"cast": cast, "crew": []}), "now_playing", NOW)
        self.assertEqual(body.count("<b>Oyuncu "), f.CAST_LIMIT)


class TestPipeline(Base):
    def test_generates_valid_rss_only(self):
        api = FakeApi({"now_playing": [1, 2], "upcoming": [3, 2]}, {i: detail(i, title=f"A & B {i} ]]> ") for i in (1, 2, 3)})
        res = self.run_it(api)
        self.assertEqual((res["new"], res["in_feed"]), (3, 3))
        root, items = self.items()
        self.assertEqual(len(items), 3)
        self.assertEqual(len({i.find("guid").text for i in items}), 3)
        self.assertEqual(root.find("channel/{http://www.w3.org/2005/Atom}link").attrib["href"], f.SITE_URL + "/rss.xml")
        for it in items:
            self.assertTrue(it.find("link").text.startswith("https://www.themoviedb.org/movie/"))
            self.assertIn("<h2>", it.find("c:encoded", NS).text)
            self.assertTrue(it.find("m:content", NS).attrib["url"].startswith("https://image.tmdb.org/"))
            self.assertLessEqual(len(it.find("description").text), 155)
        self.assertFalse(os.path.exists(os.path.join(self.root, "sitemap.xml")))
        self.assertFalse(os.path.exists(os.path.join(self.root, "feed")))
        self.assertFalse(os.path.exists(os.path.join(self.root, "makale")))

    def test_never_regenerates_known_film(self):
        api = FakeApi({"now_playing": [1, 2]}, {i: detail(i) for i in (1, 2)})
        self.run_it(api)
        api2 = FakeApi({"now_playing": [1, 2, 4]}, {i: detail(i) for i in (1, 2, 4)})
        res = self.run_it(api2, now=datetime(2026, 11, 21, 14, 0, 0, tzinfo=timezone.utc))
        self.assertEqual(api2.detail_calls, [4])
        self.assertEqual(res["new"], 1)
        _, items = self.items()
        self.assertEqual(len(items), 3)

    def test_skip_then_retry_then_stop(self):
        api = FakeApi({"now_playing": [5]}, {5: detail(5, overview="kısa")})
        self.run_it(api)
        self.assertEqual(read_json(os.path.join(self.root, "data", "index.json"))["skips"]["5"]["n"], 1)
        api.details[5] = detail(5)                                   # konu sonradan eklendi
        res = self.run_it(api)
        self.assertEqual(res["new"], 1)
        self.assertNotIn("5", read_json(os.path.join(self.root, "data", "index.json"))["skips"])
        # sürekli kısa kalan film en fazla MAX_SKIP_ATTEMPTS kez denenir
        api2 = FakeApi({"now_playing": [9, 1]}, {9: detail(9, overview="kısa"), 1: detail(1)})
        for _ in range(f.MAX_SKIP_ATTEMPTS + 3):
            self.run_it(api2)
        self.assertEqual(api2.detail_calls.count(9), f.MAX_SKIP_ATTEMPTS)

    def test_gap_completion_keeps_identity(self):
        d0 = detail(6, videos={"results": []})
        api = FakeApi({"now_playing": [6]}, {6: d0})
        self.run_it(api)
        _, items = self.items()
        guid, pub = items[0].find("guid").text, items[0].find("pubDate").text
        api.details[6] = detail(6)                                   # fragman yayınlandı
        res = self.run_it(api, now=datetime(2026, 11, 22, 6, 0, 0, tzinfo=timezone.utc))
        self.assertEqual(res["updated"], 1)
        _, items = self.items()
        self.assertEqual((items[0].find("guid").text, items[0].find("pubDate").text), (guid, pub))
        self.assertIn("youtube.com/embed", items[0].find("c:encoded", NS).text)
        calls = len(api.detail_calls)
        self.run_it(api, now=datetime(2026, 11, 23, 6, 0, 0, tzinfo=timezone.utc))      # eksik kalmadı: yeniden denenmez
        self.assertEqual(len(api.detail_calls), calls)

    def test_old_format_and_mode_change_rebuild_same_identity(self):
        api = FakeApi({"now_playing": [8]}, {8: detail(8)})
        old = f.VIDEO_MODE
        try:
            f.VIDEO_MODE = "iframe"
            self.run_it(api)
            _, items = self.items()
            guid, pub = items[0].find("guid").text, items[0].find("pubDate").text
            self.assertIn("<iframe", items[0].find("c:encoded", NS).text)
            calls = len(api.detail_calls)
            self.run_it(api)                                                   # değişiklik yok: yeniden derlenmez
            self.assertEqual(len(api.detail_calls), calls)
            f.VIDEO_MODE = "thumb"                                             # mod değişti: aynı kimlikle yenilenir
            res = self.run_it(api)
            self.assertEqual(res["updated"], 1)
            _, items = self.items()
            html_ = items[0].find("c:encoded", NS).text
            self.assertNotIn("<iframe", html_)
            self.assertIn("img.youtube.com/vi/", html_)
            self.assertEqual((items[0].find("guid").text, items[0].find("pubDate").text), (guid, pub))
            self.run_it(api)                                                   # yenilendikten sonra tekrar yok
            self.assertEqual(self.run_it(api)["updated"], 0)
            # eski sürüm (v1, 'vm' alanı yok) kayıt: bir kez yeniden derlenir
            p = os.path.join(self.root, "data", "index.json")
            data = read_json(p)
            data["articles"][0]["v"] = 1
            data["articles"][0].pop("vm")
            with open(p, "w", encoding="utf-8") as fh:
                json.dump(data, fh)
            self.assertEqual(self.run_it(api)["updated"], 1)
            self.assertEqual(self.run_it(api)["updated"], 0)
        finally:
            f.VIDEO_MODE = old

    def test_api_errors_do_not_kill_run(self):
        api = FakeApi({"now_playing": [1, 2], "upcoming": f.TmdbError("liste hatası")},
                      {1: f.TmdbError("x"), 2: detail(2)})
        res = self.run_it(api)
        self.assertEqual((res["new"], res["lists_ok"]), (1, 1))
        self.assertEqual(len(res["errors"]), 2)

    def test_empty_never_overwrites_good_rss(self):
        self.run_it(FakeApi({"now_playing": [1]}, {1: detail(1)}))
        before = read_text(os.path.join(self.root, "rss.xml"))
        os.remove(os.path.join(self.root, "data", "content", "1.html"))                 # içerik kaybı
        res = self.run_it(FakeApi({"now_playing": []}, {}))
        self.assertEqual(res["in_feed"], 0)
        self.assertEqual(read_text(os.path.join(self.root, "rss.xml")), before)

    def test_old_content_pruned_but_record_kept(self):
        self.run_it(FakeApi({"now_playing": [1]}, {1: detail(1)}))
        later = datetime(2026, 12, 25, 6, 0, 0, tzinfo=timezone.utc)
        api = FakeApi({"now_playing": [1, 2]}, {1: detail(1), 2: detail(2)})
        self.run_it(api, now=later)
        self.assertFalse(os.path.exists(os.path.join(self.root, "data", "content", "1.html")))
        self.assertEqual(api.detail_calls, [2])                                          # 1 tekrar üretilmedi
        self.assertEqual(len(read_json(os.path.join(self.root, "data", "index.json"))["articles"]), 2)

    def test_count_limit_and_corrupt_index_backup(self):
        api = FakeApi({"now_playing": [1, 2, 3]}, {i: detail(i) for i in (1, 2, 3)})
        self.assertEqual(self.run_it(api, limit=2)["new"], 2)
        p = os.path.join(self.root, "data", "index.json")
        with open(p, "w", encoding="utf-8") as fh:
            fh.write("{bozuk")
        res = self.run_it(api)                                                          # .bak'tan devam eder
        self.assertEqual(res["new"], 1)


class TestMain(Base):
    def setUp(self):
        super().setUp()
        self.saved = (f.TMDB_API_KEY, f.Api)

    def tearDown(self):
        f.TMDB_API_KEY, f.Api = self.saved
        super().tearDown()

    def main(self):
        with contextlib.redirect_stdout(io.StringIO()):          # '::error::' satırları Actions günlüğünü kirletmesin
            return f.main(["--root", self.root])

    def test_exit_codes(self):
        f.TMDB_API_KEY = ""
        self.assertEqual(self.main(), 2)                               # anahtar yok
        f.TMDB_API_KEY = "k"
        f.Api = lambda key: FakeApi({"now_playing": [1], "upcoming": [2]}, {1: detail(1), 2: detail(2)})
        self.assertEqual(self.main(), 0)
        self.assertEqual(len(self.items()[1]), 2)
        f.Api = lambda key: FakeApi({"now_playing": f.TmdbError("x"), "upcoming": f.TmdbError("y")}, {})
        self.assertEqual(self.main(), 1)                               # TMDB erişilemez: iş kırmızı biter, eski RSS yayında kalır
        self.assertEqual(len(self.items()[1]), 2)                                        # mevcut rss.xml bozulmadı
        shutil.rmtree(os.path.join(self.root, "data"))
        os.remove(os.path.join(self.root, "rss.xml"))
        self.assertEqual(self.main(), 1)                               # liste yok, kayıt yok


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class TestClient(unittest.TestCase):
    def make(self, steps):
        seen = []

        def opener(req, timeout=0):
            seen.append(req)
            s = steps.pop(0)
            if isinstance(s, Exception):
                raise s
            return _Resp(json.dumps(s).encode())
        return opener, seen

    def err(self, code, retry=None):
        h = {"Retry-After": str(retry)} if retry else {}
        return urllib.error.HTTPError("u", code, "x", h, io.BytesIO(b"{}"))

    def test_retry_429_and_v3_key(self):
        sleeps = []
        opener, seen = self.make([self.err(429, 3), self.err(503), {"ok": 1}])
        api = f.Api("KEY123", opener=opener, sleep=sleeps.append)
        self.assertEqual(api.get("/x"), {"ok": 1})
        self.assertIn("api_key=KEY123", seen[0].full_url)
        self.assertEqual(sleeps[0], 3)

    def test_v4_token_uses_header(self):
        opener, seen = self.make([{"ok": 1}])
        f.Api("eyJabc.def.ghi", opener=opener, sleep=lambda s: None).get("/x")
        self.assertEqual(seen[0].get_header("Authorization"), "Bearer eyJabc.def.ghi")
        self.assertNotIn("api_key", seen[0].full_url)

    def test_fatal_codes_and_exhausted_retries(self):
        opener, _ = self.make([self.err(401)])
        with self.assertRaises(f.TmdbError):
            f.Api("k", opener=opener, sleep=lambda s: None).get("/x")
        opener, seen = self.make([urllib.error.URLError("down")] * 5)
        with self.assertRaises(f.TmdbError):
            f.Api("k", opener=opener, sleep=lambda s: None, retries=4).get("/x")
        self.assertEqual(len(seen), 5)


class _RegionApi:
    """Bölgeye göre farklı liste döndüren sahte API (çok bölgeli toplama testi)."""
    def __init__(self, by_region):
        self.by_region, self.calls = by_region, []

    def movie_list(self, kind, page=1, region=None):
        self.calls.append((kind, region))
        if isinstance(self.by_region.get(region), Exception):
            raise self.by_region[region]
        return {"results": [{"id": i, "adult": False} for i in self.by_region.get(region, [])], "total_pages": 1}


class TestRegions(unittest.TestCase):
    def setUp(self):
        self._old = f.REGIONS, f.LISTS

    def tearDown(self):
        f.REGIONS, f.LISTS = self._old

    def test_default_is_single_region(self):
        self.assertEqual(f.REGIONS, (f.REGION,))

    def test_multi_region_dedupes_ids(self):
        f.REGIONS, f.LISTS = ("TR", "US"), ("now_playing",)
        api = _RegionApi({"TR": [1, 2], "US": [2, 3]})
        out, ok, errs = f.collect(api, lambda *_: None)
        self.assertEqual([m for m, _ in out], [1, 2, 3])
        self.assertEqual((ok, errs), (2, []))

    def test_one_region_failure_keeps_others(self):
        f.REGIONS, f.LISTS = ("TR", "US"), ("now_playing",)
        api = _RegionApi({"TR": f.TmdbError("boom"), "US": [7]})
        out, ok, errs = f.collect(api, lambda *_: None)
        self.assertEqual([m for m, _ in out], [7])
        self.assertEqual(ok, 1)
        self.assertEqual(len(errs), 1)

    def test_pause_env_override(self):
        os.environ["TMDB_PAUSE"] = "0"
        try:
            self.assertEqual(f.Api("k").pause, 0.0)
        finally:
            os.environ.pop("TMDB_PAUSE", None)
        self.assertEqual(f.Api("k").pause, 0.06)


if __name__ == "__main__":
    unittest.main()


# ----------------------------------------------------------------------------- özgün metin (yapay zekâ)
GOOD = {
    "hook": "güvenin peşinde bir komedi",
    "lead": "Biz Masal Olsak, saygın bir kariyer hayal eden genç bir avukat, beklenmedik bir anda kendini suç dünyasının ortasında bulunca işler "
            "çığrından çıkıyor. Komedi ile gerilimi aynı potada eriten film, güven duygusunu sınayan bir hikâye sunuyor.",
    "synopsis": ["Mahsun, hukuk dünyasında parlak bir gelecek planlayan işgüzar bir avukattır; ancak ilk büyük davasından kısa süre "
                 "sonra hiç tanımadığı bir çevrenin içine sürüklenir.",
                 "Bu çevrede karşısına çıkan Mümin, bir zamanlar her şeye sahipken tüm varlığını yitirmiş biridir. İkilinin yolları "
                 "kesişince ortaya hem gülümseten hem düşündüren bir ortaklık çıkar."],
    "review": ["Film, türü gereği hafif bir tonla ilerlese de arka planında dürüstlük, güven ve ikinci şans gibi sıcak temaları "
               "taşıyor. Komedi unsurları, karakterlerin birbirine ısınma sürecini doğal biçimde besliyor.",
               "Yönetmen koltuğunda Ömer Faruk Sorak oturuyor; senaryoda Cihan Talay ve Beste Bilir'in imzası var. Başrolde Mahsun "
               "Karaca ile Levent Ülgen'in ortak performansı, hikâyenin duygusal ve mizahi dengesini taşıyan en önemli unsur olarak öne çıkıyor.",
               "Anlatım temposu seyirciyi yormayan bir akışa sahip. Aile ya da arkadaş grubuyla izlenecek, tatlı bir sinema akşamı "
               "arayanların beklentisini karşılayacak bir yapım gibi görünüyor."],
    "highlights": ["Komedi ve gerilimi birleştiren hikâye kurgusu", "Mahsun Karaca ile Levent Ülgen'in ortak performansı",
                   "Hafif tonlu ama sıcak temalar"],
    "audience": "Hafif tonlu komedileri sevenler, avukat ve suç dünyası ikilisinin yarattığı çatışmayı merak edenler ve arkadaşlarıyla "
                "keyifli bir sinema akşamı planlayanlar için uygun bir seçim.",
    "meta": "Biz Masal Olsak, genç bir avukatın suç dünyasına sürüklenişini komediyle harmanlayan ve güven temasını sıcak bir dille işleyen bir yapım.",
}


def clone(o):
    return json.loads(json.dumps(o))


class FakeAi:
    """build_article/run için sahte yapay zekâ: sırayla yanıt verir (sözlük = JSON, Exception = hata)."""
    model = "test-model"

    def __init__(self, *replies):
        self.replies, self.calls, self.dead = list(replies) or [GOOD], 0, False

    @property
    def available(self):
        return not self.dead

    def complete(self, system, user):
        self.calls += 1
        r = self.replies[min(self.calls - 1, len(self.replies) - 1)]
        if isinstance(r, Exception):
            if isinstance(r, f.AiInfraError):
                self.dead = True
            raise r
        return r if isinstance(r, str) else json.dumps(r)


def rich(mid, **kw):
    cast = [{"name": f"Oyuncu {i}", "character": f"Rol {i}", "order": i, "profile_path": f"/c{i}.jpg" if i != 4 else None}
            for i in range(7)]
    d = detail(mid, title="Biz Masal Olsak", original_title="Biz Masal Olsak", backdrop_path=f"/bd{mid}.jpg", vote_average=7.43, vote_count=12345, tagline="Güvenin bedeli.",
               credits={"cast": cast + detail(mid)["credits"]["cast"], "crew": detail(mid)["credits"]["crew"]})
    d.update(kw)
    return d


class TestAiValidation(unittest.TestCase):
    def facts(self):
        return f.film_facts(rich(7), "now_playing", NOW)

    def test_good_text_passes(self):
        clean, problems = f.ai_validate(clone(GOOD), self.facts())
        self.assertEqual(problems, [])
        self.assertLessEqual(len(clean["meta"]), 155)

    def test_rejects_invented_facts(self):
        bad = clone(GOOD)
        bad["review"][1] += " Oyuncu Tom Hanks de kadroda yer alıyor, film 2019 yılında 50 milyon dolar hasılat yaptı."
        _, problems = f.ai_validate(bad, self.facts())
        text = " | ".join(problems)
        for needle in ("2019", "hasılat", "Tom"):
            self.assertIn(needle, text)

    def test_rejects_copy_markdown_english_and_cliches(self):
        c = clone(GOOD)
        c["synopsis"][0] = ("Ben Sana İnanıyorum, işgüzar avukat Mahsun'un beklediği saygın kariyerin aksine, kendisini bir anda "
                            "yeraltı dünyasının karmaşasında bulmasını konu alıyor ve hikâye devam ediyor.")
        self.assertIn("kopya", " ".join(f.ai_validate(c, self.facts())[1]))
        c = clone(GOOD)
        c["lead"] = c["lead"].replace("saygın", "**saygın**")
        self.assertIn("markdown", " ".join(f.ai_validate(c, self.facts())[1]))
        c = clone(GOOD)
        c["audience"] = "Sonuç olarak bu film komedi sevenler için mutlaka izleyin diyebileceğimiz bir yapım olarak öne çıkıyor."
        self.assertIn("yasak ifade", " ".join(f.ai_validate(c, self.facts())[1]))
        c = clone(GOOD)
        for k in ("lead", "audience", "meta"):
            c[k] = ("The film follows a young lawyer who gets pulled into the underworld and must decide whom to trust " * 2)[:200]
        c["synopsis"] = ["x " * 60] * 2
        c["review"] = ["y " * 80] * 3
        self.assertTrue(f.ai_validate(c, self.facts())[1])

    def test_rejects_wrong_shape(self):
        for k in ("lead", "synopsis", "review", "highlights", "audience", "meta"):
            c = clone(GOOD)
            c.pop(k)
            self.assertTrue(f.ai_validate(c, self.facts())[1], k)

    def test_extract_json_tolerates_fences_and_prose(self):
        self.assertEqual(f.extract_json('Tamam:\n```json\n{"a": {"b": "}"}}\n```'), {"a": {"b": "}"}})
        for bad in ("", "metin", '{"a": 1', "[1]"):
            with self.assertRaises(f.AiError):
                f.extract_json(bad)


class TestAiArticle(unittest.TestCase):
    def test_layout_cast_in_threes_hero_score_sections(self):
        rec, body = f.build_article(rich(7), "now_playing", NOW, ai=FakeAi())
        self.assertEqual(rec["gaps"], [])
        self.assertTrue(body.lstrip().startswith('<div class="separator"'))
        self.assertIn("https://image.tmdb.org/t/p/w1280/bd7.jpg", body)                   # tam genişlik kapak (backdrop)
        self.assertIn("https://image.tmdb.org/t/p/original/bd7.jpg", body)                # tıklayınca tam boy
        self.assertIn("7,4 / 10", body)
        self.assertIn("12.345 oy", body)
        self.assertIn("★★★★★★★☆☆☆", body)
        for h in ("Film Bilgileri</h2>", "Konusu</h2>", "Hakkında Yorum</h2>", "Oyuncuları</h2>", "Öne Çıkanlar</h3>", "Kimler İzlemeli?</h3>"):
            self.assertIn(h, body)
        self.assertLess(body.index("Konusu</h2>"), body.index("Hakkında Yorum</h2>"))
        self.assertLess(body.index("Hakkında Yorum</h2>"), body.index("Oyuncuları</h2>"))
        grid = body[body.index("<table", body.index("Oyuncuları</h2>")):]
        rows = grid.count("<tr>")
        self.assertEqual(rows % 2, 0)                                                      # fotoğraf satırı + ad satırı
        for tr in grid.split("<tr>")[1:]:
            self.assertEqual(tr.count("<td "), 3)                                          # her satır tam 3 sütun
        self.assertEqual(rows // 2, 3)                                                     # 9 oyuncu = 3 satır grup
        self.assertIn("/h632/c0.jpg", body)                                                # büyük oyuncu fotoğrafı
        self.assertIn("Fotoğraf bulunmuyor", body)                                           # fotoğrafsız oyuncu
        self.assertEqual(rec["text"]["lead"], GOOD["lead"])
        self.assertEqual(rec["description"], GOOD["meta"])
        self.assertEqual(rec["title"], "Biz Masal Olsak güvenin peşinde bir komedi fragman ve konusu")
        self.assertEqual(rec["image"]["width"], 1280)
        self.assertEqual(rec["thumb"]["url"], "https://image.tmdb.org/t/p/w500/p7.jpg")
        self.assertNotIn("yapay zekâ desteğiyle", body)

    def test_poster_hero_without_backdrop_and_no_votes(self):
        d = rich(8, backdrop_path=None, vote_count=3)
        _, body = f.build_article(d, "upcoming", NOW, ai=FakeAi())
        self.assertIn("/w780/p8.jpg", body)
        self.assertNotIn("★", body)
        self.assertIn("Henüz yeterli oy yok", body)

    def test_hold_then_fallback_on_final_attempt(self):
        d = rich(9)
        self.assertEqual(f.build_article(d, "now_playing", NOW, ai=FakeAi(f.AiInfraError("kota")), final=False), (None, "ai_yok"))
        rec, body = f.build_article(d, "now_playing", NOW, ai=FakeAi(f.AiInfraError("kota")), final=True)
        self.assertEqual(rec["gaps"], ["yorum"])
        self.assertNotIn("text", rec)
        self.assertIn("Bilmeniz Gerekenler</h2>", body)
        self.assertNotIn("Hakkında Yorum", body)
        self.assertNotIn("yapay zekâ desteğiyle", body)

    def test_invalid_text_is_revised_then_accepted(self):
        bad = clone(GOOD)
        bad["lead"] = "kısa"
        ai = FakeAi(bad, GOOD)
        rec, _ = f.build_article(rich(7), "now_playing", NOW, ai=ai)
        self.assertEqual((ai.calls, rec["gaps"]), (2, []))

    def test_without_ai_uses_tmdb_text_and_no_gap(self):
        rec, body = f.build_article(rich(7), "now_playing", NOW, ai=None)
        self.assertEqual(rec["gaps"], [])
        self.assertIn("1 saat 43 dakika", body)
        self.assertIn("7,4 / 10", body)


class TestAiPipeline(Base):
    def api(self):
        return FakeApi({"now_playing": [1]}, {1: rich(1)})

    def test_run_uses_ai_and_saves_text(self):
        ai = FakeAi()
        res = self.run_it(self.api(), ai=ai)
        self.assertEqual((res["new"], ai.calls), (1, 1))
        _, items = self.items()
        self.assertIn("Hakkında Yorum", items[0].find("c:encoded", NS).text)
        self.assertEqual(items[0].find("description").text, GOOD["meta"])
        self.assertEqual(items[0].find("m:thumbnail", NS).attrib["url"], "https://image.tmdb.org/t/p/w500/p1.jpg")
        self.assertIn("text", read_json(os.path.join(self.root, "data", "index.json"))["articles"][0])

    def test_ai_down_bootstrap_publishes_fallback_then_upgrades_same_identity(self):
        api = self.api()
        self.run_it(api, ai=FakeAi(f.AiInfraError("kota")))
        _, items = self.items()
        guid, pub = items[0].find("guid").text, items[0].find("pubDate").text
        self.assertNotIn("Hakkında Yorum", items[0].find("c:encoded", NS).text)
        res = self.run_it(api, now=datetime(2026, 11, 22, 6, 0, 0, tzinfo=timezone.utc), ai=FakeAi())
        self.assertEqual(res["updated"], 1)
        _, items = self.items()
        self.assertEqual((items[0].find("guid").text, items[0].find("pubDate").text), (guid, pub))
        self.assertIn("Hakkında Yorum", items[0].find("c:encoded", NS).text)

    def test_ai_down_new_film_waits_then_publishes_fallback_after_hold_runs(self):
        api = FakeApi({"now_playing": [1]}, {1: rich(1), 2: rich(2)})
        self.run_it(api, ai=FakeAi())                                   # 1 yayında
        api.lists["now_playing"] = [1, 2]                               # 2 yeni geldi
        for day in range(1, f.AI_HOLD_RUNS + 1):
            res = self.run_it(api, now=datetime(2026, 11, 21 + day, 6, 0, 0, tzinfo=timezone.utc),
                              ai=FakeAi(f.AiInfraError("kota")))
            self.assertEqual((res["new"], res["held"]), (0, 1), day)    # bekler, makale yayınlanmaz
        res = self.run_it(api, now=datetime(2026, 11, 21 + f.AI_HOLD_RUNS + 1, 6, 0, 0, tzinfo=timezone.utc),
                          ai=FakeAi(f.AiInfraError("kota")))
        self.assertEqual(res["new"], 1)                                 # AI_HOLD_RUNS sonra güvenli makale yayınlanır
        _, items = self.items()
        self.assertEqual(len(items), 2)
        self.assertNotIn("Hakkında Yorum", items[0].find("c:encoded", NS).text)

    def test_ai_recovers_during_hold_publishes_original_text(self):
        api = FakeApi({"now_playing": [1]}, {1: rich(1), 2: rich(2)})
        self.run_it(api, ai=FakeAi())
        api.lists["now_playing"] = [1, 2]
        self.run_it(api, now=datetime(2026, 11, 22, 6, 0, 0, tzinfo=timezone.utc), ai=FakeAi(f.AiInfraError("kota")))
        res = self.run_it(api, now=datetime(2026, 11, 23, 6, 0, 0, tzinfo=timezone.utc), ai=FakeAi())
        self.assertEqual(res["new"], 1)
        _, items = self.items()
        self.assertIn("Hakkında Yorum", items[0].find("c:encoded", NS).text)

    def test_format_rebuild_reuses_cached_text_without_ai_calls(self):
        api = self.api()
        self.run_it(api, ai=FakeAi())
        old = f.BUILD_VERSION
        try:
            f.BUILD_VERSION = old + 1
            ai = FakeAi()
            res = self.run_it(api, ai=ai)
        finally:
            f.BUILD_VERSION = old
        self.assertEqual((res["updated"], ai.calls), (1, 0))
        _, items = self.items()
        self.assertIn("Hakkında Yorum", items[0].find("c:encoded", NS).text)

    def test_rebuild_budget_per_run(self):
        api = FakeApi({"now_playing": [1, 2, 3]}, {i: rich(i) for i in (1, 2, 3)})
        self.run_it(api, ai=FakeAi())
        old, old_b = f.BUILD_VERSION, f.REBUILD_PER_RUN
        try:
            f.BUILD_VERSION, f.REBUILD_PER_RUN = old + 1, 2
            res = self.run_it(api, ai=FakeAi())
        finally:
            f.BUILD_VERSION, f.REBUILD_PER_RUN = old, old_b
        self.assertEqual(res["updated"], 2)


class TestAiClient(unittest.TestCase):
    def reply(self, text, finish="stop"):
        class R:
            def __enter__(s):
                return s

            def __exit__(s, *a):
                return False

            def read(s):
                return json.dumps({"choices": [{"message": {"content": text}, "finish_reason": finish}]}).encode()
        return R()

    def reply_raw(self, raw):
        class R:
            def __enter__(s):
                return s

            def __exit__(s, *a):
                return False

            def read(s):
                return raw
        return R()

    def http_error(self, code, retry=None):
        h = {"Retry-After": str(retry)} if retry is not None else {}
        return urllib.error.HTTPError("u", code, "x", h, None)

    def make(self, script, n=2):
        calls = []

        def opener(req, timeout=0):
            calls.append(json.loads(req.data)["model"])
            v = script.pop(0)
            if isinstance(v, Exception):
                raise v
            return v
        provs = [{"name": f"p{i}", "base": "https://x", "model": f"m{i}", "key": "k"} for i in range(n)]
        return f.Ai(provs, opener=opener, sleep=lambda s: None, log=lambda *a: None), calls

    def test_failover_on_quota_and_auth(self):
        ai, calls = self.make([self.http_error(429), self.reply("{}")])
        self.assertEqual(ai.complete("s", "u"), "{}")
        self.assertEqual((calls, ai.dead), (["m0", "m1"], {0}))
        ai, _ = self.make([self.http_error(401), self.http_error(403)])
        with self.assertRaises(f.AiInfraError):
            ai.complete("s", "u")
        self.assertFalse(ai.available)

    def test_invalid_body_reports_diagnostics_and_gives_up_as_infra(self):
        ai, calls = self.make([self.reply_raw(b""), self.reply_raw(b"<html>x</html>"), self.reply_raw(b"")], n=1)
        with self.assertRaises(f.AiInfraError) as cm:
            ai.complete("s", "u")
        self.assertIn("geçersiz yanıt", str(cm.exception))
        self.assertEqual(len(calls), 3)

    def test_github_models_headers(self):
        seen = {}

        def opener(req, timeout=0):
            seen.update({k.lower(): v for k, v in req.header_items()})
            return self.reply("ok")
        ai = f.Ai([{"name": "g", "base": "https://models.github.ai/inference", "model": "m", "key": "k"}], opener=opener,
                  sleep=lambda s: None, log=lambda *a: None)
        ai.complete("s", "u")
        self.assertEqual(seen["accept"], "application/vnd.github+json")
        self.assertEqual(seen["x-github-api-version"], "2022-11-28")
        self.assertEqual(seen["authorization"], "Bearer k")

    def test_short_retry_after_waits_and_retries_same_provider(self):
        ai, calls = self.make([self.http_error(429, retry=3), self.reply("ok")])
        self.assertEqual(ai.complete("s", "u"), "ok")
        self.assertEqual(calls, ["m0", "m0"])

    def test_server_error_retries_then_succeeds(self):
        ai, calls = self.make([self.http_error(503), urllib.error.URLError("ağ"), self.reply("ok")], n=1)
        self.assertEqual(ai.complete("s", "u"), "ok")
        self.assertEqual(len(calls), 3)

    def test_truncated_and_empty_are_content_errors_not_infra(self):
        ai, _ = self.make([self.reply("yarım", finish="length")], n=1)
        with self.assertRaises(f.AiError) as cm:
            ai.complete("s", "u")
        self.assertNotIsInstance(cm.exception, f.AiInfraError)
        self.assertTrue(ai.available)
        ai, _ = self.make([self.reply("  ")], n=1)
        with self.assertRaises(f.AiError):
            ai.complete("s", "u")

    def test_call_limit_and_provider_chain(self):
        ai = f.Ai([{"name": "a", "base": "https://x", "model": "m", "key": "k"}], max_calls=0, log=lambda *a: None)
        self.assertFalse(ai.available)
        env = {"AI_API_KEY": "t", "GROQ_API_KEY": "g", "OPENROUTER_API_KEY": "o"}
        names = [p["name"] for p in f.ai_providers(env)]
        self.assertEqual(names[-2:], ["groq", "openrouter"])
        self.assertEqual(f.ai_providers({}), [])


class TestWorkflow(unittest.TestCase):
    def test_workflow_is_api_free_by_default_and_documents_opt_in(self):
        y = read_text(os.path.join(os.path.dirname(__file__), "..", ".github", "workflows", "film-rss.yml"))
        self.assertIsNone(re.search(r"^\s+(AI_API_KEY|GROQ_API_KEY|OPENROUTER_API_KEY):", y, re.M))   # varsayılan: yapay zekâ kapalı
        self.assertNotIn("models: read", y.replace("`models: read`", ""))
        self.assertIn("# AI_API_KEY: ${{ github.token }}", y)                                          # isteğe bağlı açma talimatı
        self.assertIn("python -m unittest tests.test_film", y)


class TestSeoTitle(unittest.TestCase):
    def facts(self, title="Biz Masal Olsak"):
        return f.film_facts(rich(7, title=title, original_title=title), "now_playing", NOW)

    def test_title_format_and_case(self):
        self.assertEqual(f.title_case_tr("içinde kalan ve ışık"), "İçinde Kalan ve Işık")
        self.assertEqual(f.seo_title(self.facts(), "kayıp bir haritanın peşinde"), "Biz Masal Olsak kayıp bir haritanın peşinde fragman konusu")
        t = f.seo_title(self.facts(), "güvenin peşinde bir komedi")
        self.assertLessEqual(len(t), 60)
        self.assertFalse(set(t) & set(":()|!?–0123456789"))                # kalıp işaretler/rakam yok

    def test_fallback_and_long_names(self):
        self.assertEqual(f.seo_title(self.facts(), ""), "Biz Masal Olsak vizyonda fragman konusu ve oyuncu kadrosu")
        long = "Çok Uzun Bir Film Adı Ki Kanca İçin Yer Kalmıyor Hiç"        # 51 karakter: kanca sığmaz
        ff = self.facts(long)
        self.assertLess(ff["hook_room"], f.HOOK_MIN)
        st = f.seo_title(ff, "güvenin peşinde bir komedi")
        self.assertTrue(st.startswith(long) and 50 <= len(st) <= 60, st)               # ad kesilmez, aralık korunur
        very_long = "Bu Film Adı Gerçekten Çok Ama Çok Uzun Olduğu İçin Hiçbir Kanca Sığmaz"     # >60: olduğu gibi kalır
        self.assertEqual(f.seo_title(self.facts(very_long), ""), very_long)

    def test_hook_rules(self):
        facts = self.facts()
        for bad, why in (("Güvenin peşinde bir komedi", "büyük"), ("güvenin peşinde, bir komedi", "noktalama"),
                         ("güvenin 2026 peşinde", "rakam"), ("komedi filmi izle", "yasak"), ("güven peşinde", "2 kelime"),
                         ("çok uzun bir ifade ki kırk karakteri rahatça aşıyor", "uzun"), ("", "boş")):
            c = clone(GOOD)
            c["hook"] = bad
            self.assertTrue(f.ai_validate(c, facts)[1], why)
        self.assertEqual(f.ai_validate(clone(GOOD), facts)[1], [])

    def test_yoast_keyword_in_lead_and_meta_and_meta_length(self):
        facts = self.facts()
        c = clone(GOOD)
        c["lead"] = c["lead"].replace("Biz Masal Olsak, saygın", "Saygın")
        self.assertIn("lead film adını", " ".join(f.ai_validate(c, facts)[1]))
        c = clone(GOOD)
        c["meta"] = "Genç bir avukatın suç dünyasına sürüklenişini komediyle harmanlayan ve güven temasını sıcak bir dille işleyen bir yapım olarak öne çıkıyor."
        self.assertIn("meta film adını", " ".join(f.ai_validate(c, facts)[1]))
        c = clone(GOOD)
        c["meta"] = c["meta"] + " " + c["meta"]
        self.assertIn("meta", " ".join(f.ai_validate(c, facts)[1]))

    def test_long_film_name_needs_no_hook(self):
        long = "Çok Uzun Bir Film Adı Ki Kanca İçin Yer Kalmıyor Hiç"
        facts = self.facts(long)
        c = clone(GOOD)
        c["lead"] = long + ", " + c["lead"].split(", ", 1)[1]
        c["meta"] = long + ", genç bir avukatın suç dünyasına sürüklenişini komediyle işleyen bir yapım."
        c["hook"] = ""
        self.assertEqual(f.ai_validate(c, facts)[1], [])

    def test_rss_has_seo_fields(self):
        root = tempfile.mkdtemp()
        api = FakeApi({"now_playing": [1]}, {1: rich(1)})
        f.run(root=root, api=api, now=NOW, ai=FakeAi(), log=lambda *a: None)
        with open(os.path.join(root, "rss.xml"), encoding="utf-8") as fh:
            x = fh.read()
        for needle in ("<title>Biz Masal Olsak</title>",
                       "<wpr:seoTitle>Biz Masal Olsak güvenin peşinde bir komedi fragman ve konusu</wpr:seoTitle>",
                       "<wpr:focusKeyword>Biz Masal Olsak</wpr:focusKeyword>", "<wpr:metaDescription>Biz Masal Olsak,", "xmlns:wpr="):
            self.assertIn(needle, x)
        ET.fromstring(x.encode("utf-8"))


class TestSeoTitleStatus(unittest.TestCase):
    """SEO başlığı: 50–60 karakter, 'Film Adı çıkıyor/vizyonda ...'; araya ya da sona işaret girmez, Türkçe karakter korunur."""

    def facts(self, title, rd, kind, **kw):
        d = rich(7, title=title, original_title=title, release_date=rd, release_dates={"results": []}, **kw)
        return f.film_facts(d, kind, NOW)

    def title(self, title, rd, kind, **kw):
        ff = self.facts(title, rd, kind, **kw)
        return f.seo_title(ff, f.fallback_hook(ff))

    def test_exact_examples_and_range(self):
        self.assertEqual(self.title("Rafadan Tayfa: Gordion", "2026-12-25", "upcoming"),
                         "Rafadan Tayfa: Gordion çıkıyor fragman konusu ve oyuncuları")
        self.assertEqual(self.title("Rafadan Tayfa: Gordion", "2026-11-13", "now_playing"),
                         "Rafadan Tayfa: Gordion vizyonda fragman konusu ve oyuncuları")
        for t in ("Sapık", "Tren", "Işıklar Sönmeden", "Mutter: Bir Annenin Hatıra Defteri", "Çakallarla Dans 8: Şututgart Çıkarması"):
            for rd, kind in (("2026-12-25", "upcoming"), ("2026-11-13", "now_playing")):
                st = self.title(t, rd, kind)
                self.assertTrue(50 <= len(st) <= 60, (len(st), st))
                self.assertTrue(st.startswith(t) and st[-1].isalpha(), st)

    def test_status_follows_release_date_or_list(self):
        self.assertTrue(self.facts("A", "2026-12-25", "now_playing")["upcoming"])           # tarih gelecekte
        self.assertFalse(self.facts("A", "2026-11-01", "upcoming")["upcoming"])             # tarih geçmiş
        d = rich(7, title="A", original_title="A", release_date="", release_dates={"results": []})
        self.assertTrue(f.film_facts(d, "upcoming", NOW)["upcoming"])                       # tarih yok: liste belirler
        self.assertFalse(f.film_facts(d, "now_playing", NOW)["upcoming"])

    def test_title_mentions_only_what_the_article_has(self):
        ff = self.facts("Gece Yarısı Treni", "2026-11-01", "now_playing")
        self.assertTrue(ff["has_trailer"] and ff["has_cast"])
        ff["has_trailer"] = False
        self.assertNotIn("fragman", f.seo_title(ff, "vizyonda"))
        ff["has_cast"] = False
        st = f.seo_title(ff, "vizyonda")
        self.assertNotIn("fragman", st); self.assertNotIn("oyuncu", st)

    def test_no_symbols_added_and_clean_ends(self):
        st = self.title("thehouseseat - Sana Bir Sır Vereceğim", "2026-11-01", "now_playing")
        self.assertTrue(st.startswith("thehouseseat Sana Bir Sır Vereceğim vizyonda") and 50 <= len(st) <= 60, st)
        self.assertTrue(self.title("Sapık?", "2026-11-01", "now_playing").startswith("Sapık filmi vizyonda"))
        self.assertTrue(self.title("Dune: Çöl Gezegeni - Bölüm Üç", "2026-12-30", "upcoming").startswith("Dune: Çöl Gezegeni Bölüm Üç çıkıyor"))
        for t in ("Ben, Rocky", "Orta Doğu'da Bir Zamanlar", "Çakallarla Dans 8: Şututgart Çıkarması"):
            st = self.title(t, "2026-12-30", "upcoming")
            self.assertTrue(st.startswith(t), st)                                           # adın kendi noktalaması korunur
            self.assertNotIn(" - ", st)
            self.assertTrue(st[-1].isalpha(), st)
            self.assertFalse(set(st[len(t):]) & set(",;:|!?-–—()0123456789"), st)           # eklenen kısımda işaret yok

    def test_no_duplicated_film_word(self):
        for n in ("Gece Filmi", "Aşk Dede Filmi", "Kısa Film"):
            for rd, kind in (("2026-12-25", "upcoming"), ("2026-11-13", "now_playing")):
                st = f.tlower(self.title(n, rd, kind))
                self.assertNotIn("filmi filmi", st)
                self.assertNotIn("film filmi", st)

    def test_long_names_never_cut(self):
        n55 = "Işıklar İçinde Kalan Ğ Ş Ö Ü Ç Çok Uzun Film Adı Burada"
        self.assertEqual(self.title(n55, "2026-12-25", "upcoming"), n55)                    # 55 karakter: zaten aralıkta
        n70 = n55 + " Ve Devamı Da Var"
        self.assertEqual(self.title(n70, "2026-12-25", "upcoming"), n70)                    # >60: kesilmez


class TestEnglishOverviewFallback(Base):
    EN = "A young lawyer is dragged into the underworld and must decide whom to trust before the trial begins."

    def test_missing_turkish_overview_uses_english_source_with_ai(self):
        api = FakeApi({"now_playing": [1]}, {1: rich(1, overview="")}, en={1: self.EN})
        ai = FakeAi()
        res = self.run_it(api, ai=ai)
        self.assertEqual((res["new"], ai.calls), (1, 1))
        _, items = self.items()
        self.assertIn("Konusu</h2>", items[0].find("c:encoded", NS).text)

    def test_without_ai_english_is_never_published(self):
        api = FakeApi({"now_playing": [1]}, {1: rich(1, overview="")}, en={1: self.EN * 3})
        self.assertEqual(self.run_it(api, ai=None)["new"], 0)

    def test_ai_failure_never_publishes_english_text(self):
        api = FakeApi({"now_playing": [1]}, {1: rich(1, overview="")}, en={1: self.EN * 3})
        self.assertEqual(self.run_it(api, ai=FakeAi(f.AiInfraError("kota")))["new"], 0)

    def test_old_short_overview_skips_get_one_more_chance_with_ai(self):
        api = FakeApi({"now_playing": [1]}, {1: rich(1, overview="")}, en={1: self.EN})
        self.run_it(api, ai=None)                                                 # AI yok: konu_kisa kaydı
        idx = os.path.join(self.root, "data", "index.json")
        d = read_json(idx)
        d["skips"]["1"] = {"n": f.MAX_SKIP_ATTEMPTS, "r": "konu_kisa"}            # eski sürümde tüketilmiş deneme
        f.write_text(idx, json.dumps(d))
        res = self.run_it(api, now=datetime(2026, 11, 22, 6, 0, 0, tzinfo=timezone.utc), ai=FakeAi())
        self.assertEqual(res["new"], 1)


class TestRuleBasedEditorial(unittest.TestCase):
    """Yapay zekâsız mod: tür sözlüğü + verilerden derlenen özgün editoryal metin."""

    GENRES = ["Aksiyon", "Macera", "Animasyon", "Komedi", "Suç", "Belgesel", "Dram", "Aile", "Fantastik", "Tarih", "Korku",
              "Müzik", "Gizem", "Romantik", "Bilim Kurgu", "Gerilim", "Savaş", "Vahşi Batı", "TV film"]

    def film(self, mid, genres=("Komedi", "Dram"), title="Biz Masal Olsak", **kw):
        d = rich(mid, title=title, original_title=title, genres=[{"id": i, "name": g} for i, g in enumerate(genres)])
        d.update(kw)
        return d

    def text(self, d, kind="now_playing"):
        facts = f.film_facts(d, kind, NOW)
        return facts, f.fallback_text(facts, NOW)

    def test_rich_sections_and_exact_sample(self):
        facts, t = self.text(self.film(7))
        self.assertIn("Biz Masal Olsak", t["lead"])
        self.assertEqual(len(t["review"]), 3)
        self.assertEqual(t["hook"], "vizyonda")
        self.assertEqual(f.seo_title(facts, t["hook"]), "Biz Masal Olsak vizyonda fragman konusu ve oyuncu kadrosu")
        self.assertTrue(100 <= len(t["meta"]) <= 155 and "Biz Masal Olsak" in t["meta"])
        self.assertIn("Tür: komedi ve dram", t["highlights"])
        self.assertIn("için uygun bir seçim", t["audience"])
        self.assertIn("7,4 puan", t["review"][2])

    def test_deterministic_and_varied_across_films(self):
        d = self.film(5)
        self.assertEqual(self.text(d)[1], self.text(d)[1])
        leads = {self.text(self.film(m))[1]["lead"].split(" ")[0] for m in range(1, 40)}
        self.assertGreater(len(leads), 1)                                       # şablon çeşitliliği (tek kalıba sıkışmaz)

    def test_tense_follows_release_date(self):
        _, past = self.text(self.film(3, release_date="2026-10-01", release_dates={"results": []}))
        _, fut = self.text(self.film(3, release_date="2026-12-25", release_dates={"results": []}), "upcoming")
        self.assertIn("vizyona girdi", past["lead"])
        self.assertIn("vizyona girecek", fut["lead"])
        self.assertNotIn("vizyona girdi", fut["lead"])

    def test_no_invented_roles_or_broken_strings(self):
        cast = [{"name": "Ayşe Demir", "character": "Self (archive footage)", "order": 0, "profile_path": "/a.jpg"},
                {"name": "Can Yıldız", "character": "Voice", "order": 1, "profile_path": "/b.jpg"},
                {"name": "Ece Kaya", "character": "Dr. Aylin", "order": 2, "profile_path": "/c.jpg"}]
        _, t = self.text(self.film(2, credits={"cast": cast, "crew": []}))
        who = " ".join(t["review"])
        self.assertNotIn("archive", who)
        self.assertNotIn("Voice karakterini", who)
        self.assertIn("Dr. Aylin karakterini Ece Kaya canlandırıyor", who)

    def test_property_all_genres_and_missing_data(self):
        import itertools
        combos = [()] + [(g,) for g in self.GENRES] + list(itertools.islice(itertools.combinations(self.GENRES, 2), 40))
        titles = ["Biz Masal Olsak", "Ay", "Çok Uzun Bir Film Adı Ki Kanca İçin Yer Kalmıyor Hiç", "Işıklar Sönmeden"]
        n = 0
        for i, g in enumerate(combos):
            for title in titles:
                for variant in range(3):
                    d = self.film(100 + i + variant, genres=g, title=title)
                    if variant == 1:
                        d.update(runtime=0, vote_count=0, tagline="", release_dates={"results": []},
                                 credits={"cast": [], "crew": []}, production_countries=[])
                    if variant == 2:
                        d.update(runtime=88, vote_average=5.2, vote_count=400, release_date="")
                    facts, t = self.text(d)
                    n += 1
                    blob = " ".join(p for p in [t["lead"], t["audience"], t["meta"], t["hook"]] + t["synopsis"] + t["review"] + t["highlights"] if p)
                    self.assertTrue(t["lead"][0].isupper(), t["lead"])
                    self.assertIn(f.tlower(title), f.tlower(t["lead"]))
                    self.assertIn(f.tlower(title), f.tlower(t["meta"]))
                    self.assertLessEqual(len(t["meta"]), 155)
                    if len(title) <= 40:
                        self.assertGreaterEqual(len(t["meta"]), 100, t["meta"])
                    for bad in ("None", "{", "}", "  ", " ,", " .", "..", "TV film türünde", "()"):
                        self.assertNotIn(bad, blob, (bad, blob))
                    if t["hook"]:
                        self.assertIn(t["hook"], ("vizyonda", "sinemalarda", "çıkıyor", "vizyona giriyor"))
                    st = f.seo_title(facts, t["hook"])
                    self.assertLessEqual(len(st), max(60, len(title) + 6))
                    self.assertFalse(set(st) & set("()|!?,;0123456789"))
                    self.assertTrue(st[-1].isalpha(), st)                              # sonda işaret yok
                    rec, body = f.build_article(d, "now_playing", NOW, ai=None)
                    self.assertNotIn("yorum", rec["gaps"])                              # yapay zekâ yok: yorum eksiği sayılmaz
                    self.assertEqual(rec["gaps"], ["oyuncu"] if variant == 1 else [])
                    self.assertIn("Bilmeniz Gerekenler</h2>", body)
                    self.assertNotIn("None", body)
        self.assertGreater(n, 700)


class TestReset(Base):
    def test_reset_removes_all_old_items_and_rebuilds_current_format(self):
        api = FakeApi({"now_playing": [1, 2]}, {1: rich(1), 2: rich(2)})
        self.run_it(api, ai=None)
        _, items = self.items()
        self.assertEqual(len(items), 2)
        old_files = os.listdir(os.path.join(self.root, "data", "content"))
        self.assertEqual(len(old_files), 2)
        api.lists["now_playing"] = [3]                                   # 1 ve 2 artık listede yok
        api.details[3] = rich(3)
        res = f.run(root=self.root, api=api, now=datetime(2026, 11, 22, 6, 0, 0, tzinfo=timezone.utc), ai=None, log=lambda *a: None, reset=True)
        _, items = self.items()
        self.assertEqual([i.find("guid").text for i in items], ["film-3"])  # eski içeriklerin hiçbiri kalmadı
        self.assertEqual(os.listdir(os.path.join(self.root, "data", "content")), ["3.html"])
        idx = read_json(os.path.join(self.root, "data", "index.json"))
        self.assertEqual([a["tmdb_id"] for a in idx["articles"]], [3])
        self.assertEqual(res["new"], 1)

    def test_reset_works_on_empty_state_and_cli_flag(self):
        res = f.run(root=self.root, api=FakeApi({"now_playing": [1]}, {1: rich(1)}), now=NOW, ai=None, log=lambda *a: None, reset=True)
        self.assertEqual(res["new"], 1)
        y = read_text(os.path.join(os.path.dirname(__file__), "..", ".github", "workflows", "film-rss.yml"))
        self.assertIn("--reset", y)
        self.assertIn("reset:", y)
