#!/usr/bin/env python3
"""Film RSS üretici (TMDB API + yapay zekâ): Türkiye'de vizyondaki ve yakında vizyona girecek filmler.

Her film için RSS'e tam makale girer: tam genişlikte kapak görseli, TMDB puanı, film bilgileri, ÖZGÜN konu özeti,
editoryal yorum, fragman (YouTube) ve oyuncular (üçerli sıra, büyük fotoğraflı).
Özgün metinler (Auto projesi gibi) GitHub Models'in ücretsiz Llama modelleriyle yazılır; her metin yayından önce
doğrulanır (kaynakta olmayan isim/sayı/iddia, TMDB metninden kopya, Türkçe dışı dil, markdown/HTML kalıntısı reddedilir).
Yapay zekâ erişilemezse ya da metin doğrulamadan geçmezse film birkaç çalışma boyunca beklenir; hâlâ olmuyorsa
yalnızca TMDB verisinden derlenen güvenli bir makale yayınlanır ve sonraki çalışmalarda özgün metinle yenilenir.

* Yalnızca rss.xml üretilir (sitemap / feed / makale sayfası yok).
* Aynı film (TMDB kimliği) bir daha asla üretilmez; kayıt data/index.json içindedir (Actions önbelleği).
* Konusu kısa/afişi yok filmler atlanır ve sonraki çalışmalarda (en fazla MAX_SKIP_ATTEMPTS kez) yeniden denenir.
* Fragmanı, oyuncu listesi ya da özgün metni henüz yoksa makale yine yayınlanır, RECHECK_DAYS gün boyunca aynı kimlikle tamamlanır.
* Makale biçimi (BUILD_VERSION) ya da VIDEO_MODE değişirse son CONTENT_KEEP_DAYS gündeki makaleler aynı kimlikle bir kez yeniden derlenir.

Gerekli ortam değişkeni: TMDB_API_KEY (v3 anahtarı ya da v4 "API Read Access Token").
Özgün metin için: AI_API_KEY (Actions'ta yerleşik github.token; ek yedekler: GROQ_API_KEY, OPENROUTER_API_KEY).
Hiçbiri yoksa makaleler yalnızca TMDB verisinden derlenir (eski davranış).
"""
from __future__ import annotations

import argparse
import html
import json
import os
import re
import shutil
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from xml.sax.saxutils import escape, quoteattr

# ----------------------------------------------------------------------------- ayarlar
def _int(name, default):
    try:
        return int(os.environ.get(name) or default)
    except ValueError:
        return default


def _float(name, default):
    try:
        return float(os.environ.get(name) or default)
    except ValueError:
        return default


SITE_URL = (os.environ.get("SITE_URL") or "https://xmifrmx.github.io/makale").rstrip("/")
SITE_ROOT = os.environ.get("SITE_ROOT", ".")
SITE_TITLE = "Sinema Rehberi – Vizyondaki ve Yakında Gelen Filmler"
SITE_DESC = ("Türkiye'de vizyondaki ve yakında vizyona girecek filmler: fragman, konu ve oyuncular. "
             "Film verileri TMDB'den alınır.")
CONTACT = os.environ.get("WIKI_CONTACT") or "https://github.com/xmifrmx/makale"
USER_AGENT = f"FilmRSS/1.0 ({CONTACT}; GitHub Actions)"
TMDB_API_KEY = (os.environ.get("TMDB_API_KEY") or "").strip()
LANG = "tr-TR"
REGION = (os.environ.get("REGION") or "TR").strip().upper()   # tarih/vizyon bölgesi (varsayılan TR)
_WORLD = "TR,US,GB,DE,FR,ES,IT,JP,KR,IN,BR,MX,CA,AU"             # REGIONS=WORLD kısayolu: başlıca sinema pazarları
_REG_RAW = (os.environ.get("REGIONS") or "").strip().upper()
REGIONS = tuple(dict.fromkeys(                                   # sıra korunur, tekrarlar atılır; boşsa yalnızca REGION
    x.strip() for x in (_WORLD if _REG_RAW == "WORLD" else _REG_RAW).split(",") if x.strip())) or (REGION,)
if len(REGIONS) > 1:                                                               # dünya çapı modunda kanal açıklaması da buna uysun
    SITE_DESC = SITE_DESC.replace("Türkiye'de", "Dünya genelinde")
LISTS = tuple(x.strip() for x in (os.environ.get("FILM_LISTS") or "now_playing,upcoming").split(",") if x.strip())
LIST_LABEL = {"now_playing": "Vizyondakiler", "upcoming": "Yakında Vizyonda"}
MAX_PAGES = _int("MAX_PAGES", 3)                    # her liste için en fazla sayfa (sayfa başına 20 film)
FILMS_PER_RUN = _int("FILMS_PER_RUN", 0)            # bir çalışmada en fazla yeni film (0 = sınırsız)
FEED_ITEMS = _int("FEED_ITEMS", 100)                # RSS'teki en yeni film sayısı
CAST_LIMIT = _int("CAST_LIMIT", 12)
MIN_OVERVIEW_CHARS = _int("MIN_OVERVIEW_CHARS", 80)  # bundan kısa konu = makale yok (sonra yeniden denenir)
MAX_SKIP_ATTEMPTS = _int("MAX_SKIP_ATTEMPTS", 6)
RECHECK_DAYS = _int("RECHECK_DAYS", 7)               # eksik (fragman/oyuncu) makaleler için geriye bakış
CONTENT_KEEP_DAYS = _int("CONTENT_KEEP_DAYS", 30)    # makale HTML dosyaları bu kadar gün saklanır
VIDEO_MODE = (os.environ.get("VIDEO_MODE") or "iframe").strip().lower()   # iframe | thumb (iframe'i silen okuyucular için)
REBUILD_PER_RUN = _int("REBUILD_PER_RUN", 10)        # bir çalışmada en fazla yeniden derlenen eski makale (API/AI kotası korunur)
MIN_VOTES = _int("MIN_VOTES", 10)                    # bundan az oyu olan filmde puan gösterilmez ("henüz yeterli oy yok")
AI_BASE = (os.environ.get("AI_BASE_URL") or "https://models.github.ai/inference").rstrip("/")
AI_MODELS = tuple(x.strip() for x in (os.environ.get("AI_MODELS") or
                  "meta/Llama-3.3-70B-Instruct,meta/Llama-4-Maverick-17B-128E-Instruct-FP8,"
                  "meta/Llama-4-Scout-17B-16E-Instruct").split(",") if x.strip())
AI_TEMPERATURE = _float("AI_TEMPERATURE", 0.6)
AI_MAX_TOKENS = _int("AI_MAX_TOKENS", 2600)
AI_TIMEOUT = _int("AI_TIMEOUT", 120)
AI_REVISIONS = _int("AI_REVISIONS", 2)               # doğrulamadan geçmeyen metin için en fazla yeniden yazım
AI_MAX_CALLS = _int("AI_MAX_CALLS", 40)              # bir çalışmada en fazla yapay zekâ isteği
AI_HOLD_RUNS = _int("AI_HOLD_RUNS", 2)               # yapay zekâ metni alınamayan yeni film en fazla bu kadar çalışma bekler; sonra güvenli makale yayınlanır
SEO_TITLE_MIN = _int("SEO_TITLE_MIN", 50)             # SEO başlığı en az bu kadar karakter (harf, boşluk, noktalama dahil)
SEO_TITLE_MAX = _int("SEO_TITLE_MAX", 60)            # Yoast SEO başlık uzunluğu (karakter)
HOOK_MIN = 14                                        # yapay zekâ başlık kancası en az bu kadar karakter olmalı (sığmıyorsa kanca istenmez)
BUILD_VERSION = 10          # makale HTML biçimi sürümü; artmışsa eski makaleler aynı kimlikle bir kez yeniden derlenir
IMG = "https://image.tmdb.org/t/p"

COUNTRIES = {
    "Turkey": "Türkiye", "United States of America": "ABD", "United Kingdom": "Birleşik Krallık",
    "France": "Fransa", "Germany": "Almanya", "Italy": "İtalya", "Spain": "İspanya", "Japan": "Japonya",
    "South Korea": "Güney Kore", "China": "Çin", "India": "Hindistan", "Canada": "Kanada", "Russia": "Rusya",
    "Australia": "Avustralya", "Brazil": "Brezilya", "Mexico": "Meksika", "Sweden": "İsveç",
    "Denmark": "Danimarka", "Netherlands": "Hollanda", "Belgium": "Belçika", "Poland": "Polonya",
    "Ireland": "İrlanda", "Greece": "Yunanistan", "Iran": "İran", "Argentina": "Arjantin", "Norway": "Norveç",
    "Finland": "Finlandiya", "Switzerland": "İsviçre", "Austria": "Avusturya", "Czech Republic": "Çekya",
    "New Zealand": "Yeni Zelanda", "Egypt": "Mısır", "Israel": "İsrail", "Thailand": "Tayland",
    "Ukraine": "Ukrayna", "Romania": "Romanya", "Hungary": "Macaristan", "Portugal": "Portekiz",
    "Indonesia": "Endonezya", "Philippines": "Filipinler", "Saudi Arabia": "Suudi Arabistan",
    "United Arab Emirates": "Birleşik Arap Emirlikleri", "South Africa": "Güney Afrika", "Taiwan": "Tayvan",
}
AYLAR = ["Ocak", "Şubat", "Mart", "Nisan", "Mayıs", "Haziran", "Temmuz", "Ağustos", "Eylül", "Ekim", "Kasım", "Aralık"]

esc = html.escape
_BAD_XML = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")


def xml_clean(s):
    return _BAD_XML.sub("", s or "")


# ----------------------------------------------------------------------------- TMDB istemcisi
class TmdbError(RuntimeError):
    pass


def _retry_after(err):
    try:
        return int(err.headers.get("Retry-After"))
    except (TypeError, ValueError, AttributeError):
        return None


