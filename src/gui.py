"""Offline, zero-dependency, modern desktop GUI for ExcelLens."""
from dataclasses import dataclass, field
import json
import math
import os
from pathlib import Path
from shutil import disk_usage
import stat
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from check_environment import check, probe_output
from . import __version__
from .exporter import REGION_ID
from .guidance import build_recommendations, remediate_error
from .security import AuditError, local_path

PALETTE = {
    "navy": "#102838",
    "navy2": "#143447",
    "teal": "#187383",
    "teal_dark": "#0e5866",
    "teal_soft": "#e5f3f6",
    "bg": "#f1f5f8",
    "surface": "#ffffff",
    "border": "#d4e1e8",
    "ink": "#142333",
    "muted": "#4b6273",
    "ok_bg": "#e3f5ec",
    "ok_fg": "#124d2c",
    "warn_bg": "#ffedcb",
    "warn_fg": "#502b07",
    "err_bg": "#fdecea",
    "err_fg": "#8c2318",
}

UI_TEXT = {
    "tr": {
        "title": f"ExcelLens v{__version__} · Çevrimdışı Çalışma Kitabı Denetimi",
        "subtitle": "Çevrimdışı · Salt Okunur · Sıfır Kod Çalıştırma",
        "guide_btn": "? Rehber",
        "env_btn": "Ortam ✓",
        "close_guide": "✕ Rehberi Kapat",
        "guide_steps": ("1. Kaynak & İzin", "2. Çıktı Klasörü", "3. Mod & Onaylar", "4. Sonuç & Öneriler"),
        "guide_hints": (
            "Başlamak için bir .xlsx/.xlsm dosyası seçin (veya 'Örnek Üret' ile deneyin) ve salt-okunur erişimi onaylayın.",
            "Raporların yazılacağı yerel bir klasör seçin veya '+ Yeni Klasör' ile oluşturup yazma iznini onaylayın.",
            "Analiz seviyesini seçin; gelişmiş izinleri ihtiyaca göre işaretleyin ve 'Analizi Başlat' butonuna tıklayın.",
            "Analiz tamamlandı. HTML/XLSX raporunu açın veya sağdaki önerileri tek tıkla uygulayın.",
        ),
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
            "metadata": ("Envanter", "ZIP girişleri ve sayfa görünürlüğü (içerik açmaz)"),
            "structure": ("Yapı", "Formüller, bağımlılık grafı, statik VBA ve SQL envanteri"),
            "profile": ("Profil", "Sayısal kalite, Welford istatistikleri ve gizlilik eşikleri"),
            "architecture": ("Mimari", "Tablo keşfi, PK/FK/FD ilişkileri, SVG ve model planı"),
            "export": ("Veri İhracı", "Kayıpsız canonical SQLite ve analitik SQL projeksiyonu"),
        },
        "fmt_label": "Rapor Biçimi",
        "prof_label": "Kaynak Profili",
        "perm_visible_sst": "Görünür Ortak Metin İzni (gizli sayfa/sütun varken yalnızca görünür metni oku)",
        "perm_temp": "Geçici Ortak Metin İndeksi İzni (büyük metinlerde yerel SQLite taşması)",
        "perm_internal": "Kurum İçi Gerçek Adlar Onayı (sayfa ve sütun adlarını raporda göster)",
        "perm_emit_plan": "Onaylanabilir Model Planı Üret (model_plan.json)",
        "perm_export": "Ham Canonical Veri Yazma İzni (Veri ihracı için zorunlu onay)",
        "perm_analytical": "Sorgulanabilir Analitik SQL Üret (analytics/analytical.sqlite)",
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
        "ready_line": "Hazır: Tüm dosya, klasör ve kapsam izinleri onaylı.",
        "progress_idle": "Beklemede — salt okunur denetim için hazır.",
        "progress_run": "Salt okunur analiz ve SHA-256 doğrulama çalışıyor…",
        "card_results": "Sonuçlar ve Raporlar",
        "open_html": "HTML Raporu Aç",
        "open_xlsx": "XLSX Raporu Aç",
        "open_dir": "Klasörü Aç",
        "card_guidance": "Kapsamlı Öneriler ve Akıllı Yönlendirme",
        "empty_guidance": "Analiz tamamlandığında eyleme dönüştürülebilir öneriler ve tek tıkla çözüm adımları burada listelenir.",
    },
    "en": {
        "title": f"ExcelLens v{__version__} · Offline Workbook Audit",
        "subtitle": "Offline · Read-Only · Zero Code Execution",
        "guide_btn": "? Guide",
        "env_btn": "Check Env ✓",
        "close_guide": "✕ Close Guide",
        "guide_steps": ("1. Source & Consent", "2. Output Folder", "3. Mode & Approvals", "4. Results & Advice"),
        "guide_hints": (
            "Select a local .xlsx/.xlsm workbook (or click 'Sample' to generate one) and approve read-only access.",
            "Choose a direct local output folder (or create one with '+ New Folder') and approve write permission.",
            "Pick an analysis mode, review mode-specific consent toggles, and click 'Start Audit'.",
            "Audit complete. Open your HTML/XLSX reports or apply 1-click recommendations on the right.",
        ),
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
            "export": ("Export", "Lossless canonical SQLite and analytical SQL projection"),
        },
        "fmt_label": "Report Format",
        "prof_label": "Resource Profile",
        "perm_visible_sst": "Visible Shared Strings Scope (read only visible cells when hidden areas exist)",
        "perm_temp": "Temporary String Index Permission (bounded local SQLite spill)",
        "perm_internal": "Approve Internal Source Names (show sheet and column names in reports)",
        "perm_emit_plan": "Generate Approvable Model Plan (model_plan.json)",
        "perm_export": "Approve Raw Canonical Data Export (required for Export mode)",
        "perm_analytical": "Build Queryable Analytical SQL (analytics/analytical.sqlite)",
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
        "ready_line": "Ready: source, folder, and scope permissions approved.",
        "progress_idle": "Idle — ready for read-only audit.",
        "progress_run": "Running read-only audit and SHA-256 verification…",
        "card_results": "Results & Outputs",
        "open_html": "Open HTML Report",
        "open_xlsx": "Open XLSX Report",
        "open_dir": "Open Output Folder",
        "card_guidance": "Comprehensive Recommendations & Guided Fixes",
        "empty_guidance": "Actionable recommendations and 1-click fixes will appear here after running an audit.",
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
    analytical_sql: bool = True
    allow_formula_data: bool = False
    regions: list[str] = field(default_factory=list)
    plan_path: str = ""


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
    if state.mode in ("profile", "architecture", "export"):
        if state.allow_temp_data:
            argv.append("--allow-temp-data")
        if state.allow_visible_shared_strings:
            argv.append("--allow-visible-shared-strings")
    if state.mode in ("architecture", "export") and state.internal_names:
        argv.extend(["--report-policy", "internal", "--allow-internal-names"])
    if state.mode == "architecture" and state.emit_plan:
        argv.append("--emit-plan")
    if state.mode == "export":
        if state.allow_data_export:
            argv.append("--allow-data-export")
        if state.analytical_sql:
            argv.append("--analytical-sql")
        if state.allow_formula_data:
            argv.append("--allow-formula-data")
        for alias in state.regions:
            if REGION_ID.fullmatch(alias):
                argv.extend(["--region", alias])
        if state.plan_path:
            argv.extend(["--plan", state.plan_path])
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
    """Smoothly animated, dismissible 4-step visual guide banner."""

    FULL_HEIGHT = 96

    def __init__(self, parent, on_collapse, lang="tr"):
        super().__init__(parent, bg=PALETTE["navy2"], bd=0, highlightthickness=0)
        self.on_collapse = on_collapse
        self.before_widget = None
        self.lang = lang
        self._expanded = True
        self._height = self.FULL_HEIGHT
        self._target_height = self.FULL_HEIGHT
        self._step = 0
        self._anim_pos = 0.0
        self._pulse = 0.0
        self._tick_job = None

        self.canvas = tk.Canvas(
            self, height=self.FULL_HEIGHT, bg=PALETTE["navy2"],
            bd=0, highlightthickness=0,
        )
        self.canvas.pack(fill="both", expand=True)
        self.close_btn = tk.Button(
            self.canvas, text=UI_TEXT[lang]["close_guide"],
            command=self.collapse,
            bg="#21465c", fg="#ffffff", activebackground="#2b5a75", activeforeground="#ffffff",
            relief="flat", bd=0, padx=10, pady=3, font=("Segoe UI", 8, "bold"), cursor="hand2",
        )
        self.canvas.bind("<Configure>", lambda _e: self._draw())
        self._schedule_tick()

    def set_lang(self, lang):
        self.lang = lang
        self.close_btn.configure(text=UI_TEXT[lang]["close_guide"])
        self._draw()

    def set_step(self, step):
        self._step = max(0, min(3, step))
        self._draw()

    def collapse(self):
        self._expanded = False
        self._target_height = 0
        if self.on_collapse:
            self.on_collapse(False)

    def expand(self):
        self._expanded = True
        self._target_height = self.FULL_HEIGHT
        if not self.winfo_ismapped():
            if self.before_widget is not None:
                self.pack(fill="x", before=self.before_widget)
            else:
                self.pack(fill="x")
        if self.on_collapse:
            self.on_collapse(True)

    @property
    def is_expanded(self):
        return self._expanded

    def _schedule_tick(self):
        try:
            self._pulse = (self._pulse + 0.14) % (2 * math.pi)
            if abs(self._anim_pos - self._step) > 0.01:
                self._anim_pos += (self._step - self._anim_pos) * 0.24
            else:
                self._anim_pos = float(self._step)
            if abs(self._height - self._target_height) > 0.5:
                self._height += (self._target_height - self._height) * 0.28
                self.canvas.configure(height=max(0, int(round(self._height))))
            elif self._target_height == 0 and self._height != 0:
                self._height = 0
                self.canvas.configure(height=0)
                if self.winfo_ismapped():
                    self.pack_forget()
            elif self._target_height == self.FULL_HEIGHT and self._height != self.FULL_HEIGHT:
                self._height = self.FULL_HEIGHT
                self.canvas.configure(height=self.FULL_HEIGHT)
            if self._height > 8:
                self._draw()
            self._tick_job = self.after(24, self._schedule_tick)
        except tk.TclError:
            self._tick_job = None

    def destroy(self):
        if self._tick_job is not None:
            try:
                self.after_cancel(self._tick_job)
            except tk.TclError:
                pass
            self._tick_job = None
        super().destroy()

    def _draw(self):
        c = self.canvas
        w = max(560, c.winfo_width())
        c.delete("all")
        if self._height < 12:
            return
        labels = UI_TEXT[self.lang]["guide_steps"]
        hint = UI_TEXT[self.lang]["guide_hints"][self._step]
        pad_x = 56
        usable = max(320, w - 2 * pad_x - 120)
        xs = [pad_x + (usable * i / 3.0) for i in range(4)]
        cy = 28

        # Track line + animated progress fill
        c.create_line(xs[0], cy, xs[-1], cy, fill="#295268", width=4, capstyle="round")
        fill_x = xs[0] + (xs[-1] - xs[0]) * (self._anim_pos / 3.0)
        if fill_x > xs[0]:
            c.create_line(xs[0], cy, fill_x, cy, fill="#24a4b8", width=4, capstyle="round")

        pulse_r = 16 + 3.0 * (0.5 + 0.5 * math.sin(self._pulse))
        for idx, (x, title) in enumerate(zip(xs, labels)):
            done = idx < self._step
            active = idx == self._step
            if active:
                c.create_oval(x - pulse_r, cy - pulse_r, x + pulse_r, cy + pulse_r,
                              outline="#38c4d8", width=2)
            fill_col = "#1f99ad" if (done or active) else "#1b3f54"
            outline_col = "#7ce2f0" if active else ("#29b5ca" if done else "#386077")
            c.create_oval(x - 13, cy - 13, x + 13, cy + 13, fill=fill_col, outline=outline_col, width=2)
            c.create_text(x, cy, text="✓" if done else str(idx + 1), fill="#ffffff", font=("Segoe UI", 9, "bold"))
            c.create_text(x, cy + 23, text=title, fill="#ffffff" if active else "#bfd5e0",
                          font=("Segoe UI", 9, "bold" if active else "normal"))

        c.create_text(pad_x - 14, 75, anchor="w", text=hint, fill="#dcebf2", font=("Segoe UI", 9))
        c.create_window(w - 16, 18, anchor="ne", window=self.close_btn)


