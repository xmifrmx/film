# Film RSS — Premium Blogger Edition

TMDB verileriyle Türkiye'de vizyondaki ve yakında vizyona girecek filmler için RSS 2.0 akışı üretir. GitHub Actions üzerinden günde iki kez otomatik çalışır ve GitHub Pages'e yalnızca `rss.xml` dosyasını yayımlar.

## Özellikler

- RSS öğe başlığı yalnızca filmin adıdır. SEO başlığı ayrıca `wpr:seoTitle` alanında tutulur ve 50–60 karakterdir (`SEO_TITLE_MIN`/`SEO_TITLE_MAX`): `Film Adı çıkıyor fragman konusu ve oyuncuları` (vizyon tarihi gelecekteyse) ya da `Film Adı vizyonda ...`. Sonda yalnızca makalede gerçekten bulunan bölümler (fragman, oyuncular) anılır; araya virgül/tire, sona işaret girmez. Ad 60 karakterden uzunsa kesilmez.
- Türkçe film özeti, tür, Türkiye vizyon tarihi, süre, ülke, yönetmen ve senaryo bilgileri.
- TMDB izleyici puanı ve oy sayısı; IMDb puanı olarak sunulmaz.
- Üç sütunlu oyuncu kartları ve oyuncu fotoğrafları.
- TMDB'de bulunan uygun YouTube fragmanları için Blogger uyumlu iframe.
- Mobil ekrana uyumlu, harici CSS'e bağımlı olmayan premium makale tasarımı.
- UTF-8 Türkçe karakter desteği ve XML özel karakterlerinin güvenli işlenmesi.
- Yinelenen filmleri TMDB kimliğiyle engelleyen kayıt sistemi.
- Eksik fragman/oyuncu verilerini sonraki çalışmalarda yeniden kontrol etme.
- Önceki RSS dosyası korunarak hata durumunda boş akış yayımlanmasının engellenmesi.

## Kurulum

1. Bu arşivin içeriğini GitHub deposunun kök dizinine yükleyin. `.github/workflows/film-rss.yml` klasör yapısını değiştirmeyin.
2. GitHub deposunda **Settings → Secrets and variables → Actions → New repository secret** yolunu açın.
3. Secret adını `TMDB_API_KEY` yapın ve TMDB API anahtarınızı değer olarak kaydedin.
4. **Settings → Pages** bölümünde yayın kaynağını **GitHub Actions** olarak seçin.
5. **Actions** sekmesinden `Film RSS (TMDB)` iş akışını açıp **Run workflow** ile ilk çalıştırmayı başlatın.

Yayın adresi:

`https://KULLANICI.github.io/DEPO/rss.xml`

Depo adı `kullanici.github.io` biçimindeyse adres:

`https://KULLANICI.github.io/rss.xml`

## Sıfırlama uyarısı

Actions'ta **Run workflow → reset** kutusu kaydı ve tüm makaleleri siler; bütün filmler baştan üretilir ve Blogger botu bunları **yinelenen yeni yazılar** olarak alır. Normal kullanımda işaretlemeyin.

## Otomatik çalışma

İş akışı UTC saatine göre `03:17` ve `11:47` zamanlarında çalışır. Türkiye saatiyle (UTC+3) yaklaşık `06:17` ve `14:47` olur. GitHub zamanlayıcıları yoğunluk nedeniyle birkaç dakika gecikebilir. İstenildiğinde Actions ekranından elle de çalıştırılabilir.

## Önemli yapılandırma

- `TMDB_API_KEY`: Zorunludur.
- `VIDEO_MODE`: `iframe` (varsayılan) veya `thumb`.
- `FILMS_PER_RUN`: Bir çalışmada alınacak yeni film sayısı; `0` sınırsızdır.
- `FEED_ITEMS`: RSS içinde tutulacak en yeni öğe sayısı.
- `MIN_VOTES`: Puan gösterilmeden önce gereken en az TMDB oyu.
- `REGION`: Vizyon tarihi bölgesi (varsayılan `TR`).
- `REGIONS`: Film listeleri için bölgeler. Boşsa yalnızca `REGION`; `WORLD` başlıca 14 pazarı (TR, US, GB, DE, FR, ES, IT, JP, KR, IN, BR, MX, CA, AU) tarar; ya da `TR,US,GB` gibi kendi listenizi yazın. Actions'ta **Variables → `FILM_REGIONS`** olarak tanımlanır.
- `MAX_SKIP_ATTEMPTS` / `MIN_OVERVIEW_CHARS`: Türkçe özeti kısa ya da afişi olmayan filmler bu kadar çalışma boyunca yeniden denenir (iş akışında 120 ve 40). Günlükteki `TEŞHİS` satırı kaç filmin hangi nedenle elendiğini gösterir.
- `TMDB_PAUSE`: İstekler arası bekleme saniyesi (varsayılan `0.06`).
- `AI_API_KEY`: İsteğe bağlıdır. Mevcut iş akışında yapay zekâ özelliği etkin değildir; etkinleştirmek için GitHub Models izinleri ve iş akışı yapılandırması ayrıca düzenlenmelidir.

## Veri kaynağı seçimi

TMDB bu iş için en uygun ücretsiz kaynaktır: günlük istek sınırı yoktur (yalnızca saniyede yaklaşık 40 istek yumuşak sınırı vardır), dünya çapında vizyon listesi, Türkçe özet, afiş, oyuncu fotoğrafı ve fragman verir. OMDb ücretsiz anahtarla günde 1.000 istekle sınırlıdır ve vizyon listesi vermez. IMDb veri setleri yalnızca ticari olmayan kullanım içindir; özet, afiş ve vizyon listesi içermez. Wikidata anahtarsızdır ama yeni filmlerde seyrek ve özetsizdir.

Dünya çapı modunda Türkçe özeti olmayan filmler, ilk koşuldaki gibi atlanır ve sonraki çalışmalarda yeniden denenir.

## Veri ve kapsam notları

- Puan TMDB izleyici puanıdır; IMDb puanı değildir.
- Fragman yalnızca TMDB'de geçerli YouTube video kimliği bulunduğunda gömülür. Fragman bulunmayan film de diğer verileri uygunsa yayımlanabilir.
- Oyuncu, görsel, özet veya vizyon tarihi gibi bilgiler TMDB kayıtlarının doluluğuna bağlıdır; her filmde tüm alanların bulunması garanti edilemez.
- Bu proje TMDB API'sini kullanır. TMDB tarafından onaylanmış veya sertifikalandırılmış değildir. TMDB'nin API kullanım koşullarını ve ticari kullanım/lisans şartlarını projenizin kullanım biçimine göre kontrol edin.
- `data/index.json` ve içerik dosyaları Actions önbelleğinde saklanır; depoya commit edilmez. Zamanlayıcının düzenli çalışması kayıtların korunmasına yardımcı olur.
- Blogger'a aktaran bot, güvenlik nedeniyle iframe veya tablo HTML'sini temizleyebilir. Gerçek yayın öncesinde bir test Blogger yazısında kontrol edin.

## Test

Python 3.12 ile:

```bash
python -m unittest tests.test_film
```

Testler TMDB çağrılarını taklit ederek RSS/XML üretimini, yinelenen kayıt kontrolünü, başlık alanlarını, makale HTML'sini ve hata senaryolarını denetler. Gerçek TMDB anahtarı veya canlı Blogger botu testi değildir.
