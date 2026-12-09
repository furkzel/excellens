"""Offline, zero-dependency, unified 7-section desktop GUI for ExcelLens V2."""
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
from shutil import disk_usage
import stat
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from check_environment import check, probe_output
from .exporter import REGION_ID
from .guidance import build_recommendations, remediate_error
from .security import AuditError, local_path
from .version import PRODUCT_VERSION, version_info
from .v2.gui_theme import FONTS, THEMES, configure_ttk_theme, get_theme

__version__ = PRODUCT_VERSION
PALETTE = dict(THEMES["light"])

SECTION_KEYS = ("home", "workbook", "batch", "models", "quality", "exports", "settings")

UI_TEXT = {
    "tr": {
        "title": f"ExcelLens v{__version__} · Çevrimdışı Çalışma Kitabı ve Veri Mühendisliği",
        "subtitle": "Çevrimdışı · Salt Okunur · Sıfır Kod Çalıştırma · Onaylı Kapsam",
        "sections": {
            "home": "Ana Sayfa",
            "workbook": "Çalışma Kitabı",
            "batch": "Toplu İş & Ortaklar",
            "models": "Veri Modelleri",
            "quality": "Kalite & Karşılaştır",
            "exports": "Çıktılar & Geçmiş",
            "settings": "Ayarlar & Tanılama",
        },
        "guide_btn": "? Rehber",
        "env_btn": "Ortam ✓",
        "theme_dark": "Koyu Tema",
        "theme_light": "Açık Tema",
        "close_guide": "✕ Rehberi Kapat",
        "guide_steps": ("1. Kaynak & İzin", "2. Çıktı Klasörü", "3. Mod & Onaylar", "4. Sonuç & Öneriler"),
        "guide_hints": (
            "Yerel .xlsx/.xlsm dosyasını seçin (veya 'Örnek Üret') ve salt-okunur erişimi onaylayın.",
            "Raporların yazılacağı yerel klasörü seçin (veya '+ Yeni Klasör') ve yazma iznini onaylayın.",
            "Hızlı İnceleme veya Gelişmiş Analiz modunu seçin; açık izinleri işaretleyip çalıştırın.",
            "Sonuçlar hazır. Raporları açabilir, modelleri inceleyebilir veya kalite bulgularına bakabilirsiniz.",
        ),
        "wf_stages": ("Seç", "İncele", "Gözden Geçir", "Onayla", "Çalıştır", "Sonuçlar"),
        "wf_quick": "Hızlı İnceleme",
        "wf_advanced": "Gelişmiş Analiz",
        "wf_quick_note": "Hızlı İnceleme kapsamı: yalnızca dosya envanteri, yapı ve formül/hücre sayımı. Değer profilleme ve fiziksel DB ihracı yapmaz.",
        "card_source": "1. Kaynak Çalışma Kitabı (.xlsx / .xlsm)",
        "pick_file": "Dosya Seç",
        "make_sample": "Örnek Üret",
        "approve_source": "Salt-Okunur Erişim İzni Onayla",
        "approved_source": "✓ Salt-Okunur İzin Onaylı",
        "card_output": "2. Onaylı Yerel Çıktı Klasörü",
        "pick_folder": "Klasör Seç",
        "new_folder": "+ Yeni Klasör",
        "approve_output": "Klasör Yazma İznini Onayla",
        "approved_output": "✓ Yerel Yazma İzni Onaylı",
        "card_mode": "3. Analiz Modu ve Kapsam İzinleri",
        "modes": {
            "metadata": ("Envanter", "ZIP girişleri ve sayfa görünürlüğü (sayfaları açmaz)"),
            "structure": ("Yapı", "Formüller, bağımlılık grafı, statik VBA ve SQL envanteri"),
            "profile": ("Profil", "Sayısal kalite, Welford istatistikleri ve gizlilik eşikleri"),
            "architecture": ("Mimari", "Tablo keşfi, PK/FK/FD ilişkileri, SVG ve model planı"),
            "export": ("Veri İhracı", "Kayıpsız canonical SQLite ve doğrulamalı DuckDB"),
        },
        "fmt_label": "Rapor",
        "prof_label": "Profil",
        "eng_label": "Motor",
        "perm_visible_sst": "Görünür Ortak Metin İzni (gizli alan varken yalnızca görünür metni oku)",
        "perm_temp": "Geçici İndeks İzni (büyük metinlerde sınırlı yerel önbellek)",
        "perm_internal": "Kurum İçi Gerçek Adlar Onayı (sayfa ve sütun adlarını raporda göster)",
        "perm_emit_plan": "Onaylanabilir Dönüşüm Planı Üret (transformation_plan_v2.json)",
        "perm_export": "Ham Canonical Veri Yazma İzni (Veri ihracı için zorunlu onay)",
        "perm_analytical": "Sorgulanabilir Analitik SQL Üret (analytics/analytical.sqlite)",
        "perm_duckdb": "Doğrulanmış DuckDB Veritabanı Üret (model/data_model.duckdb)",
        "perm_formula": "Pasif Formül ve Önbellek Verisi İzni (çalıştırılmaz metin olarak sakla)",
        "adv_toggle_closed": "▸ Gelişmiş: Bölge Seçimi & Onaylı Model Planı",
        "adv_toggle_open": "▾ Gelişmiş: Bölge Seçimi & Onaylı Model Planı",
        "pick_regions": "Bölge Seç",
        "all_clean_regions": "Tüm temiz bölgeler",
        "pick_plan": "Plan Seç",
        "review_plan": "Planı İncele & Onayla",
        "clear_plan": "Temizle",
        "run_btn": "▶ Analizi Başlat",
        "running_btn": "Analiz Çalışıyor…",
        "cancel_btn": "■ İptal",
        "cancelling_btn": "İptal Ediliyor…",
        "ready_line": "Hazır: Tüm dosya, klasör ve kapsam izinleri onaylı.",
        "progress_idle": "Beklemede — salt okunur denetim için hazır.",
        "progress_run": "Salt okunur analiz ve SHA-256 doğrulama çalışıyor…",
        "card_results": "Sonuçlar ve Raporlar",
        "open_html": "HTML Raporu Aç",
        "open_xlsx": "XLSX Raporu Aç",
        "open_dir": "Klasörü Aç",
        "card_guidance": "Öneriler ve Akıllı Yönlendirme",
        "empty_guidance": "Analiz tamamlandığında eyleme dönüştürülebilir öneriler burada listelenir.",
    },
    "en": {
        "title": f"ExcelLens v{__version__} · Offline Workbook Intelligence & Data Engineering",
        "subtitle": "Offline · Read-Only · Zero Code Execution · Explicit Authorization",
        "sections": {
            "home": "Home",
            "workbook": "Workbook",
            "batch": "Batch & Partners",
            "models": "Data Models",
            "quality": "Quality & Compare",
            "exports": "Exports & History",
            "settings": "Settings & Diagnostics",
        },
        "guide_btn": "? Guide",
        "env_btn": "Check Env ✓",
        "theme_dark": "Dark Theme",
        "theme_light": "Light Theme",
        "close_guide": "✕ Close Guide",
        "guide_steps": ("1. Source & Consent", "2. Output Folder", "3. Mode & Approvals", "4. Results & Advice"),
        "guide_hints": (
            "Select a local .xlsx/.xlsm workbook (or click 'Sample') and approve read-only access.",
            "Choose a direct local output folder (or create one with '+ New Folder') and approve write permission.",
            "Pick Quick Inspection or Advanced Analysis, review explicit approvals, and click Start Audit.",
            "Audit complete. Open HTML/XLSX reports, inspect data models, or review quality findings.",
        ),
        "wf_stages": ("Select", "Inspect", "Review", "Approve", "Execute", "Results"),
        "wf_quick": "Quick Inspection",
        "wf_advanced": "Advanced Analysis",
        "wf_quick_note": "Quick Inspection scope: Metadata & Structure inventory only (does not run value profiling or physical database exports).",
        "card_source": "1. Source Workbook (.xlsx / .xlsm)",
        "pick_file": "Browse File",
        "make_sample": "Sample",
        "approve_source": "Approve Read-Only Access",
        "approved_source": "✓ Read-Only Access Approved",
        "card_output": "2. Approved Local Output Folder",
        "pick_folder": "Browse Folder",
        "new_folder": "+ New Folder",
        "approve_output": "Verify & Approve Folder Write",
        "approved_output": "✓ Local Write Approved",
        "card_mode": "3. Analysis Mode & Scope Permissions",
        "modes": {
            "metadata": ("Metadata", "ZIP inventory and sheet visibility (never opens sheets)"),
            "structure": ("Structure", "Formulas, dependency DAG, static VBA and SQL audit"),
            "profile": ("Profile", "Numeric quality, Welford statistics and privacy thresholds"),
            "architecture": ("Architecture", "Table discovery, PK/FK/FD relations, SVGs and model plan"),
            "export": ("Export", "Lossless canonical SQLite and verified DuckDB databases"),
        },
        "fmt_label": "Format",
        "prof_label": "Profile",
        "eng_label": "Engine",
        "perm_visible_sst": "Visible Shared Strings Scope (read only visible cells when hidden areas exist)",
        "perm_temp": "Temporary Storage Permission (bounded local staging / string index)",
        "perm_internal": "Approve Internal Source Names (show sheet and column names in reports)",
        "perm_emit_plan": "Generate Approvable Model Plan (transformation_plan_v2.json)",
        "perm_export": "Approve Raw Canonical Data Export (required for Export mode)",
        "perm_analytical": "Build Queryable Analytical SQL (analytics/analytical.sqlite)",
        "perm_duckdb": "Build Verified DuckDB Database (model/data_model.duckdb)",
        "perm_formula": "Approve Passive Formula & Cache Storage (non-executable text)",
        "adv_toggle_closed": "▸ Advanced: Region Filter & Approved Model Plan",
        "adv_toggle_open": "▾ Advanced: Region Filter & Approved Model Plan",
        "pick_regions": "Pick Regions",
        "all_clean_regions": "All clean regions",
        "pick_plan": "Browse Plan",
        "review_plan": "Review & Approve Plan",
        "clear_plan": "Clear",
        "run_btn": "▶ Start Audit",
        "running_btn": "Running Audit…",
        "cancel_btn": "■ Cancel",
        "cancelling_btn": "Cancelling…",
        "ready_line": "Ready: source, folder, and scope permissions approved.",
        "progress_idle": "Idle — ready for read-only audit.",
        "progress_run": "Running read-only audit and SHA-256 verification…",
        "card_results": "Results & Outputs",
        "open_html": "Open HTML Report",
        "open_xlsx": "Open XLSX Report",
        "open_dir": "Open Output Folder",
        "card_guidance": "Recommendations & Guided Fixes",
        "empty_guidance": "Actionable recommendations and 1-click fixes appear here after an audit.",
    },
}


@dataclass(slots=True)
class GuiState:
    source: str = ""
    output: str = ""
    mode: str = "architecture"
    fmt: str = "both"
    lang: str = "tr"
    resource_profile: str = "standard"
    source_confirmed: bool = False
    output_confirmed: bool = False
    allow_visible_shared_strings: bool = False
    allow_temp_data: bool = True
    internal_names: bool = False
    emit_plan: bool = True
    allow_data_export: bool = False
    analytical_sql: bool = False
    export_duckdb: bool = False
    allow_formula_data: bool = False
    engine: str = "auto"
    regions: list[str] = field(default_factory=list)
    plan_path: str = ""
    region_overrides_path: str = ""
    model_sqlite: bool = False
    allow_preview: bool = False
    workflow_level: str = "advanced"
    theme: str = "light"
    memory_budget_mb: int = 1024
    disk_budget_mb: int = 2048
    threads: int = 1


def validate_source_file(path_str, lang="tr"):
    """Validate source workbook path locally without modifying it."""
    tr = lang == "tr"
    raw = (path_str or "").strip()
    if not raw:
        return False, "Kaynak dosya seçilmedi." if tr else "No source file selected.", {}
    path = Path(raw)
    if path.suffix.lower() not in (".xlsx", ".xlsm"):
        return False, "Yalnızca .xlsx veya .xlsm desteklenir." if tr else "Only .xlsx or .xlsm files are supported.", {}
    try:
        local_path(path)
        info = path.stat()
        if not stat.S_ISREG(info.st_mode):
            return False, "Kaynak normal bir dosya değil." if tr else "Source is not a regular file.", {}
        with path.open("rb") as handle:
            handle.read(4)
        size_kb = max(1, round(info.st_size / 1024))
        msg = f"Yerel dosya doğrulandı ({size_kb:,} KB)" if tr else f"Local file verified ({size_kb:,} KB)"
        return True, msg, {"bytes": info.st_size}
    except AuditError as exc:
        rem = remediate_error(exc.code, exc.details, lang)
        return False, rem["title"], {"code": exc.code}
    except OSError:
        return False, "Dosya okunamıyor (Excel'de açık olabilir)." if tr else "Cannot read file (may be locked by Excel).", {}


def validate_output_dir(path_str, lang="tr", create=False):
    """Validate (and optionally create) a direct local output folder and probe write permission."""
    tr = lang == "tr"
    raw = (path_str or "").strip()
    if not raw:
        return False, "Çıktı klasörü seçilmedi." if tr else "No output folder selected.", {}
    path = Path(raw)
    try:
        local_path(path)
        if create and not path.exists():
            path.mkdir(parents=True, exist_ok=True)
        if not path.is_dir():
            return False, "Klasör mevcut değil ('+ Yeni Klasör' ile oluşturabilirsiniz)." if tr else "Folder does not exist yet.", {}
        probe_output(path)
        free_mib = disk_usage(path).free // (1024 * 1024)
        msg = f"Yazılabilir yerel klasör ({free_mib:,} MiB boş)" if tr else f"Writable local folder ({free_mib:,} MiB free)"
        return True, msg, {"free_mib": free_mib}
    except AuditError as exc:
        rem = remediate_error(exc.code, exc.details, lang)
        return False, rem["title"], {"code": exc.code}
    except OSError:
        return False, "Klasör oluşturulamadı veya yazma izni yok." if tr else "Could not create or write to folder.", {}


