"""Shared path resolution, corporate storage checks, and sanitized error classification."""
from __future__ import annotations

import errno
import os
from pathlib import Path
import re
import stat
import struct
import traceback
from urllib.parse import unquote, urlparse
from zipfile import BadZipFile
from zlib import error as CompressionError

from src.security import AuditError
from src.storage import authorized_path, explain, io_code, is_network

from .models import ErrorReport

SUPPORTED_SUFFIXES = frozenset({".xlsx", ".xlsm"})
_DRIVE_LETTER_RE = re.compile(r"^[A-Za-z]:")


def _clean_raw_input(raw: object) -> str:
    """Normalize drag-and-drop URLs, Copy-as-path quotes, PowerShell '&' prefixes, and slashes."""
    if hasattr(raw, "isLocalFile") and hasattr(raw, "toLocalFile"):
        if raw.isLocalFile():
            return str(raw.toLocalFile()).strip()
        return str(raw.toString()).strip()
    if isinstance(raw, Path):
        return str(raw).strip()

    text = str(raw or "").strip()
    if not text:
        return ""

    # PowerShell drag-and-drop prefix: & 'C:\path\file.xlsx'
    if text.startswith("&") and len(text) > 1 and text[1].isspace():
        text = text[1:].strip()

    if len(text) >= 2 and text[0] == "'" and text[-1] == "'":
        text = text[1:-1].replace("''", "'")
    elif len(text) >= 2 and text[0] == '"' and text[-1] == '"':
        text = text[1:-1]

    text = text.strip()
    if text.lower().startswith("file://"):
        parsed = urlparse(text)
        if parsed.netloc and parsed.netloc.lower() not in ("", "localhost"):
            # UNC file://server/share/file.xlsx -> \\server\share\file.xlsx
            return "\\\\" + parsed.netloc + unquote(parsed.path).replace("/", "\\")
        local = unquote(parsed.path)
        if os.name == "nt" and len(local) >= 3 and local[0] == "/" and local[2] == ":":
            local = local[1:]
        text = local

    return text.strip()


def _redact_text(text: str) -> str:
    """Remove absolute paths, user directories, and local drive specifics from diagnostics."""
    cleaned = re.sub(r"[A-Za-z]:\\[^\s\"']+", "[local-path]", text)
    cleaned = re.sub(r"\\\\[^\s\"']+", "[unc-path]", cleaned)
    return cleaned[:400]


def _sanitize_tb_filename(filename: str) -> str:
    """Reduce a traceback filename to repo-relative 'src/...' or basename only."""
    norm = filename.replace("\\", "/")
    idx = norm.rfind("/src/")
    if idx >= 0:
        return norm[idx + 1 :]
    if norm.startswith("src/"):
        return norm
    return Path(filename).name or "<unknown>"


