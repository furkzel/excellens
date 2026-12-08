# Değişiklikler

## 2.0.0-RC1

- **FR01 Düzeltmeleri**: 1900/1904 tarih seri sınırları (negatif seriler, 1900 `[0,1)` sahte gün ayrımı, yuvarlanmış mikrosaniye), çok bölümlü sayı biçimi (`positive;negative;zero;text`) ayrıştırması, 64 basamaklı Welford hassasiyeti ve boş kuantil koruması, `-0.0` entropi normalleştirmesi, tam sayı anahtar/FK kontrolleri, tek tırnaklı sayfa adı çözümü (`unquote_sheet`), paylaşılan formül çift sayım düzeltmesi ve graf kenar tekilleştirme.
- **FR03/FR04 Analitik SQL ve Dönüşüm Sertleştirmesi**: `--analytical-sql` opt-in çıktısı (`analytics/analytical.sqlite`, `schema.sql`, `analytical_mapping.json`, `example_queries.sql`), `exact_integer` / `scaled_integer_with_text` / `exact_decimal_text` / `iso_date_text` / `boolean_integer` / `text` tip politikaları, tam canonical-analitik ön yayım mutabakatı ve `decompose()` değer düzeyinde FD koruması.
- **FR05/FR10 Kapsam ve Terminoloji**: Altı kovada çakışmasız hücre muhasebesi, eksik konumların ayrı bildirimi, `Net_Earned_Premium` / `Net_Written_Premium` / `Gross_Earned_Premium` / `Paid_Claims` / `Incurred_Claims` kavramları, para birimi bağlamı, KPI gruplama, yapısal bulgu sıralaması ve eksiksiz TR/EN yerelleştirme.
- **FR06/FR09 Güvenlik ve Raporlama**: `savepassword` bağlantı niteliği sansürü, Yönetici Özeti ilk ekranı, erişilebilir `<figure>`/`<figcaption>` SVG mimari/bağımlılık diyagramları, yazdırma ve odak halkaları.
- **FR02 Performans ve Ölçüm**: `XmlRecords` ve ASCII `coord()` sıcak yol iyileştirmeleri; 10 MB tüm modlar, 100 MB `metadata`/`structure`/`profile`/`architecture` ve 500 MB `metadata` ölçümleri (500 MB `structure`/`profile`/`architecture`/`export` 600 sn bütçesi nedeniyle `NOT VALIDATED AT 500 MB`).
- **Doğrulama**: 72 temel + 25 yeni inceleme testi = **97 test geçti**.

## 2.0.0

- V1 CLI giriş noktaları ve testleri korunarak architecture ve ayrı izinli export eklendi. V1 dağıtım ZIP’i özgün hash’iyle arşivde duruyor.
- Sabit güvenlik bütçeleriyle standard ve large profiller, paylaşılan metinler için kümeli SQLite yazımı ve sınırlı okuma önbelleği, seyrek XML callback iyileştirmeleri.
- Excel Table öncelikli çok bölgeli keşif, basit birleşik başlık ve tekrar/toplam ayırımları, scoped adlar ve desteklenen yapılandırılmış tablo referansları.
- Yerel Türkçe, İngilizce ve sınırlı Fransızca sözlük; KPI kapsamı ve lineage; exact, sampled ve partial ilişkisel gözlemler; AS-IS/TO-BE ve ERD.
- Canonical SQLite, keşif planı, açık onaylı rename/reorder/append/decompose, tam typed satır ve join/tekrar mutabakatı, kaynak ve çıktı hash raporu.
- Internal ad politikası, HTML bölüm navigasyonu ve SVG, XLSX sütun özeti, düşük çeşitlilikte değer ifşasını azaltan bastırma. SQLGlot ile gerçek sentetik SQL ayrıştırma doğrulaması.

Dokümante edilen sınırlar arasında sınırlı Excel formül grameri, başlık keşfinde sezgisel sınırlar, örneklem ve karşılaştırma bütçeleri, test edilmemiş gerçek VBA ve Python 3.15 ile 500 MB kapsamı bulunur.

## 1.0.0

- Windows terminal akışı, çevrimdışı ortam kontrolü, üç gizlilik kapsamı ve SHA-256 bütünlük kapısı.
- Bütçeli ZIP/XML, ilişkilerle bağlı bileşen envanteri, seyrek satır okuyucu ve profil için onaylı SQLite taşması.
- Statik A1 taraması, sayfa ve sınırlı hücre grafı, formül ve terim tabanlı KPI adayları.
- Eşikli veri kalitesi özeti, Welford, tip 7 IQR ve MAD.
- Ortak sonuç modelinden bağımsız HTML ve openpyxl ile XLSX rapor şablonları, sentetik üretici ve pilot paket.

Bilinen sınırlar arasında tanınmayan formül grameri, aralıkların hücre grafına açılmaması, koruma belirsizliğinde VBA envanteri, sınırlı SQL lehçesi ve Power Query/Power Pivot ikili içeriklerinin envanteri bulunur. Python ve bağımlılıkların test kapsamı [doğrulama kaydında](docs/VERIFICATION.md) yer alır.