def missing_requirements(state: GuiState, lang="tr"):
    """Return ordered list of missing file/folder/consent items before launching audit."""
    tr = lang == "tr"
    missing = []
    ok_src, _, _ = validate_source_file(state.source, lang)
    if not ok_src:
        missing.append("Geçerli bir .xlsx/.xlsm kaynak dosyası seçin" if tr else "Select a valid .xlsx/.xlsm source file")
    elif not state.source_confirmed:
        missing.append("'Salt-Okunur Erişim İzni Onayla' butonuna tıklayın" if tr else "Approve read-only source access")

    ok_out, _, _ = validate_output_dir(state.output, lang)
    if not ok_out:
        missing.append("Yazılabilir yerel çıktı klasörü seçin" if tr else "Select a writable local output folder")
    elif not state.output_confirmed:
        missing.append("'Klasör Yazma İznini Onayla' butonuna tıklayın" if tr else "Approve output folder write access")

    if state.mode == "export" and not state.allow_data_export:
        missing.append("Ham canonical veri yazma iznini onaylayın" if tr else "Approve raw canonical data export")
    return missing


def build_gui_argv(state: GuiState):
    """Build deterministic, valid main.py CLI arguments from GUI state."""
    argv = [
        "--mode", state.mode,
        "--format", state.fmt,
        "--lang", state.lang,
        "--resource-profile", state.resource_profile,
        "--output", state.output,
    ]
    if state.engine != "auto":
        argv.extend(["--engine", state.engine])
    if state.mode in ("profile", "architecture", "export"):
        if state.allow_temp_data:
            argv.append("--allow-temp-data")
        if state.allow_visible_shared_strings:
            argv.append("--allow-visible-shared-strings")
    if state.mode in ("architecture", "export") and state.internal_names:
        argv.extend(["--report-policy", "internal", "--allow-internal-names"])
    if state.mode == "architecture" and state.emit_plan:
        argv.append("--emit-plan")
    if state.mode in ("architecture", "export") and state.region_overrides_path:
        argv.extend(["--region-overrides", state.region_overrides_path])
    if state.mode == "export":
        if state.allow_data_export:
            argv.append("--allow-data-export")
        if state.analytical_sql:
            argv.append("--analytical-sql")
        if state.export_duckdb:
            argv.append("--export-duckdb")
        if state.allow_formula_data:
            argv.append("--allow-formula-data")
        for alias in state.regions:
            if REGION_ID.fullmatch(alias):
                argv.extend(["--region", alias])
        if state.plan_path:
            argv.extend(["--plan", state.plan_path])
            if state.model_sqlite:
                argv.append("--model-sqlite")
    argv.extend(["--", state.source])
    return argv


def save_approved_plan(source_plan_path, target_plan_path, approved_indices):
    """Approve selected non-conflicting operations in a model_plan.json copy."""
    src = Path(source_plan_path)
    dst = Path(target_plan_path)
    local_path(src)
    local_path(dst)
    data = json.loads(src.read_text(encoding="utf-8"))
    ops = data.get("operations", [])
    chosen = set(approved_indices)
    if not chosen:
        raise AuditError("plan_approval", 2)
    touched = set()
    for idx, op in enumerate(ops):
        active = idx in chosen
        if active:
            regions = set(op.get("regions", ()))
            if touched & regions:
                raise AuditError("conflicting_operations", 4)
            touched.update(regions)
        op["approved"] = active
    data["approved"] = True
    dst.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return data


