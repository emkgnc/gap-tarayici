# Full gap ve parabolik hareket tarayıcı (ABD hisseleri)

Sitede iki sayfa var:
- **Full gap** (`docs/index.html`): son 5 işlem gününde full gap yapan hisseler.
- **Parabolik hareket** (`docs/parabolik.html`): son 5 işlem gününde aşırı yükselen (parabolic short adayı) ya da sert düşen (parabolic long adayı) hisseler.

## Full gap sayfası

- **Yukarı full gap:** gap günündeki en düşük fiyat, önceki günün en yüksek fiyatının üstünde.
- **Aşağı full gap:** gap günündeki en yüksek fiyat, önceki günün en düşük fiyatının altında.

Her gap için boşluğun büyüklüğünü, açılış farkını, boşluğun sonraki günlerde dolup dolmadığını, gap'ten bu yana fiyat hareketini, piyasa değerini, ADR'ı ve ortalama hacmi gösterir.

Sayfa açıldığında hazır gelen filtreler:
- Piyasa değeri en az **50 milyon $**
- ADR (20 gün) **%3,5'ten büyük**
- 20 günlük ortalama hacim en az **500 bin** hisse
- Fiyat en az **1 $**

Hepsi sayfadan değiştirilebilir. "Varsayılan filtreler" düğmesi bu ayarlara geri döner.

## Parabolik hareket sayfası

5 günlük değişim (son kapanış ÷ 5 işlem günü önceki kapanış) şirket büyüklüğüne göre kademeli eşikleri geçen hisseler:

| Büyüklük | Short (yükseliş) | Long (düşüş) |
|---|---|---|
| Büyük (≥ 10 milyar $) | +%50 | −%20 |
| Orta (2–10 milyar $) | +%100 | −%30 |
| Küçük (< 2 milyar $) | +%200 | −%40 |

Her hisse için 5 maddelik kontrol listesi (long tarafında yönler ters):
1. Üst üste en az 3 yükseliş günü
2. Son 3 günün en az 2'sinde günlük kazanç bir önceki günden büyük (hızlanma)
3. Son 2 günde hacim art arda artmış
4. Son 2 gün önceki kapanışın üstünde açılmış (gap)
5. Fiyat 10 günlük ortalamadan en az 3 ADR uzakta

Varsayılan filtreler: piyasa değeri en az **30 milyon $**, ADR **%3,5'ten büyük**, 20 günlük ortalama hacim en az **200 bin**, fiyat en az 1 $. Eşikler ve filtreler sayfadan değiştirilebilir. Taramaya baştan girmek için 5 günde en az %25 yükseliş ya da %15 düşüş gerekir.

Veri gün sonu verisidir: sayfa gün içindeki tetik anını değil, izlenecek adayları gösterir.

## Nasıl çalışır

```
GitHub Actions (her gün 09:00 ve 17:30 TR)
   └─ scan_gaps.py → Massive API'den son 20 işlem gününün fiyatları
                   → SEC'ten hisse sayıları (piyasa değeri için)
        ├─ docs/data.js      → full gap sayfası (docs/index.html)
        └─ docs/parabolic.js → parabolik sayfa (docs/parabolik.html)
```

