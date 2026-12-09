# Bakım

| `main.py`, `Run.cmd`, `ExcelLens.cmd` | Masaüstü GUI başlatıcı (`--version` dahil), CLI, toplu iş akışı ve SHA-256 kapısı |
| `src/version.py` | Merkezi ürün/motor/şema sürüm ve build kimliği (`2.0.0-rc1`) |
| `src/gui.py`, `src/v2/gui_theme.py`, `src/guidance.py` | Çevrimdışı 7 bölümlü Tkinter/ttk masaüstü kabuğu (Light/Dark, TR/EN, Hızlı/Gelişmiş) ve öneri motoru |
| `check_environment.py` | Yerel Python, V2 bağımlılık özellikleri, maskeleme ve yazma denemesi |
| `src/security.py`, `src/capabilities.py`, `src/contracts.py` | ZIP/XML/yol sınırları, 7 kabiliyet durumu ve kararlı V2 modül sözleşmeleri |
| `src/extractor.py`, `src/v2/ingest.py`, `src/v2/staging.py` | OpenXML ön denetim, tek geçişli güvenli Expat akışı ve sınırlı staging |
| `src/formulas.py`, `src/profiling.py`, `src/v2/polars_engine.py` | Statik bağımlılıklar, 64-basamak Welford/kuantil ve Polars profilleme |
| `src/analyzer.py`, `src/models.py`, `src/vba_reader.py` | İzinli iş akışı, ortak rapor modeli ve dahili MS-CFB/MS-OVBA statik VBA okuyucu |
| `src/reporter.py`, `src/v2/schema_advisor.py`, `src/v2/model_builder.py` | HTML/XLSX rapor, bağımsız AS-IS/TO-BE Mermaid & SVG diyagramları, tipli DuckDB & DDL üretimi |
| `src/v2/{inventory,regions,classifier,discovery_engine,lineage,gui_advisor}.py` | Kitap nesne envanteri, 15 rol sınıflandırması, iki aşamalı PK/FK/FD doğrulama ve manuel bölge düzeltme |
| `src/v2/{partner_contracts,column_matcher,quality,drift,batch_store,batch,consolidator,batch_reporter,gui_batch}.py` | İş ortağı şema kontratları, TR/EN eşleştirme, sapma, SQLite checkpoint ve Bronze/Silver/Gold mutabakatı |
| `src/exporter.py`, `src/v2/exporter.py`, `src/v2/duckdb_engine.py` | Canonical SQLite, gömülü DuckDB ve tam satır/ondalık mutabakatı |
| `tests/`, `examples/` | Sentetik kabul senaryoları, R00–R04 red-team testleri |
| `tools/` | Sentetik performans ölçümü, wheelhouse manifesti ve yeniden üretilebilir dağıtım ZIP |

Paket üreticisi V2 sürüm adayı için **dist/ExcelLens-2.0.0-rc1-Windows.zip** adını kullanır ve önceki **ExcelLens-1.0.0-Stable-Windows.zip**, V1 ve V2 pilot arşivlerinin üzerine yazmayı açıkça reddeder; korunan arşivlerin SHA-256 özeti her paketleme sırasında doğrulanır. Bağımlılık kilidi, wheel adı ve SHA-256 manifestini birlikte güncelleyin (`requirements-experimental.txt` varsayılan kuruluma dahil edilmez).

## Sürüm ve bağımlılık değişiklikleri

1. Onaylı wheel ve geçişli bağımlılık sürümlerini çevrimdışı, proje içi venv'de doğrulayın. Paket kimlik ve hash kayıtlarını kurumun wheel yönetim sürecinde tutun.
2. **python -m unittest discover -s tests -v** komutunu çalıştırın. Ortam raporu ile geçen ve atlanan testleri kaydedin. Örnek üzerinde her modu ve gerekli rapor biçimlerini kontrol edin.
3. Kurumsal hedef Python sürümü, çalışma dizini ve uç nokta politikası ile sentetik pilotu tekrarlayın. Numune raporlarını kurumun izinli konumlarında saklayın.
4. Sürüm, CHANGELOG ve doğrulama kaydını güncelleyin. **python -m tools.build_pilot** komutuyla izin listeli paket ve SHA-256 dosyasını üretin.

## Kurum IT onayları

Doğrudan yerel çıktı dizini, disk kotaları, ağ yalıtımı, eşitleme, uç nokta kaydı, geçici profil içeriği, wheel tedariki ve aktarım kanalı kurum kararıdır. Çalışma sırasında raporlar aynı dizindeki geçici klasörde hazırlanır. Kaldırma güvenli silme değildir. Başka süreçlerin kaynak veya raporlara erişimi ve dosya sistemindeki yarışlar OS politikalarıyla yönetilir. Kaynağın iki hash arasında orijinal baytlarına geri dönmesi bu kontrolün dışındadır.

Varsayılan sınırlar kaynak kodunda Limits sınıfındadır. CLI'nin izin verdiği güvenlik limitleri bir arıza nedeni doğrulandıktan sonra kontrollü değiştirilebilir. Yüksek sıkıştırma ve parçaların birden çok akışta okunması gerçek kullanımda ölçülmelidir.

### Kaynak profilleri

Standard V1 tipi varsayılanı korur. Sıkıştırılmış arşiv 1 GiB, açılmış toplam 3 GiB, parça 768 MiB, hücre 20 milyon, XML öğesi 60 milyon, geçici SQLite 128 MiB. Large açık seçimle sırasıyla 2 GiB, 12 GiB, 3 GiB, 75 milyon, 420 milyon ve 512 MiB sunar. ZIP oran varsayılanı 500, XML derinliği 48, kayıt karakteri 4 milyon. Large en az 256 MiB yerel boş disk ve Windows ölçülebiliyorsa 512 MiB kullanılabilir bellek ister. Export dosya bütçesi 1/6 GiB ve kapsam satır bütçesi 3/10 milyon. Analiz ve tam doğrulama aynı XML’i birden çok kez okuduğunda kendi gerçek okuma bütçeleri geçerlidir.