class AnimatedGuide(tk.Frame):
    """Static, event-driven dismissible 4-step guide banner (zero idle CPU loops)."""

    FULL_HEIGHT = 82

    def __init__(self, parent, on_collapse, lang="tr"):
        super().__init__(parent, bg=PALETTE["navy2"], bd=0, highlightthickness=0)
        self.on_collapse = on_collapse
        self.before_widget = None
        self.lang = lang
        self._expanded = True
        self._step = 0
        self._paused = False

        self.canvas = tk.Canvas(self, height=self.FULL_HEIGHT, bg=PALETTE["navy2"], bd=0, highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        self.close_btn = tk.Button(
            self.canvas, text=UI_TEXT[lang]["close_guide"], command=self.collapse,
            bg="#21465c", fg="#ffffff", activebackground="#2b5a75", activeforeground="#ffffff",
            relief="flat", bd=0, padx=10, pady=3, font=FONTS["small_bold"], cursor="hand2",
        )
        self.canvas.bind("<Configure>", lambda _e: self._draw())
        self._draw()

    def set_lang(self, lang):
        self.lang = lang
        self.close_btn.configure(text=UI_TEXT[lang]["close_guide"])
        self._draw()

    def set_step(self, step):
        step = max(0, min(3, step))
        if step != self._step:
            self._step = step
            self._draw()

    def collapse(self):
        self._expanded = False
        try:
            self.pack_forget()
        except tk.TclError:
            pass
        if self.on_collapse:
            self.on_collapse(False)

    def expand(self):
        self._expanded = True
        if not self.winfo_ismapped():
            if self.before_widget is not None:
                self.pack(fill="x", before=self.before_widget)
            else:
                self.pack(fill="x")
        self._draw()
        if self.on_collapse:
            self.on_collapse(True)

    @property
    def is_expanded(self):
        return self._expanded

    def _draw(self):
        c = self.canvas
        w = max(560, c.winfo_width())
        c.delete("all")
        if not self._expanded:
            return
        labels = UI_TEXT[self.lang]["guide_steps"]
        hint = UI_TEXT[self.lang]["guide_hints"][self._step]
        pad_x = 56
        usable = max(320, w - 2 * pad_x - 130)
        xs = [pad_x + (usable * i / 3.0) for i in range(4)]
        cy = 24
        c.create_line(xs[0], cy, xs[-1], cy, fill="#295268", width=3, capstyle="round")
        fill_x = xs[0] + (xs[-1] - xs[0]) * (self._step / 3.0)
        if fill_x > xs[0]:
            c.create_line(xs[0], cy, fill_x, cy, fill="#24a4b8", width=3, capstyle="round")
        for idx, (x, title) in enumerate(zip(xs, labels)):
            done = idx < self._step
            active = idx == self._step
            fill_col = "#1f99ad" if (done or active) else "#1b3f54"
            outline_col = "#7ce2f0" if active else ("#29b5ca" if done else "#386077")
            c.create_oval(x - 12, cy - 12, x + 12, cy + 12, fill=fill_col, outline=outline_col, width=2)
            c.create_text(x, cy, text="✓" if done else str(idx + 1), fill="#ffffff", font=FONTS["small_bold"])
            c.create_text(x, cy + 20, text=title, fill="#ffffff" if active else "#bfd5e0",
                          font=FONTS["small_bold"] if active else FONTS["small"])
        c.create_text(pad_x - 14, 65, anchor="w", text=hint, fill="#dcebf2", font=FONTS["small"])
        c.create_window(w - 16, 14, anchor="ne", window=self.close_btn)


class AnimatedProgress(tk.Canvas):
    """Lightweight stage-aware progress indicator (ticks only while running)."""

    def __init__(self, parent):
        super().__init__(parent, height=10, bg="#dce7ed", bd=0, highlightthickness=0)
        self._active = False
        self._status = "idle"
        self._offset = 0.0
        self._job = None
        self.bind("<Configure>", lambda _e: self._draw())
        self._draw()

    def start(self):
        self._active = True
        self._status = "running"
        self._tick()

    def finish(self, status_kind):
        self._active = False
        self._status = status_kind
        if self._job is not None:
            try:
                self.after_cancel(self._job)
            except tk.TclError:
                pass
            self._job = None
        self._draw()

    def _tick(self):
        if not self._active:
            return
        try:
            self._offset = (self._offset + 0.08) % 1.0
            self._draw()
            self._job = self.after(120, self._tick)
        except tk.TclError:
            self._job = None

    def _draw(self):
        self.delete("all")
        w = max(120, self.winfo_width())
        h = 10
        if self._status == "idle":
            return
        if self._status in ("ok", "partial", "err"):
            color = {"ok": "#198754", "partial": "#d97706", "err": "#c0392b"}[self._status]
            self.create_rectangle(0, 0, w, h, fill=color, outline="")
            return
        bar_w = max(60, int(w * 0.28))
        x0 = int((w + bar_w) * self._offset) - bar_w
        self.create_rectangle(max(0, x0), 0, min(w, x0 + bar_w), h, fill=PALETTE["teal"], outline="")


class ExcelLensApp:
    """Unified 7-section offline ExcelLens V2 desktop application."""

    def __init__(self, root, initial_lang="tr"):
        self.root = root
        self.lang = initial_lang
        self.state = GuiState(lang=initial_lang)
        self.palette = get_theme(self.state.theme)
        self._running = False
        self._batch_running = False
        self._run_started_at = 0.0
        self._timer_job = None
        self._cancel_token = None
        self._cached_env = {}
        self._last_result = None
        self.last_result = None
        self._last_batch_summary = None
        self._last_batch_paths = None
        self._last_target = None
        self._last_error = None
        self._adv_open = False
        self._active_section = "home"
        self._session_history: list[dict[str, str]] = []
        self._disposition_choices: dict[str, str] = {}
        self._ttk_style = ttk.Style(self.root)

        self.root.title(UI_TEXT[self.lang]["title"])
        self.root.geometry("1220x780")
        self.root.minsize(920, 620)
        self.root.configure(bg=self.palette["bg"])
        self._configure_styles()
        self._build_ui()
        self._bind_shortcuts()
        self.show_section("home")
        self.refresh_ui()

    def _configure_styles(self):
        self.palette = configure_ttk_theme(self._ttk_style, self.state.theme)

    def _bind_shortcuts(self):
        for idx, sec in enumerate(SECTION_KEYS, start=1):
            self.root.bind(f"<Control-Key-{idx}>", lambda _e, s=sec: self.show_section(s))
        self.root.bind("<Escape>", lambda _e: self._handle_escape())
        self.root.protocol("WM_DELETE_WINDOW", self._on_close_requested)

    def _handle_escape(self):
        if self._running:
            self._cancel_audit()
        elif self._batch_running:
            self._cancel_batch_worker()

    def _on_close_requested(self):
        if self._running or self._batch_running:
            msg = (
                "Aktif işlem çalışıyor. İptal edilip kapatılsın mı?"
                if self.lang == "tr"
                else "An operation is running. Cancel and close safely?"
            )
            if not messagebox.askyesno("ExcelLens", msg, parent=self.root):
                return
            if self._cancel_token is not None:
                self._cancel_token.cancel()
            if self._batch_cancel is not None:
                self._batch_cancel.cancel()
        if self._timer_job is not None:
            try:
                self.root.after_cancel(self._timer_job)
            except tk.TclError:
                pass
        self.root.destroy()

    def _hdr_btn(self, parent, text, cmd):
        p = self.palette
        return tk.Button(
            parent, text=text, command=cmd, bg=p["hdr_btn_bg"], fg="#ffffff",
            activebackground=p["hdr_btn_active"], activeforeground="#ffffff",
            relief="flat", bd=0, padx=10, pady=5, font=FONTS["small_bold"], cursor="hand2",
        )

    def _card(self, parent):
        p = self.palette
        return tk.Frame(
            parent, bg=p["surface"], highlightbackground=p["border"],
            highlightthickness=1, padx=14, pady=10,
        )

    def _build_ui(self):
        p = self.palette
        # Header
        self.hdr = tk.Frame(self.root, bg=p["navy"], padx=16, pady=10)
        self.hdr.pack(fill="x")
        left_hdr = tk.Frame(self.hdr, bg=p["navy"])
        left_hdr.pack(side="left", fill="x", expand=True)
        self.lbl_title = tk.Label(left_hdr, text=f"ExcelLens v{__version__}", bg=p["navy"],
                                  fg="#ffffff", font=FONTS["title"])
        self.lbl_title.pack(anchor="w")
        self.lbl_sub = tk.Label(left_hdr, text=UI_TEXT[self.lang]["subtitle"], bg=p["navy"],
                                fg="#b6d2de", font=FONTS["small"])
        self.lbl_sub.pack(anchor="w")

        right_hdr = tk.Frame(self.hdr, bg=p["navy"])
        right_hdr.pack(side="right")
        self.btn_guide = self._hdr_btn(right_hdr, UI_TEXT[self.lang]["guide_btn"], self._toggle_guide)
        self.btn_guide.pack(side="left", padx=3)
        self.btn_env = self._hdr_btn(right_hdr, UI_TEXT[self.lang]["env_btn"], self._show_env_check)
        self.btn_env.pack(side="left", padx=3)
        self.btn_theme = self._hdr_btn(right_hdr, UI_TEXT[self.lang]["theme_dark"], self._toggle_theme)
        self.btn_theme.pack(side="left", padx=3)
        self.btn_tr = self._hdr_btn(right_hdr, "TR", lambda: self.set_lang("tr"))
        self.btn_tr.pack(side="left", padx=(6, 2))
        self.btn_en = self._hdr_btn(right_hdr, "EN", lambda: self.set_lang("en"))
        self.btn_en.pack(side="left", padx=2)

        # Event-driven Guide Banner
        self.guide = AnimatedGuide(self.root, on_collapse=self._on_guide_toggle, lang=self.lang)
        self.guide.pack(fill="x")

        # Unified Desktop Shell Body: Sidebar + Active Section Container
        self.shell_body = tk.Frame(self.root, bg=p["bg"])
        self.shell_body.pack(fill="both", expand=True)
        self.guide.before_widget = self.shell_body
        self.shell_body.columnconfigure(1, weight=1)
        self.shell_body.rowconfigure(0, weight=1)

        self.sidebar = tk.Frame(self.shell_body, bg=p["sidebar_bg"], width=196)
        self.sidebar.grid(row=0, column=0, sticky="ns")
        self.sidebar.grid_propagate(False)
        self.nav_buttons: dict[str, tk.Button] = {}
        for idx, sec in enumerate(SECTION_KEYS, start=1):
            btn = tk.Button(
                self.sidebar, text=UI_TEXT[self.lang]["sections"][sec],
                command=lambda s=sec: self.show_section(s),
                bg=p["sidebar_bg"], fg=p["sidebar_fg"],
                activebackground=p["sidebar_active"], activeforeground="#ffffff",
                anchor="w", relief="flat", bd=0, padx=14, pady=9, font=FONTS["body_bold"], cursor="hand2",
            )
            btn.pack(fill="x", padx=6, pady=(6 if idx == 1 else 2, 0))
            self.nav_buttons[sec] = btn
        self.lbl_side_ver = tk.Label(
            self.sidebar, text=f"v{__version__}\nCtrl+1..7 · Esc", bg=p["sidebar_bg"], fg="#8aa8ba",
            justify="left", font=FONTS["small"], padx=14, pady=10,
        )
        self.lbl_side_ver.pack(side="bottom", anchor="w")

        self.content_stack = tk.Frame(self.shell_body, bg=p["bg"], padx=14, pady=12)
        self.content_stack.grid(row=0, column=1, sticky="nsew")
        self.content_stack.rowconfigure(0, weight=1)
        self.content_stack.columnconfigure(0, weight=1)

        self.sections: dict[str, tk.Frame] = {}
        for sec in SECTION_KEYS:
            f = tk.Frame(self.content_stack, bg=p["bg"])
            f.grid(row=0, column=0, sticky="nsew")
            self.sections[sec] = f

        self._build_home_section(self.sections["home"])
        self._build_workbook_section(self.sections["workbook"])
        self._build_batch_section(self.sections["batch"])
        self._build_models_section(self.sections["models"])
        self._build_quality_section(self.sections["quality"])
        self._build_exports_section(self.sections["exports"])
        self._build_settings_section(self.sections["settings"])

    def show_section(self, key: str):
        if key not in self.sections:
            return
        self._active_section = key
        self.sections[key].tkraise()
        p = self.palette
        for k, btn in self.nav_buttons.items():
            active = k == key
            btn.configure(
                bg=p["sidebar_active"] if active else p["sidebar_bg"],
                fg=p["sidebar_fg_active"] if active else p["sidebar_fg"],
            )

    def _build_home_section(self, parent: tk.Frame):
        p = self.palette
        hdr_card = self._card(parent)
        hdr_card.pack(fill="x", pady=(0, 12))
        self.lbl_home_h1 = tk.Label(hdr_card, bg=p["surface"], fg=p["navy"], font=FONTS["h1"], anchor="w")
        self.lbl_home_h1.pack(fill="x")
        self.lbl_home_sub = tk.Label(hdr_card, bg=p["surface"], fg=p["muted"], font=FONTS["body"], anchor="w")
        self.lbl_home_sub.pack(fill="x", pady=(2, 0))

        grid_f = tk.Frame(parent, bg=p["bg"])
        grid_f.pack(fill="both", expand=True)
        grid_f.columnconfigure(0, weight=1)
        grid_f.columnconfigure(1, weight=1)
        grid_f.rowconfigure(0, weight=1)
        grid_f.rowconfigure(1, weight=1)

        self.home_cards = []
        actions = (
            ("inspect", lambda: self._quick_start("quick", "structure", "workbook")),
            ("batch", lambda: self.show_section("batch")),
            ("model", lambda: self._quick_start("advanced", "architecture", "workbook")),
            ("compare", lambda: self.show_section("quality")),
        )
        for idx, (key, cmd) in enumerate(actions):
            r, c = divmod(idx, 2)
            card = self._card(grid_f)
            card.grid(row=r, column=c, sticky="nsew", padx=(0, 8) if c == 0 else (8, 0), pady=(0, 8) if r == 0 else (8, 0))
            lbl_t = tk.Label(card, bg=p["surface"], fg=p["navy"], font=FONTS["h2"], anchor="w")
            lbl_t.pack(anchor="w")
            lbl_d = tk.Label(card, bg=p["surface"], fg=p["muted"], font=FONTS["body"], wraplength=380, justify="left", anchor="w")
            lbl_d.pack(anchor="w", pady=(4, 12), fill="x")
            btn = tk.Button(card, command=cmd, bg=p["teal"], fg="#ffffff", activebackground=p["teal_dark"],
                            relief="flat", padx=14, pady=6, font=FONTS["body_bold"], cursor="hand2")
            btn.pack(anchor="w")
            self.home_cards.append((key, lbl_t, lbl_d, btn))

        foot = self._card(parent)
        foot.pack(fill="x", pady=(12, 0))
        self.lbl_home_ready = tk.Label(foot, bg=p["surface"], fg=p["ink"], font=FONTS["small"], anchor="w", justify="left")
        self.lbl_home_ready.pack(fill="x")

    def _quick_start(self, wf_level: str, mode: str, section: str):
        self.set_workflow_level(wf_level)
        self.set_mode(mode)
        self.show_section(section)

    def _build_workbook_section(self, parent: tk.Frame):
        p = self.palette
        # Top workflow bar + Quick/Advanced toggle
        wf_bar = self._card(parent)
        wf_bar.pack(fill="x", pady=(0, 8))
        top_wf = tk.Frame(wf_bar, bg=p["surface"])
        top_wf.pack(fill="x")
        self.wf_stage_labels = []
        for s in UI_TEXT[self.lang]["wf_stages"]:
            lbl = tk.Label(top_wf, text=s, bg=p["btn_soft_bg"], fg=p["navy"], padx=8, pady=3, font=FONTS["small_bold"])
            lbl.pack(side="left", padx=(0, 4))
            self.wf_stage_labels.append(lbl)
        self.btn_wf_adv = tk.Button(top_wf, text=UI_TEXT[self.lang]["wf_advanced"],
                                    command=lambda: self.set_workflow_level("advanced"),
                                    relief="flat", padx=10, pady=3, font=FONTS["small_bold"], cursor="hand2")
        self.btn_wf_adv.pack(side="right", padx=(4, 0))
        self.btn_wf_quick = tk.Button(top_wf, text=UI_TEXT[self.lang]["wf_quick"],
                                      command=lambda: self.set_workflow_level("quick"),
                                      relief="flat", padx=10, pady=3, font=FONTS["small_bold"], cursor="hand2")
        self.btn_wf_quick.pack(side="right", padx=(4, 0))
        self.lbl_wf_note = tk.Label(wf_bar, bg=p["surface"], fg=p["warn_fg"], font=FONTS["small"], anchor="w")

        # Main 2-column workbook workspace
        body = tk.Frame(parent, bg=p["bg"])
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=5)
        body.columnconfigure(1, weight=5)
        body.rowconfigure(0, weight=1)

        left_wrap = tk.Frame(body, bg=p["bg"])
        left_wrap.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        left_canvas = tk.Canvas(left_wrap, bg=p["bg"], bd=0, highlightthickness=0)
        left_scroll = ttk.Scrollbar(left_wrap, orient="vertical", command=left_canvas.yview)
        self.left_col = tk.Frame(left_canvas, bg=p["bg"])
        self.left_col.bind("<Configure>", lambda _e: left_canvas.configure(scrollregion=left_canvas.bbox("all")))
        left_win = left_canvas.create_window((0, 0), window=self.left_col, anchor="nw")
        left_canvas.bind("<Configure>", lambda e: left_canvas.itemconfigure(left_win, width=e.width))
        left_canvas.configure(yscrollcommand=left_scroll.set)
        left_canvas.pack(side="left", fill="both", expand=True)
        left_scroll.pack(side="right", fill="y")

        self.right_col = tk.Frame(body, bg=p["bg"])
        self.right_col.grid(row=0, column=1, sticky="nsew", padx=(8, 0))
        self.right_col.rowconfigure(2, weight=1)
        self.right_col.columnconfigure(0, weight=1)

        self._build_left_cards()
        self._build_right_cards()

    def _build_left_cards(self):
        p = self.palette
        # Card 1: Source
        c1 = self._card(self.left_col)
        c1.pack(fill="x", pady=(0, 8))
        self.lbl_c1 = tk.Label(c1, bg=p["surface"], fg=p["navy"], font=FONTS["h2"])
        self.lbl_c1.pack(anchor="w")
        r1 = tk.Frame(c1, bg=p["surface"], pady=5)
        r1.pack(fill="x")
        self.var_source = tk.StringVar()
        self.var_source.trace_add("write", lambda *_: self._on_source_edit())
        tk.Entry(r1, textvariable=self.var_source, bg=p["entry_bg"], fg=p["ink"], relief="solid", bd=1,
                 font=FONTS["body"]).pack(side="left", fill="x", expand=True, ipady=3)
        self.btn_pick_file = tk.Button(r1, command=self._browse_source, bg=p["navy2"], fg="#fff",
                                       relief="flat", padx=10, pady=4, font=FONTS["body_bold"], cursor="hand2")
        self.btn_pick_file.pack(side="left", padx=(6, 0))
        self.btn_sample = tk.Button(r1, command=self._create_sample, bg=p["btn_soft_bg"], fg=p["btn_soft_fg"],
                                    relief="flat", padx=9, pady=4, font=FONTS["body_bold"], cursor="hand2")
        self.btn_sample.pack(side="left", padx=(5, 0))
        self.lbl_src_status = tk.Label(c1, bg=p["surface"], fg=p["muted"], font=FONTS["small"])
        self.lbl_src_status.pack(anchor="w", pady=(0, 4))
        self.btn_src_consent = tk.Button(c1, command=self._toggle_source_consent, relief="flat", padx=12, pady=4,
                                         font=FONTS["body_bold"], cursor="hand2")
        self.btn_src_consent.pack(anchor="w")

        # Card 2: Output
        c2 = self._card(self.left_col)
        c2.pack(fill="x", pady=(0, 8))
        self.lbl_c2 = tk.Label(c2, bg=p["surface"], fg=p["navy"], font=FONTS["h2"])
        self.lbl_c2.pack(anchor="w")
        r2 = tk.Frame(c2, bg=p["surface"], pady=5)
        r2.pack(fill="x")
        self.var_output = tk.StringVar()
        self.var_output.trace_add("write", lambda *_: self._on_output_edit())
        tk.Entry(r2, textvariable=self.var_output, bg=p["entry_bg"], fg=p["ink"], relief="solid", bd=1,
                 font=FONTS["body"]).pack(side="left", fill="x", expand=True, ipady=3)
        self.btn_pick_out = tk.Button(r2, command=self._browse_output, bg=p["navy2"], fg="#fff",
                                      relief="flat", padx=10, pady=4, font=FONTS["body_bold"], cursor="hand2")
        self.btn_pick_out.pack(side="left", padx=(6, 0))
        self.btn_new_dir = tk.Button(r2, command=self._create_output_subfolder, bg=p["btn_soft_bg"], fg=p["btn_soft_fg"],
                                     relief="flat", padx=9, pady=4, font=FONTS["body_bold"], cursor="hand2")
        self.btn_new_dir.pack(side="left", padx=(5, 0))
        self.lbl_out_status = tk.Label(c2, bg=p["surface"], fg=p["muted"], font=FONTS["small"])
        self.lbl_out_status.pack(anchor="w", pady=(0, 4))
        self.btn_out_consent = tk.Button(c2, command=self._toggle_output_consent, relief="flat", padx=12, pady=4,
                                         font=FONTS["body_bold"], cursor="hand2")
        self.btn_out_consent.pack(anchor="w")

        # Card 3: Mode & Permissions
        self.card_mode = self._card(self.left_col)
        self.card_mode.pack(fill="x", pady=(0, 8))
        self.lbl_c3 = tk.Label(self.card_mode, bg=p["surface"], fg=p["navy"], font=FONTS["h2"])
        self.lbl_c3.pack(anchor="w")
        self.mode_bar = tk.Frame(self.card_mode, bg=p["surface"], pady=5)
        self.mode_bar.pack(fill="x")
        self.mode_buttons = {}
        for idx, m in enumerate(("metadata", "structure", "profile", "architecture", "export")):
            b = tk.Button(self.mode_bar, command=lambda mode=m: self.set_mode(mode),
                          relief="flat", padx=8, pady=5, font=FONTS["small_bold"], cursor="hand2")
            b.grid(row=0, column=idx, padx=(0, 4), sticky="ew")
            self.mode_bar.columnconfigure(idx, weight=1)
            self.mode_buttons[m] = b
        self.lbl_mode_desc = tk.Label(self.card_mode, bg=p["teal_soft"], fg=p["navy"],
                                      padx=8, pady=5, anchor="w", font=FONTS["small"])
        self.lbl_mode_desc.pack(fill="x", pady=(0, 6))

        opt_row = tk.Frame(self.card_mode, bg=p["surface"])
        opt_row.pack(fill="x", pady=(0, 4))
        self.var_fmt = tk.StringVar(value=self.state.fmt)
        self.var_prof = tk.StringVar(value=self.state.resource_profile)
        self.var_eng = tk.StringVar(value=self.state.engine)
        self.lbl_fmt = tk.Label(opt_row, bg=p["surface"], fg=p["muted"], font=FONTS["small_bold"])
        self.lbl_fmt.pack(side="left")
        ttk.Combobox(opt_row, textvariable=self.var_fmt, values=("html", "xlsx", "both"), state="readonly", width=6).pack(side="left", padx=(4, 8))
        self.lbl_prof = tk.Label(opt_row, bg=p["surface"], fg=p["muted"], font=FONTS["small_bold"])
        self.lbl_prof.pack(side="left")
        ttk.Combobox(opt_row, textvariable=self.var_prof, values=("standard", "large"), state="readonly", width=9).pack(side="left", padx=(4, 8))
        self.lbl_eng = tk.Label(opt_row, bg=p["surface"], fg=p["muted"], font=FONTS["small_bold"])
        self.lbl_eng.pack(side="left")
        ttk.Combobox(opt_row, textvariable=self.var_eng, values=("auto", "v2", "legacy"), state="readonly", width=7).pack(side="left", padx=4)

        self.perm_frame = tk.Frame(self.card_mode, bg=p["surface"])
        self.perm_frame.pack(fill="x", pady=(3, 2))
        self.var_visible_sst = tk.BooleanVar(value=self.state.allow_visible_shared_strings)
        self.var_temp = tk.BooleanVar(value=self.state.allow_temp_data)
        self.var_internal = tk.BooleanVar(value=self.state.internal_names)
        self.var_emit_plan = tk.BooleanVar(value=self.state.emit_plan)
        self.var_export = tk.BooleanVar(value=self.state.allow_data_export)
        self.var_analytical = tk.BooleanVar(value=self.state.analytical_sql)
        self.var_duckdb = tk.BooleanVar(value=self.state.export_duckdb)
        self.var_formula = tk.BooleanVar(value=self.state.allow_formula_data)
        for v in (self.var_visible_sst, self.var_temp, self.var_internal, self.var_emit_plan,
                  self.var_export, self.var_analytical, self.var_duckdb, self.var_formula, self.var_eng):
            v.trace_add("write", lambda *_: self._sync_state_from_vars())

        self.btn_adv = tk.Button(self.card_mode, command=self._toggle_advanced, bg=p["surface_alt"], fg=p["navy2"],
                                 anchor="w", relief="flat", padx=8, pady=4, font=FONTS["small_bold"], cursor="hand2")
        self.btn_adv.pack(fill="x", pady=(5, 0))
        self.adv_frame = tk.Frame(self.card_mode, bg=p["surface_alt"], padx=8, pady=6)
        adv_r1 = tk.Frame(self.adv_frame, bg=p["surface_alt"])
        adv_r1.pack(fill="x", pady=2)
        self.btn_pick_regions = tk.Button(adv_r1, command=self._open_region_picker, bg=p["btn_soft_bg"], fg=p["btn_soft_fg"],
                                          relief="flat", padx=8, pady=3, font=FONTS["small_bold"], cursor="hand2")
        self.btn_pick_regions.pack(side="left")
        self.lbl_regions = tk.Label(adv_r1, bg=p["surface_alt"], fg=p["muted"], font=FONTS["small"])
        self.lbl_regions.pack(side="left", padx=8)
        adv_r2 = tk.Frame(self.adv_frame, bg=p["surface_alt"])
        adv_r2.pack(fill="x", pady=(4, 0))
        self.var_plan = tk.StringVar()
        self.btn_pick_plan = tk.Button(adv_r2, command=self._browse_plan, bg=p["btn_soft_bg"], fg=p["btn_soft_fg"],
                                       relief="flat", padx=8, pady=3, font=FONTS["small_bold"], cursor="hand2")
        self.btn_pick_plan.pack(side="left")
        self.btn_review_plan = tk.Button(adv_r2, command=self._open_plan_reviewer, bg=p["btn_soft_bg"], fg=p["btn_soft_fg"],
                                         relief="flat", padx=8, pady=3, font=FONTS["small_bold"], cursor="hand2")
        self.btn_review_plan.pack(side="left", padx=(4, 0))
        self.btn_clear_plan = tk.Button(adv_r2, command=lambda: self._set_plan(""), bg=p["err_bg"], fg=p["err_fg"],
                                        relief="flat", padx=8, pady=3, font=FONTS["small_bold"], cursor="hand2")
        self.btn_clear_plan.pack(side="left", padx=(4, 0))
        self.lbl_plan = tk.Label(self.adv_frame, bg=p["surface_alt"], fg=p["muted"], font=FONTS["small"])
        self.lbl_plan.pack(anchor="w", pady=(3, 0))

        # Run Box
        run_box = tk.Frame(self.left_col, bg=p["bg"], pady=2)
        run_box.pack(fill="x")
        run_row = tk.Frame(run_box, bg=p["bg"])
        run_row.pack(fill="x")
        self.btn_run = tk.Button(run_row, command=self._start_audit, bg=p["teal"], fg="#ffffff",
                                 activebackground=p["teal_dark"], activeforeground="#ffffff",
                                 relief="flat", padx=16, pady=9, font=FONTS["h2"], cursor="hand2")
        self.btn_run.pack(side="left", fill="x", expand=True)
        self.btn_cancel = tk.Button(run_row, command=self._cancel_audit, bg=p["btn_soft_bg"], fg=p["navy"],
                                    relief="flat", padx=12, pady=9, font=FONTS["body_bold"],
                                    state="disabled", cursor="hand2")
        self.btn_cancel.pack(side="left", padx=(6, 0))
        self.lbl_readiness = tk.Label(run_box, bg=p["bg"], fg=p["muted"], wraplength=440, justify="left", font=FONTS["small"])
        self.lbl_readiness.pack(anchor="w", pady=(4, 0))

    def _build_right_cards(self):
        p = self.palette
        p_card = self._card(self.right_col)
        p_card.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        self.lbl_prog = tk.Label(p_card, bg=p["surface"], fg=p["navy"], font=FONTS["body_bold"])
        self.lbl_prog.pack(anchor="w", pady=(0, 5))
        self.prog_bar = AnimatedProgress(p_card)
        self.prog_bar.pack(fill="x")
        self.lbl_cells = tk.Label(p_card, bg=p["surface"], fg=p["muted"], font=FONTS["small"])
        self.lbl_cells.pack(anchor="w", pady=(4, 0))

        r_card = self._card(self.right_col)
        r_card.grid(row=1, column=0, sticky="ew", pady=(0, 8))
        self.lbl_res_hdr = tk.Label(r_card, bg=p["surface"], fg=p["navy"], font=FONTS["h2"])
        self.lbl_res_hdr.pack(anchor="w")
        self.lbl_res_summary = tk.Label(r_card, bg=p["surface"], fg=p["muted"], font=FONTS["body"])
        self.lbl_res_summary.pack(anchor="w", pady=(2, 6))
        btn_row = tk.Frame(r_card, bg=p["surface"])
        btn_row.pack(fill="x")
        self.btn_open_html = tk.Button(btn_row, command=lambda: self._open_output("report.html"),
                                       bg=p["teal"], fg="#fff", relief="flat", padx=10, pady=4,
                                       font=FONTS["small_bold"], state="disabled", cursor="hand2")
        self.btn_open_html.pack(side="left", padx=(0, 5))
        self.btn_open_xlsx = tk.Button(btn_row, command=lambda: self._open_output("report.xlsx"),
                                       bg=p["navy2"], fg="#fff", relief="flat", padx=10, pady=4,
                                       font=FONTS["small_bold"], state="disabled", cursor="hand2")
        self.btn_open_xlsx.pack(side="left", padx=(0, 5))
        self.btn_open_dir = tk.Button(btn_row, command=lambda: self._open_output(""),
                                      bg=p["btn_soft_bg"], fg=p["btn_soft_fg"], relief="flat", padx=10, pady=4,
                                      font=FONTS["small_bold"], state="disabled", cursor="hand2")
        self.btn_open_dir.pack(side="left")

        self.right_nb = ttk.Notebook(self.right_col)
        self.right_nb.grid(row=2, column=0, sticky="nsew")

        # Guidance Tab
        g_card = tk.Frame(self.right_nb, bg=p["surface"], padx=8, pady=6)
        self.right_nb.add(g_card, text="Guidance" if self.lang == "en" else "Öneriler")
        self.lbl_guid_hdr = tk.Label(g_card, bg=p["surface"], fg=p["navy"], font=FONTS["h2"])
        self.lbl_guid_hdr.pack(anchor="w", pady=(0, 4))
        g_wrap = tk.Frame(g_card, bg=p["surface"])
        g_wrap.pack(fill="both", expand=True)
        self.g_canvas = tk.Canvas(g_wrap, bg=p["surface"], bd=0, highlightthickness=0)
        g_scroll = ttk.Scrollbar(g_wrap, orient="vertical", command=self.g_canvas.yview)
        self.g_feed = tk.Frame(self.g_canvas, bg=p["surface"])
        self.g_feed.bind("<Configure>", lambda _e: self.g_canvas.configure(scrollregion=self.g_canvas.bbox("all")))
        g_win = self.g_canvas.create_window((0, 0), window=self.g_feed, anchor="nw")
        self.g_canvas.bind("<Configure>", lambda e: self.g_canvas.itemconfigure(g_win, width=e.width))
        self.g_canvas.configure(yscrollcommand=g_scroll.set)
        self.g_canvas.pack(side="left", fill="both", expand=True)
        g_scroll.pack(side="right", fill="y")

        # Regions & Bounded Preview Tab inside Workbook section
        reg_tab = tk.Frame(self.right_nb, bg=p["surface"], padx=8, pady=6)
        self.right_nb.add(reg_tab, text="Sheets & Regions" if self.lang == "en" else "Sayfa & Bölgeler")
        self.tree_regions = ttk.Treeview(reg_tab, columns=("id", "kind", "info", "rows", "role", "state"), show="headings", height=7)
        for col_k, col_w in (("id", 75), ("kind", 80), ("info", 120), ("rows", 50), ("role", 95), ("state", 80)):
            self.tree_regions.heading(col_k, text=col_k.title())
            self.tree_regions.column(col_k, width=col_w, anchor="w")
        self.tree_regions.pack(fill="both", expand=True)
        reg_btns = tk.Frame(reg_tab, bg=p["surface"], pady=5)
        reg_btns.pack(fill="x")
        self.var_allow_preview = tk.BooleanVar(value=self.state.allow_preview)
        tk.Checkbutton(reg_btns, text="Opt-in Preview" if self.lang == "en" else "Önizleme İzni",
                       variable=self.var_allow_preview, bg=p["surface"], fg=p["ink"],
                       command=self._sync_state_from_vars).pack(side="left")
        tk.Button(reg_btns, text="Define Region" if self.lang == "en" else "Bölge Tanımla",
                  command=self._open_manual_override_dialog, bg=p["navy2"], fg="#fff",
                  relief="flat", padx=8, pady=3, font=FONTS["small_bold"]).pack(side="right", padx=2)
        tk.Button(reg_btns, text="Preview (25r)" if self.lang == "en" else "Önizle (25)",
                  command=self._open_region_preview, bg=p["teal"], fg="#fff",
                  relief="flat", padx=8, pady=3, font=FONTS["small_bold"]).pack(side="right", padx=2)

    def _build_batch_section(self, parent: tk.Frame):
        p = self.palette
        ctrl = self._card(parent)
        ctrl.pack(fill="x", pady=(0, 8))
        tk.Label(ctrl, text="Batch & Partner Intelligence" if self.lang == "en" else "Toplu İş & İş Ortağı İstihbaratı",
                 bg=p["surface"], fg=p["navy"], font=FONTS["h1"]).pack(anchor="w", pady=(0, 6))

        b_ctrl = tk.Frame(ctrl, bg=p["surface"])
        b_ctrl.pack(fill="x", pady=(0, 4))
        self.var_batch_partner = tk.StringVar(value="Partner_Alpha")
        self.var_batch_period = tk.StringVar(value="2025-01")
        self.var_batch_contract = tk.StringVar(value="")
        self.var_batch_consolidate = tk.BooleanVar(value=False)
        self.var_batch_export = tk.BooleanVar(value=False)
        self._batch_items = []
        self._batch_cancel = None

        tk.Button(b_ctrl, text="Add Folder" if self.lang == "en" else "Klasör Ekle",
                  command=self._batch_add_folder, bg=p["navy2"], fg="#fff", relief="flat",
                  padx=9, pady=4, font=FONTS["small_bold"]).pack(side="left", padx=2)
        tk.Button(b_ctrl, text="Pick Contract" if self.lang == "en" else "Kontrat Seç",
                  command=self._batch_pick_contract, bg=p["btn_soft_bg"], fg=p["btn_soft_fg"], relief="flat",
                  padx=9, pady=4, font=FONTS["small_bold"]).pack(side="left", padx=2)
        tk.Label(b_ctrl, text="Partner:", bg=p["surface"], fg=p["ink"], font=FONTS["small"]).pack(side="left", padx=(8, 2))
        tk.Entry(b_ctrl, textvariable=self.var_batch_partner, width=15).pack(side="left")
        tk.Label(b_ctrl, text="Period:", bg=p["surface"], fg=p["ink"], font=FONTS["small"]).pack(side="left", padx=(6, 2))
        tk.Entry(b_ctrl, textvariable=self.var_batch_period, width=10).pack(side="left")

        tbl_card = self._card(parent)
        tbl_card.pack(fill="both", expand=True, pady=(0, 8))
        self.tree_batch = ttk.Treeview(
            tbl_card,
            columns=("item", "partner", "period", "status", "cap", "quality", "drift", "disposition"),
            show="headings", height=10,
        )
        for ck, cw in (("item", 95), ("partner", 105), ("period", 75), ("status", 85), ("cap", 80), ("quality", 55), ("drift", 55), ("disposition", 130)):
            self.tree_batch.heading(ck, text=ck.title())
            self.tree_batch.column(ck, width=cw, anchor="w")
        self.tree_batch.pack(fill="both", expand=True)

        disp_bar = tk.Frame(tbl_card, bg=p["surface"], pady=5)
        disp_bar.pack(fill="x")
        self.var_disposition = tk.StringVar(value="included")
        tk.Label(disp_bar, text="Explicit Submission Disposition:", bg=p["surface"], fg=p["ink"], font=FONTS["small_bold"]).pack(side="left")
        ttk.Combobox(
            disp_bar, textvariable=self.var_disposition, state="readonly", width=26,
            values=("included", "excluded_by_approved_selection", "superseded", "duplicate_candidate_pending_review", "pending_decision"),
        ).pack(side="left", padx=6)
        tk.Button(disp_bar, text="Apply to Selected Item", command=self._apply_item_disposition,
                  bg=p["btn_soft_bg"], fg=p["btn_soft_fg"], relief="flat", padx=8, pady=3, font=FONTS["small_bold"]).pack(side="left")

        act_card = self._card(parent)
        act_card.pack(fill="x")
        b_opt = tk.Frame(act_card, bg=p["surface"])
        b_opt.pack(fill="x")
        tk.Checkbutton(b_opt, text="Approve Raw Batch Export" if self.lang == "en" else "Toplu Veri İhracı İzni",
                       variable=self.var_batch_export, bg=p["surface"], fg=p["ink"]).pack(side="left", padx=2)
        tk.Checkbutton(b_opt, text="Consolidate Approved DuckDB Gold" if self.lang == "en" else "Birleştirilmiş Gold DuckDB",
                       variable=self.var_batch_consolidate, bg=p["surface"], fg=p["ink"]).pack(side="left", padx=8)
        self.lbl_batch_status = tk.Label(act_card, text="Batch queue idle.", bg=p["surface"], fg=p["muted"], font=FONTS["small"], anchor="w")
        self.lbl_batch_status.pack(fill="x", pady=(4, 6))

        b_act = tk.Frame(act_card, bg=p["surface"])
        b_act.pack(fill="x")
        tk.Button(b_act, text="Run Batch" if self.lang == "en" else "Toplu İşi Başlat",
                  command=lambda: self._start_batch_worker(resume=False), bg=p["teal"], fg="#fff",
                  relief="flat", padx=12, pady=5, font=FONTS["body_bold"]).pack(side="left", padx=2)
        tk.Button(b_act, text="Resume Checkpoint" if self.lang == "en" else "Kaldığı Yerden Sürdür",
                  command=lambda: self._start_batch_worker(resume=True), bg=p["navy2"], fg="#fff",
                  relief="flat", padx=10, pady=5, font=FONTS["body_bold"]).pack(side="left", padx=4)
        tk.Button(b_act, text="Cancel" if self.lang == "en" else "İptal",
                  command=self._cancel_batch_worker, bg=p["danger_bg"], fg=p["danger_fg"],
                  relief="flat", padx=10, pady=5, font=FONTS["body_bold"]).pack(side="right", padx=2)

    def _build_models_section(self, parent: tk.Frame):
        p = self.palette
        nb = ttk.Notebook(parent)
        nb.pack(fill="both", expand=True)

        # Relationships subtab
        t_rel = tk.Frame(nb, bg=p["surface"], padx=8, pady=8)
        nb.add(t_rel, text="Relationships & Keys")
        tk.Label(
            t_rel,
            text="Note: Full-population verification does not auto-grant physical FK enforcement or business approval.",
            bg=p["teal_soft"], fg=p["navy"], padx=8, pady=4, anchor="w", font=FONTS["small"],
        ).pack(fill="x", pady=(0, 6))
        self.tree_rels = ttk.Treeview(t_rel, columns=("rel", "kind", "status", "detail", "cap"), show="headings", height=11)
        for col_k, col_w in (("rel", 210), ("kind", 90), ("status", 140), ("detail", 140), ("cap", 90)):
            self.tree_rels.heading(col_k, text=col_k.title())
            self.tree_rels.column(col_k, width=col_w, anchor="w")
        self.tree_rels.pack(fill="both", expand=True)

        # Model Plan & Build subtab
        t_mod = tk.Frame(nb, bg=p["surface"], padx=8, pady=8)
        nb.add(t_mod, text="Transformation Plan & Physical DB")
        self.tree_model = ttk.Treeview(t_mod, columns=("step", "op", "regions", "output", "approved"), show="headings", height=9)
        for col_k, col_w in (("step", 80), ("op", 90), ("regions", 120), ("output", 170), ("approved", 95)):
            self.tree_model.heading(col_k, text=col_k.title())
            self.tree_model.column(col_k, width=col_w, anchor="w")
        self.tree_model.pack(fill="both", expand=True)

        mod_btns = tk.Frame(t_mod, bg=p["surface"], pady=6)
        mod_btns.pack(fill="x")
        tk.Button(mod_btns, text="AS-IS Diagram", command=lambda: self._open_output("documentation/as_is_erd.svg"),
                  bg=p["btn_soft_bg"], fg=p["btn_soft_fg"], relief="flat", padx=8, pady=4, font=FONTS["small_bold"]).pack(side="left", padx=2)
        tk.Button(mod_btns, text="TO-BE ERD", command=lambda: self._open_output("documentation/to_be_erd.svg"),
                  bg=p["btn_soft_bg"], fg=p["btn_soft_fg"], relief="flat", padx=8, pady=4, font=FONTS["small_bold"]).pack(side="left", padx=2)
        self.var_model_sqlite = tk.BooleanVar(value=self.state.model_sqlite)
        tk.Checkbutton(mod_btns, text="+SQLite Compatible Output", variable=self.var_model_sqlite,
                       bg=p["surface"], fg=p["ink"], command=self._sync_state_from_vars).pack(side="left", padx=8)
        tk.Button(mod_btns, text="Approve Plan", command=self._open_plan_reviewer,
                  bg=p["navy2"], fg="#fff", relief="flat", padx=10, pady=4, font=FONTS["small_bold"]).pack(side="right", padx=2)
        tk.Button(mod_btns, text="Generate DuckDB", command=self._switch_to_model_export,
                  bg=p["teal"], fg="#fff", relief="flat", padx=10, pady=4, font=FONTS["small_bold"]).pack(side="right", padx=2)

        # Type Conversion Inventory subtab
        t_typ = tk.Frame(nb, bg=p["surface"], padx=8, pady=8)
        nb.add(t_typ, text="Type Projections & Fallbacks")
        self.tree_types = ttk.Treeview(
            t_typ,
            columns=("table", "column", "recommended", "physical", "outcome", "reason"),
            show="headings", height=12,
        )
        for col_k, col_w in (("table", 130), ("column", 130), ("recommended", 110), ("physical", 110), ("outcome", 120), ("reason", 180)):
            self.tree_types.heading(col_k, text=col_k.title())
            self.tree_types.column(col_k, width=col_w, anchor="w")
        self.tree_types.pack(fill="both", expand=True)

    def _build_quality_section(self, parent: tk.Frame):
        p = self.palette
        nb = ttk.Notebook(parent)
        nb.pack(fill="both", expand=True)

        t_q = tk.Frame(nb, bg=p["surface"], padx=8, pady=8)
        nb.add(t_q, text="Quality Findings")
        self.tree_quality = ttk.Treeview(t_q, columns=("severity", "item", "category", "scope", "detail"), show="headings", height=12)
        for ck, cw in (("severity", 80), ("item", 110), ("category", 130), ("scope", 110), ("detail", 280)):
            self.tree_quality.heading(ck, text=ck.title())
            self.tree_quality.column(ck, width=cw, anchor="w")
        self.tree_quality.pack(fill="both", expand=True)

        t_d = tk.Frame(nb, bg=p["surface"], padx=8, pady=8)
        nb.add(t_d, text="Period Drift & Compatibility")
        self.tree_drift = ttk.Treeview(t_d, columns=("pair", "compatibility", "layer", "kind", "detail"), show="headings", height=12)
        for ck, cw in (("pair", 140), ("compatibility", 120), ("layer", 115), ("kind", 130), ("detail", 220)):
            self.tree_drift.heading(ck, text=ck.title())
            self.tree_drift.column(ck, width=cw, anchor="w")
        self.tree_drift.pack(fill="both", expand=True)

        t_r = tk.Frame(nb, bg=p["surface"], padx=8, pady=8)
        nb.add(t_r, text="Financial Reconciliation")
        self.tree_recon = ttk.Treeview(t_r, columns=("partner", "period", "measure", "bronze", "gold", "status"), show="headings", height=12)
        for ck, cw in (("partner", 110), ("period", 80), ("measure", 130), ("bronze", 120), ("gold", 120), ("status", 110)):
            self.tree_recon.heading(ck, text=ck.title())
            self.tree_recon.column(ck, width=cw, anchor="w")
        self.tree_recon.pack(fill="both", expand=True)

    def _build_exports_section(self, parent: tk.Frame):
        p = self.palette
        card = self._card(parent)
        card.pack(fill="both", expand=True)
        tk.Label(card, text="Authorized Session Runs & Outputs (session-only, never auto-persisted)",
                 bg=p["surface"], fg=p["navy"], font=FONTS["h2"]).pack(anchor="w", pady=(0, 6))
        self.tree_history = ttk.Treeview(card, columns=("run_id", "workflow", "status", "target", "artifacts"), show="headings", height=12)
        for ck, cw in (("run_id", 130), ("workflow", 110), ("status", 100), ("target", 220), ("artifacts", 200)):
            self.tree_history.heading(ck, text=ck.title())
            self.tree_history.column(ck, width=cw, anchor="w")
        self.tree_history.pack(fill="both", expand=True)
        row = tk.Frame(card, bg=p["surface"], pady=6)
        row.pack(fill="x")
        tk.Button(row, text="Open Selected Folder", command=self._open_selected_history_folder,
                  bg=p["teal"], fg="#fff", relief="flat", padx=10, pady=4, font=FONTS["small_bold"]).pack(side="left", padx=2)
        tk.Button(row, text="Open HTML Report", command=lambda: self._open_output("report.html"),
                  bg=p["navy2"], fg="#fff", relief="flat", padx=10, pady=4, font=FONTS["small_bold"]).pack(side="left", padx=4)

    def _build_settings_section(self, parent: tk.Frame):
        p = self.palette
        top = self._card(parent)
        top.pack(fill="x", pady=(0, 8))
        tk.Label(top, text="Engine, Resource Budgets & Appearance", bg=p["surface"], fg=p["navy"], font=FONTS["h2"]).pack(anchor="w", pady=(0, 6))

        self.var_memory_budget = tk.StringVar(value=str(self.state.memory_budget_mb))
        self.var_disk_budget = tk.StringVar(value=str(self.state.disk_budget_mb))
        self.var_threads = tk.StringVar(value=str(self.state.threads))
        self.var_theme = tk.StringVar(value=self.state.theme)

        grid = tk.Frame(top, bg=p["surface"])
        grid.pack(fill="x")
        fields = (
            ("Memory Budget (MiB):", self.var_memory_budget),
            ("Temp Disk Budget (MiB):", self.var_disk_budget),
            ("Worker Threads:", self.var_threads),
        )
        for r_idx, (lbl, var) in enumerate(fields):
            tk.Label(grid, text=lbl, bg=p["surface"], fg=p["ink"], font=FONTS["small_bold"], width=24, anchor="w").grid(row=r_idx, column=0, pady=3, sticky="w")
            tk.Entry(grid, textvariable=var, width=12).grid(row=r_idx, column=1, pady=3, sticky="w")
        tk.Button(top, text="Apply Budgets", command=self._apply_budgets,
                  bg=p["teal"], fg="#fff", relief="flat", padx=10, pady=4, font=FONTS["small_bold"]).pack(anchor="w", pady=(6, 0))

        diag = self._card(parent)
        diag.pack(fill="both", expand=True)
        info = version_info()
        about_txt = (
            f"Product: {info['product_version']} | Engine: {info['engine_version']} | Build: {info['build_identity']}\n"
            f"Report Schema v{info['report_schema_version']} | Plan Schema v{info['plan_schema_version']} | "
            f"Supported Python: {', '.join(info['verified_python_matrix'])}\n"
            "Privacy: Default-deny authorization. Raw workbook cells are never exported or persisted unless explicitly approved."
        )
        tk.Label(diag, text=about_txt, bg=p["surface"], fg=p["ink"], font=FONTS["small"], justify="left", anchor="w").pack(fill="x", pady=(0, 8))
        tk.Button(diag, text="Run Offline Dependency Check", command=self._show_env_check,
                  bg=p["navy2"], fg="#fff", relief="flat", padx=10, pady=4, font=FONTS["small_bold"]).pack(anchor="w", pady=(0, 6))
        self.txt_diag = tk.Text(diag, height=10, bg=p["entry_bg"], fg=p["ink"], font=FONTS["mono"])
        self.txt_diag.pack(fill="both", expand=True)
        self.txt_diag.insert("end", json.dumps(info, indent=2))
        self.txt_diag.configure(state="disabled")

    def _apply_budgets(self):
        try:
            self.state.memory_budget_mb = max(128, int(self.var_memory_budget.get()))
            self.state.disk_budget_mb = max(256, int(self.var_disk_budget.get()))
            self.state.threads = max(1, min(8, int(self.var_threads.get())))
        except ValueError:
            messagebox.showwarning("ExcelLens", "Numeric values required for budgets.", parent=self.root)

    def _apply_item_disposition(self):
        sel = self.tree_batch.selection()
        if not sel:
            return
        disp = self.var_disposition.get()
        for iid in sel:
            vals = list(self.tree_batch.item(iid, "values"))
            if vals:
                self._disposition_choices[vals[0]] = disp
                if len(vals) >= 8:
                    vals[7] = disp
                self.tree_batch.item(iid, values=tuple(vals))

    def _toggle_theme(self):
        self.set_theme("dark" if self.state.theme == "light" else "light")

    def _recolor_widget_tree(self, widget, old_p: dict[str, str], new_p: dict[str, str]):
        # Separate bg vs fg role mappings so #ffffff button text or #102838 backgrounds never collide across roles
        bg_keys = (
            "bg", "surface", "surface_alt", "sidebar_bg", "sidebar_hover", "sidebar_active",
            "navy", "navy2", "hdr_btn_bg", "hdr_btn_active", "teal", "teal_dark", "teal_soft",
            "btn_soft_bg", "entry_bg", "ok_bg", "warn_bg", "err_bg", "danger_bg", "border",
        )
        fg_keys = ("ink", "muted", "sidebar_fg", "btn_soft_fg", "ok_fg", "warn_fg", "err_fg")
        bg_map = {old_p[k].lower(): new_p[k] for k in bg_keys if k in old_p and k in new_p}
        fg_map = {old_p[k].lower(): new_p[k] for k in fg_keys if k in old_p and k in new_p}
        heading_fg = new_p["ink"] if new_p["name"] == "dark" else new_p["navy"]
        fg_map[old_p["navy"].lower()] = heading_fg
        fg_map[old_p["navy2"].lower()] = heading_fg
        if old_p["name"] == "dark":
            fg_map[old_p["ink"].lower()] = new_p["ink"]
        if not widget.winfo_class().startswith("T"):
            for opt in ("bg", "background", "highlightbackground", "selectcolor"):
                try:
                    cur = str(widget.cget(opt)).lower()
                    if cur in bg_map:
                        widget.configure(**{opt: bg_map[cur]})
                except tk.TclError:
                    pass
            # Preserve pure white text on colored headers/buttons cleanly
            is_dark_container = False
            try:
                cur_bg = str(widget.cget("bg")).lower()
                is_dark_container = cur_bg in (
                    new_p["navy"].lower(), new_p["navy2"].lower(), new_p["sidebar_bg"].lower(),
                    new_p["teal"].lower(), new_p["teal_dark"].lower(), new_p["hdr_btn_bg"].lower(),
                    new_p["danger_bg"].lower(),
                )
            except tk.TclError:
                pass
            for opt in ("fg", "foreground", "insertbackground"):
                try:
                    cur = str(widget.cget(opt)).lower()
                    if cur == "#ffffff" or (is_dark_container and opt in ("fg", "foreground") and cur in fg_map):
                        if cur == "#ffffff":
                            continue
                    if cur in fg_map and not is_dark_container:
                        widget.configure(**{opt: fg_map[cur]})
                except tk.TclError:
                    pass
        for child in widget.winfo_children():
            self._recolor_widget_tree(child, old_p, new_p)

    def set_theme(self, theme_name: str):
        old_p = dict(self.palette)
        self.state.theme = theme_name if theme_name in THEMES else "light"
        self.var_theme.set(self.state.theme)
        self._configure_styles()
        new_p = self.palette
        self.root.configure(bg=new_p["bg"])
        self._recolor_widget_tree(self.root, old_p, new_p)
        # Ensure header strip & sidebar retain their distinct dark framing in both themes
        self.hdr.configure(bg=new_p["navy"])
        for ch in self.hdr.winfo_children():
            ch.configure(bg=new_p["navy"])
        self.lbl_title.configure(bg=new_p["navy"], fg="#ffffff")
        self.lbl_sub.configure(bg=new_p["navy"], fg="#b6d2de")
        for b in (self.btn_guide, self.btn_env, self.btn_theme, self.btn_tr, self.btn_en):
            b.configure(bg=new_p["hdr_btn_bg"], fg="#ffffff", activebackground=new_p["hdr_btn_active"])
        self.sidebar.configure(bg=new_p["sidebar_bg"])
        self.lbl_side_ver.configure(bg=new_p["sidebar_bg"], fg="#8aa8ba")
        self.show_section(self._active_section)
        self.refresh_ui()

    def set_workflow_level(self, level: str):
        self.state.workflow_level = "quick" if level == "quick" else "advanced"
        if self.state.workflow_level == "quick":
            if self.state.mode not in ("metadata", "structure"):
                self.state.mode = "structure"
            self.lbl_wf_note.configure(text=UI_TEXT[self.lang]["wf_quick_note"])
            self.lbl_wf_note.pack(anchor="w", pady=(4, 0))
            self.btn_adv.pack_forget()
            self.adv_frame.pack_forget()
        else:
            self.lbl_wf_note.pack_forget()
            if not self.btn_adv.winfo_ismapped():
                self.btn_adv.pack(fill="x", pady=(5, 0))
        self.refresh_ui()

    def _toggle_guide(self):
        if self.guide.is_expanded:
            self.guide.collapse()
        else:
            self.guide.expand()

    def _on_guide_toggle(self, expanded):
        self.btn_guide.configure(bg=self.palette["hdr_btn_active"] if expanded else self.palette["hdr_btn_bg"])

    def set_lang(self, lang):
        self.lang = lang
        self.state.lang = lang
        self.guide.set_lang(lang)
        self.refresh_ui()

    def set_mode(self, mode):
        self.state.mode = mode
        if mode in ("profile", "architecture", "export") and self.state.workflow_level == "quick":
            self.state.workflow_level = "advanced"
        self.refresh_ui()

    def _sync_state_from_vars(self):
        self.state.fmt = self.var_fmt.get()
        self.state.resource_profile = self.var_prof.get()
        self.state.engine = self.var_eng.get()
        self.state.allow_visible_shared_strings = self.var_visible_sst.get()
        self.state.allow_temp_data = self.var_temp.get()
        self.state.internal_names = self.var_internal.get()
        self.state.emit_plan = self.var_emit_plan.get()
        self.state.allow_data_export = self.var_export.get()
        self.state.analytical_sql = self.var_analytical.get()
        self.state.export_duckdb = self.var_duckdb.get()
        self.state.allow_formula_data = self.var_formula.get()
        self.state.allow_preview = self.var_allow_preview.get()
        self.state.model_sqlite = self.var_model_sqlite.get()
        self._update_readiness()

    def _on_source_edit(self):
        self.state.source = self.var_source.get().strip()
        self.state.source_confirmed = False
        self.refresh_ui()

    def _on_output_edit(self):
        self.state.output = self.var_output.get().strip()
        self.state.output_confirmed = False
        self.refresh_ui()

    def _toggle_source_consent(self):
        ok, msg, _ = validate_source_file(self.var_source.get(), self.lang)
        if not ok:
            messagebox.showwarning("ExcelLens", msg, parent=self.root)
            return
        self.state.source_confirmed = not self.state.source_confirmed
        self.refresh_ui()

    def _toggle_output_consent(self):
        ok, msg, _ = validate_output_dir(self.var_output.get(), self.lang, create=False)
        if not ok:
            messagebox.showwarning("ExcelLens", msg, parent=self.root)
            return
        self.state.output_confirmed = not self.state.output_confirmed
        self.refresh_ui()

    def _browse_source(self):
        chosen = filedialog.askopenfilename(
            parent=self.root, title=UI_TEXT[self.lang]["pick_file"],
            filetypes=[("Excel Workbook", "*.xlsx *.xlsm"), ("All files", "*.*")],
        )
        if chosen:
            self.var_source.set(chosen)
            ok, _, _ = validate_source_file(chosen, self.lang)
            self.state.source_confirmed = ok
            self.refresh_ui()

    def _browse_output(self):
        chosen = filedialog.askdirectory(parent=self.root, title=UI_TEXT[self.lang]["pick_folder"])
        if chosen:
            self.var_output.set(chosen)
            ok, _, _ = validate_output_dir(chosen, self.lang)
            self.state.output_confirmed = ok
            self.refresh_ui()

    def _create_output_subfolder(self):
        base = self.var_output.get().strip() or str(Path.home() / "ExcelLensOut")
        if base and not Path(base).exists():
            ok, msg, _ = validate_output_dir(base, self.lang, create=True)
            if ok:
                self.var_output.set(base)
                self.state.output_confirmed = True
                self.refresh_ui()
                return
            messagebox.showwarning("ExcelLens", msg, parent=self.root)
            return
        name = simpledialog.askstring("ExcelLens", "Yeni alt klasör adı:" if self.lang == "tr" else "New subfolder name:", parent=self.root)
        if not name:
            return
        target = Path(base) / name.strip()
        ok, msg, _ = validate_output_dir(str(target), self.lang, create=True)
        if not ok:
            messagebox.showwarning("ExcelLens", msg, parent=self.root)
            return
        self.var_output.set(str(target))
        self.state.output_confirmed = True
        self.refresh_ui()

    def _create_sample(self):
        from examples.generate_samples import write_architecture_sample
        out_str = self.var_output.get().strip()
        if not out_str:
            out_str = filedialog.askdirectory(
                parent=self.root,
                title="Örnek dosyanın kaydedileceği yerel klasör" if self.lang == "tr" else "Choose local folder for sample",
            )
            if not out_str:
                return
            self.var_output.set(out_str)
        ok, msg, _ = validate_output_dir(out_str, self.lang, create=True)
        if not ok:
            messagebox.showwarning("ExcelLens", msg, parent=self.root)
            return
        self.state.output_confirmed = True
        sample = Path(out_str) / "Sentetik Mimari.xlsx"
        if sample.exists():
            sample.unlink()
        write_architecture_sample(sample)
        self.var_source.set(str(sample))
        self.state.source_confirmed = True
        self.refresh_ui()

    def _toggle_advanced(self):
        self._adv_open = not self._adv_open
        if self._adv_open:
            self.adv_frame.pack(fill="x", pady=(4, 0))
        else:
            self.adv_frame.pack_forget()
        self.refresh_ui()

    def _browse_plan(self):
        chosen = filedialog.askopenfilename(parent=self.root, filetypes=[("Model Plan JSON", "*.json")])
        if chosen:
            self._set_plan(chosen)

    def _set_plan(self, path_str):
        self.state.plan_path = path_str
        self.var_plan.set(path_str)
        self.refresh_ui()

    def _rebuild_perm_panel(self):
        for w in self.perm_frame.winfo_children():
            w.destroy()
        t = UI_TEXT[self.lang]
        p = self.palette
        items = []
        if self.state.mode in ("profile", "architecture", "export"):
            items.append((self.var_visible_sst, t["perm_visible_sst"], False))
            items.append((self.var_temp, t["perm_temp"], False))
        if self.state.mode in ("architecture", "export"):
            items.append((self.var_internal, t["perm_internal"], False))
        if self.state.mode == "architecture":
            items.append((self.var_emit_plan, t["perm_emit_plan"], False))
        if self.state.mode == "export":
            items.append((self.var_export, t["perm_export"], True))
            items.append((self.var_analytical, t["perm_analytical"], False))
            items.append((self.var_duckdb, t["perm_duckdb"], False))
            items.append((self.var_formula, t["perm_formula"], False))
        for var, label, highlight in items:
            bg = p["warn_bg"] if highlight and not var.get() else p["surface"]
            fg = p["warn_fg"] if highlight and not var.get() else p["ink"]
            tk.Checkbutton(
                self.perm_frame, text=label, variable=var, bg=bg, fg=fg,
                activebackground=bg, selectcolor=p["surface"], anchor="w",
                wraplength=420, justify="left", font=FONTS["small_bold"] if highlight else FONTS["small"],
            ).pack(fill="x", pady=1)

    def _update_readiness(self):
        t = UI_TEXT[self.lang]
        p = self.palette
        missing = missing_requirements(self.state, self.lang)
        if not missing:
            self.lbl_readiness.configure(text=t["ready_line"], fg=p["ok_fg"])
            self.btn_run.configure(state="normal" if not self._running else "disabled", bg=p["teal"] if not self._running else "#7eaeb6")
        else:
            prefix = "Eksik onay/adım: " if self.lang == "tr" else "Missing step/consent: "
            self.lbl_readiness.configure(text=prefix + " · ".join(missing), fg=p["warn_fg"])
            self.btn_run.configure(state="disabled" if self._running else "normal", bg=p["teal"] if not self._running else "#7eaeb6")

        ok_src, _, _ = validate_source_file(self.state.source, self.lang)
        ok_out, _, _ = validate_output_dir(self.state.output, self.lang)
        if not (ok_src and self.state.source_confirmed):
            step = 0
        elif not (ok_out and self.state.output_confirmed):
            step = 1
        elif self._last_result is None and self._last_error is None:
            step = 2
        else:
            step = 3
        self.guide.set_step(step)

        wf_idx = 0
        if ok_src and self.state.source_confirmed and ok_out and self.state.output_confirmed:
            wf_idx = 1 if self._last_result is None else 2
        if self.state.plan_path or self.state.allow_data_export:
            wf_idx = 3
        if self._running:
            wf_idx = 4
        elif self._last_result is not None:
            wf_idx = 5
        for idx, lbl in enumerate(self.wf_stage_labels):
            lbl.configure(
                bg=p["teal"] if idx == wf_idx else (p["ok_bg"] if idx < wf_idx else p["btn_soft_bg"]),
                fg="#ffffff" if idx == wf_idx else (p["ok_fg"] if idx < wf_idx else p["navy"]),
            )

    def refresh_ui(self):
        t = UI_TEXT[self.lang]
        p = self.palette
        self.root.title(t["title"])
        self.lbl_sub.configure(text=t["subtitle"])
        self.btn_guide.configure(text=t["guide_btn"])
        self.btn_env.configure(text=t["env_btn"])
        self.btn_theme.configure(text=t["theme_dark"] if self.state.theme == "light" else t["theme_light"])
        self.btn_tr.configure(bg=p["teal"] if self.lang == "tr" else p["hdr_btn_bg"])
        self.btn_en.configure(bg=p["teal"] if self.lang == "en" else p["hdr_btn_bg"])
        for sec, btn in self.nav_buttons.items():
            btn.configure(text=t["sections"][sec])

        tr = self.lang == "tr"
        self.lbl_home_h1.configure(text="ExcelLens V2 · Çevrimdışı Çalışma Alanı" if tr else "ExcelLens V2 · Offline Workbench")
        self.lbl_home_sub.configure(text="Yapmak istediğiniz işlemi seçin; tüm denetimler yerel, salt-okunur ve açık izinle çalışır." if tr else "Choose a task below. Every inspection runs locally, read-only, with explicit consent.")
        home_meta = {
            "inspect": ("Çalışma Kitabı İncele" if tr else "Inspect a Workbook", "Yapı, formül envanteri ve bölge keşfi ile hızlı veya gelişmiş inceleme." if tr else "Quick structure inventory or advanced full workbook intelligence.", "Aç →" if tr else "Inspect →"),
            "batch": ("Birden Fazla Kitap Analiz Et" if tr else "Analyze Multiple Workbooks", "İş ortağı klasörleri, şema eşleştirme, dönem sapması ve birleştirme." if tr else "Partner batch ingestion, mapping approval, drift & consolidation.", "Toplu İş →" if tr else "Open Batch →"),
            "model": ("Veritabanı Oluştur" if tr else "Build a Database", "İlişki doğrulaması, dönüşüm planı onayı ve DuckDB/SQLite üretimi." if tr else "Verify relationships, approve model plan, generate DuckDB/SQLite.", "Modelle →" if tr else "Build DB →"),
            "compare": ("Dönemleri Karşılaştır" if tr else "Compare Reporting Periods", "Ham başlık ile canonical şema farklarını ve finansal mutabakatı görün." if tr else "Inspect canonical schema drift, compatibility & exact reconciliation.", "Karşılaştır →" if tr else "Compare →"),
        }
        for key, lt, ld, b in self.home_cards:
            ht, hd, hb = home_meta[key]
            lt.configure(text=ht)
            ld.configure(text=hd)
            b.configure(text=hb)
        self.lbl_home_ready.configure(
            text=f"Desteklenen biçimler: .xlsx, .xlsm (statik) · Doğrulanmış ortam: {', '.join(version_info()['verified_python_matrix'])} · Oturum çalıştırmaları: {len(self._session_history)}"
            if tr else f"Supported formats: .xlsx, .xlsm (static only) · Verified matrix: {', '.join(version_info()['verified_python_matrix'])} · Session runs: {len(self._session_history)}"
        )

        self.btn_wf_quick.configure(bg=p["teal"] if self.state.workflow_level == "quick" else p["btn_soft_bg"],
                                    fg="#ffffff" if self.state.workflow_level == "quick" else p["btn_soft_fg"], text=t["wf_quick"])
        self.btn_wf_adv.configure(bg=p["teal"] if self.state.workflow_level == "advanced" else p["btn_soft_bg"],
                                  fg="#ffffff" if self.state.workflow_level == "advanced" else p["btn_soft_fg"], text=t["wf_advanced"])

        self.lbl_c1.configure(text=t["card_source"])
        self.btn_pick_file.configure(text=t["pick_file"])
        self.btn_sample.configure(text=t["make_sample"])
        ok_src, src_msg, _ = validate_source_file(self.state.source, self.lang)
        self.lbl_src_status.configure(text=src_msg, fg=p["ok_fg"] if ok_src else p["muted"])
        self.btn_src_consent.configure(
            text=t["approved_source"] if (self.state.source_confirmed and ok_src) else t["approve_source"],
            bg=p["ok_bg"] if (self.state.source_confirmed and ok_src) else p["btn_soft_bg"],
            fg=p["ok_fg"] if (self.state.source_confirmed and ok_src) else p["navy"],
        )

        self.lbl_c2.configure(text=t["card_output"])
        self.btn_pick_out.configure(text=t["pick_folder"])
        self.btn_new_dir.configure(text=t["new_folder"])
        ok_out, out_msg, _ = validate_output_dir(self.state.output, self.lang)
        self.lbl_out_status.configure(text=out_msg, fg=p["ok_fg"] if ok_out else p["muted"])
        self.btn_out_consent.configure(
            text=t["approved_output"] if (self.state.output_confirmed and ok_out) else t["approve_output"],
            bg=p["ok_bg"] if (self.state.output_confirmed and ok_out) else p["btn_soft_bg"],
            fg=p["ok_fg"] if (self.state.output_confirmed and ok_out) else p["navy"],
        )

        self.lbl_c3.configure(text=t["card_mode"])
        for m, btn in self.mode_buttons.items():
            active = m == self.state.mode
            disabled_q = self.state.workflow_level == "quick" and m not in ("metadata", "structure")
            btn.configure(
                text=t["modes"][m][0],
                state="disabled" if disabled_q else "normal",
                bg=p["teal"] if active else p["btn_soft_bg"],
                fg="#ffffff" if active else p["navy"],
            )
        self.lbl_mode_desc.configure(text=t["modes"][self.state.mode][1])
        self.lbl_fmt.configure(text=t["fmt_label"])
        self.lbl_prof.configure(text=t["prof_label"])
        self.lbl_eng.configure(text=t["eng_label"])
        self._rebuild_perm_panel()

        self.btn_adv.configure(text=t["adv_toggle_open"] if self._adv_open else t["adv_toggle_closed"])
        self.btn_pick_regions.configure(text=t["pick_regions"])
        self.lbl_regions.configure(text=", ".join(self.state.regions) if self.state.regions else t["all_clean_regions"])
        self.btn_pick_plan.configure(text=t["pick_plan"])
        self.btn_review_plan.configure(text=t["review_plan"])
        self.btn_clear_plan.configure(text=t["clear_plan"])
        self.lbl_plan.configure(text=Path(self.state.plan_path).name if self.state.plan_path else "—")

        self.btn_run.configure(text=t["running_btn"] if self._running else t["run_btn"])
        self.btn_cancel.configure(
            text=t["cancelling_btn"] if (self._running and self._cancel_token and self._cancel_token.cancelled) else t["cancel_btn"],
            state="normal" if self._running else "disabled",
            bg="#f1d4d4" if self._running else p["btn_soft_bg"],
            fg=p["err_fg"] if self._running else p["navy"],
        )
        if not self._running and self._last_result is None and self._last_error is None:
            self.lbl_prog.configure(text=t["progress_idle"])
        self.lbl_res_hdr.configure(text=t["card_results"])
        self.btn_open_html.configure(text=t["open_html"])
        self.btn_open_xlsx.configure(text=t["open_xlsx"])
        self.btn_open_dir.configure(text=t["open_dir"])
        self.lbl_guid_hdr.configure(text=t["card_guidance"])
        self._update_readiness()
        self._render_guidance()

    def _cancel_audit(self):
        if self._running and self._cancel_token is not None:
            self._cancel_token.cancel()
            self.lbl_prog.configure(text=UI_TEXT[self.lang]["cancelling_btn"])
            self.refresh_ui()

    def _update_elapsed_tick(self):
        if not (self._running or self._batch_running):
            self._timer_job = None
            return
        dt = max(0.0, time.perf_counter() - self._run_started_at)
        try:
            if self._running:
                self.lbl_cells.configure(text=f"{self.lbl_cells.cget('text').split(' · ')[0]} · {dt:.1f}s")
            if self._batch_running:
                base = self.lbl_batch_status.cget("text").split(" · ")[0]
                self.lbl_batch_status.configure(text=f"{base} · {dt:.1f}s")
            self._timer_job = self.root.after(200, self._update_elapsed_tick)
        except tk.TclError:
            self._timer_job = None

    def _start_audit(self):
        if self._running:
            return
        self._sync_state_from_vars()
        missing = missing_requirements(self.state, self.lang)
        if missing:
            messagebox.showinfo("ExcelLens", "\n• ".join([""] + missing).strip(), parent=self.root)
            return
        from src.contracts import CancellationToken
        self._running = True
        self._run_started_at = time.perf_counter()
        self._cancel_token = CancellationToken()
        self._last_error = None
        self._last_result = None
        self._last_target = None
        self.prog_bar.start()
        self.lbl_prog.configure(text=UI_TEXT[self.lang]["progress_run"])
        self.lbl_cells.configure(text="Starting…")
        self.btn_open_html.configure(state="disabled")
        self.btn_open_xlsx.configure(state="disabled")
        self.btn_open_dir.configure(state="disabled")
        self.refresh_ui()
        self._update_elapsed_tick()
        argv = build_gui_argv(self.state)
        token = self._cancel_token

        def worker():
            from main import run_audit_for_gui
            t0 = time.perf_counter()

            def on_progress(cells):
                txt = f"Fiziksel hücre: {cells:,}" if self.lang == "tr" else f"Physical cells: {cells:,}"
                try:
                    self.root.after(0, lambda t=txt: self.lbl_cells.configure(text=t))
                except tk.TclError:
                    pass

            def on_stage(stage_name):
                txt = f"{UI_TEXT[self.lang]['progress_run']} [{stage_name}]"
                try:
                    self.root.after(0, lambda t=txt: self.lbl_prog.configure(text=t))
                except tk.TclError:
                    pass

            status, result, target, error = run_audit_for_gui(
                argv, progress_hook=on_progress, cancel_token=token, stage_hook=on_stage,
            )
            dt = time.perf_counter() - t0
            try:
                self.root.after(0, lambda: self._on_audit_done(status, result, target, error, dt))
            except tk.TclError:
                pass

        threading.Thread(target=worker, daemon=True).start()

    def _on_audit_done(self, status, result, target, error, elapsed):
        self._running = False
        self._cancel_token = None
        self._last_result = result
        self.last_result = result
        self._last_target = target
        self._last_error = error
        tr = self.lang == "tr"
        p = self.palette
        if error is not None:
            self.prog_bar.finish("err")
            self.lbl_prog.configure(text=(f"Durduruldu ({elapsed:.2f}s)" if tr else f"Halted ({elapsed:.2f}s)"))
            self.lbl_res_summary.configure(text=f"Exit {status}: {error.code}", fg=p["err_fg"])
        else:
            kind = "partial" if result.partial else "ok"
            self.prog_bar.finish(kind)
            self.lbl_prog.configure(text=(f"Tamamlandı ({elapsed:.2f}s)" if tr else f"Completed ({elapsed:.2f}s)"))
            status_txt = ("Kısmi Sonuç ⚠" if result.partial else "Tamamlandı ✓") if tr else ("Partial Result ⚠" if result.partial else "Completed ✓")
            self.lbl_res_summary.configure(text=f"{status_txt} · {target.name}", fg=p["warn_fg"] if result.partial else p["ok_fg"])
            if (target / "report.html").is_file():
                self.btn_open_html.configure(state="normal")
            if (target / "report.xlsx").is_file():
                self.btn_open_xlsx.configure(state="normal")
            self.btn_open_dir.configure(state="normal")
            v2_plan = target / "transformation_plan_v2.json"
            plan_file = target / "model_plan.json"
            if v2_plan.is_file():
                self.state.plan_path = str(v2_plan)
            elif plan_file.is_file() and not self.state.plan_path:
                self.state.plan_path = str(plan_file)
            self._populate_advisor_views(result)
            self._record_history_entry(target.name, result.mode, "partial" if result.partial else "completed", str(target), "report.html")
        self.refresh_ui()

    def _record_history_entry(self, run_id: str, workflow: str, status: str, target_dir: str, artifacts: str):
        self._session_history.append({
            "run_id": run_id, "workflow": workflow, "status": status, "target": target_dir, "artifacts": artifacts,
        })
        self.tree_history.insert("", 0, values=(run_id, workflow, status, target_dir, artifacts))

    def _open_selected_history_folder(self):
        sel = self.tree_history.selection()
        if not sel:
            return
        vals = self.tree_history.item(sel[0], "values")
        if len(vals) >= 4 and Path(vals[3]).exists() and hasattr(os, "startfile"):
            os.startfile(vals[3])

    def _render_guidance(self):
        p = self.palette
        for child in self.g_feed.winfo_children():
            child.destroy()
        if self._last_error is not None:
            rem = remediate_error(self._last_error.code, getattr(self._last_error, "details", ()), self.lang)
            card = tk.Frame(self.g_feed, bg=p["err_bg"], highlightbackground="#e6b0aa", highlightthickness=1, padx=10, pady=8)
            card.pack(fill="x", pady=4)
            tk.Label(card, text=rem["title"], bg=p["err_bg"], fg=p["err_fg"], font=FONTS["body_bold"], wraplength=410, justify="left").pack(anchor="w")
            tk.Label(card, text=rem["explanation"], bg=p["err_bg"], fg=p["ink"], font=FONTS["small"], wraplength=410, justify="left").pack(anchor="w", pady=(2, 4))
            for step in rem["steps"]:
                tk.Label(card, text="• " + step, bg=p["err_bg"], fg=p["ink"], font=FONTS["small"], wraplength=410, justify="left").pack(anchor="w")
            for act in rem["actions"]:
                tk.Button(card, text=act["label"], command=lambda aid=act["id"]: self.apply_action(aid),
                          bg=p["teal"], fg="#fff", relief="flat", padx=10, pady=4, font=FONTS["small_bold"], cursor="hand2").pack(anchor="w", pady=(6, 0))
            return

        if self._last_result is None:
            tk.Label(self.g_feed, text=UI_TEXT[self.lang]["empty_guidance"], bg=p["surface"],
                     fg=p["muted"], wraplength=410, justify="left", font=FONTS["body"]).pack(anchor="w", pady=8)
            return

        recs = build_recommendations(self._last_result, self.lang)
        bg_map = {"high": p["err_bg"], "ready": p["ok_bg"], "medium": p["warn_bg"], "info": p["surface_alt"]}
        fg_map = {"high": p["err_fg"], "ready": p["ok_fg"], "medium": p["warn_fg"], "info": p["navy"]}
        for rec in recs:
            bg = bg_map.get(rec["priority"], p["surface_alt"])
            fg = fg_map.get(rec["priority"], p["navy"])
            card = tk.Frame(self.g_feed, bg=bg, highlightbackground=p["border"], highlightthickness=1, padx=10, pady=8)
            card.pack(fill="x", pady=4)
            tk.Label(card, text=f"{rec['category']} · {rec['title']}", bg=bg, fg=fg, font=FONTS["body_bold"], wraplength=410, justify="left").pack(anchor="w")
            tk.Label(card, text=rec["detail"], bg=bg, fg=p["ink"], font=FONTS["small"], wraplength=410, justify="left").pack(anchor="w", pady=(2, 2))
            tk.Label(card, text=rec["next_step"], bg=bg, fg=p["muted"], font=("Segoe UI", 8, "italic"), wraplength=410, justify="left").pack(anchor="w")
            if rec.get("action_id"):
                tk.Button(card, text=self._action_label(rec["action_id"]), command=lambda aid=rec["action_id"]: self.apply_action(aid),
                          bg=p["navy2"], fg="#fff", relief="flat", padx=10, pady=4, font=FONTS["small_bold"], cursor="hand2").pack(anchor="w", pady=(5, 0))

    def _action_label(self, action_id):
        tr = self.lang == "tr"
        return {
            "enable_visible_shared_strings": "Görünür Ortak Metin İznini Aç" if tr else "Allow Visible Shared Strings",
            "prepare_clean_export": "Temiz Bölgelerle İhraca Geç" if tr else "Prepare Clean Export",
            "open_region_picker": "Bölgeleri Seç" if tr else "Pick Regions",
            "open_plan_reviewer": "Model Planını İncele" if tr else "Review Model Plan",
            "switch_architecture": "Mimari Moduna Geç" if tr else "Switch to Architecture",
            "switch_large_profile": "Büyük Dosya Profiline Geç" if tr else "Switch to Large Profile",
        }.get(action_id, action_id)

    def apply_action(self, action_id):
        """Apply a 1-click guidance/remediation action without implicit privilege escalation."""
        if action_id == "enable_visible_shared_strings":
            if self.state.mode in ("profile", "architecture", "export"):
                self.var_visible_sst.set(True)
                self.state.allow_visible_shared_strings = True
        elif action_id == "enable_formula_data":
            if self.state.mode == "export":
                self.var_formula.set(True)
                self.state.allow_formula_data = True
        elif action_id == "enable_data_export":
            if self.state.mode == "export":
                self.var_export.set(True)
                self.state.allow_data_export = True
        elif action_id == "enable_internal_names":
            if self.state.mode in ("architecture", "export"):
                self.var_internal.set(True)
                self.state.internal_names = True
        elif action_id == "switch_large_profile":
            self.var_prof.set("large")
            self.state.resource_profile = "large"
        elif action_id == "switch_architecture":
            self.state.mode = "architecture"
        elif action_id == "prepare_clean_export":
            self.state.mode = "export"
            if self._last_result and self._last_result.regions:
                clean = [r for r in self._last_result.regions if r.resolved and r.rows and "uninterpreted_value" not in r.flags]
                self.state.regions = [r.alias for r in clean]
        elif action_id == "create_output_dir":
            self._create_output_subfolder()
            return
        elif action_id == "pick_output_dir":
            self._browse_output()
            return
        elif action_id == "pick_source_file":
            self._browse_source()
            return
        elif action_id == "open_region_picker":
            self._open_region_picker()
            return
        elif action_id == "open_plan_reviewer":
            self._open_plan_reviewer()
            return
        self.refresh_ui()

    def _open_output(self, filename):
        if self._last_target is None:
            return
        target = self._last_target / filename if filename else self._last_target
        if target.exists() and hasattr(os, "startfile"):
            os.startfile(str(target))

    def _show_env_check(self):
        out = Path(self.state.output) if self.state.output and Path(self.state.output).is_dir() else None
        key = str(out) if out else ""
        if key not in self._cached_env:
            self._cached_env[key] = check(out)
        info = self._cached_env[key]
        if hasattr(self, "txt_diag"):
            self.txt_diag.configure(state="normal")
            self.txt_diag.delete("1.0", "end")
            self.txt_diag.insert("end", json.dumps({"versions": version_info(), "environment": info}, indent=2, ensure_ascii=False))
            self.txt_diag.configure(state="disabled")
        messagebox.showinfo("ExcelLens · Environment", json.dumps(info, indent=2, ensure_ascii=False), parent=self.root)

    def _open_region_picker(self):
        dlg = tk.Toplevel(self.root)
        dlg.title("Bölge Seçimi" if self.lang == "tr" else "Region Selection")
        dlg.geometry("420x360")
        dlg.transient(self.root)
        dlg.grab_set()
        vars_by_alias = {}
        regions = self._last_result.regions if self._last_result and self._last_result.regions else []
        if regions:
            for r in regions:
                v = tk.BooleanVar(value=(r.alias in self.state.regions) if self.state.regions else r.resolved)
                state_lbl = ("Temiz" if r.resolved else f"Engelli: {','.join(sorted(r.flags))}") if self.lang == "tr" else ("Clean" if r.resolved else f"Blocked: {','.join(sorted(r.flags))}")
                tk.Checkbutton(dlg, text=f"{r.alias} · {r.rows} rows · {state_lbl}", variable=v, anchor="w").pack(fill="x", padx=12, pady=2)
                vars_by_alias[r.alias] = v
        tk.Label(dlg, text="Manual region aliases (comma-separated, e.g. S001/T001):").pack(anchor="w", padx=12, pady=(8, 2))
        manual = tk.StringVar(value=", ".join(self.state.regions) if not regions else "")
        tk.Entry(dlg, textvariable=manual).pack(fill="x", padx=12)

        def save():
            chosen = [alias for alias, v in vars_by_alias.items() if v.get()]
            for item in manual.get().split(","):
                tok = item.strip()
                if tok and REGION_ID.fullmatch(tok) and tok not in chosen:
                    chosen.append(tok)
            self.state.regions = chosen
            dlg.destroy()
            self.refresh_ui()

        tk.Button(dlg, text="Uygula" if self.lang == "tr" else "Apply", command=save,
                  bg=self.palette["teal"], fg="#fff", relief="flat", padx=12, pady=5).pack(pady=12)

    def _populate_advisor_views(self, result):
        from src.v2.gui_advisor import extract_advisor_view_data
        data = extract_advisor_view_data(result)
        for tree, key in (
            (self.tree_regions, "sheets_regions"),
            (self.tree_rels, "relationships"),
            (self.tree_model, "model_steps"),
        ):
            for iid in tree.get_children():
                tree.delete(iid)
            for row in data[key]:
                tree.insert("", "end", values=row)

        for iid in self.tree_types.get_children():
            self.tree_types.delete(iid)
        mv = getattr(result, "model_validation", None) or {}
        for tc in mv.get("type_conversions", ()):
            self.tree_types.insert("", "end", values=(
                tc.get("table", ""), tc.get("column", ""), tc.get("recommended_type", ""),
                tc.get("actual_physical_type", ""), tc.get("conversion_outcome", ""), tc.get("fallback_reason") or "—",
            ))

    def _switch_to_model_export(self):
        self.state.mode = "export"
        self.state.workflow_level = "advanced"
        self.show_section("workbook")
        self.refresh_ui()

    def _open_manual_override_dialog(self):
        dlg = tk.Toplevel(self.root)
        dlg.title("Define / Correct Region" if self.lang == "en" else "Bölge Tanımla / Düzelt")
        dlg.geometry("420x260")
        dlg.transient(self.root)
        dlg.grab_set()
        v_sheet = tk.StringVar(value="S001")
        v_range = tk.StringVar(value="A1:D20")
        v_hdr = tk.StringVar(value="1")
        v_excl = tk.StringVar(value="")
        v_grain = tk.StringVar(value="fact_table")
        for lbl, var in (("Sheet alias/name:", v_sheet), ("A1 Range:", v_range), ("Header rows:", v_hdr), ("Excluded rows (comma):", v_excl), ("Intended grain:", v_grain)):
            f = tk.Frame(dlg)
            f.pack(fill="x", padx=12, pady=3)
            tk.Label(f, text=lbl, width=20, anchor="w").pack(side="left")
            tk.Entry(f, textvariable=var).pack(side="left", fill="x", expand=True)

        def save_ov():
            out_dir = Path(self.state.output) if self.state.output and Path(self.state.output).is_dir() else Path.cwd()
            ov_path = out_dir / "region_overrides.json"
            excl = [int(x.strip()) for x in v_excl.get().split(",") if x.strip().isdigit()]
            from src.v2.gui_advisor import save_region_overrides
            try:
                save_region_overrides(ov_path, None, [{
                    "sheet": v_sheet.get().strip(), "range": v_range.get().strip(),
                    "header_rows": int(v_hdr.get().strip() or "1"),
                    "excluded_rows": excl, "intended_grain": v_grain.get().strip() or "unknown",
                }])
                self.state.region_overrides_path = str(ov_path)
                dlg.destroy()
            except Exception as exc:
                messagebox.showwarning("ExcelLens", str(exc), parent=dlg)

        tk.Button(dlg, text="Save Override" if self.lang == "en" else "Kaydet", command=save_ov,
                  bg=self.palette["teal"], fg="#fff", relief="flat", padx=12, pady=5).pack(pady=10)

    def _open_region_preview(self):
        sel = self.tree_regions.selection()
        if not sel or not self._last_result or not self.state.source:
            return
        vals = self.tree_regions.item(sel[0], "values")
        alias = vals[0]
        reg = next((r for r in self._last_result.regions if r.alias == alias), None)
        if reg is None:
            return
        from src.v2.gui_advisor import bounded_region_preview
        try:
            prev = bounded_region_preview(
                Path(self.state.source), reg,
                allow_preview=self.state.allow_preview,
                allow_visible_shared_strings=self.state.allow_visible_shared_strings,
                max_rows=25,
            )
            dlg = tk.Toplevel(self.root)
            dlg.title(f"Preview · {alias}")
            txt = tk.Text(dlg, width=76, height=18)
            txt.pack(fill="both", expand=True)
            txt.insert("end", " | ".join(prev["headers"]) + "\n" + "-" * 60 + "\n")
            for r in prev["rows"]:
                txt.insert("end", " | ".join("" if v is None else str(v) for v in r) + "\n")
            txt.configure(state="disabled")
        except AuditError as exc:
            rem = remediate_error(exc.code, exc.details, self.lang)
            messagebox.showwarning("ExcelLens", rem["explanation"], parent=self.root)

    def _open_plan_reviewer(self):
        plan_src = self.state.plan_path
        if not plan_src and self._last_target:
            for cand_name in ("transformation_plan_v2.json", "model_plan.json"):
                if (self._last_target / cand_name).is_file():
                    plan_src = str(self._last_target / cand_name)
                    break
        if not plan_src or not Path(plan_src).is_file():
            messagebox.showinfo("ExcelLens", "Run Architecture (with Model Plan) first or browse a model_plan.json file.", parent=self.root)
            return
        data = json.loads(Path(plan_src).read_text(encoding="utf-8"))
        schema_ver = data.get("schema", 1)
        items = data.get("steps", []) if schema_ver == 2 else data.get("operations", [])
        dlg = tk.Toplevel(self.root)
        dlg.title("Model Planı İnceleyici" if self.lang == "tr" else "Model Plan Reviewer")
        dlg.geometry("580x440")
        dlg.transient(self.root)
        dlg.grab_set()
        checks = []
        for idx, item in enumerate(items):
            v = tk.BooleanVar(value=bool(item.get("approved")))
            if schema_ver == 2:
                lbl = f"[{item.get('step_id')}:{item.get('op')}] {' -> '.join(item.get('regions', []))} -> {item.get('output_name', '')}"
                key = item.get("step_id")
            else:
                lbl = f"[{item['op']}] {' -> '.join(item['regions'])} · {' '.join(item.get('columns', [])) or '—'} ({item.get('evidence', '')})"
                key = idx
            tk.Checkbutton(dlg, text=lbl, variable=v, anchor="w", wraplength=540, justify="left").pack(fill="x", padx=12, pady=2)
            checks.append((key, v))

        def approve():
            selected = [key for key, v in checks if v.get()]
            out_dir = Path(self.state.output) if self.state.output and Path(self.state.output).is_dir() else Path(plan_src).parent
            dst = out_dir / ("approved_plan_v2.json" if schema_ver == 2 else "approved_model_plan.json")
            try:
                from src.v2.gui_advisor import save_approved_plan_any
                save_approved_plan_any(Path(plan_src), dst, selected)
            except AuditError as exc:
                rem = remediate_error(exc.code, exc.details, self.lang)
                messagebox.showwarning("ExcelLens", rem["explanation"], parent=dlg)
                return
            self._set_plan(str(dst))
            dlg.destroy()

        tk.Button(dlg, text="Seçilen İşlemleri Onayla ve Kaydet" if self.lang == "tr" else "Approve & Save Plan",
                  command=approve, bg=self.palette["teal"], fg="#fff", relief="flat", padx=14, pady=6).pack(pady=12)

    def _batch_add_folder(self):
        chosen = filedialog.askdirectory(parent=self.root, title="Select Batch Workbook Folder")
        if not chosen:
            return
        from src.v2.gui_batch import scan_batch_folder
        try:
            items, _ = scan_batch_folder(
                Path(chosen),
                partner_id=self.var_batch_partner.get().strip() or "default_partner",
                reporting_period=self.var_batch_period.get().strip() or "unspecified",
            )
            self._batch_items = items
            self._disposition_choices = {}
            self._populate_batch_queue_preview()
        except Exception as exc:
            messagebox.showwarning("ExcelLens", str(exc), parent=self.root)

    def _batch_pick_contract(self):
        chosen = filedialog.askopenfilename(parent=self.root, filetypes=[("Partner Contract JSON", "*.json")])
        if chosen:
            self.var_batch_contract.set(chosen)

    def _populate_batch_queue_preview(self, summary=None):
        for iid in self.tree_batch.get_children():
            self.tree_batch.delete(iid)
        if summary is not None:
            from src.v2.gui_batch import extract_batch_view_data
            cons = summary.get("consolidation") or {}
            disp_by_id = {d["item_id"]: d["disposition"] for d in cons.get("pre_consolidation_coverage", ())}
            for row in extract_batch_view_data(summary)["outcomes"]:
                disp = disp_by_id.get(row[0], self._disposition_choices.get(row[0], "pending_decision"))
                self.tree_batch.insert("", "end", values=(*row, disp))
            self._populate_quality_compare_views(summary)
        else:
            for it in self._batch_items:
                disp = self._disposition_choices.get(it.item_id, "pending_decision")
                self.tree_batch.insert("", "end", values=(it.item_id, it.partner_id, it.reporting_period, "queued", "not_evaluated", 0, 0, disp))

    def _populate_quality_compare_views(self, summary):
        for tree in (self.tree_quality, self.tree_drift, self.tree_recon):
            for iid in tree.get_children():
                tree.delete(iid)
        for qf in summary.get("quality_findings", ()):
            for issue in qf.get("issues", ()):
                self.tree_quality.insert("", "end", values=(
                    issue.get("severity", ""), qf.get("item_id", ""), issue.get("category", ""),
                    issue.get("source_coordinates", ""), (issue.get("explanation") or str(issue.get("details", "")))[:140],
                ))
        for dc in summary.get("drift_findings", ()):
            pair = dc.get("item_id", "")
            compat = dc.get("comparison_state", "")
            for rw in dc.get("raw_layout_header_drift", ()):
                self.tree_drift.insert("", "end", values=(pair, compat, "raw_header", rw.get("drift_kind", ""), rw.get("explanation", "")))
            for cd in dc.get("canonical_schema_drift", ()):
                self.tree_drift.insert("", "end", values=(pair, compat, "canonical_schema", cd.get("drift_kind", ""), cd.get("explanation", "")))
        cons = summary.get("consolidation") or {}
        for rec in cons.get("reconciliations", ()):
            for mt in rec.get("partner_period_measures", ()):
                self.tree_recon.insert("", "end", values=(
                    mt.get("partner_id", ""), mt.get("reporting_period", ""), mt.get("measure", ""),
                    mt.get("expected_decimal", ""), mt.get("observed_decimal", ""), "EXACT" if mt.get("passed") else "MISMATCH",
                ))

    def _cancel_batch_worker(self):
        if self._batch_cancel is not None:
            self._batch_cancel.cancel()
            self.lbl_batch_status.configure(text="Cancelling batch…")

    def _start_batch_worker(self, *, resume=False):
        if not self._batch_items or not self.state.output or not Path(self.state.output).is_dir():
            messagebox.showinfo("ExcelLens", "Select a batch folder and approved output folder first.", parent=self.root)
            return
        from src.contracts import CancellationToken
        from src.v2.gui_batch import run_batch_job_headless
        self._batch_running = True
        self._run_started_at = time.perf_counter()
        self._batch_cancel = CancellationToken()
        self._update_elapsed_tick()
        out_root = Path(self.state.output)
        cpath = Path(self.var_batch_contract.get()) if self.var_batch_contract.get().strip() else None
        allow_exp = bool(self.var_batch_export.get())
        allow_cons = bool(self.var_batch_consolidate.get())
        items = tuple(self._batch_items)
        decisions = dict(self._disposition_choices)

        def _worker():
            try:
                summary, paths = run_batch_job_headless(
                    job_id="gui_batch_job", output_root=out_root, items=items,
                    mode="export" if allow_exp else "architecture",
                    report_policy="internal" if self.state.internal_names else "redacted",
                    contract_path=cpath, allow_data_export=allow_exp,
                    allow_consolidation=allow_cons, resume=resume,
                    consolidation_decisions=decisions, cancellation=self._batch_cancel,
                )
                self.root.after(0, lambda: self._on_batch_done(summary, paths))
            except Exception as exc:
                self.root.after(0, lambda msg=str(exc): self._on_batch_error(msg))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_batch_done(self, summary, paths):
        self._batch_running = False
        self._last_batch_summary = summary
        self._last_batch_paths = paths
        self._populate_batch_queue_preview(summary)
        self.lbl_batch_status.configure(text=f"Batch {summary['status']} ({summary['counts']['completed']} ok)")
        self._record_history_entry(summary.get("run_id", "batch"), "batch", summary.get("status", ""), str(self.state.output), "batch_report.html")

    def _on_batch_error(self, msg: str):
        self._batch_running = False
        self.lbl_batch_status.configure(text=f"Batch stopped: {msg}")


def launch(lang="tr"):
    """Launch the offline ExcelLens desktop application."""
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass
    root = tk.Tk()
    ExcelLensApp(root, initial_lang=lang)
    root.mainloop()
    return 0
