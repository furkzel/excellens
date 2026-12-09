"""Privacy-safe error remediation and prioritized recommendations for GUI and reports."""

_SAFE_REMEDIATION = {
    "incomplete_export": {
        "tr": ("Kapsam / İzin Nedeniyle Veri İhracı Durduruldu",
               "ExcelLens eksik, gizli alanla kirlenmiş veya çakışan veri yazmamak için ihracı güvenli biçimde durdurdu."),
        "en": ("Data Export Stopped for Incomplete or Restricted Scope",
               "ExcelLens halted export fail-closed to avoid writing incomplete, overlapping, or hidden-tainted data."),
    },
    "formula_export_permission": {
        "tr": ("Formül Verisi İzni Gerekli",
               "Seçilen bölgede formül hücreleri var. Pasif formül ve önbellek metnini saklamak için açık izin gerekiyor."),
        "en": ("Formula Data Permission Required",
               "Selected regions contain formulas. Explicit permission is required to store passive formula and cache text."),
    },
    "export_permission": {
        "tr": ("Ham Veri Yazma Onayı Gerekli",
               "Veri ihracı (export) modu, onaylı yerel klasöre ham tablo verisi yazmak için açık kullanıcı onayı gerektirir."),
        "en": ("Raw Data Export Consent Required",
               "Export mode requires explicit consent before writing raw canonical data to the local output folder."),
    },
    "internal_permission": {
        "tr": ("Kurum İçi Ad Politikası Onayı Gerekli",
               "Gerçek sayfa ve başlık adlarını raporda göstermek için ek kurum içi ad onayı işaretlenmelidir."),
        "en": ("Internal Name Policy Approval Required",
               "Showing real sheet and column names in reports requires explicit internal-names approval."),
    },
    "output_required": {
        "tr": ("Onaylı Yerel Çıktı Klasörü Gerekli",
               "Mevcut ve doğrudan yerel bir çıktı klasörü seçilmeli veya uygulama içinden oluşturulmalıdır."),
        "en": ("Approved Local Output Folder Required",
               "An existing direct local output folder must be selected or created."),
    },
    "local_required": {
        "tr": ("OneDrive / Ağ / Bağlantı Noktası Engellendi",
               "Güvenlik gereği ağ yolları, OneDrive eşitlemeli klasörler veya sembolik/junction yollar kullanılamaz."),
        "en": ("OneDrive / Network / Junction Path Blocked",
               "For data isolation, network shares, OneDrive-synced paths, and symlinks/junctions are blocked."),
    },
    "source_unavailable": {
        "tr": ("Kaynak Dosya Açılamadı",
               "Dosya bulunamadı, başka bir programda kilitli veya normal yerel dosya olarak okunamıyor."),
        "en": ("Could Not Open Source File",
               "The source file is missing, locked by Excel, or cannot be opened as a regular local file."),
    },
    "source_suffix": {
        "tr": ("Desteklenmeyen Dosya Biçimi",
               "ExcelLens yalnızca modern OpenXML (.xlsx ve .xlsm) çalışma kitaplarını salt okunur analiz eder."),
        "en": ("Unsupported File Format",
               "ExcelLens only audits OpenXML (.xlsx and .xlsm) workbooks read-only."),
    },
    "encrypted_or_legacy": {
        "tr": ("Şifreli veya Eski Excel Biçimi",
               "OLE kapsayıcısı algılandı (.xls, .xlsb veya parola korumalı kitap). Güvenlik gereği işlenmez."),
        "en": ("Encrypted or Legacy Workbook",
               "An OLE container was detected (.xls, .xlsb, or password-protected workbook), which is unsupported."),
    },
    "bad_zip": {
        "tr": ("Geçersiz veya Bozuk XLSX/XLSM Paketi",
               "Dosya geçerli bir OpenXML ZIP yapısında değil veya bozulmuş."),
        "en": ("Invalid or Corrupt OpenXML Package",
               "The file is not a valid OpenXML ZIP archive or appears corrupted."),
    },
    "unsupported_workbook": {
        "tr": ("Çalışma Kitabı İlişkisi Bulunamadı",
               "OpenXML paketi içinde geçerli bir Excel çalışma kitabı ana bölümü bulunamadı."),
        "en": ("Unsupported Workbook Structure",
               "No valid Excel workbook main relationship was found inside the archive."),
    },
    "plan_approval": {
        "tr": ("Model Planı Onayı Eksik",
               "Seçilen model planı dosyasında üst düzey onay veya uygulanacak en az bir işlem onaylı değil."),
        "en": ("Model Plan Not Approved",
               "The selected model plan lacks top-level approval or at least one approved operation."),
    },
    "stale_plan": {
        "tr": ("Model Planı Güncel Dosyayla Eşleşmiyor",
               "Plan dosyasındaki kaynak SHA-256 özeti seçili çalışma kitabının güncel haliyle uyuşmuyor."),
        "en": ("Model Plan Stale (SHA-256 Mismatch)",
               "The plan's source SHA-256 does not match the current workbook."),
    },
    "conflicting_operations": {
        "tr": ("Çakışan Model İşlemleri Seçildi",
               "Onaylı planda aynı kaynak bölgeyi değiştiren birden fazla işlem işaretlenmiş."),
        "en": ("Conflicting Model Operations Selected",
               "Multiple approved operations target the same source region."),
    },
    "invalid_plan": {
        "tr": ("Geçersiz Model Planı Dosyası",
               "Plan JSON dosyası okunamadı veya beklenen şemaya uymuyor."),
        "en": ("Invalid Model Plan File",
               "The model plan JSON could not be read or has an invalid schema."),
    },
    "xml_dependency": {
        "tr": ("Güvenli XML Paketi (defusedxml) Eksik",
               "Çevrimdışı sanal ortam (.venv) wheelhouse üzerinden kurulmadan XML içeriği taranamaz."),
        "en": ("defusedxml Dependency Missing",
               "XML content cannot be scanned until the offline wheelhouse dependencies are installed."),
    },
    "xlsx_dependency": {
        "tr": ("XLSX Rapor Paketi (openpyxl) Eksik",
               "HTML raporu her zaman üretilir; XLSX çıktısı için wheelhouse'daki openpyxl kurulmalıdır."),
        "en": ("openpyxl Dependency Missing",
               "HTML reports require no extra packages, while XLSX output requires openpyxl from wheelhouse."),
    },
    "resource_headroom": {
        "tr": ("Yerel Bellek veya Disk Alanı Yetersiz",
               "Büyük dosya profili için gereken asgari boş disk alanı veya kullanılabilir RAM sınırın altında."),
        "en": ("Insufficient Memory or Disk Headroom",
               "Free local disk space or available RAM is below the large-profile requirement."),
    },
    "export_storage": {
        "tr": ("İhraç İçin Disk Alanı veya Yazma İzni Yetersiz",
               "Hedef klasörde SQLite ve doğrulama dosyaları için yeterli boş alan veya yazma izni yok."),
        "en": ("Insufficient Disk Space or Write Permission",
               "The output folder lacks sufficient free space or permissions for SQLite export."),
    },
    "temp_storage": {
        "tr": ("Geçici Ortak Metin İndeksi İçin Alan Yetersiz",
               "Onaylı çıktı dizininde geçici SQLite indeksi oluşturulamadı."),
        "en": ("Temporary Index Storage Unavailable",
               "Could not allocate the temporary shared-strings SQLite index in the output directory."),
    },
}