class AnimatedProgress(tk.Canvas):
    """Smooth indeterminate/completed progress bar on Canvas."""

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
            self._offset = (self._offset + 0.035) % 1.0
            self._draw()
            self._job = self.after(20, self._tick)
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
    """Modern offline ExcelLens GUI bound directly to the verified audit pipeline."""

    def __init__(self, root, initial_lang="tr"):
        self.root = root
        self.lang = initial_lang
        self.state = GuiState(lang=initial_lang)
        self._running = False
        self._last_result = None
        self._last_target = None
        self._last_error = None
        self._adv_open = False
        self._widgets = {}
        self._perm_checks = []

        self.root.title(UI_TEXT[self.lang]["title"])
        self.root.geometry("1120x740")
        self.root.minsize(920, 620)
        self.root.configure(bg=PALETTE["bg"])
        self._configure_styles()
        self._build_ui()
        self.refresh_ui()

    def _configure_styles(self):
        style = ttk.Style(self.root)
        if "clam" in style.theme_names():
            style.theme_use("clam")
        style.configure("TFrame", background=PALETTE["bg"])
        style.configure("Card.TFrame", background=PALETTE["surface"])

    def _build_ui(self):
        # Header
        hdr = tk.Frame(self.root, bg=PALETTE["navy"], padx=18, pady=12)
        hdr.pack(fill="x")
        left_hdr = tk.Frame(hdr, bg=PALETTE["navy"])
        left_hdr.pack(side="left", fill="x", expand=True)
        self.lbl_title = tk.Label(left_hdr, text=f"ExcelLens v{__version__}", bg=PALETTE["navy"],
                                  fg="#ffffff", font=("Segoe UI", 15, "bold"))
        self.lbl_title.pack(anchor="w")
        self.lbl_sub = tk.Label(left_hdr, text=UI_TEXT[self.lang]["subtitle"], bg=PALETTE["navy"],
                                fg="#b6d2de", font=("Segoe UI", 9))
        self.lbl_sub.pack(anchor="w")

        right_hdr = tk.Frame(hdr, bg=PALETTE["navy"])
        right_hdr.pack(side="right")
        self.btn_guide = self._hdr_btn(right_hdr, UI_TEXT[self.lang]["guide_btn"], self._toggle_guide)
        self.btn_guide.pack(side="left", padx=4)
        self.btn_env = self._hdr_btn(right_hdr, UI_TEXT[self.lang]["env_btn"], self._show_env_check)
        self.btn_env.pack(side="left", padx=4)
        self.btn_tr = self._hdr_btn(right_hdr, "TR", lambda: self.set_lang("tr"))
        self.btn_tr.pack(side="left", padx=(8, 2))
        self.btn_en = self._hdr_btn(right_hdr, "EN", lambda: self.set_lang("en"))
        self.btn_en.pack(side="left", padx=2)

        # Animated Guide Banner
        self.guide = AnimatedGuide(self.root, on_collapse=self._on_guide_toggle, lang=self.lang)
        self.guide.pack(fill="x")

        # Main 2-column body
        body = tk.Frame(self.root, bg=PALETTE["bg"], padx=16, pady=12)
        body.pack(fill="both", expand=True)
        self.guide.before_widget = body
        body.columnconfigure(0, weight=5)
        body.columnconfigure(1, weight=5)
        body.rowconfigure(0, weight=1)

        # Left scrollable canvas
        left_wrap = tk.Frame(body, bg=PALETTE["bg"])
        left_wrap.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        left_canvas = tk.Canvas(left_wrap, bg=PALETTE["bg"], bd=0, highlightthickness=0)
        left_scroll = ttk.Scrollbar(left_wrap, orient="vertical", command=left_canvas.yview)
        self.left_col = tk.Frame(left_canvas, bg=PALETTE["bg"])
        self.left_col.bind("<Configure>", lambda _e: left_canvas.configure(scrollregion=left_canvas.bbox("all")))
        left_win = left_canvas.create_window((0, 0), window=self.left_col, anchor="nw")
        left_canvas.bind("<Configure>", lambda e: left_canvas.itemconfigure(left_win, width=e.width))
        left_canvas.configure(yscrollcommand=left_scroll.set)
        left_canvas.pack(side="left", fill="both", expand=True)
        left_scroll.pack(side="right", fill="y")

        # Right pane
        self.right_col = tk.Frame(body, bg=PALETTE["bg"])
        self.right_col.grid(row=0, column=1, sticky="nsew", padx=(8, 0))
        self.right_col.rowconfigure(2, weight=1)
        self.right_col.columnconfigure(0, weight=1)

        self._build_left_cards()
        self._build_right_cards()

    def _hdr_btn(self, parent, text, cmd):
        return tk.Button(
            parent, text=text, command=cmd, bg="#1d4459", fg="#ffffff",
            activebackground="#275873", activeforeground="#ffffff",
            relief="flat", bd=0, padx=10, pady=5, font=("Segoe UI", 9, "bold"), cursor="hand2",
        )

    def _card(self, parent):
        return tk.Frame(
            parent, bg=PALETTE["surface"], highlightbackground=PALETTE["border"],
            highlightthickness=1, padx=14, pady=11,
        )

    def _build_left_cards(self):
        # Card 1: Source
        c1 = self._card(self.left_col)
        c1.pack(fill="x", pady=(0, 10))
        self.lbl_c1 = tk.Label(c1, bg=PALETTE["surface"], fg=PALETTE["navy"], font=("Segoe UI", 10, "bold"))
        self.lbl_c1.pack(anchor="w")
        r1 = tk.Frame(c1, bg=PALETTE["surface"], pady=6)
        r1.pack(fill="x")
        self.var_source = tk.StringVar()
        self.var_source.trace_add("write", lambda *_: self._on_source_edit())
        tk.Entry(r1, textvariable=self.var_source, bg="#f8fbfc", fg=PALETTE["ink"], relief="solid", bd=1,
                 font=("Segoe UI", 9)).pack(side="left", fill="x", expand=True, ipady=4)
        self.btn_pick_file = tk.Button(r1, command=self._browse_source, bg=PALETTE["navy2"], fg="#fff",
                                       relief="flat", padx=10, pady=4, font=("Segoe UI", 9, "bold"), cursor="hand2")
        self.btn_pick_file.pack(side="left", padx=(6, 0))
        self.btn_sample = tk.Button(r1, command=self._create_sample, bg="#e3edf2", fg=PALETTE["navy"],
                                    relief="flat", padx=9, pady=4, font=("Segoe UI", 9, "bold"), cursor="hand2")
        self.btn_sample.pack(side="left", padx=(5, 0))
        self.lbl_src_status = tk.Label(c1, bg=PALETTE["surface"], fg=PALETTE["muted"], font=("Segoe UI", 8))
        self.lbl_src_status.pack(anchor="w", pady=(0, 5))
        self.btn_src_consent = tk.Button(c1, command=self._toggle_source_consent, relief="flat", padx=12, pady=5,
                                         font=("Segoe UI", 9, "bold"), cursor="hand2")
        self.btn_src_consent.pack(anchor="w")

        # Card 2: Output
        c2 = self._card(self.left_col)
        c2.pack(fill="x", pady=(0, 10))
        self.lbl_c2 = tk.Label(c2, bg=PALETTE["surface"], fg=PALETTE["navy"], font=("Segoe UI", 10, "bold"))
        self.lbl_c2.pack(anchor="w")
        r2 = tk.Frame(c2, bg=PALETTE["surface"], pady=6)
        r2.pack(fill="x")
        self.var_output = tk.StringVar()
        self.var_output.trace_add("write", lambda *_: self._on_output_edit())
        tk.Entry(r2, textvariable=self.var_output, bg="#f8fbfc", fg=PALETTE["ink"], relief="solid", bd=1,
                 font=("Segoe UI", 9)).pack(side="left", fill="x", expand=True, ipady=4)
        self.btn_pick_out = tk.Button(r2, command=self._browse_output, bg=PALETTE["navy2"], fg="#fff",
                                      relief="flat", padx=10, pady=4, font=("Segoe UI", 9, "bold"), cursor="hand2")
        self.btn_pick_out.pack(side="left", padx=(6, 0))
        self.btn_new_dir = tk.Button(r2, command=self._create_output_subfolder, bg="#e3edf2", fg=PALETTE["navy"],
                                     relief="flat", padx=9, pady=4, font=("Segoe UI", 9, "bold"), cursor="hand2")
        self.btn_new_dir.pack(side="left", padx=(5, 0))
        self.lbl_out_status = tk.Label(c2, bg=PALETTE["surface"], fg=PALETTE["muted"], font=("Segoe UI", 8))
        self.lbl_out_status.pack(anchor="w", pady=(0, 5))
        self.btn_out_consent = tk.Button(c2, command=self._toggle_output_consent, relief="flat", padx=12, pady=5,
                                         font=("Segoe UI", 9, "bold"), cursor="hand2")
        self.btn_out_consent.pack(anchor="w")

        # Card 3: Mode & Dynamic Permissions
        c3 = self._card(self.left_col)
        c3.pack(fill="x", pady=(0, 10))
        self.lbl_c3 = tk.Label(c3, bg=PALETTE["surface"], fg=PALETTE["navy"], font=("Segoe UI", 10, "bold"))
        self.lbl_c3.pack(anchor="w")
        self.mode_bar = tk.Frame(c3, bg=PALETTE["surface"], pady=6)
        self.mode_bar.pack(fill="x")
        self.mode_buttons = {}
        for idx, m in enumerate(("metadata", "structure", "profile", "architecture", "export")):
            b = tk.Button(self.mode_bar, command=lambda mode=m: self.set_mode(mode),
                          relief="flat", padx=9, pady=5, font=("Segoe UI", 9, "bold"), cursor="hand2")
            b.grid(row=0, column=idx, padx=(0, 4), sticky="ew")
            self.mode_bar.columnconfigure(idx, weight=1)
            self.mode_buttons[m] = b
        self.lbl_mode_desc = tk.Label(c3, bg=PALETTE["teal_soft"], fg=PALETTE["navy"],
                                      padx=8, pady=5, anchor="w", font=("Segoe UI", 8))
        self.lbl_mode_desc.pack(fill="x", pady=(0, 8))

        opt_row = tk.Frame(c3, bg=PALETTE["surface"])
        opt_row.pack(fill="x", pady=(0, 6))
        self.var_fmt = tk.StringVar(value=self.state.fmt)
        self.var_prof = tk.StringVar(value=self.state.resource_profile)
        self.lbl_fmt = tk.Label(opt_row, bg=PALETTE["surface"], fg=PALETTE["muted"], font=("Segoe UI", 8, "bold"))
        self.lbl_fmt.pack(side="left")
        ttk.Combobox(opt_row, textvariable=self.var_fmt, values=("html", "xlsx", "both"),
                     state="readonly", width=8).pack(side="left", padx=(4, 14))
        self.lbl_prof = tk.Label(opt_row, bg=PALETTE["surface"], fg=PALETTE["muted"], font=("Segoe UI", 8, "bold"))
        self.lbl_prof.pack(side="left")
        ttk.Combobox(opt_row, textvariable=self.var_prof, values=("standard", "large"),
                     state="readonly", width=10).pack(side="left", padx=4)

        self.perm_frame = tk.Frame(c3, bg=PALETTE["surface"])
        self.perm_frame.pack(fill="x", pady=(4, 2))
        self.var_visible_sst = tk.BooleanVar(value=self.state.allow_visible_shared_strings)
        self.var_temp = tk.BooleanVar(value=self.state.allow_temp_data)
        self.var_internal = tk.BooleanVar(value=self.state.internal_names)
        self.var_emit_plan = tk.BooleanVar(value=self.state.emit_plan)
        self.var_export = tk.BooleanVar(value=self.state.allow_data_export)
        self.var_analytical = tk.BooleanVar(value=self.state.analytical_sql)
        self.var_formula = tk.BooleanVar(value=self.state.allow_formula_data)
        for v in (self.var_visible_sst, self.var_temp, self.var_internal, self.var_emit_plan,
                  self.var_export, self.var_analytical, self.var_formula):
            v.trace_add("write", lambda *_: self._sync_state_from_vars())

        # Advanced collapsible drawer
        self.btn_adv = tk.Button(c3, command=self._toggle_advanced, bg="#f4f8fa", fg=PALETTE["navy2"],
                                 anchor="w", relief="flat", padx=8, pady=4, font=("Segoe UI", 8, "bold"), cursor="hand2")
        self.btn_adv.pack(fill="x", pady=(6, 0))
        self.adv_frame = tk.Frame(c3, bg="#f8fbfc", padx=8, pady=6)
        adv_r1 = tk.Frame(self.adv_frame, bg="#f8fbfc")
        adv_r1.pack(fill="x", pady=2)
        self.btn_pick_regions = tk.Button(adv_r1, command=self._open_region_picker, bg="#e3edf2", fg=PALETTE["navy"],
                                          relief="flat", padx=8, pady=3, font=("Segoe UI", 8, "bold"), cursor="hand2")
        self.btn_pick_regions.pack(side="left")
        self.lbl_regions = tk.Label(adv_r1, bg="#f8fbfc", fg=PALETTE["muted"], font=("Segoe UI", 8))
        self.lbl_regions.pack(side="left", padx=8)
        adv_r2 = tk.Frame(self.adv_frame, bg="#f8fbfc")
        adv_r2.pack(fill="x", pady=(4, 0))
        self.var_plan = tk.StringVar()
        self.btn_pick_plan = tk.Button(adv_r2, command=self._browse_plan, bg="#e3edf2", fg=PALETTE["navy"],
                                       relief="flat", padx=8, pady=3, font=("Segoe UI", 8, "bold"), cursor="hand2")
        self.btn_pick_plan.pack(side="left")
        self.btn_review_plan = tk.Button(adv_r2, command=self._open_plan_reviewer, bg="#e3edf2", fg=PALETTE["navy"],
                                         relief="flat", padx=8, pady=3, font=("Segoe UI", 8, "bold"), cursor="hand2")
        self.btn_review_plan.pack(side="left", padx=(4, 0))
        self.btn_clear_plan = tk.Button(adv_r2, command=lambda: self._set_plan(""), bg="#f1e6e6", fg=PALETTE["err_fg"],
                                        relief="flat", padx=8, pady=3, font=("Segoe UI", 8, "bold"), cursor="hand2")
        self.btn_clear_plan.pack(side="left", padx=(4, 0))
        self.lbl_plan = tk.Label(self.adv_frame, bg="#f8fbfc", fg=PALETTE["muted"], font=("Segoe UI", 8))
        self.lbl_plan.pack(anchor="w", pady=(3, 0))

        # Run button + readiness line
        run_box = tk.Frame(self.left_col, bg=PALETTE["bg"], pady=2)
        run_box.pack(fill="x")
        self.btn_run = tk.Button(run_box, command=self._start_audit, bg=PALETTE["teal"], fg="#ffffff",
                                 activebackground=PALETTE["teal_dark"], activeforeground="#ffffff",
                                 relief="flat", padx=16, pady=10, font=("Segoe UI", 10, "bold"), cursor="hand2")
        self.btn_run.pack(fill="x")
        self.lbl_readiness = tk.Label(run_box, bg=PALETTE["bg"], fg=PALETTE["muted"],
                                      wraplength=470, justify="left", font=("Segoe UI", 8))
        self.lbl_readiness.pack(anchor="w", pady=(4, 0))

    def _build_right_cards(self):
        # Progress Card
        p_card = self._card(self.right_col)
        p_card.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        self.lbl_prog = tk.Label(p_card, bg=PALETTE["surface"], fg=PALETTE["navy"], font=("Segoe UI", 9, "bold"))
        self.lbl_prog.pack(anchor="w", pady=(0, 6))
        self.prog_bar = AnimatedProgress(p_card)
        self.prog_bar.pack(fill="x")
        self.lbl_cells = tk.Label(p_card, bg=PALETTE["surface"], fg=PALETTE["muted"], font=("Segoe UI", 8))
        self.lbl_cells.pack(anchor="w", pady=(5, 0))

        # Results Card
        r_card = self._card(self.right_col)
        r_card.grid(row=1, column=0, sticky="ew", pady=(0, 10))
        self.lbl_res_hdr = tk.Label(r_card, bg=PALETTE["surface"], fg=PALETTE["navy"], font=("Segoe UI", 10, "bold"))
        self.lbl_res_hdr.pack(anchor="w")
        self.lbl_res_summary = tk.Label(r_card, bg=PALETTE["surface"], fg=PALETTE["muted"], font=("Segoe UI", 9))
        self.lbl_res_summary.pack(anchor="w", pady=(2, 8))
        btn_row = tk.Frame(r_card, bg=PALETTE["surface"])
        btn_row.pack(fill="x")
        self.btn_open_html = tk.Button(btn_row, command=lambda: self._open_output("report.html"),
                                       bg=PALETTE["teal"], fg="#fff", relief="flat", padx=10, pady=5,
                                       font=("Segoe UI", 8, "bold"), state="disabled", cursor="hand2")
        self.btn_open_html.pack(side="left", padx=(0, 5))
        self.btn_open_xlsx = tk.Button(btn_row, command=lambda: self._open_output("report.xlsx"),
                                       bg=PALETTE["navy2"], fg="#fff", relief="flat", padx=10, pady=5,
                                       font=("Segoe UI", 8, "bold"), state="disabled", cursor="hand2")
        self.btn_open_xlsx.pack(side="left", padx=(0, 5))
        self.btn_open_dir = tk.Button(btn_row, command=lambda: self._open_output(""),
                                      bg="#e3edf2", fg=PALETTE["navy"], relief="flat", padx=10, pady=5,
                                      font=("Segoe UI", 8, "bold"), state="disabled", cursor="hand2")
        self.btn_open_dir.pack(side="left")

        # Guidance & Recommendations Feed
        g_card = self._card(self.right_col)
        g_card.grid(row=2, column=0, sticky="nsew")
        self.lbl_guid_hdr = tk.Label(g_card, bg=PALETTE["surface"], fg=PALETTE["navy"], font=("Segoe UI", 10, "bold"))
        self.lbl_guid_hdr.pack(anchor="w", pady=(0, 6))
        g_wrap = tk.Frame(g_card, bg=PALETTE["surface"])
        g_wrap.pack(fill="both", expand=True)
        self.g_canvas = tk.Canvas(g_wrap, bg=PALETTE["surface"], bd=0, highlightthickness=0)
        g_scroll = ttk.Scrollbar(g_wrap, orient="vertical", command=self.g_canvas.yview)
        self.g_feed = tk.Frame(self.g_canvas, bg=PALETTE["surface"])
        self.g_feed.bind("<Configure>", lambda _e: self.g_canvas.configure(scrollregion=self.g_canvas.bbox("all")))
        g_win = self.g_canvas.create_window((0, 0), window=self.g_feed, anchor="nw")
        self.g_canvas.bind("<Configure>", lambda e: self.g_canvas.itemconfigure(g_win, width=e.width))
        self.g_canvas.configure(yscrollcommand=g_scroll.set)
        self.g_canvas.pack(side="left", fill="both", expand=True)
        g_scroll.pack(side="right", fill="y")

    def _toggle_guide(self):
        if self.guide.is_expanded:
            self.guide.collapse()
        else:
            self.guide.expand()

    def _on_guide_toggle(self, expanded):
        self.btn_guide.configure(bg="#275873" if expanded else "#1d4459")

    def set_lang(self, lang):
        self.lang = lang
        self.state.lang = lang
        self.guide.set_lang(lang)
        self.refresh_ui()

    def set_mode(self, mode):
        self.state.mode = mode
        self.refresh_ui()

    def _sync_state_from_vars(self):
        self.state.fmt = self.var_fmt.get()
        self.state.resource_profile = self.var_prof.get()
        self.state.allow_visible_shared_strings = self.var_visible_sst.get()
        self.state.allow_temp_data = self.var_temp.get()
        self.state.internal_names = self.var_internal.get()
        self.state.emit_plan = self.var_emit_plan.get()
        self.state.allow_data_export = self.var_export.get()
        self.state.analytical_sql = self.var_analytical.get()
        self.state.allow_formula_data = self.var_formula.get()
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
            parent=self.root,
            title=UI_TEXT[self.lang]["pick_file"],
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
        name = simpledialog.askstring(
            "ExcelLens",
            "Yeni alt klasör adı:" if self.lang == "tr" else "New subfolder name:",
            parent=self.root,
        )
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
        chosen = filedialog.askopenfilename(
            parent=self.root,
            filetypes=[("Model Plan JSON", "*.json")],
        )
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
            items.append((self.var_formula, t["perm_formula"], False))
        for var, label, highlight in items:
            bg = PALETTE["warn_bg"] if highlight and not var.get() else PALETTE["surface"]
            fg = PALETTE["warn_fg"] if highlight and not var.get() else PALETTE["ink"]
            tk.Checkbutton(
                self.perm_frame, text=label, variable=var, bg=bg, fg=fg,
                activebackground=bg, selectcolor="#ffffff", anchor="w",
                wraplength=435, justify="left", font=("Segoe UI", 8, "bold" if highlight else "normal"),
            ).pack(fill="x", pady=1)

    def _update_readiness(self):
        t = UI_TEXT[self.lang]
        missing = missing_requirements(self.state, self.lang)
        if not missing:
            self.lbl_readiness.configure(text=t["ready_line"], fg=PALETTE["ok_fg"])
            self.btn_run.configure(state="normal" if not self._running else "disabled",
                                   bg=PALETTE["teal"] if not self._running else "#7eaeb6")
        else:
            prefix = "Eksik onay/adım: " if self.lang == "tr" else "Missing step/consent: "
            self.lbl_readiness.configure(text=prefix + " · ".join(missing), fg=PALETTE["warn_fg"])
            self.btn_run.configure(state="disabled" if self._running else "normal",
                                   bg=PALETTE["teal"] if not self._running else "#7eaeb6")

        # Update guide step dynamically
        ok_src, _, _ = validate_source_file(self.state.source, self.lang)
        ok_out, _, _ = validate_output_dir(self.state.output, self.lang)
        if not (ok_src and self.state.source_confirmed):
            self.guide.set_step(0)
        elif not (ok_out and self.state.output_confirmed):
            self.guide.set_step(1)
        elif self._last_result is None and self._last_error is None:
            self.guide.set_step(2)
        else:
            self.guide.set_step(3)

    def refresh_ui(self):
        t = UI_TEXT[self.lang]
        self.root.title(t["title"])
        self.lbl_sub.configure(text=t["subtitle"])
        self.btn_guide.configure(text=t["guide_btn"])
        self.btn_env.configure(text=t["env_btn"])
        self.btn_tr.configure(bg=PALETTE["teal"] if self.lang == "tr" else "#1d4459")
        self.btn_en.configure(bg=PALETTE["teal"] if self.lang == "en" else "#1d4459")

        self.lbl_c1.configure(text=t["card_source"])
        self.btn_pick_file.configure(text=t["pick_file"])
        self.btn_sample.configure(text=t["make_sample"])
        ok_src, src_msg, _ = validate_source_file(self.state.source, self.lang)
        self.lbl_src_status.configure(text=src_msg, fg=PALETTE["ok_fg"] if ok_src else PALETTE["muted"])
        if self.state.source_confirmed and ok_src:
            self.btn_src_consent.configure(text=t["approved_source"], bg=PALETTE["ok_bg"], fg=PALETTE["ok_fg"])
        else:
            self.btn_src_consent.configure(text=t["approve_source"], bg="#e9f1f4", fg=PALETTE["navy"])

        self.lbl_c2.configure(text=t["card_output"])
        self.btn_pick_out.configure(text=t["pick_folder"])
        self.btn_new_dir.configure(text=t["new_folder"])
        ok_out, out_msg, _ = validate_output_dir(self.state.output, self.lang)
        self.lbl_out_status.configure(text=out_msg, fg=PALETTE["ok_fg"] if ok_out else PALETTE["muted"])
        if self.state.output_confirmed and ok_out:
            self.btn_out_consent.configure(text=t["approved_output"], bg=PALETTE["ok_bg"], fg=PALETTE["ok_fg"])
        else:
            self.btn_out_consent.configure(text=t["approve_output"], bg="#e9f1f4", fg=PALETTE["navy"])

        self.lbl_c3.configure(text=t["card_mode"])
        for m, btn in self.mode_buttons.items():
            active = m == self.state.mode
            btn.configure(
                text=t["modes"][m][0],
                bg=PALETTE["teal"] if active else "#e9f1f4",
                fg="#ffffff" if active else PALETTE["navy"],
            )
        self.lbl_mode_desc.configure(text=t["modes"][self.state.mode][1])
        self.lbl_fmt.configure(text=t["fmt_label"])
        self.lbl_prof.configure(text=t["prof_label"])
        self._rebuild_perm_panel()

        self.btn_adv.configure(text=t["adv_toggle_open"] if self._adv_open else t["adv_toggle_closed"])
        self.btn_pick_regions.configure(text=t["pick_regions"])
        self.lbl_regions.configure(text=", ".join(self.state.regions) if self.state.regions else t["all_clean_regions"])
        self.btn_pick_plan.configure(text=t["pick_plan"])
        self.btn_review_plan.configure(text=t["review_plan"])
        self.btn_clear_plan.configure(text=t["clear_plan"])
        self.lbl_plan.configure(text=Path(self.state.plan_path).name if self.state.plan_path else "—")

        self.btn_run.configure(text=t["running_btn"] if self._running else t["run_btn"])
        if not self._running and self._last_result is None and self._last_error is None:
            self.lbl_prog.configure(text=t["progress_idle"])
        self.lbl_res_hdr.configure(text=t["card_results"])
        self.btn_open_html.configure(text=t["open_html"])
        self.btn_open_xlsx.configure(text=t["open_xlsx"])
        self.btn_open_dir.configure(text=t["open_dir"])
        self.lbl_guid_hdr.configure(text=t["card_guidance"])
        self._update_readiness()
        self._render_guidance()

    def _start_audit(self):
        if self._running:
            return
        self._sync_state_from_vars()
        missing = missing_requirements(self.state, self.lang)
        if missing:
            messagebox.showinfo("ExcelLens", "\n• ".join([""] + missing).strip(), parent=self.root)
            return
        self._running = True
        self._last_error = None
        self._last_result = None
        self._last_target = None
        self.prog_bar.start()
        self.lbl_prog.configure(text=UI_TEXT[self.lang]["progress_run"])
        self.lbl_cells.configure(text="")
        self.btn_open_html.configure(state="disabled")
        self.btn_open_xlsx.configure(state="disabled")
        self.btn_open_dir.configure(state="disabled")
        self.refresh_ui()
        argv = build_gui_argv(self.state)

        def worker():
            from main import run_audit_for_gui
            t0 = time.perf_counter()

            def on_progress(cells):
                txt = f"Fiziksel hücre: {cells:,}" if self.lang == "tr" else f"Physical cells: {cells:,}"
                try:
                    self.root.after(0, lambda t=txt: self.lbl_cells.configure(text=t))
                except tk.TclError:
                    pass

            status, result, target, error = run_audit_for_gui(argv, progress_hook=on_progress)
            dt = time.perf_counter() - t0
            try:
                self.root.after(0, lambda: self._on_audit_done(status, result, target, error, dt))
            except tk.TclError:
                pass

        threading.Thread(target=worker, daemon=True).start()

    def _on_audit_done(self, status, result, target, error, elapsed):
        self._running = False
        self._last_result = result
        self._last_target = target
        self._last_error = error
        tr = self.lang == "tr"
        if error is not None:
            self.prog_bar.finish("err")
            self.lbl_prog.configure(text=(f"Durduruldu ({elapsed:.2f}s)" if tr else f"Halted ({elapsed:.2f}s)"))
            self.lbl_res_summary.configure(text=f"Exit {status}: {error.code}", fg=PALETTE["err_fg"])
        else:
            kind = "partial" if result.partial else "ok"
            self.prog_bar.finish(kind)
            self.lbl_prog.configure(text=(f"Tamamlandı ({elapsed:.2f}s)" if tr else f"Completed ({elapsed:.2f}s)"))
            status_txt = ("Kısmi Sonuç ⚠" if result.partial else "Tamamlandı ✓") if tr else (
                "Partial Result ⚠" if result.partial else "Completed ✓"
            )
            self.lbl_res_summary.configure(
                text=f"{status_txt} · {target.name}",
                fg=PALETTE["warn_fg"] if result.partial else PALETTE["ok_fg"],
            )
            if (target / "report.html").is_file():
                self.btn_open_html.configure(state="normal")
            if (target / "report.xlsx").is_file():
                self.btn_open_xlsx.configure(state="normal")
            self.btn_open_dir.configure(state="normal")
            plan_file = target / "model_plan.json"
            if plan_file.is_file() and not self.state.plan_path:
                self.state.plan_path = str(plan_file)
        self.refresh_ui()

    def _render_guidance(self):
        for child in self.g_feed.winfo_children():
            child.destroy()
        if self._last_error is not None:
            rem = remediate_error(self._last_error.code, getattr(self._last_error, "details", ()), self.lang)
            card = tk.Frame(self.g_feed, bg=PALETTE["err_bg"], highlightbackground="#e6b0aa",
                            highlightthickness=1, padx=10, pady=8)
            card.pack(fill="x", pady=4)
            tk.Label(card, text=rem["title"], bg=PALETTE["err_bg"], fg=PALETTE["err_fg"],
                     font=("Segoe UI", 9, "bold"), wraplength=430, justify="left").pack(anchor="w")
            tk.Label(card, text=rem["explanation"], bg=PALETTE["err_bg"], fg=PALETTE["ink"],
                     font=("Segoe UI", 8), wraplength=430, justify="left").pack(anchor="w", pady=(2, 4))
            for step in rem["steps"]:
                tk.Label(card, text="• " + step, bg=PALETTE["err_bg"], fg=PALETTE["ink"],
                         font=("Segoe UI", 8), wraplength=430, justify="left").pack(anchor="w")
            for act in rem["actions"]:
                tk.Button(card, text=act["label"], command=lambda aid=act["id"]: self.apply_action(aid),
                          bg=PALETTE["teal"], fg="#fff", relief="flat", padx=10, pady=4,
                          font=("Segoe UI", 8, "bold"), cursor="hand2").pack(anchor="w", pady=(6, 0))
            return

        if self._last_result is None:
            tk.Label(self.g_feed, text=UI_TEXT[self.lang]["empty_guidance"], bg=PALETTE["surface"],
                     fg=PALETTE["muted"], wraplength=430, justify="left", font=("Segoe UI", 9)).pack(anchor="w", pady=8)
            return

        recs = build_recommendations(self._last_result, self.lang)
        bg_map = {"high": PALETTE["err_bg"], "ready": PALETTE["ok_bg"], "medium": PALETTE["warn_bg"], "info": "#f4f8fa"}
        fg_map = {"high": PALETTE["err_fg"], "ready": PALETTE["ok_fg"], "medium": PALETTE["warn_fg"], "info": PALETTE["navy"]}
        for rec in recs:
            bg = bg_map.get(rec["priority"], "#f4f8fa")
            fg = fg_map.get(rec["priority"], PALETTE["navy"])
            card = tk.Frame(self.g_feed, bg=bg, highlightbackground=PALETTE["border"],
                            highlightthickness=1, padx=10, pady=8)
            card.pack(fill="x", pady=4)
            tk.Label(card, text=f"{rec['category']} · {rec['title']}", bg=bg, fg=fg,
                     font=("Segoe UI", 9, "bold"), wraplength=430, justify="left").pack(anchor="w")
            tk.Label(card, text=rec["detail"], bg=bg, fg=PALETTE["ink"],
                     font=("Segoe UI", 8), wraplength=430, justify="left").pack(anchor="w", pady=(2, 2))
            tk.Label(card, text=rec["next_step"], bg=bg, fg=PALETTE["muted"],
                     font=("Segoe UI", 8, "italic"), wraplength=430, justify="left").pack(anchor="w")
            if rec.get("action_id"):
                btn_lbl = self._action_label(rec["action_id"])
                tk.Button(card, text=btn_lbl, command=lambda aid=rec["action_id"]: self.apply_action(aid),
                          bg=PALETTE["navy2"], fg="#fff", relief="flat", padx=10, pady=4,
                          font=("Segoe UI", 8, "bold"), cursor="hand2").pack(anchor="w", pady=(5, 0))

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
        """Apply a 1-click guidance/remediation action safely."""
        if action_id == "enable_visible_shared_strings":
            self.var_visible_sst.set(True)
            self.state.allow_visible_shared_strings = True
            if self.state.mode in ("metadata", "structure"):
                self.state.mode = "architecture"
        elif action_id == "enable_formula_data":
            self.var_formula.set(True)
            self.state.allow_formula_data = True
        elif action_id == "enable_data_export":
            self.var_export.set(True)
            self.state.allow_data_export = True
        elif action_id == "enable_internal_names":
            self.var_internal.set(True)
            self.state.internal_names = True
        elif action_id == "switch_large_profile":
            self.var_prof.set("large")
            self.state.resource_profile = "large"
        elif action_id == "switch_architecture":
            self.state.mode = "architecture"
        elif action_id == "prepare_clean_export":
            self.state.mode = "export"
            self.var_export.set(True)
            self.var_analytical.set(True)
            self.state.allow_data_export = True
            self.state.analytical_sql = True
            if self._last_result and self._last_result.regions:
                clean = [r for r in self._last_result.regions if r.resolved and r.rows and "uninterpreted_value" not in r.flags]
                self.state.regions = [r.alias for r in clean]
                if any(r.formula_count for r in clean):
                    self.var_formula.set(True)
                    self.state.allow_formula_data = True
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
        info = check(out)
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
                state_lbl = ("Temiz" if r.resolved else f"Engelli: {','.join(sorted(r.flags))}") if self.lang == "tr" else (
                    "Clean" if r.resolved else f"Blocked: {','.join(sorted(r.flags))}"
                )
                tk.Checkbutton(dlg, text=f"{r.alias} · {r.rows} satır · {state_lbl}",
                               variable=v, anchor="w").pack(fill="x", padx=12, pady=2)
                vars_by_alias[r.alias] = v
        tk.Label(dlg, text="Ek / manuel bölgeler (virgülle, ör. S001/T001):" if self.lang == "tr"
                 else "Manual region aliases (comma-separated):").pack(anchor="w", padx=12, pady=(8, 2))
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
                  bg=PALETTE["teal"], fg="#fff", relief="flat", padx=12, pady=5).pack(pady=12)

    def _open_plan_reviewer(self):
        plan_src = self.state.plan_path
        if not plan_src and self._last_target and (self._last_target / "model_plan.json").is_file():
            plan_src = str(self._last_target / "model_plan.json")
        if not plan_src or not Path(plan_src).is_file():
            messagebox.showinfo(
                "ExcelLens",
                "Önce Mimari (Model Planı Üret) çalıştırın veya bir model_plan.json seçin." if self.lang == "tr"
                else "Run Architecture (with Model Plan) first or browse a model_plan.json file.",
                parent=self.root,
            )
            return
        data = json.loads(Path(plan_src).read_text(encoding="utf-8"))
        ops = data.get("operations", [])
        dlg = tk.Toplevel(self.root)
        dlg.title("Model Planı İnceleyici" if self.lang == "tr" else "Model Plan Reviewer")
        dlg.geometry("560x420")
        dlg.transient(self.root)
        dlg.grab_set()
        checks = []
        for idx, op in enumerate(ops):
            v = tk.BooleanVar(value=bool(op.get("approved")))
            lbl = f"[{op['op']}] {' -> '.join(op['regions'])} · {' '.join(op.get('columns', [])) or '—'} ({op.get('evidence', '')})"
            tk.Checkbutton(dlg, text=lbl, variable=v, anchor="w", wraplength=520, justify="left").pack(
                fill="x", padx=12, pady=2
            )
            checks.append((idx, v))

        def approve():
            selected = [idx for idx, v in checks if v.get()]
            out_dir = Path(self.state.output) if self.state.output and Path(self.state.output).is_dir() else Path(plan_src).parent
            dst = out_dir / "approved_model_plan.json"
            try:
                save_approved_plan(plan_src, dst, selected)
            except AuditError as exc:
                rem = remediate_error(exc.code, exc.details, self.lang)
                messagebox.showwarning("ExcelLens", rem["explanation"], parent=dlg)
                return
            self._set_plan(str(dst))
            dlg.destroy()

        tk.Button(dlg, text="Seçilen İşlemleri Onayla ve Kaydet" if self.lang == "tr" else "Approve & Save Plan",
                  command=approve, bg=PALETTE["teal"], fg="#fff", relief="flat", padx=14, pady=6).pack(pady=12)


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