- Fiyatlar: [Massive](https://massive.com) (eski adıyla Polygon.io) **Grouped Daily** uç noktası. Tek istekte bir günün bütün ABD hisseleri gelir. Gap'ler son 5 güne bakılarak bulunur; ADR ve ortalama hacim için 20 gün çekilir.
- Ücretsiz planda dakikada 5 istek hakkı var. Script istekler arasında bekler, bu yüzden bir tarama 4–5 dakika sürer.
- Piyasa değeri: SEC'e bildirilen dolaşımdaki hisse sayısı (şirket raporlarının kapağındaki `dei:EntityCommonStockSharesOutstanding`) × son kapanış, yani yaklaşık değer. SEC'e ulaşılamazsa Nasdaq'ın hisse tarayıcısı denenir. İkisi de alınamazsa liste yine oluşur; sayfa bir uyarı gösterir ve piyasa değeri filtresini uygulamaz.
- SEC isteklerde iletişim bilgisi ister. Script varsayılan olarak `gap-tarayici <github-kullanıcı-adın>@users.noreply.github.com` gönderir. İstersen repoda Settings → Secrets and variables → Actions → **Variables** altına `SEC_USER_AGENT` adıyla `Ad Soyad e-posta@adresin.com` ekleyip workflow'a geçirebilirsin.
- **ADR%** = 100 × (son 20 günde ortalama(en yüksek / en düşük) − 1). 10 günden az verisi olan yeni hisselerde hesaplanmaz.
- Script sadece Python'un kendi kütüphanelerini kullanır, `pip install` gerekmez.

## Kurulum (bir kez, ~10 dakika)

1. **Massive anahtarı:** massive.com'da ücretsiz hesap aç. Dashboard → Keys bölümünden API anahtarını kopyala.
2. **GitHub reposu:** Yeni bir repo aç (örneğin `gap-tarayici`) ve bu klasördeki her şeyi içine yükle. `.github` klasörü de dahil.
   - GitHub Pages ücretsiz hesapta yalnızca **public** repolarda çalışır. API anahtarın gizli kalır (adım 3), sadece sonuç listesi herkese açık olur.
   - GitHub Student Developer Pack'in varsa, Pro ile private repoda da kullanabilirsin.
3. **Anahtarı gizli olarak ekle:** Repo → Settings → Secrets and variables → Actions → *New repository secret*
   - Name: `MASSIVE_API_KEY`
   - Secret: kopyaladığın anahtar
4. **Pages'i aç:** Repo → Settings → Pages → Build and deployment → Source: **GitHub Actions**
5. **İlk taramayı başlat:** Repo → Actions → *Gap taraması* → **Run workflow**. Bittiğinde site şu adreste olur:
   `https://<kullanıcı-adın>.github.io/<repo-adı>/`

Bundan sonra tarama her gün kendiliğinden çalışır. Bir çalışma başarısız olursa GitHub sana e-posta atar ve site bir önceki sonucu göstermeye devam eder.

## Kendi bilgisayarında çalıştırma

```bash
# macOS / Linux
MASSIVE_API_KEY=anahtarın python3 scan_gaps.py

# Windows (PowerShell)
$env:MASSIVE_API_KEY="anahtarın"; python scan_gaps.py
```

Sonra `docs/index.html` dosyasını tarayıcıda aç. Repodaki `docs/data.js` başlangıçta **örnek veri** içerir. İlk gerçek tarama bu dosyanın üzerine yazar.

Testler: `python3 -m unittest -v test_scan_gaps.py`

## Ayarlar (`scan_gaps.py` başı)

| Ayar | Varsayılan | Anlamı |
|---|---|---|
| `WINDOW_DAYS` | 5 | Kaç işlem gününe bakılır |
| `MIN_PRICE` | 1.0 | Gap günü kapanışı 1 $ altındaki hisseler alınmaz |
| `MIN_VOLUME` | 50 000 | Gap günü hacmi bunun altındakiler alınmaz |
| `MIN_AVG_VOLUME` | 100 000 | 20 günlük ortalama hacmi bunun altındakiler alınmaz |
| `ADR_DAYS` | 20 | ADR ve ortalama hacmin hesaplandığı gün sayısı |

Sayfadaki filtreler bunların üstüne ek daraltma yapar: yön, dolma durumu, gün, en az gap %, piyasa değeri, ADR, ortalama hacim, fiyat, hisse arama.

## Zamanlama hakkında bilinmesi gerekenler

- **GitHub zamanlaması UTC'dir.** `0 6 * * *` = 09:00 TR, `30 14 * * *` = 17:30 TR. Türkiye'de yaz saati olmadığı için bu sabit kalır. Yoğun saatlerde GitHub taramayı birkaç dakika geç başlatabilir.
- **Ücretsiz planda o günün verisi yok.** Bir günün verisi New York saatiyle gece yarısından sonra açılır, bu da İstanbul'da sabah 08:00 civarına denk gelir (ABD yaz saatinde 07:00). Bu yüzden:
  - **09:00 taraması** bir önceki ABD işlem gününü ekler.
  - **17:30 taraması** ücretsiz planda 09:00 ile aynı listeyi üretir. Yeni bir gün eklemez.
- ABD borsası İstanbul saatiyle kışın **17:30**, yazın **16:30**'da açılır.

## Sınırlar

- ETF, varant ve tercihli hisselerin piyasa değeri olmadığı için, piyasa değeri filtresi açıkken listede görünmezler.
- Fiyatlar bölünmelere göre düzeltilmiştir (`adjusted=true`).
- Yatırım tavsiyesi değildir.