def _add_action(actions, seen, action_id, label):
    if action_id not in seen:
        seen.add(action_id)
        actions.append({"id": action_id, "label": label})


def remediate_error(code, details=(), lang="tr"):
    """Return privacy-safe plain-language guidance and 1-click GUI actions for an AuditError."""
    tr = lang == "tr"
    detail_set = set(details or ())
    title, explanation = _SAFE_REMEDIATION.get(
        code,
        ("İşlem Güvenli Biçimde Durduruldu" if tr else "Operation Halted Safely",
         "Kaynak bütünlüğü ve gizlilik kurallarını korumak için işlem tamamlanmadı." if tr
         else "The operation stopped to preserve source integrity and privacy guarantees."),
    )
    steps = []
    actions = []
    seen = set()

    if code == "incomplete_export":
        has_sst = "shared_strings_restricted" in detail_set or any(
            d.endswith(":uninterpreted_value") for d in detail_set
        )
        region_issues = [
            d for d in sorted(detail_set)
            if any(flag in d for flag in (":hidden_intersection", ":merged_body", ":overlapping_regions",
                                          ":hidden_row_in_region", ":column_definition_incomplete"))
        ]
        budget_issues = detail_set & {"cell_budget", "region_budget", "architecture_region_budget"}
        if has_sst:
            steps.append(
                "Dosyada gizli sayfa/satır/sütun bulunduğu için ExcelLens ortak metin havuzunu (sharedStrings) varsayılan olarak kapattı."
                if tr else
                "Hidden sheets, rows, or columns caused ExcelLens to lock the sharedStrings pool by default."
            )
            _add_action(actions, seen, "enable_visible_shared_strings",
                        "Görünür Ortak Metin İznini Aç" if tr else "Allow Visible Shared Strings")
        if region_issues or "no_resolved_regions" in detail_set:
            steps.append(
                f"Sorunlu bölgeler ({', '.join(region_issues[:4]) or 'çözülen bölge yok'}) gizli sütun, birleşik hücre veya çakışma içeriyor. Temiz bölgeleri seçin."
                if tr else
                f"Flagged regions ({', '.join(region_issues[:4]) or 'none resolved'}) intersect hidden cells, merges, or overlaps. Select clean regions."
            )
            _add_action(actions, seen, "open_region_picker",
                        "Temiz Bölgeleri Seç" if tr else "Pick Clean Regions")
        if budget_issues:
            steps.append(
                "Standart hücre/bölge bütçesi aşıldı. Büyük Dosya (large) profiline geçin."
                if tr else
                "The standard cell or region budget was exceeded. Switch to the Large resource profile."
            )
            _add_action(actions, seen, "switch_large_profile",
                        "Büyük Dosya Profiline Geç" if tr else "Switch to Large Profile")
        if "workbook_restricted" in detail_set:
            steps.append(
                "Çalışma kitabı düzeyinde koruma var; yetkili bir kopyada korumayı kaldırıp yeniden deneyin."
                if tr else
                "Workbook-level protection is active; remove protection on an authorized copy and retry."
            )
        if not steps:
            steps.append(
                "Önce Mimari (architecture) analizini çalıştırıp temiz bölge takma adlarını doğrulayın."
                if tr else
                "Run Architecture mode first to verify clean region aliases."
            )
            _add_action(actions, seen, "switch_architecture",
                        "Mimari Analizine Geç" if tr else "Switch to Architecture Mode")
    elif code == "formula_export_permission":
        steps.append(
            "Formüller yalnızca çalıştırılamayan metin ve mevcut önbellek değeri olarak saklanır; Excel çalıştırılmaz."
            if tr else
            "Formulas are stored purely as passive text and cached values; Excel is never executed."
        )
        _add_action(actions, seen, "enable_formula_data",
                    "Pasif Formül İznini Onayla" if tr else "Approve Passive Formula Data")
    elif code == "export_permission":
        steps.append(
            "Ham verilerin yerel çıktı klasörüne yazılacağını onaylamak için Veri İhracı Onayı kutusunu işaretleyin."
            if tr else
            "Check the Raw Data Export consent box to authorize writing canonical SQLite tables."
        )
        _add_action(actions, seen, "enable_data_export",
                    "Veri İhracı İznini Onayla" if tr else "Approve Raw Data Export")
    elif code == "internal_permission":
        steps.append(
            "Kurum içi gerçek ad gösterimi için ayrı onay kutusunu işaretleyin veya 'Takma Adlı (Redacted)' politikasını seçin."
            if tr else
            "Approve internal name disclosure or keep the default Redacted policy."
        )
        _add_action(actions, seen, "enable_internal_names",
                    "Kurum İçi Ad Onayını Aç" if tr else "Approve Internal Names")
    elif code == "output_required":
        steps.append(
            "C:\\... gibi doğrudan yerel bir klasör seçin veya 'Yerel Klasör Oluştur' butonunu kullanın."
            if tr else
            "Choose a direct local folder (e.g. C:\\...) or create one now."
        )
        _add_action(actions, seen, "create_output_dir",
                    "Yeni Yerel Klasör Oluştur" if tr else "Create Local Output Folder")
    elif code == "local_required":
        steps.append(
            "C:\\ExcelLensOut gibi OneDrive dışında, yerel diskte doğrudan bir klasör/dosya yolu seçin."
            if tr else
            "Choose a direct local path outside OneDrive/network mounts (e.g. C:\\ExcelLensOut)."
        )
        _add_action(actions, seen, "pick_output_dir",
                    "Başka Yerel Klasör Seç" if tr else "Choose Local Folder")
    elif code in ("source_unavailable", "source_suffix", "encrypted_or_legacy", "bad_zip", "unsupported_workbook"):
        steps.append(
            "Dosyanın Excel'de açık olmadığından emin olun ve geçerli, şifresiz bir .xlsx/.xlsm dosyası seçin."
            if tr else
            "Ensure the file is closed in Excel and select a valid, unencrypted .xlsx/.xlsm file."
        )
        _add_action(actions, seen, "pick_source_file",
                    "Başka Kaynak Dosya Seç" if tr else "Choose Source File")
    elif code in ("plan_approval", "stale_plan", "conflicting_operations", "invalid_plan", "invalid_plan_mapping"):
        steps.append(
            "Güncel Mimari çalıştırmasından yeni bir model_plan.json üretin ve Plan İnceleyici ile çakışmasız işlemleri onaylayın."
            if tr else
            "Generate a fresh model_plan.json from Architecture mode and approve non-conflicting operations in Plan Reviewer."
        )
        _add_action(actions, seen, "open_plan_reviewer",
                    "Model Planı İnceleyiciyi Aç" if tr else "Open Plan Reviewer")
    elif code in ("xml_dependency", "xlsx_dependency"):
        steps.append(
            "Çevrimdışı wheelhouse paketlerini kurmak için terminalde .venv kurulumunu tamamlayın veya HTML formatını seçin."
            if tr else
            "Install pinned wheels from wheelhouse/ into .venv, or select HTML output format."
        )
    else:
        steps.append(
            "Ayrıntılı kod: " + code + (f" [{', '.join(details)}]" if details else "")
            if tr else
            "Diagnostic code: " + code + (f" [{', '.join(details)}]" if details else "")
        )

    return {"code": code, "title": title, "explanation": explanation, "steps": steps, "actions": actions}


