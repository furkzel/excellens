# Bakım

| Dosya | Sorumluluk |
|---|---|
| main.py, Run.cmd, ExcelLens.cmd | Masaüstü GUI başlatıcı, CLI, çıkış kodları ve kaynak hash kontrolü |
| src/gui.py, src/guidance.py | Çevrimdışı Tkinter arayüzü, animasyonlu rehber, izin onayları ve öneri/çözüm motoru |
| check_environment.py | Yerel Python, paket özellikleri, maskeleme ve yazma denemesi |
| src/security.py | ZIP, yol ve XML sınırları |
| src/extractor.py | OpenXML bileşenleri, erişim ön koşulları, hücre ve satır okuyucu |
| src/formulas.py, src/profiling.py | Statik bağımlılıklar, formül ve veri istatistikleri |
| src/analyzer.py, src/models.py, src/vba_reader.py | İzinli iş akışı, ortak rapor modeli ve dahili MS-CFB/MS-OVBA statik VBA okuyucu |
| src/reporter.py | HTML ve XLSX, güvenli literal, atomik yayın |
| src/intelligence.py, src/optimizer.py | Bölge ve semantik keşif, typed ilişkiler ve plan adayları |
| src/exporter.py | Plan şeması, canonical SQLite, tam mutabakat ve çıktı manifesti |
| tests/, examples/ | Sentetik kabul senaryoları ve testler |
| tools/ | Sentetik performans ölçümü ve yeniden üretilebilir dağıtım ZIP |

Paket üreticisi **dist/ExcelLens-1.0.0-Stable-Windows.zip** adını kullanır ve önceki V1/V2 pilot ZIP’lerinin üzerine yazmayı açıkça reddeder. V1/V2 arşivleri özgün dosyalarıyla korunur. Bağımlılık kilidi, wheel adı ve SHA-256 manifestini birlikte güncelleyin. SQLGlot kendi isteğe bağlı gereksinim dosyasından kurulur.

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