class Api:
    BASE = "https://api.themoviedb.org/3"

    def __init__(self, key, opener=None, sleep=time.sleep, retries=4, pause=None):
        pause = _float("TMDB_PAUSE", 0.06) if pause is None else pause
        self.key, self.sleep, self.retries, self.pause = (key or "").strip(), sleep, retries, pause
        self.open = opener or urllib.request.urlopen

    def get(self, path, **params):
        headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
        if self.key.startswith("eyJ"):                       # v4 okuma belirteci (JWT)
            headers["Authorization"] = "Bearer " + self.key
        else:                                                # v3 API anahtarı
            params["api_key"] = self.key
        url = f"{self.BASE}{path}?{urllib.parse.urlencode(params)}"
        last = None
        for n in range(self.retries + 1):
            wait = 2 ** n
            try:
                with self.open(urllib.request.Request(url, headers=headers), timeout=25) as r:
                    data = json.loads(r.read().decode("utf-8"))
                self.sleep(self.pause)
                return data
            except urllib.error.HTTPError as e:
                if e.code in (401, 403):
                    raise TmdbError(f"TMDB yetkisiz ({e.code}): TMDB_API_KEY geçersiz olabilir")
                if e.code == 404:
                    raise TmdbError(f"TMDB 404: {path}")
                if e.code not in (429, 500, 502, 503, 504):
                    raise TmdbError(f"TMDB HTTP {e.code}: {path}")
                last, wait = f"HTTP {e.code}", _retry_after(e) or wait
            except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
                last = str(e)
            if n < self.retries:
                self.sleep(min(wait, 30))
        raise TmdbError(f"TMDB yanıt vermedi ({last}): {path}")

    def movie_list(self, kind, page=1, region=None):
        return self.get(f"/movie/{kind}", language=LANG, region=region or REGION, page=page)

    def movie_overview_en(self, mid):
        """Türkçe konu özeti olmayan filmler için İngilizce özet (yalnızca özgün Türkçe metin yazdırmak için kaynak)."""
        return " ".join((self.get(f"/movie/{mid}", language="en-US").get("overview") or "").split())

    def movie_detail(self, mid):
        return self.get(f"/movie/{mid}", language=LANG, append_to_response="credits,videos,release_dates",
                        include_video_language="tr,en,null")


# ----------------------------------------------------------------------------- biçimlendirme
def shorten(text, limit=155):
    t = " ".join((text or "").split())
    if len(t) <= limit:
        return t
    return t[:limit - 1].rsplit(" ", 1)[0].rstrip(" ,;:-–—") + "…"


def tr_date(iso):
    try:
        y, m, d = (int(x) for x in (iso or "")[:10].split("-"))
        return f"{d} {AYLAR[m - 1]} {y}"
    except (ValueError, IndexError):
        return ""


def tr_runtime(minutes):
    try:
        m = int(minutes)
    except (TypeError, ValueError):
        return ""
    if m <= 0:
        return ""
    h, mm = divmod(m, 60)
    return " ".join(p for p in ((f"{h} saat" if h else ""), (f"{mm} dakika" if mm else "")) if p)


def release_date(d):
    """Türkiye sinema vizyon tarihi (varsa), yoksa TMDB'nin genel çıkış tarihi."""
    found = []
    for c in (d.get("release_dates") or {}).get("results", []):
        if c.get("iso_3166_1") == REGION:
            found += [r["release_date"][:10] for r in c.get("release_dates", [])
                      if r.get("type") in (2, 3) and r.get("release_date")]
    return min(found) if found else (d.get("release_date") or "")


def pick_trailer(d):
    vids = [v for v in (d.get("videos") or {}).get("results", [])
            if v.get("site") == "YouTube" and v.get("type") in ("Trailer", "Teaser")
            and re.fullmatch(r"[\w-]{6,20}", v.get("key") or "")]
    vids.sort(key=lambda v: v.get("published_at") or "", reverse=True)
    vids.sort(key=lambda v: (v.get("iso_639_1") != "tr", v.get("type") != "Trailer", not v.get("official")))
    return vids[0] if vids else None


def _people(d, jobs, limit):
    names = []
    for job in jobs:
        for p in (d.get("credits") or {}).get("crew", []):
            n = (p.get("name") or "").strip()
            if p.get("job") == job and n and n not in names:
                names.append(n)
    return names[:limit]


# ----------------------------------------------------------------------------- yapay zekâ (özgün metin)
class AiError(RuntimeError):
    """Model yanıtı kullanılamaz (boş, kesik, geçersiz JSON). İçerik hatası: yeniden yazdırılır."""


class AiInfraError(AiError):
    """Servis erişilemiyor / yetkisiz / kota bitti: o sağlayıcı bu çalışmada devre dışı bırakılır."""


def ai_providers(env=None):
    env = os.environ if env is None else env
    out = []
    key = (env.get("AI_API_KEY") or "").strip()
    if key:
        out += [{"name": m, "base": AI_BASE, "model": m, "key": key} for m in AI_MODELS]
    if (env.get("GROQ_API_KEY") or "").strip():
        out.append({"name": "groq", "base": "https://api.groq.com/openai/v1", "model": "llama-3.3-70b-versatile",
                    "key": env["GROQ_API_KEY"].strip()})
    if (env.get("OPENROUTER_API_KEY") or "").strip():
        out.append({"name": "openrouter", "base": "https://openrouter.ai/api/v1",
                    "model": "meta-llama/llama-3.3-70b-instruct:free", "key": env["OPENROUTER_API_KEY"].strip()})
    return out


