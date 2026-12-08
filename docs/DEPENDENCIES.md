# Çevrimdışı bağımlılıklar

| Wheel | Sürüm | Asgari Python meta verisi | Wheel lisans beyanı |
|---|---|---|---|
| defusedxml | 0.7.1 | 2.7, 3.0–3.4 hariç | PSFL |
| openpyxl | 3.1.5 | 3.8 | MIT |
| et_xmlfile | 2.0.0 | 3.8 | MIT ve dağıtımda yer alan ek Python lisans metni |
| sqlglot | 27.0.0 | 3.9 | MIT |

ExcelLens Python 3.12+ hedefler. Çalışma zamanı doğrulaması Windows Python 3.13.17 x64 ile yapıldı. Wheel dosyaları platformdan bağımsızdır ve lisans metinlerini içerir. Kurum onayı çalışma zamanı ve lisans kullanımı için ayrıdır. Kurulum Python venv içinde, wheelhouse/SHA256SUMS.txt ve hash sabitlemeli requirements dosyalarıyla yapılır.

- **requirements.txt** güvenli XML çekirdeği.
- **requirements-optional.txt** XLSX yazıcı ve geçişli bağımlılığı.
- **requirements-sql.txt** isteğe bağlı statik, sınırlı SQL Server sorgu ayrıştırması. SQLGlot bu ortamda geçişli wheel gerektirmedi.
- **oletools** ve gerçek VBA projesi pilot doğrulama kapsamının dışında (**NOT TESTED**). Windows Python 3.13.17 üzerinde `pip download --only-binary=:all: oletools olefile` denemesinde `oletools` bağımlılığı `pcodedmp` üzerinden `win-unicode-console` için ikili wheel bulunamadığından (`ResolutionImpossible`) çekirdek veya isteğe bağlı wheelhouse'a dahil edilmemiştir. Uygulama VBA bileşeni envanterini sunar. Ek paket gerekiyorsa kurumun güvenli wheel tedarik ve doğrulama süreci uygulanır.
- **Python 3.15** bu makinede yüklü olmadığından **NOT VALIDATED ON PYTHON 3.15**. Kurum hedef ortamında kurulum sonrası `python -m unittest discover -s tests -v` çalıştırılmalıdır.