def _format_sanitized_exception_details(exc: BaseException) -> str:
    """Format unexpected exceptions with failing module, function, and line without leaking user data."""
    parts = [f"exception={type(exc).__name__}"]
    frames = traceback.extract_tb(exc.__traceback__) if exc.__traceback__ is not None else []
    if frames:
        app_frames = [
            fr
            for fr in frames
            if "/src/" in fr.filename.replace("\\", "/")
            or fr.filename.replace("\\", "/").startswith("src/")
            or Path(fr.filename).name == "main.py"
        ]
        target = app_frames[-1] if app_frames else frames[-1]
        rel_file = _sanitize_tb_filename(target.filename)
        func = target.name or "<unknown>"
        parts.append(f"location={rel_file}:{target.lineno} in {func}")
    if isinstance(exc, (NameError, AttributeError)):
        sym = getattr(exc, "name", None)
        if isinstance(sym, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", sym):
            parts.append(f"symbol={sym}")
    return _redact_text("; ".join(parts))


def _make_error(
    code: str,
    lang: str,
    en: tuple[str, str, str],
    tr_msg: tuple[str, str, str],
    *,
    basic_possible: bool = False,
    details: str = "",
) -> ErrorReport:
    title, summary, action = tr_msg if lang == "tr" else en
    return ErrorReport(
        code=code,
        title=title,
        summary=summary,
        corrective_action=action,
        basic_inspection_possible=basic_possible,
        sanitized_details=_redact_text(details) if details else f"code={code}",
    )


def _check_storage_policy(path: Path, lang: str) -> ErrorReport | None:
    """Strict local-storage rules. Eligible network sources use storage.authorized_path instead."""
    raw_str = str(path)
    if "\x00" in raw_str:
        return _make_error(
            "invalid_path",
            lang,
            ("Invalid file path", "The path contains invalid null characters.", "Provide a valid local path to an .xlsx or .xlsm file."),
            ("Geçersiz dosya yolu", "Dosya yolu geçersiz karakter içeriyor.", "Geçerli bir yerel .xlsx veya .xlsm yolu girin."),
        )

    # Check UNC or network paths before resolving
    stripped = raw_str[4:] if raw_str.startswith("\\\\?\\") else raw_str
    if stripped.upper().startswith(("UNC\\", "GLOBALROOT")) or raw_str.startswith(("\\\\", "//")) and not raw_str.startswith("\\\\?\\"):
        return _make_error(
            "restricted_storage_unc",
            lang,
            (
                "Unsupported path type",
                "Device, pipe and other special Windows paths are not supported here.",
                "Use an ordinary drive path (e.g. C:\\Work\\Book.xlsx) or a shared-folder path (\\\\server\\share\\Book.xlsx).",
            ),
            (
                "Desteklenmeyen yol türü",
                "Aygıt, pipe ve diğer özel Windows yolları burada desteklenmez.",
                "Normal bir sürücü yolu (ör. C:\\Work\\Book.xlsx) veya paylaşılan klasör yolu (\\\\server\\share\\Book.xlsx) kullanın.",
            ),
        )

    # Alternate data streams or unexpected colons in relative segments
    parts_after_anchor = path.parts[1 if path.anchor else 0:]
    if any(":" in part for part in parts_after_anchor):
        return _make_error(
            "invalid_path",
            lang,
            ("Invalid path syntax", "The file path contains an unsupported ':' segment.", "Select the workbook directly through the file picker."),
            ("Geçersiz yol sözdizimi", "Dosya yolu desteklenmeyen ':' karakteri içeriyor.", "Çalışma kitabını dosya seçici ile seçin."),
        )

    if os.name == "nt":
        from ctypes import windll

        anchor = path.absolute().anchor
        if anchor.startswith("\\\\?\\"):
            anchor = anchor[4:]
        if anchor and windll.kernel32.GetDriveTypeW(anchor) == 4:
            return _make_error(
                "restricted_storage_mapped_drive",
                lang,
                (
                    "Mapped network drive blocked by policy",
                    "This path is located on a mapped network drive, which is restricted by offline local-storage policy.",
                    "Copy the workbook to a local disk folder approved by your organization and open it from there.",
                ),
                (
                    "Eşlenmiş ağ sürücüsü politika gereği engellendi",
                    "Dosya çevrimdışı yerel depolama politikası kapsamında kısıtlanan bir ağ sürücüsünde bulunuyor.",
                    "Çalışma kitabını kurumunuzca onaylı yerel disk klasörüne kopyalayıp oradan açın.",
                ),
            )

    absolute = path.absolute()
    for item in (*reversed(absolute.parents), absolute):
        try:
            info = item.lstat()
        except FileNotFoundError:
            continue
        except PermissionError as exc:
            return _classify_os_error(exc, lang)
        except OSError:
            continue

        if info.st_mode and stat.S_ISLNK(info.st_mode):
            return _make_error(
                "restricted_storage_reparse",
                lang,
                (
                    "Symbolic link or junction blocked",
                    "The path traverses a symbolic link or directory junction, which is disallowed by security policy.",
                    "Open the workbook directly from its real local directory instead of a shortcut/junction.",
                ),
                (
                    "Sembolik bağ veya kavşak (junction) engellendi",
                    "Yol güvenlik politikası gereği izin verilmeyen bir sembolik bağ veya klasör kavşağı içeriyor.",
                    "Çalışma kitabını kısayol/junction yerine gerçek yerel klasöründen açın.",
                ),
            )

        # Windows reparse point (0x400) such as OneDrive cloud placeholders / junctions
        if getattr(info, "st_file_attributes", 0) & 0x400:
            return _make_error(
                "restricted_storage_reparse",
                lang,
                (
                    "Cloud-synced or reparse-point folder blocked",
                    "A directory or file along this path uses a Windows reparse point (such as OneDrive Files On-Demand).",
                    "Move or copy the file to a standard local folder outside cloud-synced reparse folders, then open it.",
                ),
                (
                    "Bulut eşitlemeli veya reparse-point klasör engellendi",
                    "Bu yol üzerindeki bir klasör veya dosya Windows reparse point (ör. OneDrive İsteğe Bağlı Dosyalar) kullanıyor.",
                    "Dosyayı bulut eşitlemeli klasörlerin dışındaki standart bir yerel klasöre kopyalayıp açın.",
                ),
            )

    return None


_NETWORK_UNAVAILABLE = (
    (
        "Shared folder unavailable",
        "Windows could not reach the shared folder. The connection may be lost, or the drive may be disconnected.",
        "Check the network or VPN connection, open the folder in Windows Explorer, then try again.",
    ),
    (
        "Paylaşılan klasöre ulaşılamıyor",
        "Windows paylaşılan klasöre ulaşamadı. Bağlantı kopmuş veya ağ sürücüsünün bağlantısı kesilmiş olabilir.",
        "Ağ veya VPN bağlantısını kontrol edin, klasörü Windows Gezgini'nde açın ve yeniden deneyin.",
    ),
)


def _classify_os_error(exc: OSError, lang: str) -> ErrorReport:
    winerr = getattr(exc, "winerror", None)
    code = io_code(exc, "")
    if code == "network_unavailable":
        return _make_error(code, lang, *_NETWORK_UNAVAILABLE, details=f"winerror={winerr}")
    if code == "sharing_violation":
        return _make_error(
            "sharing_violation",
            lang,
            (
                "File is locked by another application",
                "Another program (such as Microsoft Excel) currently holds an exclusive lock on this workbook.",
                "Close the workbook in other applications or save a read-only copy locally, then retry.",
            ),
            (
                "Dosya başka bir uygulama tarafından kilitli",
                "Başka bir program (ör. Microsoft Excel) şu anda çalışma kitabı üzerinde kilit tutuyor.",
                "Diğer uygulamalardaki dosyayı kapatın veya yerel bir kopya üzerinden tekrar deneyin.",
            ),
            details=f"winerror={winerr}",
        )
    if code == "access_denied" or exc.errno in (errno.EACCES, errno.EPERM):
        return _make_error(
            "access_denied",
            lang,
            (
                "Access denied",
                "Windows denied read permission for this workbook or its parent folder.",
                "Check file read permissions or copy the workbook to a folder where your user account has read access.",
            ),
            (
                "Erişim reddedildi",
                "Windows bu çalışma kitabını veya üst klasörünü okuma iznini reddetti.",
                "Okuma izinlerini kontrol edin veya dosyayı okuma izniniz olan yerel bir klasöre kopyalayın.",
            ),
            details=f"errno={exc.errno}, winerror={winerr}",
        )
    if isinstance(exc, FileNotFoundError) or exc.errno == errno.ENOENT:
        return _make_error(
            "missing_file",
            lang,
            (
                "File not found",
                "The specified workbook path does not exist or was moved.",
                "Verify the path or select the workbook again using the file picker.",
            ),
            (
                "Dosya bulunamadı",
                "Belirtilen çalışma kitabı yolu mevcut değil veya taşınmış.",
                "Yolu kontrol edin veya dosya seçici ile dosyayı yeniden seçin.",
            ),
        )
    return _make_error(
        "io_error",
        lang,
        (
            "Could not read file",
            "An operating system I/O error prevented opening the file.",
            "Check disk availability and file permissions, then try again.",
        ),
        (
            "Dosya okunamadı",
            "İşletim sistemi G/Ç hatası nedeniyle dosya açılamadı.",
            "Disk erişimini ve dosya izinlerini kontrol edip tekrar deneyin.",
        ),
        details=f"errno={exc.errno}, winerror={winerr}",
    )


def is_network_input(raw: object) -> bool:
    """Recognize a remote selection without contacting the server, so the GUI can probe it off-thread."""
    try:
        return is_network(Path(_clean_raw_input(raw)))
    except (ValueError, OSError):
        return False


def resolve_workbook_path(raw: object, lang: str = "en") -> tuple[Path | None, ErrorReport | None]:
    """Resolve drag-and-drop, picker, or pasted paths into an authorized workbook path."""
    cleaned = _clean_raw_input(raw)
    if not cleaned:
        return None, _make_error(
            "invalid_path",
            lang,
            ("No file path provided", "The dropped item or path field did not contain a file path.", "Drop an .xlsx or .xlsm file or choose one with Select file."),
            ("Dosya yolu belirtilmedi", "Bırakılan öğe veya yol alanı geçerli bir dosya yolu içermiyor.", "Bir .xlsx veya .xlsm dosyası bırakın ya da Dosya seç ile seçin."),
        )

    # Support Windows long paths cleanly when user pastes >260 chars or \\?\ paths
    if os.name == "nt" and not cleaned.startswith("\\\\") and len(cleaned) >= 250 and _DRIVE_LETTER_RE.match(cleaned):
        candidate_str = "\\\\?\\" + os.path.abspath(cleaned)
    elif os.name == "nt" and len(cleaned) >= 250 and re.match(r"[\\/]{2}[^\\/?.]", cleaned):
        candidate_str = "\\\\?\\UNC\\" + os.path.abspath(cleaned)[2:]
    else:
        candidate_str = cleaned

    try:
        path = Path(candidate_str)
    except (ValueError, OSError):
        return None, _make_error(
            "invalid_path",
            lang,
            ("Invalid file path", "The provided path could not be parsed.", "Verify the file path and try again."),
            ("Geçersiz dosya yolu", "Girilen dosya yolu çözümlenemedi.", "Dosya yolunu kontrol edip tekrar deneyin."),
        )

    if is_network(path):
        try:
            authorized_path(path)
        except (OSError, AuditError) as exc:
            return None, classify_runtime_error(exc, lang)
    else:
        policy_issue = _check_storage_policy(path, lang)
        if policy_issue is not None:
            return None, policy_issue

    try:
        st = path.stat()
    except OSError as exc:
        return None, _classify_os_error(exc, lang)

    if stat.S_ISDIR(st.st_mode):
        return None, _make_error(
            "unsupported_format",
            lang,
            ("Folder dropped instead of workbook", "ExcelLens inspects individual .xlsx or .xlsm files, not folders.", "Drop a single .xlsx or .xlsm workbook file."),
            ("Çalışma kitabı yerine klasör bırakıldı", "ExcelLens klasörleri değil tekil .xlsx veya .xlsm dosyalarını inceler.", "Tek bir .xlsx veya .xlsm dosyası bırakın."),
        )
    if not stat.S_ISREG(st.st_mode):
        return None, _make_error(
            "missing_file",
            lang,
            ("Not a regular file", "The selected target is not a readable regular file.", "Select a valid .xlsx or .xlsm file."),
            ("Normal dosya değil", "Seçilen hedef okunabilir bir normal dosya değil.", "Geçerli bir .xlsx veya .xlsm dosyası seçin."),
        )

    if path.suffix.lower() not in SUPPORTED_SUFFIXES:
        ext = path.suffix.lower() or "(no extension)"
        return None, _make_error(
            "unsupported_format",
            lang,
            (
                f"Unsupported file type ({ext})",
                "ExcelLens supports static .xlsx and .xlsm workbooks only. Legacy .xls and binary .xlsb are unsupported.",
                "Save or export the workbook as .xlsx in Excel if needed, then reopen it.",
            ),
            (
                f"Desteklenmeyen dosya türü ({ext})",
                "ExcelLens yalnızca statik .xlsx ve .xlsm dosyalarını destekler. Eski .xls ve ikili .xlsb desteklenmez.",
                "Gerekirse dosyayı .xlsx biçiminde kaydedip yeniden açın.",
            ),
        )

    # Probe read-only open immediately so sharing violations or ACL blocks surface cleanly
    try:
        with path.open("rb") as probe:
            probe.read(8)
    except OSError as exc:
        return None, _classify_os_error(explain(exc, path), lang)

    return path, None


def classify_runtime_error(exc: BaseException, lang: str = "en") -> ErrorReport:
    """Convert runtime, ZIP, XML, and dependency exceptions into clear corporate-safe explanations."""
    if isinstance(exc, OSError):
        return _classify_os_error(exc, lang)
    if isinstance(exc, ImportError):
        return _make_error(
            "missing_dependency",
            lang,
            (
                "Required runtime dependency unavailable",
                "A required offline Python library (such as defusedxml) is missing from the active environment.",
                "Reinstall the pinned offline wheelhouse requirements and relaunch ExcelLens.",
            ),
            (
                "Gerekli çalışma zamanı bağımlılığı eksik",
                "Gerekli çevrimdışı Python kütüphanelerinden biri (ör. defusedxml) ortamda bulunamadı.",
                "Sabitlenmiş çevrimdışı wheelhouse paketlerini yeniden kurup ExcelLens'i başlatın.",
            ),
            details=type(exc).__name__,
        )
    if isinstance(exc, (BadZipFile, CompressionError, struct.error)):
        return _make_error(
            "corrupted_workbook",
            lang,
            (
                "Corrupted or invalid XLSX/XLSM archive",
                "The file could not be read as a valid OpenXML ZIP archive.",
                "Verify the file is not truncated, partially downloaded, or password-protected.",
            ),
            (
                "Bozuk veya geçersiz XLSX/XLSM arşivi",
                "Dosya geçerli bir OpenXML ZIP paketi olarak okunamadı.",
                "Dosyanın eksik inmemiş, bozulmamış veya şifreli olmadığından emin olun.",
            ),
            details=type(exc).__name__,
        )
    if isinstance(exc, AuditError):
        mapping = {
            "encrypted_or_legacy": (
                ("Unsupported OLE container", "An OLE/CFB container was detected. Password-protected workbooks and legacy .xls files cannot be opened.", "Remove workbook encryption in Microsoft Excel (Save As unencrypted .xlsx) if authorized."),
                ("Desteklenmeyen OLE kapsayıcısı", "OLE kapsayıcı algılandı. Şifre korumalı dosyalar ve eski .xls biçimi açılamaz.", "Yetkiniz varsa dosyayı Microsoft Excel'de şifresiz .xlsx olarak kaydedin."),
            ),
            "bad_zip": (
                ("Invalid or damaged OpenXML archive", "The ZIP header or directory structure of this workbook is invalid.", "Check that the file is a valid, uncorrupted .xlsx/.xlsm workbook."),
                ("Geçersiz veya bozuk OpenXML arşivi", "Bu çalışma kitabının ZIP başlığı veya dizin yapısı geçersiz.", "Dosyanın bozulmamış bir .xlsx/.xlsm çalışma kitabı olduğunu doğrulayın."),
            ),
            "unsupported_workbook": (
                ("Unsupported workbook structure", "No valid main OpenXML workbook part was found inside this archive.", "Confirm the file is a standard Excel workbook (.xlsx/.xlsm)."),
                ("Desteklenmeyen çalışma kitabı yapısı", "Arşiv içinde geçerli bir ana OpenXML çalışma kitabı bölümü bulunamadı.", "Dosyanın standart bir Excel çalışma kitabı (.xlsx/.xlsm) olduğunu doğrulayın."),
            ),
            "xml_dependency": (
                ("Secure XML parser unavailable", "defusedxml is not installed in this environment.", "Install requirements.txt from the offline wheelhouse."),
                ("Güvenli XML ayrıştırıcı kullanılamıyor", "defusedxml bu ortamda kurulu değil.", "Çevrimdışı wheelhouse içinden requirements.txt paketini kurun."),
            ),
            "archive_limit": (
                ("Workbook exceeds maximum archive size limit", "The compressed file exceeds the safety limit configured for offline inspection.", "Inspect smaller splits or use a machine configured for the large profile."),
                ("Çalışma kitabı arşiv boyut sınırını aşıyor", "Sıkıştırılmış dosya çevrimdışı inceleme için belirlenen güvenlik sınırını aşıyor.", "Daha küçük parçalara bölünmüş dosyaları açın veya büyük profil kullanın."),
            ),
            "expansion_limit": (
                ("Workbook expanded XML size exceeds safety budget", "The uncompressed XML content exceeds the safe ZIP expansion limit.", "Verify the file is not malformed or excessively bloated with unused formatting."),
                ("Açılmış XML boyutu güvenlik bütçesini aşıyor", "Sıkıştırması açılmış XML içeriği güvenli ZIP genişleme sınırını aşıyor.", "Dosyanın gereksiz biçimlendirmelerle şişirilmiş veya bozuk olmadığını kontrol edin."),
            ),
            "ratio_limit": (
                ("Suspicious ZIP compression ratio blocked", "A ZIP member exceeded the maximum safe compression ratio.", "Review the file provenance; extreme compression ratios are blocked for safety."),
                ("Yüksek ZIP sıkıştırma oranı engellendi", "Bir ZIP üyesi izin verilen maksimum sıkıştırma oranını aştı.", "Dosya kaynağını kontrol edin; aşırı sıkıştırma oranları güvenlik için engellenir."),
            ),
            "xml_forbidden": (
                ("Unsafe XML declaration blocked", "The workbook XML contained a forbidden DTD, entity, or external reference.", "Do not open untrusted XML payloads; re-save from a trusted Excel source if legitimate."),
                ("Güvensiz XML bildirimi engellendi", "Çalışma kitabı XML'i yasaklı DTD, varlık (entity) veya dış referans içeriyor.", "Güvenilmeyen dosyaları açmayın; dosya meşruysa güvenilir Excel'den yeniden kaydedin."),
            ),
            "xml_invalid": (
                ("Invalid XML inside workbook", "An internal XML worksheet or metadata part is malformed.", "Attempt repairing the workbook in Excel (Open and Repair) before inspecting."),
                ("Çalışma kitabında geçersiz XML", "İç XML sayfası veya üstveri bölümü bozuk.", "İncelemeden önce dosyayı Excel'de Aç ve Onar ile onarmayı deneyin."),
            ),
            "local_required": (
                ("Restricted storage location", "This location is a link, a cloud-synced folder or a path type that this operation does not support.", "Choose an ordinary folder that is not a link or a cloud-synced location."),
                ("Kısıtlı depolama konumu", "Bu konum bir bağlantı, bulut eşitlemeli klasör veya bu işlemin desteklemediği bir yol türüdür.", "Bağlantı veya bulut eşitlemeli olmayan normal bir klasör seçin."),
            ),
            "restricted_storage_reparse": (
                ("Link or cloud placeholder blocked", "The shared path passes through a link or junction, or the file content is not stored on the share.", "Open the workbook from its real shared folder after its content is available there."),
                ("Bağlantı veya bulut yer tutucusu engellendi", "Paylaşım yolu bir bağlantı veya junction içeriyor ya da dosya içeriği paylaşımda bulunmuyor.", "İçerik paylaşımda hazır olduktan sonra kitabı gerçek paylaşım klasöründen açın."),
            ),
            "unsupported_storage": (
                ("Unsupported network location", "Only ordinary Windows file shares (SMB) are supported. WebDAV, device and other remote locations are not.", "Open the workbook from a Windows shared folder or a local folder."),
                ("Desteklenmeyen ağ konumu", "Yalnızca normal Windows dosya paylaşımları (SMB) desteklenir. WebDAV, aygıt ve diğer uzak konumlar desteklenmez.", "Kitabı bir Windows paylaşılan klasöründen veya yerel klasörden açın."),
            ),
            "network_unavailable": _NETWORK_UNAVAILABLE,
            "network_output_exists": (
                ("File already exists on the shared folder", "Exports to a shared folder never replace an existing file. Nothing was overwritten.", "Choose a new file name or an empty folder."),
                ("Dosya paylaşılan klasörde zaten var", "Paylaşılan klasöre yapılan dışa aktarmalar mevcut dosyayı değiştirmez. Hiçbir dosyanın üzerine yazılmadı.", "Yeni bir dosya adı veya boş bir klasör seçin."),
            ),
            "output_uncertain": (
                ("Export could not be confirmed", "The shared folder stopped responding or changed during publication. The output may be incomplete, and a temporary .excellens_stage file may remain.", "Check the destination folder before using any file from this export, then export again under a new name."),
                ("Dışa aktarma doğrulanamadı", "Yayımlama sırasında paylaşılan klasör yanıt vermedi veya değişti. Çıktı eksik olabilir ve geçici bir .excellens_stage dosyası kalmış olabilir.", "Bu dışa aktarmadan bir dosya kullanmadan önce hedef klasörü kontrol edin, ardından yeni bir adla yeniden dışa aktarın."),
            ),
            "source_changed": (
                ("Source workbook modified during session", "The source file changed on disk since it was opened. Cached previews and lineage were invalidated for integrity.", "Reopen the workbook to inspect the updated file safely."),
                ("Kaynak çalışma kitabı oturum sırasında değişti", "Kaynak dosya açıldıktan sonra diskte değişti. Bütünlük için önbellek ve köken sonuçları geçersiz kılındı.", "Güncel dosyayı güvenle incelemek için çalışma kitabını yeniden açın."),
            ),
            "cell_budget": (
                ("Selection exceeds the in-memory analysis budget", "The requested table or region holds more cells than the current memory budget allows for Data Studio analysis. The workbook itself is not at fault and was not changed.", "Select a smaller region or row range, or use the Explorer Working View with full scope (temporary disk) to filter, sort and export the whole table."),
                ("Seçim bellek içi analiz bütçesini aşıyor", "İstenen tablo veya bölge, Veri Stüdyosu analizi için geçerli bellek bütçesinin izin verdiğinden fazla hücre içeriyor. Sorun çalışma kitabında değildir ve dosya değiştirilmedi.", "Daha küçük bir bölge veya satır aralığı seçin ya da tüm tabloyu filtrelemek, sıralamak ve dışa aktarmak için Gezgin Çalışma Görünümü'nü tam kapsamla (geçici disk) kullanın."),
            ),
            "temp_storage": (
                ("Temporary storage unavailable for this request", "Full-scope processing needs the application's own temporary storage, which is turned off, over its quota, or below the free-space reserve. The workbook itself is not at fault.", "Enable session temporary storage in Settings, free disk space, or choose a smaller scope."),
                ("Bu istek için geçici depolama kullanılamıyor", "Tam kapsamlı işlem uygulamanın kendi geçici depolamasını gerektirir; bu depolama kapalı, kotası dolmuş veya boş alan rezervinin altında. Sorun çalışma kitabında değildir.", "Ayarlar'dan oturum geçici depolamasını açın, disk alanı boşaltın veya daha küçük bir kapsam seçin."),
            ),
            "output_collision": (
                ("Unsafe export destination", "The export destination matches the source workbook or an existing file without replacement approval.", "Choose a new destination filename or explicitly confirm replacing the existing file."),
                ("Güvenli olmayan dışa aktarma hedefi", "Hedef yol kaynak çalışma kitabıyla çakışıyor veya üzerine yazma onayı olmadan mevcut bir dosyayı gösteriyor.", "Yeni bir hedef dosya adı seçin veya mevcut dosyanın değiştirilmesini açıkça onaylayın."),
            ),
            "stale_snapshot": (
                ("Workbook snapshot invalidated", "The active analysis snapshot became stale before read completion.", "Reopen the workbook to publish a fresh snapshot safely."),
                ("Çalışma kitabı anlık görüntüsü geçersiz", "Okuma tamamlanmadan önce etkin analiz anlık görüntüsü geçerliliğini yitirdi.", "Yeni bir anlık görüntü oluşturmak için çalışma kitabını yeniden açın."),
            ),
            "native_policy_denied": (
                ("Native security policy denied access", "The native ingestion engine blocked access to a restricted sheet or shared-string scope.", "Verify sheet protection/visibility settings and reopen if authorized."),
                ("Yerel motor güvenlik politikası erişimi reddetti", "Yerel ayrıştırma motoru kısıtlı bir sayfaya veya paylaşılan metin kapsamına erişimi engelledi.", "Sayfa koruma ve görünürlük ayarlarını doğrulayıp yetkiliyseniz yeniden açın."),
            ),
            "native_limit": (
                ("Native safety budget exceeded", "A safety limit (memory, XML nodes, or record size) stopped native ingestion.", "Inspect a smaller workbook or adjust the resource profile before reopening."),
                ("Yerel güvenlik bütçesi aşıldı", "Güvenlik sınırı (bellek, XML düğümü veya kayıt boyutu) yerel okumayı durdurdu.", "Daha küçük bir kitap inceleyin veya kaynak profilini yükseltip yeniden açın."),
            ),
            "blueprint_privacy": (
                ("Blueprint stopped by the privacy check", "The final check found text from the source workbook in the prepared package. Nothing was saved.", "Export again. If the message returns, report it without sending the workbook."),
                ("Paket gizlilik denetiminde durduruldu", "Son denetim, hazırlanan pakette kaynak kitaptan bir metin buldu. Hiçbir dosya kaydedilmedi.", "Yeniden dışa aktarın. İleti tekrarlanırsa çalışma kitabını göndermeden bildirin."),
            ),
            "blueprint_related_limit": (
                ("Too many related workbooks", "One blueprint can include at most eight related workbooks.", "Remove some of them and try again."),
                ("Çok fazla ilişkili çalışma kitabı", "Bir pakete en fazla sekiz ilişkili çalışma kitabı eklenebilir.", "Bazılarını çıkarıp yeniden deneyin."),
            ),
            "memory_limit": (
                ("Memory budget exceeded", "A memory reservation did not fit the RAM budget or the free physical memory. Decoded cells need far more memory than the compressed file. Technical details list the amounts.", "Close this workbook and other memory-heavy programs, then reopen it. In Settings, use the automatic RAM budget, or a larger manual budget if this computer has enough free memory."),
                ("Bellek bütçesi aşıldı", "Bir bellek ayırma isteği RAM bütçesine veya boş fiziksel belleğe sığmadı. Çözülen hücreler, sıkıştırılmış dosyadan çok daha fazla bellek gerektirir. Miktarlar teknik ayrıntılarda listelenir.", "Bu kitabı ve çok bellek kullanan diğer programları kapatıp yeniden açın. Ayarlar'da otomatik RAM bütçesini veya bilgisayarda yeterli boş bellek varsa daha yüksek bir elle bütçe kullanın."),
            ),
            "xml_root": (
                ("Unexpected OpenXML root element", "An internal XML worksheet or table part had an invalid root element.", "Verify or repair the workbook in Microsoft Excel before reopening."),
                ("Beklenmeyen OpenXML kök öğesi", "İç XML sayfası veya tablo bölümü geçersiz bir kök öğe içeriyor.", "Dosyayı Microsoft Excel'de doğrulayıp onardıktan sonra yeniden açın."),
            ),
            "native_unsupported": (
                ("Unsupported native snapshot operation", "The requested native operation is not supported by the loaded engine.", "Update the native extension or open with Python fallback configured before start."),
                ("Desteklenmeyen yerel motor işlemi", "İstenen yerel işlem yüklü motor sürümü tarafından desteklenmiyor.", "Yerel eklentiyi güncelleyin veya başlatmadan önce Python modunu seçin."),
            ),
            "native_internal": (
                ("Native ingestion internal error", "The native parsing engine stopped fail-closed due to an internal error.", "Reopen the workbook or collect the sanitized diagnostic code."),
                ("Yerel ayrıştırma iç hatası", "Yerel ayrıştırma motoru bir iç hata nedeniyle güvenli şekilde durduruldu.", "Çalışma kitabını yeniden açın veya anonim tanılama kodunu inceleyin."),
            ),
        }
        if exc.code in mapping:
            en_msg, tr_msg = mapping[exc.code]
            return _make_error(exc.code, lang, en_msg, tr_msg, details="; ".join(
                (f"audit_error={exc.code}", *(exc.details if exc.code == "memory_limit" else ()))))
        return _make_error(
            exc.code,
            lang,
            (
                f"Inspection blocked ({exc.code})",
                "ExcelLens security or structural validation stopped processing this file.",
                "Review the sanitized diagnostic code or test with a clean copy saved as .xlsx.",
            ),
            (
                f"İnceleme engellendi ({exc.code})",
                "ExcelLens güvenlik veya yapı doğrulaması bu dosyanın işlenmesini durdurdu.",
                "Tanılama kodunu inceleyin veya temiz bir .xlsx kopyası ile deneyin.",
            ),
            details=f"audit_error={exc.code}",
        )

    return _make_error(
        "unexpected_error",
        lang,
        (
            "Unexpected inspection error",
            "An unexpected error occurred while reading the workbook.",
            "Try reopening the file or inspect Technical details (sanitized).",
        ),
        (
            "Beklenmeyen inceleme hatası",
            "Çalışma kitabı okunurken beklenmeyen bir hata oluştu.",
            "Dosyayı yeniden açmayı deneyin veya Teknik ayrıntıları kontrol edin.",
        ),
        details=_format_sanitized_exception_details(exc),
    )