class Ai:
    """OpenAI uyumlu sohbet istemcisi (yalnızca standart kütüphane) + sağlayıcı zinciri.

    Bir sağlayıcı altyapı hatası verirse (401/403/404/400, 429 kota, 5xx, ağ) bu çalışma boyunca devre dışı kalır ve
    sıradaki denenir. Kesilmiş/boş yanıt AiError'dır (aynı sağlayıcıyla yeniden denenebilir).
    """

    def __init__(self, providers, opener=None, sleep=time.sleep, max_calls=None, log=print):
        self.providers, self.dead, self.calls = list(providers), set(), 0
        self.open, self.sleep, self.log = opener or urllib.request.urlopen, sleep, log
        self.max_calls = AI_MAX_CALLS if max_calls is None else max_calls
        self.model = ""

    @property
    def available(self):
        return self.calls < self.max_calls and any(i not in self.dead for i in range(len(self.providers)))

    def complete(self, system, user):
        last = None
        for i, p in enumerate(self.providers):
            if i in self.dead:
                continue
            if self.calls >= self.max_calls:
                break
            try:
                text = self._call(p, system, user)
                self.model = p["model"]
                return text
            except AiInfraError as e:
                self.dead.add(i)
                last = e
                self.log(f"::warning::yapay zekâ sağlayıcısı devre dışı ({p['name']}): {str(e)[:160]}")
        raise AiInfraError(f"kullanılabilir yapay zekâ sağlayıcısı kalmadı: {last}" if last else "yapay zekâ isteği sınırına ulaşıldı")

    def _call(self, p, system, user):
        payload = json.dumps({"model": p["model"], "temperature": AI_TEMPERATURE, "max_tokens": AI_MAX_TOKENS,
                              "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}).encode()
        github = "models.github.ai" in p["base"]
        headers = {"Content-Type": "application/json", "Accept": "application/vnd.github+json" if github else "application/json",
                   "Authorization": "Bearer " + p["key"], "User-Agent": USER_AGENT}
        if github:
            headers["X-GitHub-Api-Version"] = "2022-11-28"
        last = None
        for n in range(3):
            self.calls += 1
            try:
                req = urllib.request.Request(p["base"] + "/chat/completions", data=payload, headers=headers, method="POST")
                with self.open(req, timeout=AI_TIMEOUT) as r:
                    raw = r.read()
                    status = getattr(r, "status", None) or "?"
                    ctype = str(getattr(r, "headers", {}).get("Content-Type", "?")) if hasattr(r, "headers") else "?"
                try:
                    d = json.loads(raw.decode("utf-8"))
                except ValueError:                                 # boş/HTML/akış yanıtı: günlükte görülebilsin
                    last = f"geçersiz yanıt (HTTP {status}, {ctype}, {len(raw)} bayt): {raw[:140].decode('utf-8', 'replace')!r}"
                    self.sleep(2 * (n + 1))
                    continue
            except urllib.error.HTTPError as e:
                if e.code == 429:
                    wait = _retry_after(e)
                    if wait is not None and wait <= 20 and n < 2:      # kısa dakika sınırı: bekle ve yeniden dene
                        self.sleep(wait + 1)
                        continue
                    raise AiInfraError(f"HTTP 429 (kota/istek sınırı) {p['name']}")
                if e.code in (500, 502, 503, 504):
                    last = f"HTTP {e.code}"
                    self.sleep(2 * (n + 1))
                    continue
                try:
                    detail_ = e.read().decode("utf-8", "replace")[:200]
                except Exception:
                    detail_ = ""
                raise AiInfraError(f"HTTP {e.code} {p['name']} {detail_}".strip())
            except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
                last = str(e)
                self.sleep(2 * (n + 1))
                continue
            ch = (d.get("choices") or [{}])[0]
            text = ((ch.get("message") or {}).get("content") or "").strip()
            if ch.get("finish_reason") == "length":
                raise AiError("yanıt token sınırında kesildi")
            if not text:
                raise AiError("model boş yanıt döndürdü")
            return text
        raise AiInfraError(f"yanıt alınamadı: {last} [{p['name']}]")


def extract_json(text):
    """Metindeki ilk dengeli JSON nesnesi (``` çitlerini ve ön/son açıklamaları tolere eder)."""
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", (text or "").strip(), flags=re.I)
    start = t.find("{")
    if start < 0:
        raise AiError("yanıtta JSON nesnesi yok")
    depth, in_str, esc_ = 0, False, False
    for i in range(start, len(t)):
        c = t[i]
        if in_str:
            if esc_:
                esc_ = False
            elif c == "\\":
                esc_ = True
            elif c == '"':
                in_str = False
        elif c == '"':
            in_str = True
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                try:
                    obj = json.loads(t[start:i + 1])
                except ValueError as e:
                    raise AiError(f"geçersiz JSON: {e}")
                if not isinstance(obj, dict):
                    raise AiError("JSON bir nesne değil")
                return obj
    raise AiError("JSON tamamlanmamış")


AI_SYSTEM = """Sen deneyimli bir Türkçe sinema editörüsün. Sana verilen FİLM VERİLERİNDEN yararlanarak tamamen özgün, akıcı ve şık bir film tanıtım yazısı hazırlarsın. Kurallar:

1. YALNIZCA verilen verilerdeki bilgileri kullan. Verilerde olmayan olay, kişi, tarih, sayı, ödül, gişe/bütçe bilgisi, seri/uyarlama/devam filmi bilgisi ekleme; kendi belleğinden bilgi tamamlama. Emin değilsen yazma.
2. Metinde özel isim olarak YALNIZCA verilen film, kişi, rol ve ülke adları geçebilir. Başka kişi, film ya da marka adı yazma. Verilmeyen sayı ve yıl yazma; süre ve puanı verildiği gibi kullan, türetme yapma.
3. SPOILER YOK: finali, ölümleri, sürpriz dönüşleri anlatma. Konu özetini filmin kurulumuyla sınırla.
4. TMDB'deki resmî konu özetini KOPYALAMA. Art arda 6 kelimeden uzun ifadeyi ondan alma; bilgiyi kendi cümlelerinle, farklı cümle yapılarıyla anlat.
5. Kusursuz, doğal Türkçe. Cümle uzunlukları çeşitli olsun. Kalıp giriş, "sonuç olarak/özetle/kısacası", "Bu yazıda", "Elbette", abartılı reklam dili ("mutlaka izleyin", "kaçırmayın"), dolgu ve tekrar YASAK. Yapay zekâ olduğuna dair hiçbir ifade yazma.
6. Yorum bölümü açıklayıcı olsun: filmin türüne özgü atmosferi, ele aldığı temaları, anlatım tonunu, kadronun ve yönetmenin filmdeki yerini, hangi izleyiciye hitap ettiğini verilere dayanarak değerlendir. Puan yalnızca verilmişse ve yalnızca verildiği gibi anılabilir.
7. Metinlerde bağlantı, URL, HTML, markdown (#, *, **), madde işareti karakteri ya da emoji kullanma.
8. SEO (Yoast): giriş paragrafı ve meta açıklama, filmin adını AYNEN içermelidir. Başlık kancası (hook) filmin konusuna özgü, merak uyandıran, 3-6 kelimelik, TAMAMEN KÜÇÜK HARFLİ bir ifadedir; özel isim, rakam, noktalama ve "film/fragman/konu/oyuncu/izle/puan" gibi kalıp sözcükler içermez.
9. Konu özeti İngilizce verilmişse içeriği yalnızca anlamı için kullan; metni baştan, doğal Türkçe ve kendi cümlelerinle yaz.

Çıktın YALNIZCA tek bir JSON nesnesi olsun; öncesinde/sonrasında açıklama ve markdown çiti yok."""

AI_SCHEMA = """{
  "hook": "başlık kancası: konuya özgü 3-6 kelimelik küçük harfli ifade, noktalama/rakam/özel isim yok; biçim örneği (KOPYALAMA): kayıp bir haritanın peşinde",
  "lead": "giriş paragrafı: filmin adını aynen içeren, merak uyandıran özgün 2 cümle (130-380 karakter)",
  "synopsis": ["özgün konu özeti, 2 paragraf, spoiler'sız; her paragraf en az 100 karakter"],
  "review": ["editoryal yorum, 3 paragraf: (1) atmosfer ve temalar, (2) yönetmen ve kadro, (3) anlatım tonu ve beklentiler; her paragraf en az 150 karakter"],
  "highlights": ["3-4 kısa 'öne çıkan' maddesi (her biri 20-120 karakter, nokta ile bitmesin)"],
  "audience": "bu film kimlere hitap ediyor? 1-2 cümle (60-300 karakter)",
  "meta": "meta açıklama: filmin adını aynen içeren özgün tek cümle (100-155 karakter, tam olarak bu aralıkta)"
}"""

_TR_WORDS = ("ve", "bir", "bu", "için", "ile", "olarak", "da", "de", "daha", "gibi", "çok", "ama")
_TR_DAYS = ("Pazartesi", "Salı", "Çarşamba", "Perşembe", "Cuma", "Cumartesi", "Pazar")
_NAME_OK = {"türkiye", "türk", "türkçe", "tmdb", "youtube", "hollywood", "avrupa", "amerika", "amerikan", "fransız",
            "ingiliz", "alman", "italyan", "japon", "kore", "ispanyol"}
_HOOK_BAN = {"film", "filmi", "filmin", "fragman", "konu", "konusu", "oyuncu", "oyuncular", "izle", "indir", "puan", "vizyon",
             "yeni", "tek", "mutlaka", "muhteşem", "harika", "efsane", "en"}
_BANNED = re.compile(r"bu yazıda|bu makalede|aşağıda|sonuç olarak|özetle|kısacası|elbette|tabii ki|yapay zek|dil modeli|"
                     r"mutlaka izle|kaçırmayın|kesinlikle izle|izlemeye değer mi", re.I)
_UNSOURCED = ("oscar", "altın küre", "bafta", "cannes", "ödül", "gişe", "hasılat", "bütçe", "milyon", "milyar", "rekor",
              "uyarlama", "uyarlan", "devam filmi", "serinin", "romanından", "çizgi roman", "gerçek olaylar", "gerçek bir hikâye")
_CAP = re.compile(r"(?<![\wçğıöşüÇĞİÖŞÜ'’])[A-ZÇĞİÖŞÜ][\wçğıöşüÇĞİÖŞÜâîû]*")


def tlower(s):
    return (s or "").replace("İ", "i").replace("I", "ı").lower()


def words(s):
    return re.findall(r"[\wçğıöşü]+", tlower(s))


def longest_run(a, b):
    """İki kelime listesinde en uzun ortak art arda dizinin uzunluğu."""
    best, prev = 0, [0] * (len(b) + 1)
    for x in a:
        cur = [0] * (len(b) + 1)
        for j, y in enumerate(b, 1):
            if x == y:
                cur[j] = prev[j - 1] + 1
                best = max(best, cur[j])
        prev = cur
    return best


def unsupported_names(text, blob):
    """Cümle başında olmayan büyük harfli sözcüklerden (özel isim) kaynak verilerde geçmeyenler."""
    known = set(words(blob)) | _NAME_OK | {tlower(x) for x in AYLAR + list(_TR_DAYS)}
    bad = []
    for sent in re.split(r"(?<=[.!?…])\s+|\n+", text):
        m0 = re.search(r"[^\W\d_]", sent)
        if not m0:
            continue
        for m in _CAP.finditer(sent):
            if m.start() == m0.start():
                continue
            t = tlower(m.group(0))
            if t not in known and m.group(0) not in bad:
                bad.append(m.group(0))
    return bad


def _paras(v):
    if isinstance(v, str):
        v = re.split(r"\n\s*\n", v)
    if not isinstance(v, list):
        return []
    return [" ".join(x.split()) for x in v if isinstance(x, str) and x.strip()]


def ai_validate(obj, facts):
    """-> (temiz metin sözlüğü | None, sorun listesi). Boş sorun listesi = yayına uygun."""
    p = []
    c = {"lead": " ".join(str(obj.get("lead") or "").split()),
         "synopsis": _paras(obj.get("synopsis")), "review": _paras(obj.get("review")),
         "highlights": [" ".join(x.split()).rstrip(" .") for x in (obj.get("highlights") or []) if isinstance(x, str) and x.strip()]
         if isinstance(obj.get("highlights"), list) else [],
         "audience": " ".join(str(obj.get("audience") or "").split()),
         "meta": " ".join(str(obj.get("meta") or "").split())}
    if not 100 <= len(c["lead"]) <= 420:
        p.append(f"lead uzunluğu {len(c['lead'])} (100-420 olmalı)")
    if not 1 <= len(c["synopsis"]) <= 3 or sum(map(len, c["synopsis"])) < 280 or min(map(len, c["synopsis"] or [0])) < 80:
        p.append("synopsis: 1-3 paragraf, toplam en az 280 karakter, her paragraf en az 80 karakter olmalı")
    if not 2 <= len(c["review"]) <= 4 or sum(map(len, c["review"])) < 450 or min(map(len, c["review"] or [0])) < 120:
        p.append("review: 2-4 paragraf, toplam en az 450 karakter, her paragraf en az 120 karakter olmalı")
    if not 3 <= len(c["highlights"]) <= 5 or any(not 15 <= len(x) <= 140 for x in c["highlights"]):
        p.append("highlights: 3-5 madde, her biri 15-140 karakter olmalı")
    if not 50 <= len(c["audience"]) <= 340:
        p.append("audience 50-340 karakter olmalı")
    if not 100 <= len(c["meta"]) <= 155:
        p.append(f"meta {len(c['meta'])} karakter (100-155 olmalı)")
    key = tlower(facts["title"])
    if key not in tlower(c["lead"]):
        p.append("lead film adını aynen içermeli (SEO)")
    if key not in tlower(c["meta"]):
        p.append("meta film adını aynen içermeli (SEO)")
    c["hook"] = " ".join(str(obj.get("hook") or "").split()).strip(" ,.")
    if facts["hook_room"] >= HOOK_MIN:
        if not re.fullmatch(r"[a-zçğıöşüâîû]+(?: [a-zçğıöşüâîû]+){2,5}", c["hook"]):
            p.append("hook: 3-6 kelime, yalnızca küçük harf ve boşluk olmalı (noktalama, rakam, büyük harf/özel isim yok)")
        elif not HOOK_MIN <= len(c["hook"]) <= facts["hook_room"]:
            p.append(f"hook {len(c['hook'])} karakter ({HOOK_MIN}-{facts['hook_room']} olmalı)")
        elif set(words(c["hook"])) & _HOOK_BAN:
            p.append("hook'ta yasak kalıp sözcük var: " + ", ".join(sorted(set(words(c["hook"])) & _HOOK_BAN)))
    else:
        c["hook"] = ""
    allt = "\n".join([c["lead"], c["audience"], c["meta"], c["hook"]] + c["synopsis"] + c["review"] + c["highlights"])
    if p:
        return None, p
    blob = facts["blob"]
    if re.search(r"https?://|www\.|<[a-z/!]|\*\*|^\s*#|[\u2022\U0001F300-\U0001FAFF]", allt, re.M):
        p.append("metinde URL, HTML, markdown ya da emoji var")
    m = _BANNED.search(allt)
    if m:
        p.append(f"yasak ifade: '{m.group(0)}'")
    lw = words(allt)
    if sum(lw.count(w) for w in _TR_WORDS) < max(6, len(lw) // 40):
        p.append("metin Türkçe görünmüyor")
    src = words(facts["overview"] + " " + facts["tagline"])
    run = longest_run(lw, src)
    if run > 7:
        p.append(f"TMDB metninden {run} kelimelik art arda kopya var (en fazla 7)")
    known_nums = set(re.findall(r"\d+(?:[.,]\d+)?", blob))
    nums = [n for n in re.findall(r"\d+(?:[.,]\d+)?", allt) if n not in known_nums and n.replace(",", ".") not in known_nums]
    if nums:
        p.append("verilerde olmayan sayı: " + ", ".join(dict.fromkeys(nums)))
    lowblob = tlower(blob)
    un = [w for w in _UNSOURCED if w in tlower(allt) and w not in lowblob]
    if un:
        p.append("verilerde olmayan iddia konusu: " + ", ".join(un))
    names = unsupported_names(allt, blob)
    if names:
        p.append("verilerde olmayan özel isim: " + ", ".join(names[:6]))
    if p:
        return None, p
    return c, []


def ai_user_prompt(facts, feedback=""):
    f = facts
    lines = [f"Ad: {f['title']}"]
    if f["orig"]:
        lines.append(f"Özgün ad: {f['orig']}")
    for lbl, val in (("Yıl", f["year"]), ("Vizyon tarihi (Türkiye)" if REGION == "TR" else "Vizyon tarihi", f["rel_txt"]), ("Süre", f["runtime"]),
                     ("Türler", ", ".join(f["genres"])), ("Yapımcı ülke", ", ".join(f["countries"])),
                     ("Slogan", f["tagline"]), ("Yönetmen", ", ".join(f["directors"])), ("Senaryo", ", ".join(f["writers"]))):
        if val:
            lines.append(f"{lbl}: {val}")
    if f["cast"]:
        lines.append("Oyuncular (rol): " + "; ".join(f"{c['name']}" + (f" ({c['role']})" if c["role"] else "") for c in f["cast"][:8]))
    lines.append("TMDB izleyici puanı: " + (f"{f['score_txt']} / 10 ({f['votes_txt']} oy)" if f["score"] else "yok (puan yazma)"))
    lines.append("")
    lines.append("RESMÎ KONU ÖZETİ" + (" (İNGİLİZCE; Türkçe ve özgün yaz)" if f["foreign"] else "") +
                 " (yalnızca anlamı için kullan, cümlelerini kopyalama):\n" + f["overview"])
    lines.append("Başlık kancası (hook) için en fazla karakter: " + (str(f["hook_room"]) if f["hook_room"] >= HOOK_MIN else "kanca YAZMA, hook alanını boş bırak"))
    names = [f["title"], f["orig"]] + f["directors"] + f["writers"] + [c["name"] for c in f["cast"]] + \
            [c["role"] for c in f["cast"] if c["role"]] + f["countries"]
    out = ("FİLM VERİLERİ (tek kaynağın budur)\n" + "\n".join(lines) +
           "\n\nMetinde geçebilecek özel isimler: " + "; ".join(dict.fromkeys(n for n in names if n)) +
           "\n\nÇıktı şeması (YALNIZCA bu JSON):\n" + AI_SCHEMA)
    if feedback:
        out += "\n\nÖNCEKİ DENEME REDDEDİLDİ. Şu sorunları gider: " + feedback
    return out


def ai_write(ai, facts, log=print):
    """Özgün metin sözlüğü ya da None (yapay zekâ yok/erişilemiyor/doğrulamadan geçmedi)."""
    if not ai:
        return None
    feedback = ""
    for attempt in range(AI_REVISIONS + 1):
        if not ai.available:
            return None
        try:
            obj = extract_json(ai.complete(AI_SYSTEM, ai_user_prompt(facts, feedback)))
        except AiInfraError as e:
            log(f"::warning::yapay zekâ erişilemiyor: {str(e)[:160]}")
            return None
        except AiError as e:
            feedback = str(e)
            continue
        clean, problems = ai_validate(obj, facts)
        if clean:
            clean["model"] = ai.model
            return clean
        feedback = "; ".join(problems[:6])
        log(f"  metin reddedildi ({attempt + 1}. deneme): {feedback[:200]}")
    return None


# ----------------------------------------------------------------------------- makale
def join_tr(items):
    items = [x for x in items if x]
    return items[0] if len(items) == 1 else (", ".join(items[:-1]) + " ve " + items[-1] if items else "")


def num_tr(n):
    return f"{n:,}".replace(",", ".")


def film_facts(d, kind, now):
    """TMDB ayrıntısından makale/yapay zekâ için temiz veri sözlüğü."""
    title = " ".join((d.get("title") or "").split())
    orig = " ".join((d.get("original_title") or "").split())
    raw = (d.get("overview") or "").replace("\r", "")
    paras = [" ".join(p.split()) for p in re.split(r"\n\s*\n", raw) if p.strip()]
    rel = release_date(d)
    cast = sorted((d.get("credits") or {}).get("cast", []), key=lambda c: c.get("order", 999))
    cast = [{"name": c["name"].strip(), "role": (c.get("character") or "").strip(), "pic": c.get("profile_path")}
            for c in cast if (c.get("name") or "").strip()][:CAST_LIMIT]
    try:
        avg, votes = float(d.get("vote_average") or 0), int(d.get("vote_count") or 0)
    except (TypeError, ValueError):
        avg, votes = 0.0, 0
    score = round(avg, 1) if votes >= MIN_VOTES and avg > 0 else None
    f = {"mid": d.get("id"), "title": title, "orig": orig if orig and orig != title else "", "paras": paras,
         "overview": " ".join(paras), "tagline": " ".join((d.get("tagline") or "").split()),
         "year": (d.get("release_date") or rel or "")[:4], "rel_iso": rel, "rel_txt": tr_date(rel),
         "runtime": tr_runtime(d.get("runtime")), "minutes": d.get("runtime") or "",
         "genres": [g["name"] for g in d.get("genres") or [] if g.get("name")],
         "countries": [COUNTRIES.get(c.get("name"), c.get("name")) for c in d.get("production_countries") or [] if c.get("name")],
         "directors": _people(d, ("Director",), 3), "writers": _people(d, ("Screenplay", "Writer"), 3), "cast": cast,
         "score": score, "votes": votes, "score_txt": f"{score:.1f}".replace(".", ",") if score else "",
         "votes_txt": num_tr(votes), "foreign": bool(d.get("_foreign"))}
    f["upcoming"] = (rel > now.strftime("%Y-%m-%d")) if rel else (kind == "upcoming")   # vizyon tarihi gelecekte mi
    f["has_trailer"], f["has_cast"] = bool(pick_trailer(d)), bool(cast)
    f["title_suffix"] = "" if tlower(title).endswith(("filmi", "film")) else " Filmi"
    f["hook_room"] = SEO_TITLE_MAX - len(title) - len(f["title_suffix"]) - 2      # yapay zekâ kancası için ayrılan azami uzunluk (SEO_TITLE_MAX içinde kalması için temkinli hesap)
    blob_parts = [title, orig, f["overview"], f["tagline"], f["year"], f["rel_txt"], f["runtime"], str(f["minutes"]), "10",
                  " ".join(f["genres"]), " ".join(f["countries"]), " ".join(f["directors"]), " ".join(f["writers"]),
                  " ".join(c["name"] + " " + c["role"] for c in cast)]
    if score:
        blob_parts += [f["score_txt"], f"{score:.1f}", f["votes_txt"], str(votes)]
    f["blob"] = " ".join(x for x in blob_parts if x)
    return f


# --- Yapay zekâsız editoryal metin: tür sözlüğü + verilerden derlenen, filme özgü, yanlış bilgi içermeyen şablonlar -----------------
# Her cümle ya TMDB verisinden (ad, tür, süre, tarih, kadro, puan) ya da türün genel özelliğinden gelir. Filmin içeriği hakkında
# izlenmeden kesin hüküm verilmez. Özel isimlere Türkçe ek getirilmez ("X yönetmenliğinde", "Y karakterini X canlandırıyor").
GENRE_TR = {   # tür: (anlatım tarzı, genel tür özelliği cümlesi, hedef kitle)
    "Aksiyon": ("tempolu ve hareketli bir anlatım", "Aksiyon türündeki yapımlar genellikle tempolu sahneler ve hareketli bir anlatımla öne çıkar.", "aksiyon severler"),
    "Macera": ("keşif ve yolculuk duygusu taşıyan bir anlatım", "Macera türü, keşif ve yolculuk duygusunu merkeze alan hikâyeleriyle bilinir.", "macera filmlerinden hoşlananlar"),
    "Animasyon": ("görsel hayal gücünü öne çıkaran bir anlatım", "Animasyon yapımları, görsel hayal gücünü ve renkli bir dünya kurgusunu öne çıkarır.", "animasyon severler"),
    "Komedi": ("hafif tonlu, güldürü ağırlıklı bir anlatım", "Komedi türündeki yapımlar genellikle hafif tonlu ve güldürü ağırlıklı bir anlatımla izleyiciyle buluşur.", "komediyi sevenler"),
    "Suç": ("suç dünyasının gerilimini işleyen bir atmosfer", "Suç türü, kurallarla çatışan karakterleri ve gerilimli bir atmosferi ön plana çıkarır.", "suç ve polisiye meraklıları"),
    "Belgesel": ("gerçek olaylara ve gözleme dayalı bir anlatım", "Belgesel türü, gerçek olaylara ve gözleme dayalı bir anlatım sunar.", "belgesel meraklıları"),
    "Dram": ("duygusal derinliği ön plana çıkaran bir anlatım", "Dram türündeki yapımlar duygusal derinliği ve karakterlerin iç dünyasını ön plana çıkarır.", "dramatik hikâyeleri sevenler"),
    "Aile": ("herkesin izleyebileceği sıcak bir ton", "Aile filmleri, her yaştan izleyiciye hitap eden sıcak bir tonla tanınır.", "aileyle birlikte film izlemek isteyenler"),
    "Fantastik": ("hayal gücüne yaslanan bir dünya kurgusu", "Fantastik türü, hayal gücüne yaslanan dünyalar ve olağanüstü unsurlarla ilerler.", "fantastik evrenleri sevenler"),
    "Tarih": ("geçmişin atmosferini yansıtan bir anlatım", "Tarih türü, geçmişin atmosferini ve dönemin koşullarını perdeye taşır.", "tarih meraklıları"),
    "Korku": ("ürperti ve gerilim üzerine kurulu bir atmosfer", "Korku türü, ürperti ve gerilim üzerine kurulu bir atmosferle ilerler.", "korku filmi severler"),
    "Müzik": ("müziğin eşlik ettiği bir anlatım", "Müzik temalı yapımlarda şarkılar ve performanslar anlatımın önemli bir parçasıdır.", "müzik temalı filmleri sevenler"),
    "Gizem": ("merak ve sır perdesi üzerine kurulu bir anlatım", "Gizem türü, merak uyandıran sorular ve çözülmeyi bekleyen sırlar etrafında şekillenir.", "gizem meraklıları"),
    "Romantik": ("duygusal ve romantik bir ton", "Romantik filmler, duygusal bağlara ve ilişkilere odaklanan bir tonla öne çıkar.", "romantik hikâyeleri sevenler"),
    "Bilim Kurgu": ("hayal gücü ve teknolojiyle harmanlanan bir kurgu", "Bilim kurgu türü, hayal gücünü teknoloji ve gelecek fikriyle harmanlar.", "bilim kurgu meraklıları"),
    "Gerilim": ("merak ve gerilim dolu bir anlatım", "Gerilim türü, seyirciyi koltuğa bağlayan bir merak ve gerilim duygusu üzerine kuruludur.", "gerilimi sevenler"),
    "Savaş": ("savaşın atmosferini yansıtan bir anlatım", "Savaş türü, çatışma ortamının atmosferini ve karakterler üzerindeki etkisini işler.", "savaş sineması takipçileri"),
    "Vahşi Batı": ("western atmosferi taşıyan bir anlatım", "Vahşi Batı türü, western atmosferini ve o dünyanın kurallarını perdeye taşır.", "western severler"),
}
_HOOK_RE = re.compile(r"[a-zçğıöşüâîû]+(?: [a-zçğıöşüâîû]+){2,5}")
_ROLE_BAD = re.compile(r"[()/\d]|\b(voice|uncredited|archive|self|himself|herself|narrator|additional|extra)\b", re.I)


def pick(seed, slot, options):
    """Aynı film için hep aynı, filmler arasında farklı seçim (yeniden derlemede metin değişmez)."""
    return options[zlib.crc32(f"{seed}:{slot}".encode()) % len(options)]


def _clean_role(r):
    r = " ".join((r or "").split())
    return "" if (not r or len(r) > 40 or _ROLE_BAD.search(r)) else r


STATUS_HOOK = {True: ("çıkıyor", "vizyona giriyor"), False: ("vizyonda", "sinemalarda")}   # (öncelikli, yedek): yalnızca harf ve boşluk


def fallback_hook(f):
    """Başlık kancası: vizyon durumuna uygun, noktalamasız kısa ifade ('çıkıyor' / 'vizyonda'); sığmazsa boş."""
    room = SEO_TITLE_MAX - len(clean_title(f["title"])) - 1
    for h in STATUS_HOOK[bool(f.get("upcoming"))]:
        if len(h) <= room:
            return h
    return ""


def fallback_text(f, now):
    """Yapay zekâ olmadan, yalnızca TMDB verisinden filme özgü editoryal metin (konu özeti dışında hepsi derlenir)."""
    seed, title = f["mid"], f["title"]
    gl = [g for g in f["genres"] if g in GENRE_TR][:2]
    gtxt = tlower(join_tr(gl)) if gl else ""
    upcoming = bool(f["rel_iso"]) and f["rel_iso"] > now.strftime("%Y-%m-%d")
    when = (f"{f['rel_txt']} tarihinde vizyona " + ("girecek" if upcoming else "girdi")) if f["rel_txt"] and f["rel_iso"] else ""
    country = next((c for c in f["countries"] if c in COUNTRIES.values()), "")
    prod = f"{country} yapımı " if country else (f"{f['year']} yapımı " if f["year"] else "")
    dirs, writers = join_tr(f["directors"]), join_tr(f["writers"])
    names = [c["name"] for c in f["cast"]]
    cast3, cast2 = join_tr(names[:3]), join_tr(names[:2])
    roles = [(_clean_role(c["role"]), c["name"]) for c in f["cast"][:4]]
    roles = [(r, n) for r, n in roles if r and tlower(r) != tlower(n)][:2]

    # --- giriş
    kind = f"{gtxt} türünde bir film" if gtxt else "bir film"
    s1a = f"{title}, {prod}{kind}" + (f"; {when}." if when else ".")
    s1b = f"{_cap_tr(gtxt)} türündeki {title}, {when}." if (gtxt and when) else s1a
    s1 = pick(seed, "s1", [s1a, s1b])
    cast_s = (pick(seed, "s2", [f"Yönetmen koltuğunda {dirs} var; kadroda {cast3} gibi isimler yer alıyor.",
                                f"{dirs} yönetmenliğindeki yapımın kadrosunda {cast3} yer alıyor."]) if dirs and cast3 else
              (f"Yönetmen koltuğunda {dirs} var." if dirs else (f"Kadroda {cast3} gibi isimler yer alıyor." if cast3 else "")))
    tone_s = GENRE_TR[gl[0]][1] if gl else ""
    lead = " ".join(x for x in (s1, cast_s, tone_s) if x)

    # --- yorum: (1) tür ve atmosfer, (2) yönetmen-kadro, (3) süre-vizyon-puan
    review = []
    if gl:
        tone = GENRE_TR[gl[0]][0]
        p1 = (f"{title}, {gtxt} türlerini bir araya getirdiği için {tone} arayan izleyiciye hitap ediyor. {GENRE_TR[gl[1]][1]}"
              if len(gl) == 2 else f"{title}, {gtxt} türünde olduğundan {tone} arayan izleyiciye hitap ediyor.")
        review.append(p1)
    who = []
    if dirs:
        who.append(f"Yönetmen koltuğunda {dirs} oturuyor.")
    if writers:
        who.append(f"Senaryo {writers} imzasını taşıyor.")
    if len(names) >= 2:
        who.append(f"Başrollerde {cast2} yer alıyor" + (
            f"; " + ", ".join(f"{r} karakterini {n}" for r, n in roles) + " canlandırıyor." if roles else "."))
    elif len(names) == 1:
        who.append(f"Kadroda {names[0]} yer alıyor.")
    if who:
        review.append(" ".join(who))
    facts_p = []
    if f["runtime"]:
        m = int(f["minutes"] or 0)
        facts_p.append(f"{f['runtime']} süren film, " + ("kısa sayılabilecek bir süreye sahip." if m <= 90 else
                       "standart bir film uzunluğuna sahip." if m <= 135 else "uzun soluklu bir yapım olarak öne çıkıyor."))
    if f["score"]:
        sc = f["score"]
        read = ("yüksek bir ilgi gördüğünü" if sc >= 7.5 else "olumlu karşılandığını" if sc >= 6.5 else
                "izleyici arasında karışık yorumlar aldığını" if sc >= 5.5 else "izleyici beklentisini sınırlı karşıladığını")
        facts_p.append(f"TMDB izleyicileri {f['votes_txt']} oyla filme 10 üzerinden {f['score_txt']} puan verdi; bu puan filmin {read} gösteriyor.")
    elif upcoming:
        facts_p.append("Henüz vizyona girmediği için izleyici puanı oluşmadı.")
    else:
        facts_p.append("Henüz yeterli sayıda oy olmadığı için izleyici puanı oluşmadı.")
    review.append(" ".join(facts_p))
    review = [p for p in review if p]

    # --- öne çıkanlar ve kimler izlemeli
    hl = []
    if gl:
        hl.append(f"Tür: {gtxt}")
    if dirs:
        hl.append(f"Yönetmen: {dirs}")
    if names:
        hl.append(f"Oyuncular: {join_tr(names[:3])}")
    if f["runtime"]:
        hl.append(f"Süre: {f['runtime']}")
    if f["score"]:
        hl.append(f"TMDB puanı: {f['score_txt']} / 10")
    elif f["rel_txt"]:
        hl.append(f"Vizyon tarihi: {f['rel_txt']}")
    aud = ""
    if gl:
        aud = f"{title}, {join_tr([GENRE_TR[g][2] for g in gl])} için uygun bir seçim."
        m = int(f["minutes"] or 0)
        if m and m <= 90:
            aud += " Kısa süresi, zamanı kısıtlı olanlar için de uygun."
        elif m >= 150:
            aud += " Uzun süresi nedeniyle izlemeden önce zaman ayırmakta fayda var."

    # --- meta açıklama (Yoast: 100-155 karakter, film adı içerir)
    heads = ([f"{title}, {dirs} yönetmenliğinde {gtxt} türünde bir film." if dirs and gtxt else "",
              f"{title}, {dirs} yönetmenliğinde bir film." if dirs else "",
              f"{title}, {gtxt} türünde bir film." if gtxt else "", f"{title} filmi."])
    mids = [f"{cast3} rol alıyor." if cast3 else "", f"{cast2} rol alıyor." if cast2 else "", ""]
    tails = ["Konusu, oyuncuları ve izleyici puanı bu sayfada.", "Konusu ve oyuncu kadrosu bu sayfada.", "Konusunu ve oyuncularını öğrenin."]
    meta = ""
    for h in heads:
        for m_ in mids:
            for t_ in tails:
                cand = " ".join(x for x in (h, m_, t_) if x)
                if h and 100 <= len(cand) <= 155:
                    meta = cand
                    break
            if meta:
                break
        if meta:
            break
    if not meta:
        meta = shorten(f"{title} filmi. {f['overview']}")
    return {"lead": lead, "synopsis": f["paras"], "review": review, "highlights": hl, "audience": aud,
            "hook": fallback_hook(f), "meta": meta}


_TITLE_SMALL = {"ve", "ile", "de", "da", "ki", "mi", "mı", "mu", "mü", "ya", "veya"}


def _cap_tr(w):
    return ("İ" if w[0] == "i" else "I" if w[0] == "ı" else w[0].upper()) + w[1:]


def title_case_tr(s):
    """Türkçe başlık biçimi: her sözcüğün baş harfi büyük (bağlaçlar hariç); i/ı doğru büyütülür."""
    return " ".join(w if (i and w in _TITLE_SMALL) else _cap_tr(w) for i, w in enumerate(s.split()))


def clean_title(name):
    """Başlık için film adı: boşluklar sadeleşir, ' - ' gibi ayraçlar kalkar, sondaki işaretler atılır (adın kendi noktalaması korunur)."""
    n = " ".join((name or "").split())
    n = re.sub(r"\s+[-–—|]\s+", " ", n)
    return n.rstrip(" .,;:!?-–—|/") or " ".join((name or "").split())


def _title_tails(f):
    """Başlık sonu: yalnızca makalede gerçekten bulunan bölümler anılır (uzundan kısaya)."""
    t, c = f.get("has_trailer"), f.get("has_cast")
    if t and c:
        return ("fragman konusu ve oyuncu kadrosu", "fragman konusu ve oyuncuları", "fragman ve konusu",
                "fragman konusu", "fragman", "")
    if t:
        return ("fragman konusu ve film bilgileri", "fragman ve konusu", "fragman konusu", "fragman", "")
    if c:
        return ("konusu oyuncu kadrosu ve film bilgileri", "konusu ve oyuncu kadrosu", "konusu ve oyuncuları",
                "konusu ve kadrosu", "konusu", "")
    return ("konusu ve tüm film bilgileri", "konusu ve film bilgileri", "konusu ve detayları", "konusu", "")


def _title_candidates(f, name, hook=""):
    """Aday başlıklar, tercih sırasıyla: önce (varsa) yapay zekâ kancası, sonra vizyon durumu ifadeleri."""
    own = " ".join((hook or "").split()).strip(" ,.;:-–—|!?")
    status = list(STATUS_HOOK[bool(f.get("upcoming"))])
    groups = [[own]] if own and own not in status else []
    groups.append(([own] if own in status else []) + [h for h in status if h != own])
    out = []
    for group in groups:
        for tail in _title_tails(f):
            for h in group:
                forms = [f"{name} {h}"]
                if not tlower(name).endswith(("film", "filmi")):          # 'Gece Filmi filmi' gibi yinelenen sözcük olmasın
                    forms.append(f"{name} filmi {h}")
                    if h == "çıkıyor":
                        forms.append(f"{name} filmi ne zaman çıkıyor")
                out += [x + (f" {tail}" if tail else "") for x in forms]
    return out + [name]


def seo_title(f, hook=""):
    """Yoast uyumlu SEO başlığı: SEO_TITLE_MIN–SEO_TITLE_MAX karakter (50–60), araya/sona işaret girmez.
    Örnek: 'Rafadan Tayfa: Gordion çıkıyor fragman konusu ve oyuncuları'. Aralığa giren en zengin biçim seçilir;
    hiçbiri girmezse en uzun sığan biçim, o da yoksa yalnızca film adı (ad asla kesilmez)."""
    name = clean_title(f["title"])
    cands = _title_candidates(f, name, hook)
    for c in cands:
        if SEO_TITLE_MIN <= len(c) <= SEO_TITLE_MAX:
            return c
    fit = [c for c in cands if len(c) <= SEO_TITLE_MAX]
    return max(fit, key=len) if fit else name


def stars(score):
    n = max(0, min(10, int(round(score))))
    return "★" * n + "☆" * (10 - n)


def score_label(score):
    return "Çok Beğenildi" if score >= 7.5 else "Beğenildi" if score >= 6.5 else "Karışık" if score >= 5.5 else "Düşük Puan"


def cast_grid(cast, cols=3):
    """Oyuncuları üç sütunlu kartlarda, fotoğraf ve ad/rol satırlarını ayırarak sunar."""
    rows = []
    for i in range(0, len(cast), cols):
        chunk = cast[i:i + cols]
        pictures, identities = [], []
        for c in chunk:
            name, role = esc(c["name"]), esc(c["role"])
            if c["pic"]:
                portrait = (
                    f'<img alt="{name}" height="180" loading="lazy" decoding="async" '
                    f'src="{IMG}/h632{c["pic"]}" width="120" '
                    'style="display:block;width:100%;max-width:120px;height:auto;'
                    'margin:0 auto;border-radius:12px;object-fit:cover;" />'
                )
            else:
                portrait = (
                    '<div style="width:100%;max-width:120px;min-height:150px;margin:0 auto;'
                    'display:flex;align-items:center;justify-content:center;background:#edf1f7;'
                    'border:1px solid #dce3ed;border-radius:12px;color:#667085;font-size:12px;'
                    'line-height:1.4;padding:10px;">Fotoğraf bulunmuyor</div>'
                )
            pictures.append(
                '<td align="center" valign="bottom" style="width:33.333%;padding:12px 7px 5px;'
                'vertical-align:bottom;background:#f7f9fc;border:1px solid #e7ecf3;border-bottom:0;'
                'border-radius:12px 12px 0 0;">' + portrait + '</td>'
            )
            identities.append(
                '<td align="center" valign="top" style="width:33.333%;padding:8px 7px 12px;'
                'vertical-align:top;background:#f7f9fc;border:1px solid #e7ecf3;border-top:0;'
                'border-radius:0 0 12px 12px;">'
                f'<div style="color:#17243b;font-size:14px;line-height:1.4;"><b>{name}</b></div>'
                + (f'<div style="color:#667085;font-size:12px;line-height:1.45;margin-top:4px;">{role}</div>' if role else '')
                + '</td>'
            )
        while len(pictures) < cols:
            pictures.append('<td style="width:33.333%;padding:6px;"></td>')
            identities.append('<td style="width:33.333%;padding:6px;"></td>')
        rows.append('<tr>' + ''.join(pictures) + '</tr>')
        rows.append('<tr>' + ''.join(identities) + '</tr>')
    return (
        '<table role="presentation" border="0" cellpadding="0" cellspacing="8" '
        'style="width:100%;table-layout:fixed;border-collapse:separate;border-spacing:8px;">'
        '<tbody>\n' + '\n'.join(rows) + '\n</tbody></table>'
    )


def build_article(d, kind, now, keep=None, ai=None, final=True, text=None, log=print):
    """TMDB film ayrıntısından (rec, body) üretir. Uygun değilse (None, neden) döner.

    ai: yapay zekâ istemcisi (None = yapılandırılmamış, güvenli TMDB metni kullanılır).
    final: False iken yapay zekâ metni alınamazsa makale yayınlanmaz ((None, "ai_yok") döner; sonra yeniden denenir).
    text: önceden üretilmiş özgün metin (yeniden derlemede yapay zekâ çağrılmaz).
    """
    f = film_facts(d, kind, now)
    mid, title = f["mid"], f["title"]
    if not mid or not title:
        return None, "bos_ad"
    if text is None and len(f["overview"]) < MIN_OVERVIEW_CHARS:
        return None, "konu_kisa"
    poster, back = d.get("poster_path"), d.get("backdrop_path")
    if not poster:
        return None, "afis_yok"

    gaps = []
    if text is None and ai is not None:
        text = ai_write(ai, f, log)
        if text is None:
            if keep is not None or not final:
                return None, "ai_yok"          # yenilemede eski içerik korunur; yeni filmde sonra yeniden denenir
            gaps.append("yorum")
    if text is None and f["foreign"]:
        return None, "konu_kisa"                   # İngilizce özet yalnızca özgün Türkçe metin için kullanılır; yapay zekâ yoksa yayınlanmaz
    if text is None:
        text = fallback_text(f, now)
        ai_made = False
    else:
        ai_made = True

    t = esc(title)
    link = f"https://www.themoviedb.org/movie/{mid}"
    hero_src = f"{IMG}/w1280{back}" if back else f"{IMG}/w780{poster}"
    hero_dim = (1280, 720) if back else (780, 1170)
    out = [
        f'<div class="separator" style="clear:both;text-align:center;margin:0 0 22px;">'
        f'<a href="{IMG}/original{back or poster}" rel="noopener noreferrer" target="_blank">'
        f'<img alt="{t}{" filminden bir kare" if back else " afişi"}" decoding="async" height="{hero_dim[1]}" src="{hero_src}" '
        f'style="display:block;width:100%;max-width:100%;height:auto;margin:0 auto;border:0;'
        f'border-radius:16px;box-shadow:0 12px 34px rgba(18,35,65,.16);" '
        f'width="{hero_dim[0]}" /></a></div>',
        '<div class="bb-film-article" style="max-width:900px;margin:0 auto;color:#263247;'
        'font-family:Arial,Helvetica,sans-serif;font-size:16px;line-height:1.75;">',
        '<p style="display:inline-block;margin:0 0 14px;padding:5px 11px;background:#edf3ff;'
        'border:1px solid #d9e5ff;border-radius:999px;color:#244f9e;font-size:11px;'
        'font-weight:700;letter-spacing:1px;">SİNEMA REHBERİ · FİLM DOSYASI</p>'
    ]
    out.append(
        '<div style="margin:0 0 22px;padding:18px 20px;background:#f5f8fd;'
        'border:1px solid #e4ebf5;border-left:4px solid #315da8;border-radius:12px;">'
        f'<p style="margin:0;color:#25344d;font-size:17px;line-height:1.8;font-weight:600;">'
        f'{esc(text["lead"], quote=False)}</p></div>'
    )
    tag = f["tagline"]
    if tag:
        out.append(f"<blockquote><p><i>{esc(tag, quote=False)}</i></p></blockquote>")

    # --- TMDB puanı
    if f["score"]:
        out.append(
            '<div style="margin:22px 0;padding:18px;text-align:center;background:#101d33;'
            'border:1px solid #263a5b;border-radius:14px;color:#fff;">'
            f'<div style="color:#f5c76a;font-size:20px;letter-spacing:3px;line-height:1.4;">{stars(f["score"])}</div>'
            f'<div style="margin:3px 0;color:#fff;font-size:30px;line-height:1.25;font-weight:700;">'
            f'{f["score_txt"]}<span style="font-size:14px;color:#c6d1e2;"> / 10</span></div>'
            f'<div style="color:#c6d1e2;font-size:12px;">TMDB izleyici puanı · {f["votes_txt"]} oy · '
            f'{score_label(f["score"])}</div></div>'
        )
    else:
        out.append(
            '<div style="margin:22px 0;padding:14px 16px;text-align:center;background:#f5f7fa;'
            'border:1px solid #e4e8ef;border-radius:12px;color:#667085;">'
            '<b style="color:#344054;">TMDB puanı:</b> Henüz yeterli oy bulunmuyor</div>'
        )

    # --- film bilgileri (afiş solda, bilgiler sağda)
    facts_txt = " • ".join(x for x in (f["year"], f["runtime"], ", ".join(f["countries"][:2])) if x)
    rows = [("Tür", ", ".join(f["genres"])), ("Künye", facts_txt), ("Vizyon Tarihi", f["rel_txt"]),
            ("TMDB Puanı", f"{f['score_txt']} / 10 ({f['votes_txt']} oy)" if f["score"] else "Henüz yeterli oy yok")]
    if f["orig"]:
        rows.append(("Diğer Adı", f["orig"]))
    rows += [("Yönetmen", ", ".join(f["directors"])), ("Senarist", ", ".join(f["writers"]))]
    rows = [(a, b) for a, b in rows if b]
    out.append(f'<h2 style="margin:30px 0 14px;padding:0 0 9px;border-bottom:2px solid #e8edf5;'
               f'color:#172b4d;font-size:22px;line-height:1.35;font-weight:700;">{t} Film Bilgileri</h2>')
    trs = []
    for i, (lbl, val) in enumerate(rows):
        pic = ""
        if i == 0 and back:
            pic = (f'<td rowspan="{len(rows)}" valign="top" style="width: 34%; padding: 6px 14px 6px 0;">'
                   f'<a href="{IMG}/original{poster}" rel="noopener" target="_blank">'
                   f'<img alt="{t} afişi" height="390" src="{IMG}/w500{poster}" width="260" '
                   'style="max-width: 100%; height: auto; border-radius: 10px;" /></a></td>')
        trs.append(f'<tr>{pic}<td valign="top" style="padding: 6px 8px; white-space: nowrap;"><b>{lbl}</b></td>'
                   f'<td valign="top" style="padding: 6px 8px;">{esc(val, quote=False)}</td></tr>')
    out.append('<table border="0" cellpadding="0" cellspacing="0" style="width: 100%;"><tbody>\n' + "\n".join(trs) + "\n</tbody></table>")

    # --- konu (özgün özet) + fragman
    out.append(f'<h2 style="margin:30px 0 14px;padding:0 0 9px;border-bottom:2px solid #e8edf5;'
               f'color:#172b4d;font-size:22px;line-height:1.35;font-weight:700;">{t} Konusu</h2>')
    out += [f'<p style="margin:0 0 15px;color:#344054;font-size:16px;line-height:1.85;">'
            f'{esc(p, quote=False)}</p>' for p in text["synopsis"]]
    tr = pick_trailer(d)
    if tr:
        k = tr["key"]
        watch = f"https://www.youtube.com/watch?v={k}"
        if VIDEO_MODE == "thumb":        # iframe'i silen okuyucular için: tıklanabilir önizleme görseli + bağlantı
            video = (f'<p style="text-align: center;"><a href="{watch}" rel="noopener" target="_blank">'
                     f'<img alt="{t} fragmanını izle" height="360" src="https://img.youtube.com/vi/{k}/hqdefault.jpg" '
                     f'style="max-width: 100%; height: auto; border-radius: 10px;" width="480" /></a></p>')
            video += (f'<p style="text-align: center;"><a href="{watch}" rel="noopener" target="_blank">'
                      f'{t} fragmanını YouTube\'da izle</a></p>')
        else:                            # gömülü YouTube VİDEO oynatıcısı: Blogger'ın kendi video kodu (stil silinse de görünür, stil varsa 16:9 sığar)
            video = ('<div class="separator" style="clear: both; text-align: center; margin: 12px 0;">'
                     '<iframe allow="accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture; web-share" '
                     'allowfullscreen="" class="BLOG_video_class" frameborder="0" height="360" loading="lazy" '
                     f'src="https://www.youtube.com/embed/{k}" '
                     'referrerpolicy="strict-origin-when-cross-origin" '
                     'style="display:block;width:100%;max-width:720px;height:auto;aspect-ratio: 16 / 9;'
                     'margin:0 auto;border:0;border-radius:10px;" '
                     f'title="{t} fragmanı" width="640" youtube-src-id="{k}"></iframe></div>')
        out.append(video)
    else:
        gaps.append("fragman")

    # --- yorum (özgün değerlendirme)
    if text["review"]:
        out.append(f"<h2>{t} Hakkında Yorum</h2>" if ai_made else f"<h2>{t} Hakkında Bilmeniz Gerekenler</h2>")
        out += [f"<p>{esc(p, quote=False)}</p>" for p in text["review"]]
    if text["highlights"]:
        out.append("<h3>Öne Çıkanlar</h3>\n<ul>\n" + "\n".join(f"<li>{esc(x, quote=False)}</li>" for x in text["highlights"]) + "\n</ul>")
    if text["audience"]:
        out.append(f"<h3>Kimler İzlemeli?</h3>\n<p>{esc(text['audience'], quote=False)}</p>")

    # --- oyuncular (üçerli sıra)
    out.append(f'<h2 style="margin:30px 0 14px;padding:0 0 9px;border-bottom:2px solid #e8edf5;'
               f'color:#172b4d;font-size:22px;line-height:1.35;font-weight:700;">{t} Oyuncuları</h2>')
    if f["cast"]:
        out.append("<p>Kadronun ilk sıralarında yer alan oyuncular ve canlandırdıkları karakterler:</p>")
        out.append(cast_grid(f["cast"]))
    else:
        gaps.append("oyuncu")
        out.append("<p>Oyuncu bilgisi henüz yayınlanmadı.</p>")

    out.append("<blockquote><p><i>Film bilgileri ve görseller The Movie Database (TMDB) verilerinden derlenmiştir.</i></p></blockquote>")
    out.append('</div>')
    body = "\n".join(out) + "\n"

    stamp = lambda dt: dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    rec = {
        "id": f"film-{mid}", "tmdb_id": mid, "kind": kind, "v": BUILD_VERSION, "vm": VIDEO_MODE,
        "pub": stamp(now), "date": now.strftime("%Y-%m-%d"),
        "title": seo_title(f, text.get("hook", "")), "keyword": title,
        "link": link, "description": text["meta"], "gaps": gaps,
        "categories": ["Film", LIST_LABEL.get(kind, "Film")] + f["genres"],
        "image": {"url": hero_src, "width": hero_dim[0], "height": hero_dim[1]},
        "thumb": {"url": f"{IMG}/w500{poster}", "width": 500, "height": 750},
        "content_file": f"data/content/{mid}.html",
    }
    if ai_made:
        rec["text"] = text
    if keep:                                         # eksik tamamlamada kimlik ve yayın zamanı değişmez
        rec.update(id=keep["id"], pub=keep["pub"], date=keep["date"])
        rec["updated"] = stamp(now)
    return rec, body


# ----------------------------------------------------------------------------- RSS
def _dt(iso):
    return datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def rfc822(dt):
    return format_datetime(dt.astimezone(timezone.utc), usegmt=False).replace("-0000", "+0000")


def cdata(s):
    return "<![CDATA[" + xml_clean(s).replace("]]>", "]]]]><![CDATA[>") + "]]>"


def build_rss(records, contents, now):
    items = []
    for r in records:
        body = contents.get(r["id"])
        if not body:
            continue
        img = r["image"]
        cats = "".join(f"      <category>{escape(xml_clean(c))}</category>\n" for c in r["categories"])
        items.append(
            "    <item>\n"
            f"      <title>{escape(xml_clean(r.get('keyword') or r['title']))}</title>\n"
            f"      <link>{escape(r['link'])}</link>\n"
            f"      <guid isPermaLink=\"false\">{escape(r['id'])}</guid>\n"
            f"      <pubDate>{rfc822(_dt(r['pub']))}</pubDate>\n"
            "      <dc:creator>Sinema Rehberi</dc:creator>\n"
            f"{cats}"
            f"      <description>{escape(xml_clean(r['description']))}</description>\n"
            f"      <wpr:seoTitle>{escape(xml_clean(r['title']))}</wpr:seoTitle>\n"
            f"      <wpr:metaDescription>{escape(xml_clean(r['description']))}</wpr:metaDescription>\n"
            f"      <wpr:focusKeyword>{escape(xml_clean(r.get('keyword') or r['title']))}</wpr:focusKeyword>\n"
            f"      <media:content url={quoteattr(img['url'])} medium=\"image\" width=\"{img['width']}\" height=\"{img['height']}\" />\n"
            + (f"      <media:thumbnail url={quoteattr(r['thumb']['url'])} width=\"{r['thumb']['width']}\" height=\"{r['thumb']['height']}\" />\n"
               if r.get("thumb") else "") +
            f"      <content:encoded>{cdata(body)}</content:encoded>\n"
            "    </item>\n")
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:atom="http://www.w3.org/2005/Atom" '
        'xmlns:media="http://search.yahoo.com/mrss/" xmlns:wpr="https://github.com/wikipedia-premium-rss/ns">\n'
        "  <channel>\n"
        f"    <title>{escape(SITE_TITLE)}</title>\n"
        f"    <link>{escape(SITE_URL)}/</link>\n"
        f"    <description>{escape(SITE_DESC)}</description>\n"
        "    <language>tr</language>\n"
        f"    <lastBuildDate>{rfc822(now)}</lastBuildDate>\n"
        "    <ttl>720</ttl>\n"
        "    <generator>filmrss (GitHub Actions, TMDB)</generator>\n"
        f'    <atom:link href="{escape(SITE_URL)}/rss.xml" rel="self" type="application/rss+xml" />\n'
        + "".join(items) + "  </channel>\n</rss>\n")


def write_text(path, text):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    os.replace(tmp, path)


def write_feed(root, articles, now, log=print):
    """Yalnızca rss.xml yazar. Hiç öğe yoksa mevcut rss.xml'in üzerine yazılmaz (boş RSS yayınlanmasın)."""
    ordered = sorted(articles, key=lambda a: (a["pub"], a["id"]), reverse=True)
    latest = ordered[:FEED_ITEMS] if FEED_ITEMS > 0 else ordered
    contents = {}
    for r in latest:
        try:
            with open(os.path.join(root, r["content_file"]), encoding="utf-8") as f:
                contents[r["id"]] = f.read()
        except OSError:
            log(f"::warning::içerik dosyası eksik, RSS'e eklenmedi: {r['content_file']}")
    if not contents:
        log("::warning::RSS'e eklenecek içerik yok; rss.xml yazılmadı")
        return 0
    write_text(os.path.join(root, "rss.xml"), build_rss(latest, contents, now))
    return len(contents)


# ----------------------------------------------------------------------------- kalıcı kayıt
class StoreError(RuntimeError):
    pass


def _index_path(root):
    return os.path.join(root, "data", "index.json")


def _read_index(path):
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if not (isinstance(data, dict) and isinstance(data.get("articles"), list)):
        raise ValueError("beklenmeyen biçim")
    return data


def store_load(root, log=print):
    p = _index_path(root)
    for cand in (p, p + ".bak"):
        if os.path.exists(cand):
            try:
                data = _read_index(cand)
                if cand != p:
                    log("::warning::index.json okunamadı, .bak yedeğinden devam ediliyor")
                if not isinstance(data.get("skips"), dict):
                    data["skips"] = {}
                return data
            except (OSError, ValueError):
                continue
    if os.path.exists(p) or os.path.exists(p + ".bak"):
        raise StoreError("data/index.json bozuk ve yedek okunamadı")
    return {"version": 1, "articles": [], "skips": {}}


def store_save(root, data, backup=True):
    p = _index_path(root)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    if backup and os.path.exists(p):
        try:
            _read_index(p)
            shutil.copyfile(p, p + ".bak")
        except (OSError, ValueError):
            pass
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, p)


# ----------------------------------------------------------------------------- akış
def collect(api, log):
    """Vizyondaki + yakında vizyona girecek film kimlikleri (tekrarsız). -> (liste, başarılı_liste_sayısı, hatalar)"""
    out, seen, ok, errors = [], set(), 0, []
    for kind in LISTS:
        for region in REGIONS:
            try:
                page, total = 1, 1
                while page <= min(total, MAX_PAGES):
                    j = api.movie_list(kind, page) if len(REGIONS) == 1 else api.movie_list(kind, page, region=region)
                    total = int(j.get("total_pages") or 1)
                    for m in j.get("results", []):
                        mid = m.get("id")
                        if mid and not m.get("adult") and mid not in seen:
                            seen.add(mid)
                            out.append((mid, kind))
                    page += 1
                ok += 1
            except TmdbError as e:
                log(f"::warning::{kind} listesi alınamadı ({region}): {e}")
                errors.append(str(e))
    return out, ok, errors


_AUTO = object()


def make_ai(log=print):
    providers = ai_providers()
    if not providers:
        log("::notice::AI_API_KEY tanımlı değil: makaleler yalnızca TMDB verisinden derlenecek (özgün metin yok)")
        return None
    return Ai(providers, log=log)


def reset_state(root, log=print):
    """Eski RSS içeriklerinin TAMAMINI siler (kayıt, makale dosyaları, rss.xml); sonraki üretim güncel biçimle sıfırdan kurulur."""
    shutil.rmtree(os.path.join(root, "data"), ignore_errors=True)
    try:
        os.remove(os.path.join(root, "rss.xml"))
    except OSError:
        pass
    log("::notice::SIFIRLAMA: eski RSS içerikleri (kayıt, makaleler, rss.xml) silindi; film listesi güncel biçimle yeniden kuruluyor")


def run(root=None, api=None, now=None, limit=None, log=print, ai=_AUTO, reset=False):
    root = root or SITE_ROOT
    if reset:
        reset_state(root, log)
    now = (now or datetime.now(timezone.utc)).replace(microsecond=0)
    api = api or Api(TMDB_API_KEY)
    ai = make_ai(log) if ai is _AUTO else ai
    data = store_load(root, log)
    arts, skips = data["articles"], data["skips"]
    known = {a["tmdb_id"] for a in arts}
    bootstrap = not arts                                   # ilk çalışmada rss.xml mutlaka oluşsun (beklemeden)

    cands, lists_ok, errors = collect(api, log)
    def retry_ok(m):
        sk = skips.get(str(m), {})
        if sk.get("n", 0) < MAX_SKIP_ATTEMPTS:
            return True
        # Türkçe özeti olmadığı için elenmiş filmler: yapay zekâ varsa İngilizce özetten özgün Türkçe metinle bir kez daha denenir
        return bool(ai) and sk.get("r") == "konu_kisa" and not sk.get("en")
    todo = [(m, k) for m, k in cands if m not in known and retry_ok(m)]
    cap = FILMS_PER_RUN if limit is None else limit
    if cap and cap > 0:
        todo = todo[:cap]
    log(f"aday: {len(cands)} | zaten yayımlanmış: {sum(1 for m, _ in cands if m in known)} | işlenecek: {len(todo)}")

    new, streak, first, held = [], 0, True, 0
    for mid, kind in todo:
        try:
            d = api.movie_detail(mid)
        except TmdbError as e:
            log(f"::warning::film alınamadı ({mid}): {e}")
            errors.append(str(e))
            streak += 1
            if streak >= 5:
                log("::warning::ardışık API hatası: üretim durduruldu, kalanlar sonraki çalışmada işlenecek")
                break
            continue
        streak = 0
        n = skips.get(str(mid), {}).get("n", 0)
        if ai and ai.available and len(" ".join((d.get("overview") or "").split())) < MIN_OVERVIEW_CHARS:
            try:                                           # Türkçe özet yok: İngilizce özet, özgün Türkçe metnin kaynağı olur
                en = api.movie_overview_en(mid)
            except TmdbError:
                en = ""
            if len(en) >= MIN_OVERVIEW_CHARS:
                d["overview"], d["_foreign"] = en, True
        rec, extra = build_article(d, kind, now + timedelta(seconds=len(new)), ai=ai,
                                   final=bootstrap or n >= min(MAX_SKIP_ATTEMPTS - 1, AI_HOLD_RUNS), log=log)
        if rec is None:
            skips[str(mid)] = {"n": n + 1, "r": extra, "en": bool(ai)}
            held += extra == "ai_yok"
            log(f"- " + ("beklemede (yapay zekâ metni alınamadı, " + f"{n + 1}/{AI_HOLD_RUNS + 1}. deneme)" if extra == "ai_yok" else f"atlandı ({extra})")
                + f": {d.get('title') or mid}")
            continue
        write_text(os.path.join(root, rec["content_file"]), extra)
        arts.append(rec)
        new.append(rec)
        skips.pop(str(mid), None)
        store_save(root, data, backup=first)             # her makaleden sonra kalıcılaştır
        first = False
        log(f"+ {rec['title']}" + (f"  eksik={rec['gaps']}" if rec["gaps"] else ""))

    # (1) fragman / oyuncu / özgün metin sonradan gelen filmleri, (2) biçimi eskimiş (BUILD_VERSION / VIDEO_MODE değişmiş)
    # makaleleri aynı kimlik ve yayın zamanıyla yeniden derle (en yeniden başlayarak, çalışma başına en fazla REBUILD_PER_RUN)
    gap_floor = (now - timedelta(days=RECHECK_DAYS)).strftime("%Y-%m-%d")
    fmt_floor = (now - timedelta(days=CONTENT_KEEP_DAYS)).strftime("%Y-%m-%d")
    fresh, updated, budget = {r["id"] for r in new}, 0, REBUILD_PER_RUN
    for r in sorted(arts, key=lambda a: a["pub"], reverse=True):
        if r["id"] in fresh or budget <= 0:
            continue
        fmt_stale = r.get("v", 0) < BUILD_VERSION or r.get("vm") != VIDEO_MODE
        need_gap = bool(r.get("gaps")) and r["date"] >= gap_floor
        if not (need_gap or (fmt_stale and r["date"] >= fmt_floor)):
            continue
        if need_gap and set(r["gaps"]) == {"yorum"} and not (ai and ai.available) and not fmt_stale:
            continue                                       # yalnızca özgün metin eksik ve yapay zekâ yok: boşuna API çağrısı yapma
        budget -= 1
        try:
            d = api.movie_detail(r["tmdb_id"])
        except TmdbError as e:
            log(f"::warning::yeniden derleme için film alınamadı ({r['tmdb_id']}): {e}")
            continue
        rec, extra = build_article(d, r.get("kind", "now_playing"), now, keep=r, ai=ai, text=r.get("text"), log=log)
        if rec is None or len(rec["gaps"]) > len(r.get("gaps") or []):
            continue                                       # yeni derleme daha eksik: eski içerik korunur
        if not fmt_stale and len(rec["gaps"]) == len(r.get("gaps") or []):
            continue                                       # eksik tamamlanmadı, biçim güncel: değişiklik yok
        write_text(os.path.join(root, rec["content_file"]), extra)
        r.clear()
        r.update(rec)
        updated += 1
        log(f"~ yenilendi: {rec['title']}  (kalan eksik: {rec['gaps'] or 'yok'})")

    # eski içerik dosyalarını temizle (kayıt kalır: aynı film tekrar üretilmez)
    old = (now - timedelta(days=CONTENT_KEEP_DAYS)).strftime("%Y-%m-%d")
    for r in arts:
        if r["date"] < old:
            try:
                os.remove(os.path.join(root, r["content_file"]))
            except OSError:
                pass

    in_feed = write_feed(root, arts, now, log)
    store_save(root, data)
    if skips:                                              # teşhis: neden yeni film çıkmıyor?
        why = {}
        for v in skips.values():
            why[v.get("r", "?")] = why.get(v.get("r", "?"), 0) + 1
        dead = sum(1 for v in skips.values() if v.get("n", 0) >= MAX_SKIP_ATTEMPTS)
        log(f"TEŞHİS elenen={len(skips)} kalıcı_elenen={dead} nedenler={why} (MAX_SKIP_ATTEMPTS={MAX_SKIP_ATTEMPTS}, MIN_OVERVIEW_CHARS={MIN_OVERVIEW_CHARS})")
    log(f"ÖZET yeni={len(new)} tamamlanan={updated} rss_öğe={in_feed} toplam_kayıt={len(arts)} beklemede={held} "
        f"ai_istek={ai.calls if ai else 0} bekleyen_atlanan={sum(1 for v in skips.values() if v.get('n', 0) < MAX_SKIP_ATTEMPTS)}")
    return {"new": len(new), "updated": updated, "in_feed": in_feed, "errors": errors, "lists_ok": lists_ok, "held": held}


def main(argv=None):
    ap = argparse.ArgumentParser(description="TMDB tabanlı film RSS üretici")
    ap.add_argument("--root", default=SITE_ROOT)
    ap.add_argument("--count", type=int, help="bir çalışmada en fazla yeni film (boş/0 = sınırsız)")
    ap.add_argument("--no-ai", action="store_true", help="yapay zekâ kullanma (yalnızca TMDB verisi)")
    ap.add_argument("--reset", action="store_true", help="eski RSS içeriklerinin tamamını sil ve güncel biçimle sıfırdan kur")
    a = ap.parse_args(argv)
    if not TMDB_API_KEY:
        print("::error::TMDB_API_KEY tanımlı değil. Settings → Secrets and variables → Actions → New repository secret")
        return 2
    try:
        res = run(root=a.root, limit=a.count, ai=None if a.no_ai else _AUTO, reset=a.reset)
    except StoreError as e:
        print(f"::error::{e}")
        return 1
    if res["lists_ok"] == 0:
        print("::error::Film listeleri alınamadı: " + "; ".join(res["errors"] or ["bilinmeyen hata"]))
        return 1
    if res["in_feed"] == 0:
        print("::error::RSS'e eklenecek film yok: " + "; ".join(res["errors"] or ["uygun film bulunamadı"]))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