def build_recommendations(result, lang="tr"):
    """Build prioritized, privacy-safe actionable recommendations from an AnalysisResult."""
    tr = lang == "tr"
    recs = []
    partial = set(result.partial)
    findings = result.rows.get("Findings", [])
    kpis = result.rows.get("KPI Candidates", [])
    macros = {m.label: m.value for m in result.rows.get("Macros", [])}

    # 1. Scope & SharedStrings readiness
    if "workbook_restricted" in partial:
        recs.append({
            "priority": "high",
            "category": "Kapsam ve Erişim" if tr else "Scope & Access",
            "title": "Çalışma kitabı korumalı (workbookProtection)" if tr else "Workbook structure protected",
            "detail": "Kitap düzeyinde koruma bulunduğu için sayfalar salt okunur güvenlik kuralıyla açılmadı." if tr
            else "Workbook-level protection prevented opening worksheet parts.",
            "next_step": "Yetkili bir kopyada Çalışma Kitabını Koru kilidini kaldırıp analizi tekrarlayın." if tr
            else "Remove workbook protection on an authorized copy and re-run.",
            "action_id": None,
        })
    elif "shared_strings_restricted" in partial:
        recs.append({
            "priority": "high",
            "category": "Ortak Metin Havuzu" if tr else "Shared Strings Pool",
            "title": "Gizli sayfa/satır/sütun nedeniyle metin havuzu kapalı" if tr
            else "Shared strings locked due to hidden sheets/rows/columns",
            "detail": "Varsayılan gizlilik politikası gizli alanlarla paylaşılan sharedStrings.xml havuzunu kilitledi; bu durum export ve profil metinlerini engeller." if tr
            else "Default privacy closed sharedStrings.xml because hidden areas exist, blocking text profiling and export.",
            "next_step": "'Görünür Ortak Metin İzni' (--allow-visible-shared-strings) ile yalnızca görünür korumasız hücrelerin metinlerini okuyabilirsiniz." if tr
            else "Enable 'Visible Shared Strings Scope' (--allow-visible-shared-strings) to read only strings referenced by visible unprotected cells.",
            "action_id": "enable_visible_shared_strings",
        })
    elif "shared_strings_scoped_visible_only" in partial:
        recs.append({
            "priority": "info",
            "category": "Ortak Metin Havuzu" if tr else "Shared Strings Pool",
            "title": "Ortak metin havuzu görünür hücrelerle sınırlandı" if tr
            else "Shared strings safely scoped to visible cells",
            "detail": "Gizli sayfa, satır ve sütunlara ait metinler hiç açılmadan ve indekslenmeden kapsam dışında tutuldu." if tr
            else "Hidden sheets, rows, and columns remained unopened and excluded from the string pool.",
            "next_step": "Temiz görünür bölgelerde export ve analitik SQL güvenle çalıştırılabilir." if tr
            else "Clean visible regions are ready for export and analytical SQL.",
            "action_id": None,
        })

    # 2. Region & Export readiness (Architecture / Export)
    if result.regions:
        clean = [r for r in result.regions if r.resolved and r.rows and "uninterpreted_value" not in r.flags]
        blocked = [r for r in result.regions if not r.resolved or "uninterpreted_value" in r.flags]
        formula_clean = [r for r in clean if r.formula_count]
        if clean and result.mode == "architecture" and "shared_strings_restricted" not in partial:
            aliases = ", ".join(r.alias for r in clean[:6]) + ("…" if len(clean) > 6 else "")
            recs.append({
                "priority": "ready",
                "category": "Veri İhracı & SQL" if tr else "Export & Analytical SQL",
                "title": (f"{len(clean)} temiz bölge SQLite ve Analitik SQL için hazır" if tr
                          else f"{len(clean)} clean region(s) ready for SQLite & Analytical SQL"),
                "detail": (f"Doğrulanmış bölgeler: {aliases}." + (
                           f" ({len(formula_clean)} bölgede pasif formül izni gerekir.)" if formula_clean else "")
                           if tr else
                           f"Verified regions: {aliases}." + (
                           f" ({len(formula_clean)} region(s) require passive formula permission.)" if formula_clean else "")),
                "next_step": "Veri İhracı (export) moduna geçip temiz bölgeleri ön seçebilirsiniz; ham veri ve varsa pasif formül izinleri ayrıca onaylanmalıdır." if tr
                else "Switch to Export mode with clean regions pre-selected; raw data and any passive formula permissions still require explicit approval.",
                "action_id": "prepare_clean_export",
            })
        if blocked:
            flags = sorted({flag for r in blocked for flag in r.flags})
            sample_aliases = ", ".join(r.alias for r in blocked[:4])
            recs.append({
                "priority": "medium",
                "category": "Bölge Kalitesi" if tr else "Region Hygiene",
                "title": (f"{len(blocked)} bölge yapısal engeller nedeniyle otomatik ihraç dışı" if tr
                          else f"{len(blocked)} region(s) excluded from auto-export"),
                "detail": (f"Etkilenen bölgeler ({sample_aliases}) şu nedenlerle çözümlenmedi: {', '.join(flags) or 'unresolved'}." if tr
                           else f"Affected regions ({sample_aliases}) were marked unresolved due to: {', '.join(flags) or 'unresolved'}."),
                "next_step": "İhraçta yalnızca temiz bölgeleri seçin veya kopya çalışma kitabında gövde birleşmelerini/gizli kesişimleri temizleyin." if tr
                else "Select only clean regions during export, or unmerge/unhide intersecting areas in a working copy.",
                "action_id": "open_region_picker",
            })

    # 3. Formula cycles & health findings
    cycle_findings = [f for f in findings if "static_dependency_cycle" in f.label]
    if cycle_findings:
        recs.append({
            "priority": "high",
            "category": "Bağımlılık Mimarisi" if tr else "Dependency Architecture",
            "title": "Statik formül/sayfa döngüsü (SCC) saptandı" if tr else "Static dependency cycle(s) detected",
            "detail": (f"{len(cycle_findings)} graf katmanında döngüsel referans bileşeni bulundu; yinelemeli hesaplama ve veri soyu izlenebilirliği riski taşır." if tr
                       else f"Cyclic reference components found across {len(cycle_findings)} graph layer(s), risking fragile recalculation and lineage ambiguity."),
            "next_step": "Bulgular / Bağımlılıklar bölümündeki döngü üyelerini Excel'de ayırarak DAG yapısına dönüştürün." if tr
            else "Inspect cycle members under Dependencies/Findings and break circular links into a clean DAG.",
            "action_id": None,
        })

    health_labels = {f.label.split(" ", 1)[-1] for f in findings}
    if health_labels & {"volatile_formulas", "unresolved_formulas", "full_column", "full_row"}:
        recs.append({
            "priority": "medium",
            "category": "Formül Sağlığı" if tr else "Formula Health",
            "title": "Formül dayanıklılığı ve performans iyileştirme adayları" if tr
            else "Formula reliability and performance candidates",
            "detail": (f"Tespit edilen bulgular: {', '.join(sorted(health_labels & {'volatile_formulas', 'unresolved_formulas', 'full_column', 'full_row'}))}." if tr
                       else f"Observed formula findings: {', '.join(sorted(health_labels & {'volatile_formulas', 'unresolved_formulas', 'full_column', 'full_row'}))}."),
            "next_step": "Volatile (NOW/TODAY/INDIRECT) işlevleri sabit tarih/parametre hücrelerine, tam sütun referanslarını ise Excel Table aralıklarına çevirin." if tr
            else "Replace volatile functions with explicit parameter cells and convert full-column references to bounded Excel Tables.",
            "action_id": None,
        })

    # 4. Relational model proposals
    if result.proposals or result.joins:
        counts = {}
        for op in result.proposals:
            counts[op["op"]] = counts.get(op["op"], 0) + 1
        summary_parts = [f"{k}: {v}" for k, v in sorted(counts.items())]
        recs.append({
            "priority": "medium" if (counts.get("decompose") or counts.get("append")) else "info",
            "category": "Hedef Veri Modeli (TO-BE)" if tr else "Target Data Model (TO-BE)",
            "title": (f"{len(result.proposals)} model dönüşüm önerisi ve {len(result.joins)} FK adayı bulundu" if tr
                      else f"{len(result.proposals)} model proposal(s) and {len(result.joins)} FK candidate(s)"),
            "detail": (f"Öneri dağılımı ({', '.join(summary_parts) or 'FK adayları'}). Yapısal normalizasyon (decompose) ve birleştirme (append) kozmetik işlemlerden önce sıralanır." if tr
                       else f"Proposal breakdown ({', '.join(summary_parts) or 'FK candidates'}). Structural normalization (decompose) and consolidation (append) are prioritized."),
            "next_step": "Üretilen model_plan.json dosyasını Plan İnceleyici ile gözden geçirip onayladığınız işlemleri uygulayın." if tr
            else "Review the generated model_plan.json in Plan Reviewer and explicitly approve only verified operations.",
            "action_id": "open_plan_reviewer",
        })

    # 5. Macros & Binary components
    if "vba_protection_unknown" in partial:
        recs.append({
            "priority": "medium",
            "category": "Makro / VBA Güvenliği" if tr else "Macro / VBA Security",
            "title": "Parola korumalı veya belirsiz VBA projesi" if tr else "Protected or ambiguous VBA project",
            "detail": "vbaProject.bin içinde koruma bayrağı (DPB/CMG/GC) saptandığı için makro içeriği ayrıştırılmadı." if tr
            else "VBA protection markers (DPB/CMG/GC) were detected; macro source was not parsed.",
            "next_step": "Yetkili ortamda VBA projesini inceleyip iş mantığını SQL/ETL adımlarına taşıma kapsamına alın." if tr
            else "Review the VBA project in an authorized sandbox and document business rules for migration.",
            "action_id": None,
        })
    elif macros.get("vba_modules"):
        recs.append({
            "priority": "info",
            "category": "Makro / VBA Envanteri" if tr else "Macro / VBA Inventory",
            "title": (f"{macros['vba_modules']} VBA modülü ve {macros.get('vba_procedures', 0)} yordam statik olarak incelendi" if tr
                      else f"{macros['vba_modules']} VBA module(s) and {macros.get('vba_procedures', 0)} procedure(s) audited statically"),
            "detail": "Makrolar çalıştırılmadan statik belirteçler (Refresh, SaveAs, Write, Call) ve hedef sayfa referansları raporlandı." if tr
            else "Static side-effect indicators and visible sheet targets were inventoried without executing VBA.",
            "next_step": "Makrolar sekmesindeki yazma/dışa aktarma sinyallerini veri hattı otomasyon planına ekleyin." if tr
            else "Review write/export flags under the Macros section when planning pipeline automation.",
            "action_id": None,
        })

    # 6. KPI Governance
    if kpis:
        recs.append({
            "priority": "info",
            "category": "KPI Yönetişimi" if tr else "KPI Governance",
            "title": (f"{len(kpis)} statik KPI / kavram adayı işaretlendi" if tr
                      else f"{len(kpis)} static KPI / concept candidate(s) identified"),
            "detail": "Terim ve formül yapısına göre bulunan adaylar otomatik iş tanımı kanıtı değildir; kurumsal sözlük ve satır tanesi (grain) onayı gerekir." if tr
            else "Lexical and formula-based KPI candidates are not verified business definitions; owner grain sign-off is required.",
            "next_step": "KPI Adayları ve Semantik sekmelerini iş sahibiyle doğrulayın." if tr
            else "Confirm definitions and grain in KPI Candidates and Semantics with the business owner.",
            "action_id": None,
        })

    # 7. Next mode progression for lighter modes
    if result.mode in ("metadata", "structure", "profile") and "workbook_restricted" not in partial:
        recs.append({
            "priority": "info",
            "category": "Sonraki Adım" if tr else "Next Step",
            "title": "Tam tablo keşfi için Mimari (architecture) analizine geçin" if tr
            else "Advance to Architecture mode for full table & relation discovery",
            "detail": "Mimari modu tüm tabloları, 6 kovalı hücre kapsamını, PK/FK/FD adaylarını, SVG haritalarını ve onaylanabilir model planını üretir." if tr
            else "Architecture mode produces multi-region discovery, 6-bucket cell coverage, PK/FK/FD candidates, SVG maps, and a model plan.",
            "next_step": "Kapsamlı öneriler ve ihraca hazırlık için Mimari modunu çalıştırın." if tr
            else "Run Architecture mode to unlock full recommendations and export planning.",
            "action_id": "switch_architecture",
        })

    order = {"high": 0, "ready": 1, "medium": 2, "info": 3}
    recs.sort(key=lambda item: order.get(item["priority"], 9))
    return recs
