"""Interactive Dependency Workspace: Workbook Map, Formula Lineage, External Links, Dependency Matrix."""
from __future__ import annotations

from .extract_dialog import save_picture, suggested_path

from collections import defaultdict
import math
from pathlib import Path
import re

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QFontMetrics,
    QImage,
    QPainter,
    QPainterPath,
    QPen,
    QPolygonF,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGraphicsItem,
    QGraphicsPathItem,
    QGraphicsPolygonItem,
    QGraphicsRectItem,
    QGraphicsScene,
    QGraphicsTextItem,
    QGraphicsView,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QSplitter,
    QTableView,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)
from PySide6.QtGui import QAction, QActionGroup

from ..i18n import fmt_int, localize_coverage, localize_edge_kind, tr
from .icons import make_icon
from ..intelligence import build_cell_lineage, compute_reachability, find_dependency_paths, render_graph_to_svg
from ..models import (
    DependencyEdge,
    ExternalLinkItem,
    LineageGraph,
    LineageNode,
    SheetSummary,
    WorkbookIntelligence,
    WorkbookOverview,
)
from .theme import PALETTES

_SAMPLE_COORD_RE = re.compile(r"^(.+?)!([A-Z]{1,3}[1-9]\d*)")
_CELL_COORD_RE = re.compile(r"^([A-Z]{1,3})([1-9]\d*)$")


def _parse_coord(coord_str: str) -> tuple[int, int] | None:
    m = _CELL_COORD_RE.match(coord_str.strip().upper())
    if not m:
        return None
    col_str, row_str = m.groups()
    col = 0
    for ch in col_str:
        col = col * 26 + (ord(ch) - 64)
    return int(row_str), col


class ZoomableGraphView(QGraphicsView):
    """Smooth zoomable and pannable QGraphicsView with viewport caching & spatial BSP culling."""

    def __init__(self, scene: QGraphicsScene, parent: QWidget | None = None) -> None:
        super().__init__(scene, parent)
        scene.setItemIndexMethod(QGraphicsScene.ItemIndexMethod.BspTreeIndex)
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)
        self.setViewportUpdateMode(QGraphicsView.ViewportUpdateMode.SmartViewportUpdate)
        self.setOptimizationFlag(QGraphicsView.OptimizationFlag.DontAdjustForAntialiasing, True)
        self.setCacheMode(QGraphicsView.CacheModeFlag.CacheBackground)
        self._zoom_factor = 1.0

    def wheelEvent(self, event: QWheelEvent) -> None:
        delta = event.angleDelta().y()
        if delta == 0:
            super().wheelEvent(event)
            return
        factor = 1.15 if delta > 0 else 1.0 / 1.15
        next_zoom = self._zoom_factor * factor
        if 0.2 <= next_zoom <= 4.0:
            self._zoom_factor = next_zoom
            self.scale(factor, factor)

    def zoom_in(self) -> None:
        if self._zoom_factor * 1.2 <= 4.0:
            self._zoom_factor *= 1.2
            self.scale(1.2, 1.2)

    def zoom_out(self) -> None:
        if self._zoom_factor / 1.2 >= 0.2:
            self._zoom_factor /= 1.2
            self.scale(1.0 / 1.2, 1.0 / 1.2)

    def fit_graph(self) -> None:
        rect = self.scene().itemsBoundingRect()
        if rect.isValid() and not rect.isEmpty():
            self.fitInView(rect.adjusted(-24, -24, 24, 24), Qt.AspectRatioMode.KeepAspectRatio)
            t = self.transform()
            self._zoom_factor = max(0.2, min(4.0, t.m11()))

    def reset_zoom(self) -> None:
        self.resetTransform()
        self._zoom_factor = 1.0


class _InteractiveNodeItem(QGraphicsRectItem):
    """Clickable rounded node card in QGraphicsScene with LOD simplification."""

    def __init__(self, rect: QRectF, node_key: str, on_click, parent: QGraphicsItem | None = None) -> None:
        super().__init__(rect, parent)
        self.node_key = node_key
        self._on_click = on_click
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAcceptedMouseButtons(Qt.MouseButton.LeftButton)
        self.setCacheMode(QGraphicsItem.CacheMode.DeviceCoordinateCache)

    def paint(self, painter: QPainter, option, widget=None) -> None:
        painter.setPen(self.pen())
        painter.setBrush(self.brush())
        lod = option.levelOfDetailFromTransform(painter.worldTransform()) if option is not None else 1.0
        if lod < 0.35:
            painter.drawRect(self.rect())
        else:
            painter.drawRoundedRect(self.rect(), 8, 8)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._on_click:
            self._on_click(self.node_key)
            event.accept()
            return
        super().mousePressEvent(event)


class _InteractiveEdgeItem(QGraphicsPathItem):
    """Clickable directed edge path."""

    def __init__(self, path: QPainterPath, edge_idx: int, on_click, parent: QGraphicsItem | None = None) -> None:
        super().__init__(path, parent)
        self.edge_idx = edge_idx
        self._on_click = on_click
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAcceptedMouseButtons(Qt.MouseButton.LeftButton)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._on_click:
            self._on_click(self.edge_idx)
            event.accept()
            return
        super().mousePressEvent(event)


def _node_palette_colors(pal: dict[str, str], role_or_kind: str) -> tuple[QColor, QColor]:
    mapping = {
        "raw_data": ("node_data_bg", "node_data_fg"),
        "parameter_table": ("node_param_bg", "node_param_fg"),
        "calculation": ("node_calc_bg", "node_calc_fg"),
        "summary_dashboard": ("node_summary_bg", "node_summary_fg"),
        "pivot_report": ("node_pivot_bg", "node_pivot_fg"),
        "documentation": ("node_doc_bg", "node_doc_fg"),
        "general": ("node_general_bg", "node_general_fg"),
        "empty": ("node_doc_bg", "node_doc_fg"),
        "external": ("node_external_bg", "node_external_fg"),
        "restricted": ("node_restricted_bg", "node_restricted_fg"),
        "unresolved": ("node_external_bg", "node_external_fg"),
        "focus": ("accent_soft", "accent"),
        "input_cell": ("node_data_bg", "node_data_fg"),
        "formula_cell": ("node_calc_bg", "node_calc_fg"),
        "range": ("node_param_bg", "node_param_fg"),
        "named_range": ("node_pivot_bg", "node_pivot_fg"),
        "structured_table": ("node_summary_bg", "node_summary_fg"),
    }
    bg_k, fg_k = mapping.get(role_or_kind, ("node_general_bg", "node_general_fg"))
    return QColor(pal.get(bg_k, pal["surface_alt"])), QColor(pal.get(fg_k, pal["border"]))


def _draw_arrowhead(
    scene: QGraphicsScene,
    tip: QPointF,
    prev_pt: QPointF,
    color: QColor,
    size: float = 8.5,
    z_value: float = 1.0,
) -> None:
    dx = tip.x() - prev_pt.x()
    dy = tip.y() - prev_pt.y()
    length = math.hypot(dx, dy)
    if length < 1e-4:
        return
    ux, uy = dx / length, dy / length
    px, py = -uy, ux
    p1 = tip
    p2 = QPointF(tip.x() - ux * size + px * (size * 0.45), tip.y() - uy * size + py * (size * 0.45))
    p3 = QPointF(tip.x() - ux * size - px * (size * 0.45), tip.y() - uy * size - py * (size * 0.45))
    poly = QGraphicsPolygonItem(QPolygonF([p1, p2, p3]))
    poly.setBrush(QBrush(color))
    poly.setPen(QPen(Qt.PenStyle.NoPen))
    poly.setZValue(z_value)
    scene.addItem(poly)


class _DependencyMapTableModel(QAbstractTableModel):
    """Virtualized table model for Workbook Map directed dependency edges."""

    def __init__(self, lang: str = "en", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._lang = lang
        self._edges: tuple[DependencyEdge, ...] = ()

    def set_lang(self, lang: str) -> None:
        self._lang = lang
        self.headerDataChanged.emit(Qt.Orientation.Horizontal, 0, 5)
        if self._edges:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self._edges) - 1, 5))

    def set_edges(self, edges: list[DependencyEdge] | tuple[DependencyEdge, ...]) -> None:
        self.beginResetModel()
        self._edges = tuple(edges)
        self.endResetModel()

    def clear(self) -> None:
        if not self._edges:
            return
        self.beginResetModel()
        self._edges = ()
        self.endResetModel()

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._edges)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else 6

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if role != Qt.ItemDataRole.DisplayRole:
            return None
        if orientation == Qt.Orientation.Vertical:
            return str(section + 1)
        keys = ("dep_source", "dep_target", "dep_kind", "dep_count", "dep_status", "dep_samples")
        return tr(self._lang, keys[section]) if 0 <= section < len(keys) else ""

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid() or role != Qt.ItemDataRole.DisplayRole:
            return None
        r, c = index.row(), index.column()
        if not (0 <= r < len(self._edges)):
            return None
        e = self._edges[r]
        if c == 0:
            return e.source_sheet
        if c == 1:
            return e.target_sheet
        if c == 2:
            return localize_edge_kind(self._lang, e.edge_kind)
        if c == 3:
            return fmt_int(self._lang, e.ref_count)
        if c == 4:
            st_txt = localize_coverage(self._lang, e.resolution_status) if e.resolution_status in ("exact", "partial", "restricted") else (
                "Çözüldü" if (self._lang == "tr" and e.resolution_status == "resolved") else e.resolution_status
            )
            return st_txt.replace("_", " ")
        if c == 5:
            return " | ".join(e.sample_refs[:3])
        return None


class _ExternalLinksTableModel(QAbstractTableModel):
    """Virtualized table model for static external workbook/query links."""

    def __init__(self, lang: str = "en", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._lang = lang
        self._links: tuple[ExternalLinkItem, ...] = ()

    def set_lang(self, lang: str) -> None:
        self._lang = lang
        self.headerDataChanged.emit(Qt.Orientation.Horizontal, 0, 6)

    def set_links(self, links: list[ExternalLinkItem] | tuple[ExternalLinkItem, ...]) -> None:
        self.beginResetModel()
        self._links = tuple(links)
        self.endResetModel()

    def clear(self) -> None:
        if not self._links:
            return
        self.beginResetModel()
        self._links = ()
        self.endResetModel()

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._links)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else 7

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if role != Qt.ItemDataRole.DisplayRole:
            return None
        if orientation == Qt.Orientation.Vertical:
            return str(section + 1)
        lang = self._lang
        headers = (
            "External Identity" if lang != "tr" else "Dış Kimlik",
            "Type" if lang != "tr" else "Tür",
            "Referring Sheet" if lang != "tr" else "Referans Veren Sayfa",
            tr(lang, "dep_count"),
            tr(lang, "dep_status"),
            "Masked Target" if lang != "tr" else "Maskelenmiş Hedef",
            tr(lang, "dep_samples"),
        )
        return headers[section] if 0 <= section < len(headers) else ""

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid() or role != Qt.ItemDataRole.DisplayRole:
            return None
        r, c = index.row(), index.column()
        if not (0 <= r < len(self._links)):
            return None
        item = self._links[r]
        if c == 0:
            return item.workbook_identity
        if c == 1:
            return item.link_type
        if c == 2:
            return item.referring_sheet
        if c == 3:
            return f"{item.ref_count:,}"
        if c == 4:
            return item.resolution_status.replace("_", " ")
        if c == 5:
            return item.masked_target
        if c == 6:
            return ", ".join(item.sample_coords) or item.detail
        return None


class DependencyMatrixModel(QAbstractTableModel):
    """Virtualized sparse Precedent (row) x Dependent (col) matrix model."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._sheets: list[SheetSummary] = []
        self._visible_indices: list[int] = []
        self._counts: dict[tuple[str, str], int] = {}
        self._samples: dict[tuple[str, str], tuple[str, ...]] = {}
        self._max_count: int = 1
        self._theme = "light"

    def set_theme(self, theme: str) -> None:
        self._theme = theme
        self.layoutChanged.emit()

    def set_data_source(
        self,
        overview: WorkbookOverview | None,
        edges: list[DependencyEdge],
        filter_text: str = "",
    ) -> None:
        self.beginResetModel()
        self._sheets = list(overview.sheets) if overview else []
        self._counts.clear()
        self._samples.clear()
        internal_kinds = {"cross_sheet", "named_range", "structured_table"}
        for e in edges:
            if e.edge_kind not in internal_kinds:
                continue
            key = (e.source_sheet, e.target_sheet)
            self._counts[key] = self._counts.get(key, 0) + e.ref_count
            if key not in self._samples and e.sample_refs:
                self._samples[key] = e.sample_refs
        self._max_count = max(self._counts.values(), default=1) or 1
        self._apply_filter_internal(filter_text)
        self.endResetModel()

    def apply_filter(self, filter_text: str) -> None:
        self.beginResetModel()
        self._apply_filter_internal(filter_text)
        self.endResetModel()

    def _apply_filter_internal(self, filter_text: str) -> None:
        term = filter_text.strip().casefold()
        if not term:
            self._visible_indices = list(range(len(self._sheets)))
        else:
            self._visible_indices = [
                i for i, sh in enumerate(self._sheets)
                if term in sh.name.casefold()
            ]

    def sheet_at(self, idx: int) -> SheetSummary | None:
        if 0 <= idx < len(self._visible_indices):
            return self._sheets[self._visible_indices[idx]]
        return None

    def entry_info(self, row: int, col: int) -> tuple[SheetSummary, SheetSummary, int, tuple[str, ...]] | None:
        src = self.sheet_at(row)
        tgt = self.sheet_at(col)
        if src is None or tgt is None:
            return None
        cnt = self._counts.get((src.name, tgt.name), 0)
        return src, tgt, cnt, self._samples.get((src.name, tgt.name), ())

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._visible_indices)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._visible_indices)

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole):
        sh = self.sheet_at(section)
        if sh is None:
            return None
        if role == Qt.ItemDataRole.DisplayRole:
            prefix = "🔒 " if not sh.accessible else ""
            name = sh.name if len(sh.name) <= 18 else sh.name[:16] + "…"
            return f"{prefix}{name}"
        if role == Qt.ItemDataRole.ToolTipRole:
            return f"{sh.name} ({sh.coverage})"
        return None

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        info = self.entry_info(index.row(), index.column())
        if info is None:
            return None
        src, tgt, cnt, _ = info
        pal = PALETTES.get(self._theme, PALETTES["light"])

        if role == Qt.ItemDataRole.TextAlignmentRole:
            return int(Qt.AlignmentFlag.AlignCenter)

        if not src.accessible or not tgt.accessible:
            if role == Qt.ItemDataRole.DisplayRole:
                return "🔒"
            if role == Qt.ItemDataRole.ForegroundRole:
                return QColor(pal["muted"])
            if role == Qt.ItemDataRole.BackgroundRole:
                return QColor(pal["surface_alt"])
            return None

        if src.name == tgt.name:
            if role == Qt.ItemDataRole.DisplayRole:
                return "—"
            if role == Qt.ItemDataRole.ForegroundRole:
                return QColor(pal["muted"])
            if role == Qt.ItemDataRole.BackgroundRole:
                return QColor(pal["surface_alt"])
            return None

        is_partial = (src.coverage in ("leading_region", "partial", "metadata") or tgt.coverage in ("leading_region", "partial", "metadata"))

        if role == Qt.ItemDataRole.DisplayRole:
            if cnt > 0:
                return f"{cnt:,}" + ("?" if is_partial else "")
            return "?" if is_partial else "0"

        if role == Qt.ItemDataRole.ToolTipRole:
            cov_note = "partial/leading-region" if is_partial else "exact"
            return f"Precedent: {src.name} → Dependent: {tgt.name}\nObserved refs: {cnt:,} ({cov_note})"

        if role == Qt.ItemDataRole.BackgroundRole and cnt > 0:
            ratio = math.log1p(cnt) / max(1.0, math.log1p(self._max_count))
            if ratio >= 0.66:
                return QColor(pal["matrix_high"])
            if ratio >= 0.33:
                return QColor(pal["matrix_mid"])
            return QColor(pal["matrix_low"])

        if role == Qt.ItemDataRole.ForegroundRole:
            if cnt > 0:
                ratio = math.log1p(cnt) / max(1.0, math.log1p(self._max_count))
                return QColor("#FFFFFF") if ratio >= 0.33 else QColor(pal["ink"])
            return QColor(pal["muted"])
        return None


class DependenciesView(QWidget):
    """Interactive 4-tab Dependency Intelligence Workspace."""

    navigate_to_sheet = Signal(str)
    navigate_to_cell = Signal(str, int, int)
    reverse_lineage_requested = Signal(str, int, int)
    inspect_further_requested = Signal(str)
    presentation_toggled = Signal(bool)

    def __init__(self, lang: str = "en", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._lang = lang
        self._theme = "light"
        self._overview: WorkbookOverview | None = None
        self._intel: WorkbookIntelligence | None = None
        self._selected_map_node: str | None = None
        self._selected_map_edge: DependencyEdge | None = None
        self._highlighted_path_nodes: set[str] = set()
        self._highlighted_path_edges: set[tuple[str, str]] = set()
        self._filtered_map_edges: list[DependencyEdge] = []
        self._last_map_nodes: list[tuple[str, float, float, float, float, str, str]] = []
        self._last_map_edges_svg: list[tuple[float, float, float, float, str, str]] = []
        self._current_lineage: LineageGraph | None = None
        self._selected_lineage_node: LineageNode | None = None
        self._lineage_formula_keys: list[tuple[str, int, int]] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)

        banner = QFrame()
        banner.setObjectName("DisclaimerBanner")
        b_lay = QHBoxLayout(banner)
        b_lay.setContentsMargins(12, 6, 12, 6)
        self.disclaimer_lbl = QLabel()
        self.disclaimer_lbl.setWordWrap(True)
        b_lay.addWidget(self.disclaimer_lbl, 1)
        root.addWidget(banner)

        self.subtabs = QTabWidget()
        root.addWidget(self.subtabs, 1)

        self._init_workbook_map_tab()
        self._init_formula_lineage_tab()
        self._init_external_links_tab()
        self._init_matrix_tab()

        self.retranslate(lang)
        self.set_theme("light")

    # ------------------------------------------------------------------ Tab 1: Workbook Map
    def _init_workbook_map_tab(self) -> None:
        tab = QWidget()
        lay = QVBoxLayout(tab)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(8)

        # Graph Theory Metrics Strip
        self.metrics_strip = QFrame()
        self.metrics_strip.setObjectName("DisclaimerBanner")
        m_lay = QHBoxLayout(self.metrics_strip)
        m_lay.setContentsMargins(10, 6, 10, 6)
        m_lay.setSpacing(14)
        self.metric_labels: dict[str, tuple[QLabel, QLabel]] = {}
        for key in (
            "dep_metric_most_ref",
            "dep_metric_most_dep",
            "dep_metric_cycles",
            "dep_metric_chain",
            "dep_metric_ext",
            "dep_metric_cov",
        ):
            box = QVBoxLayout()
            box.setSpacing(1)
            k_lbl = QLabel()
            k_lbl.setObjectName("KpiLabel")
            v_lbl = QLabel("—")
            v_lbl.setStyleSheet("font-weight: 700; font-size: 9pt;")
            box.addWidget(k_lbl)
            box.addWidget(v_lbl)
            m_lay.addLayout(box, 1)
            self.metric_labels[key] = (k_lbl, v_lbl)
        lay.addWidget(self.metrics_strip)

        # Toolbar
        tb = QHBoxLayout()
        tb.setSpacing(6)
        self.map_search = QLineEdit()
        self.map_search.setMinimumWidth(110)
        self.map_search.setMaximumWidth(160)
        self.map_search.textChanged.connect(self._render_workbook_map)

        self.map_filter = QComboBox()
        self.map_filter.setMinimumWidth(135)
        self.map_filter.currentIndexChanged.connect(self._render_workbook_map)

        self.map_layout_combo = QComboBox()
        self.map_layout_combo.setMinimumWidth(135)
        self.map_layout_combo.currentIndexChanged.connect(self._render_workbook_map)

        # Kept as hidden/compat attributes; controlled via More menu & Drawer
        self._edge_limit = 100
        self.map_focus = QComboBox()
        self.map_focus.setMinimumWidth(145)
        self.map_focus.setMaximumWidth(190)
        self.map_focus.currentIndexChanged.connect(self._render_workbook_map)
        self.map_hide_iso_chk = QCheckBox()
        self.map_hide_iso_chk.toggled.connect(self._render_workbook_map)

        self.map_count_lbl = QLabel("")
        self.map_count_lbl.setObjectName("Muted")

        self.map_zoom_in = QPushButton()
        self.map_zoom_in.setFixedWidth(32)
        self.map_zoom_out = QPushButton()
        self.map_zoom_out.setFixedWidth(32)
        self.map_fit_btn = QPushButton()
        self.map_reset_btn = QPushButton()
        self.map_reset_btn.setVisible(False)

        self.map_more_btn = QToolButton()
        self.map_more_btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.map_more_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.map_more_menu = QMenu(self.map_more_btn)
        self.map_more_btn.setMenu(self.map_more_menu)

        self.act_map_pres = QAction(self)
        self.act_map_pres.setCheckable(True)
        self.act_map_pres.toggled.connect(self.presentation_toggled.emit)
        self.act_map_png = QAction(self)
        self.act_map_png.triggered.connect(self._export_map_png)
        self.act_map_svg = QAction(self)
        self.act_map_svg.triggered.connect(self._export_map_svg)
        self.act_map_hide_iso = QAction(self)
        self.act_map_hide_iso.setCheckable(True)
        self.act_map_hide_iso.toggled.connect(self.map_hide_iso_chk.setChecked)

        self._limit_group = QActionGroup(self)
        self._limit_group.setExclusive(True)
        self._limit_actions: dict[int, QAction] = {}
        for lim in (100, 250, 0):
            act = QAction(self)
            act.setCheckable(True)
            act.setChecked(lim == 100)
            act.triggered.connect(lambda _c, v=lim: self._set_edge_limit(v))
            self._limit_group.addAction(act)
            self._limit_actions[lim] = act

        self.map_more_menu.addAction(self.act_map_pres)
        self.map_more_menu.addAction(self.act_map_png)
        self.map_more_menu.addAction(self.act_map_svg)
        self.map_more_menu.addSeparator()
        self.map_more_menu.addAction(self.act_map_hide_iso)
        self.map_more_menu.addSeparator()
        for lim in (100, 250, 0):
            self.map_more_menu.addAction(self._limit_actions[lim])

        tb.addWidget(self.map_focus)
        tb.addWidget(self.map_search)
        tb.addWidget(self.map_filter)
        tb.addWidget(self.map_layout_combo)
        tb.addWidget(self.map_count_lbl)
        tb.addStretch(1)
        tb.addWidget(self.map_zoom_out)
        tb.addWidget(self.map_zoom_in)
        tb.addWidget(self.map_fit_btn)
        tb.addWidget(self.map_more_btn)
        lay.addLayout(tb)

        # Dependency Path Finder + Technical Panel Toggle Row
        pf_row = QHBoxLayout()
        pf_row.setSpacing(6)
        self.path_from_lbl = QLabel()
        self.path_from_combo = QComboBox()
        self.path_from_combo.setMinimumWidth(130)
        self.path_to_lbl = QLabel()
        self.path_to_combo = QComboBox()
        self.path_to_combo.setMinimumWidth(130)
        self.path_find_btn = QPushButton()
        self.path_find_btn.clicked.connect(self._on_find_path)
        self.path_clear_btn = QPushButton("✕")
        self.path_clear_btn.setFixedWidth(28)
        self.path_clear_btn.clicked.connect(self._on_clear_path)
        self.path_result_lbl = QLabel("")
        self.path_result_lbl.setObjectName("Muted")
        self.tech_toggle_btn = QPushButton()
        self.tech_toggle_btn.setCheckable(True)
        self.tech_toggle_btn.toggled.connect(self._toggle_tech_panel)
        pf_row.addWidget(self.path_from_lbl)
        pf_row.addWidget(self.path_from_combo)
        pf_row.addWidget(self.path_to_lbl)
        pf_row.addWidget(self.path_to_combo)
        pf_row.addWidget(self.path_find_btn)
        pf_row.addWidget(self.path_clear_btn)
        pf_row.addWidget(self.path_result_lbl, 1)
        pf_row.addWidget(self.tech_toggle_btn)
        lay.addLayout(pf_row)

        # Collapsible Technical Graph Panel (Bottlenecks, SCC Cycles, Region Dependencies)
        self.tech_panel = QFrame()
        self.tech_panel.setObjectName("Card")
        self.tech_panel.setVisible(False)
        tp_lay = QVBoxLayout(self.tech_panel)
        tp_lay.setContentsMargins(10, 8, 10, 8)
        tp_lay.setSpacing(4)
        self.tech_summary_lbl = QLabel("—")
        self.tech_summary_lbl.setWordWrap(True)
        tp_lay.addWidget(self.tech_summary_lbl)
        lay.addWidget(self.tech_panel)

        # Graph + Bottom Details Splitter
        splitter = QSplitter(Qt.Orientation.Vertical)
        self.map_scene = QGraphicsScene(self)
        self.map_view = ZoomableGraphView(self.map_scene)
        self.map_view.setMinimumHeight(290)
        self.map_zoom_in.clicked.connect(self.map_view.zoom_in)
        self.map_zoom_out.clicked.connect(self.map_view.zoom_out)
        self.map_fit_btn.clicked.connect(self.map_view.fit_graph)
        self.map_reset_btn.clicked.connect(self.map_view.reset_zoom)
        splitter.addWidget(self.map_view)

        bottom = QWidget()
        bot_lay = QVBoxLayout(bottom)
        bot_lay.setContentsMargins(0, 4, 0, 0)
        bot_lay.setSpacing(6)

        # Selection Detail Strip
        self.map_detail_card = QFrame()
        self.map_detail_card.setObjectName("Card")
        d_lay = QHBoxLayout(self.map_detail_card)
        d_lay.setContentsMargins(10, 6, 10, 6)
        self.map_detail_lbl = QLabel("—")
        self.map_detail_lbl.setWordWrap(True)
        self.map_open_sheet_btn = QPushButton()
        self.map_open_sheet_btn.setVisible(False)
        self.map_open_sheet_btn.clicked.connect(self._on_map_open_sheet)
        self.map_inspect_btn = QPushButton()
        self.map_inspect_btn.setVisible(False)
        self.map_inspect_btn.clicked.connect(self._on_map_inspect_further)
        d_lay.addWidget(self.map_detail_lbl, 1)
        d_lay.addWidget(self.map_inspect_btn)
        d_lay.addWidget(self.map_open_sheet_btn)
        bot_lay.addWidget(self.map_detail_card)

        self._map_table_model = _DependencyMapTableModel(self._lang, self)
        self.map_table = QTableView()
        self.map_table.setModel(self._map_table_model)
        self.map_table.setAlternatingRowColors(True)
        self.map_table.setEditTriggers(QTableView.EditTrigger.NoEditTriggers)
        self.map_table.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        self.map_table.setSelectionMode(QTableView.SelectionMode.SingleSelection)
        self.map_table.setVerticalScrollMode(QTableView.ScrollMode.ScrollPerPixel)
        self.map_table.verticalHeader().setDefaultSectionSize(26)
        self.map_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.map_table.horizontalHeader().setStretchLastSection(True)
        self.map_table.clicked.connect(self._on_map_table_clicked)
        self.map_table.doubleClicked.connect(self._on_map_table_double_clicked)
        bot_lay.addWidget(self.map_table, 1)

        splitter.addWidget(bottom)
        splitter.setSizes([380, 210])
        lay.addWidget(splitter, 1)

        # Legend Strip
        self.legend_lbl = QLabel()
        self.legend_lbl.setObjectName("Muted")
        self.legend_lbl.setWordWrap(True)
        lay.addWidget(self.legend_lbl)

        self.subtabs.addTab(tab, "")

    # ------------------------------------------------------------------ Tab 2: Formula Lineage
    def _init_formula_lineage_tab(self) -> None:
        tab = QWidget()
        lay = QVBoxLayout(tab)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(8)

        tb = QHBoxLayout()
        tb.setSpacing(6)
        self.lin_combo = QComboBox()
        self.lin_combo.setMinimumWidth(260)
        self.lin_combo.currentIndexChanged.connect(self._on_lineage_combo_changed)

        self.lin_depth_lbl = QLabel()
        self.lin_depth_combo = QComboBox()
        for d in (1, 2, 3):
            self.lin_depth_combo.addItem(str(d), d)
        self.lin_depth_combo.setCurrentIndex(1)
        self.lin_depth_combo.currentIndexChanged.connect(self._rebuild_current_lineage)

        self.lin_what_dep_btn = QPushButton()
        self.lin_what_dep_btn.setObjectName("PrimaryBtn")
        self.lin_what_dep_btn.clicked.connect(self._on_what_depends_clicked)

        self.lin_open_sheet_btn = QPushButton()
        self.lin_open_sheet_btn.clicked.connect(self._on_lineage_open_sheet)

        self.lin_zoom_in = QPushButton()
        self.lin_zoom_in.setFixedWidth(32)
        self.lin_zoom_out = QPushButton()
        self.lin_zoom_out.setFixedWidth(32)
        self.lin_fit_btn = QPushButton()

        tb.addWidget(self.lin_combo, 1)
        tb.addWidget(self.lin_depth_lbl)
        tb.addWidget(self.lin_depth_combo)
        tb.addWidget(self.lin_what_dep_btn)
        tb.addWidget(self.lin_open_sheet_btn)
        tb.addWidget(self.lin_zoom_in)
        tb.addWidget(self.lin_zoom_out)
        tb.addWidget(self.lin_fit_btn)
        lay.addLayout(tb)

        self.lin_scene = QGraphicsScene(self)
        self.lin_view = ZoomableGraphView(self.lin_scene)
        self.lin_view.setMinimumHeight(310)
        self.lin_zoom_in.clicked.connect(self.lin_view.zoom_in)
        self.lin_zoom_out.clicked.connect(self.lin_view.zoom_out)
        self.lin_fit_btn.clicked.connect(self.lin_view.fit_graph)
        lay.addWidget(self.lin_view, 1)

        # Lineage Node Detail + Impact Card
        detail_card = QFrame()
        detail_card.setObjectName("Card")
        dc_lay = QVBoxLayout(detail_card)
        dc_lay.setContentsMargins(10, 8, 10, 8)
        dc_lay.setSpacing(6)

        top_d = QHBoxLayout()
        self.lin_detail_lbl = QLabel()
        self.lin_detail_lbl.setWordWrap(True)
        self.lin_detail_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.lin_focus_node_btn = QPushButton()
        self.lin_focus_node_btn.setVisible(False)
        self.lin_focus_node_btn.clicked.connect(self._on_focus_selected_lineage_node)
        self.lin_jump_btn = QPushButton()
        self.lin_jump_btn.setVisible(False)
        self.lin_jump_btn.clicked.connect(self._on_jump_selected_lineage_node)
        top_d.addWidget(self.lin_detail_lbl, 1)
        top_d.addWidget(self.lin_focus_node_btn)
        top_d.addWidget(self.lin_jump_btn)
        dc_lay.addLayout(top_d)

        self.lin_impact_lbl = QLabel()
        self.lin_impact_lbl.setObjectName("Muted")
        self.lin_impact_lbl.setWordWrap(True)
        dc_lay.addWidget(self.lin_impact_lbl)

        lay.addWidget(detail_card)
        self.subtabs.addTab(tab, "")

    # ------------------------------------------------------------------ Tab 3: External Links
    def _init_external_links_tab(self) -> None:
        tab = QWidget()
        lay = QVBoxLayout(tab)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(8)

        ext_banner = QFrame()
        ext_banner.setObjectName("DisclaimerBanner")
        eb_lay = QVBoxLayout(ext_banner)
        eb_lay.setContentsMargins(10, 6, 10, 6)
        self.ext_banner_lbl = QLabel()
        self.ext_banner_lbl.setWordWrap(True)
        eb_lay.addWidget(self.ext_banner_lbl)
        lay.addWidget(ext_banner)

        splitter = QSplitter(Qt.Orientation.Vertical)
        self.ext_scene = QGraphicsScene(self)
        self.ext_view = ZoomableGraphView(self.ext_scene)
        self.ext_view.setMinimumHeight(210)
        splitter.addWidget(self.ext_view)

        self._ext_table_model = _ExternalLinksTableModel(self._lang, self)
        self.ext_table = QTableView()
        self.ext_table.setModel(self._ext_table_model)
        self.ext_table.setAlternatingRowColors(True)
        self.ext_table.setEditTriggers(QTableView.EditTrigger.NoEditTriggers)
        self.ext_table.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        self.ext_table.setSelectionMode(QTableView.SelectionMode.SingleSelection)
        self.ext_table.setVerticalScrollMode(QTableView.ScrollMode.ScrollPerPixel)
        self.ext_table.verticalHeader().setDefaultSectionSize(26)
        self.ext_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.ext_table.horizontalHeader().setStretchLastSection(True)
        self.ext_table.doubleClicked.connect(self._on_ext_table_double_clicked)
        splitter.addWidget(self.ext_table)
        splitter.setSizes([240, 260])
        lay.addWidget(splitter, 1)

        self.subtabs.addTab(tab, "")

    # ------------------------------------------------------------------ Tab 4: Dependency Matrix
    def _init_matrix_tab(self) -> None:
        tab = QWidget()
        lay = QVBoxLayout(tab)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(8)

        top = QHBoxLayout()
        self.mat_hint_lbl = QLabel()
        self.mat_hint_lbl.setObjectName("Muted")
        self.mat_hint_lbl.setWordWrap(True)
        self.mat_search = QLineEdit()
        self.mat_search.setMaximumWidth(200)
        self.mat_search.textChanged.connect(self._on_matrix_filter_changed)
        top.addWidget(self.mat_hint_lbl, 1)
        top.addWidget(self.mat_search)
        lay.addLayout(top)

        self.matrix_model = DependencyMatrixModel(self)
        self.matrix_table = QTableView()
        self.matrix_table.setModel(self.matrix_model)
        self.matrix_table.setSelectionMode(QTableView.SelectionMode.SingleSelection)
        self.matrix_table.horizontalHeader().setDefaultSectionSize(128)
        self.matrix_table.verticalHeader().setMinimumWidth(135)
        self.matrix_table.verticalHeader().setDefaultSectionSize(28)
        self.matrix_table.selectionModel().currentChanged.connect(self._on_matrix_cell_selected)
        lay.addWidget(self.matrix_table, 1)

        mat_det = QFrame()
        mat_det.setObjectName("Card")
        md_lay = QHBoxLayout(mat_det)
        md_lay.setContentsMargins(10, 6, 10, 6)
        self.mat_detail_lbl = QLabel("—")
        self.mat_detail_lbl.setWordWrap(True)
        self.mat_jump_btn = QPushButton()
        self.mat_jump_btn.setVisible(False)
        self.mat_jump_btn.clicked.connect(self._on_matrix_jump)
        md_lay.addWidget(self.mat_detail_lbl, 1)
        md_lay.addWidget(self.mat_jump_btn)
        lay.addWidget(mat_det)

        self.subtabs.addTab(tab, "")

    # ------------------------------------------------------------------ Lifecycle / Theme / i18n
    def set_theme(self, theme: str) -> None:
        self._theme = theme
        pal = PALETTES.get(theme, PALETTES["light"])
        ic = pal["ink"]
        self.map_zoom_in.setIcon(make_icon("zoom_in", ic))
        self.map_zoom_out.setIcon(make_icon("zoom_out", ic))
        self.map_fit_btn.setIcon(make_icon("fit", ic))
        self.map_more_btn.setIcon(make_icon("more", ic))
        self.lin_zoom_in.setIcon(make_icon("zoom_in", ic))
        self.lin_zoom_out.setIcon(make_icon("zoom_out", ic))
        self.lin_fit_btn.setIcon(make_icon("fit", ic))
        self.matrix_model.set_theme(theme)
        self._render_workbook_map()
        self._render_lineage_graph()
        self._render_external_links()

    def _set_edge_limit(self, val: int) -> None:
        self._edge_limit = val
        self._render_workbook_map()

    def retranslate(self, lang: str) -> None:
        self._lang = lang
        self.disclaimer_lbl.setText(tr(lang, "dep_disclaimer"))
        self.subtabs.setTabText(0, tr(lang, "dep_tab_map"))
        self.subtabs.setTabText(1, tr(lang, "dep_tab_lineage"))
        self.subtabs.setTabText(2, tr(lang, "dep_tab_external"))
        self.subtabs.setTabText(3, tr(lang, "dep_tab_matrix"))

        for key, (k_lbl, _) in self.metric_labels.items():
            k_lbl.setText(tr(lang, key))

        self.map_search.setPlaceholderText(tr(lang, "dep_search_nodes"))
        self._repopulate_combo(
            self.map_filter,
            [
                ("all", "dep_filter_all"),
                ("internal", "dep_filter_internal"),
                ("objects", "dep_filter_objects"),
                ("external", "dep_filter_external"),
                ("unresolved", "dep_filter_unresolved"),
            ],
        )
        self._repopulate_combo(
            self.map_layout_combo,
            [("hier", "dep_layout_hier"), ("grid", "dep_layout_grid")],
        )
        self.map_more_btn.setText(tr(lang, "more_actions") + " ▾")
        self.act_map_pres.setText(tr(lang, "presentation_mode"))
        self.act_map_png.setText(tr(lang, "export_png"))
        self.act_map_svg.setText(tr(lang, "export_svg"))
        self.act_map_hide_iso.setText(tr(lang, "dep_hide_isolated"))
        for lim, lk in ((100, "dep_limit_100"), (250, "dep_limit_250"), (0, "dep_limit_all")):
            self._limit_actions[lim].setText(tr(lang, lk))
        self.map_hide_iso_chk.setText(tr(lang, "dep_hide_isolated"))
        self.map_fit_btn.setText(tr(lang, "dep_fit"))
        self.map_reset_btn.setText(tr(lang, "dep_reset"))
        self.path_from_lbl.setText(tr(lang, "dep_path_from"))
        self.path_to_lbl.setText(tr(lang, "dep_path_to"))
        self.path_find_btn.setText(tr(lang, "dep_find_path"))
        self.tech_toggle_btn.setText(tr(lang, "dep_tech_panel"))
        self.map_open_sheet_btn.setText(tr(lang, "dep_open_sheet"))
        self.map_inspect_btn.setText(tr(lang, "dep_inspect_further"))

        self._map_table_model.set_lang(lang)

        self.legend_lbl.setText(
            "Legend:  ● Parameter/Input   ● Raw Data   ● Calculation   ● Summary/Dashboard   ● Pivot   ● External   ● Restricted   — Solid: Static internal   -- Dashed: External / Unresolved"
            if lang != "tr"
            else "Açıklama:  ● Parametre/Girdi   ● Ham Veri   ● Hesaplama   ● Özet/Panel   ● Pivot   ● Dış   ● Kısıtlı   — Düz: İç statik   -- Kesikli: Dış / Çözülemeyen"
        )

        self.lin_depth_lbl.setText(tr(lang, "dep_depth_lbl"))
        self.lin_what_dep_btn.setText(tr(lang, "dep_what_depends"))
        self.lin_open_sheet_btn.setText(tr(lang, "dep_open_sheet"))
        self.lin_fit_btn.setText(tr(lang, "dep_fit"))
        self.lin_focus_node_btn.setText(tr(lang, "dep_focus_node"))
        self.lin_jump_btn.setText(tr(lang, "dep_jump_cell"))
        if self._current_lineage is None:
            self.lin_detail_lbl.setText(tr(lang, "dep_lineage_empty"))
            self.lin_impact_lbl.setText(tr(lang, "dep_impact_disclaimer"))

        self.ext_banner_lbl.setText(tr(lang, "dep_ext_banner"))
        self._ext_table_model.set_lang(lang)

        self.mat_hint_lbl.setText(tr(lang, "dep_matrix_hint"))
        self.mat_search.setPlaceholderText(tr(lang, "sheets_filter"))
        self.mat_jump_btn.setText(tr(lang, "dep_jump_cell"))

        if self._intel is not None:
            self._update_metrics_strip()
            self._render_workbook_map()
            self._render_lineage_graph()

    def _repopulate_combo(self, combo: QComboBox, entries: list[tuple[object, str]]) -> None:
        cur = combo.currentData()
        combo.blockSignals(True)
        combo.clear()
        for val, key in entries:
            combo.addItem(tr(self._lang, key), val)
            if cur is not None and val == cur:
                combo.setCurrentIndex(combo.count() - 1)
        combo.blockSignals(False)

    def clear(self) -> None:
        self._overview = None
        self._intel = None
        self._selected_map_node = None
        self._selected_map_edge = None
        self._current_lineage = None
        self._selected_lineage_node = None
        self.map_focus.clear()
        self.map_detail_lbl.clear()
        self.map_count_lbl.clear()
        self.map_view.resetTransform()
        self.map_search.clear()
        self.subtabs.setCurrentIndex(0)
        self.lin_detail_lbl.clear()
        self.lin_impact_lbl.clear()
        self.lin_focus_node_btn.hide()
        self.lin_jump_btn.hide()
        self.path_result_lbl.clear()
        self.tech_summary_lbl.clear()
        self._last_map_nodes = []
        self._last_map_edges_svg = []
        self._lineage_formula_keys.clear()
        self.map_scene.clear()
        self._map_table_model.clear()
        self.lin_scene.clear()
        self.lin_combo.clear()
        self.ext_scene.clear()
        self._ext_table_model.clear()
        self.matrix_model.set_data_source(None, [])
        for _, v_lbl in self.metric_labels.values():
            v_lbl.setText("—")

    def set_intelligence(self, overview: WorkbookOverview, intelligence: WorkbookIntelligence) -> None:
        self._overview = overview
        self._intel = intelligence
        self._selected_map_node = None
        self._selected_map_edge = None
        self._highlighted_path_nodes.clear()
        self._highlighted_path_edges.clear()
        self.path_result_lbl.setText("")

        acc_names = [s.name for s in overview.sheets if s.accessible]
        previous = self.map_focus.currentData() if self.map_focus.count() else None
        gm = intelligence.graph_metrics
        primary = gm.most_referenced_sheet[0] if gm and gm.most_referenced_sheet else ""
        self.map_focus.blockSignals(True)
        self.map_focus.clear()
        self.map_focus.addItem("Tüm ağ" if self._lang == "tr" else "Whole network", "")
        for name in acc_names:
            self.map_focus.addItem(name, name)
        default = primary or next((e.source_sheet for e in intelligence.edges if e.source_sheet in acc_names), "")
        if not default and acc_names:
            default = max((s for s in overview.sheets if s.accessible), key=lambda sh: sh.formula_cells).name
        self.map_focus.setCurrentIndex(max(0, self.map_focus.findData(default if previous is None else previous)))
        self.map_focus.blockSignals(False)
        for cb in (self.path_from_combo, self.path_to_combo):
            cb.blockSignals(True)
            cb.clear()
            for nm in acc_names:
                cb.addItem(nm, nm)
            cb.blockSignals(False)
        if len(acc_names) >= 2:
            self.path_to_combo.setCurrentIndex(len(acc_names) - 1)

        self._update_tech_panel()
        self._update_metrics_strip()
        self._render_workbook_map()
        self._populate_lineage_selector()
        self._render_external_links()
        self.matrix_model.set_data_source(overview, intelligence.edges, self.mat_search.text())
        self.mat_jump_btn.setVisible(False)
        self.mat_detail_lbl.setText("—")

    def _toggle_tech_panel(self, visible: bool) -> None:
        self.tech_panel.setVisible(visible)

    def _update_tech_panel(self) -> None:
        if self._intel is None:
            self.tech_summary_lbl.setText("—")
            return
        lines: list[str] = []
        bns = self._intel.bottlenecks
        if bns:
            top_b = ", ".join(
                f"{b.sheet_name} (C_B={b.betweenness:.1f}, in={b.in_degree}, out={b.out_degree})"
                for b in bns[:5]
            )
            lines.append(f"Structural Connectors / Bottlenecks: {top_b}")
        gm = self._intel.graph_metrics
        if gm and gm.scc_groups:
            cyc_txt = "; ".join(" ↔ ".join(g) for g in gm.scc_groups[:4])
            lines.append(
                f"Sheet-Level Cyclic Groups (SCC): {cyc_txt} "
                "(sheet-level mutual references, not necessarily cell circularity)"
            )
        if self._intel.region_edges:
            re_txt = "; ".join(
                f"{re_item.source_sheet}!{re_item.source_region} → {re_item.target_sheet}!{re_item.target_region} ({re_item.ref_count})"
                for re_item in self._intel.region_edges[:4]
            )
            lines.append(f"Top Region Dependencies: {re_txt}")
        self.tech_summary_lbl.setText("\n".join(lines) if lines else "No structural bottlenecks or sheet-level cycles observed.")

    def _on_find_path(self) -> None:
        if self._overview is None or self._intel is None:
            return
        src = self.path_from_combo.currentData()
        tgt = self.path_to_combo.currentData()
        if not src or not tgt:
            return
        res = find_dependency_paths(self._overview, self._intel.edges, src, tgt)
        self._highlighted_path_nodes.clear()
        self._highlighted_path_edges.clear()
        if not res.paths:
            prefix = f"Yol bulunamadı: {src} → {tgt}." if self._lang == "tr" else f"No observed path {src} → {tgt}."
            self.path_result_lbl.setText(prefix + (f" ({res.coverage_warning})" if res.coverage_warning else ""))
        else:
            best = res.paths[0]
            self._highlighted_path_nodes.update(best)
            for a, b in zip(best, best[1:]):
                self._highlighted_path_edges.add((a, b))
            hop_lbl = "adım" if self._lang == "tr" else "hop(s)"
            path_lbl = "Yol" if self._lang == "tr" else "Path"
            self.path_result_lbl.setText(f"{path_lbl} ({res.shortest_hops} {hop_lbl}): {' → '.join(best)}")
        self._render_workbook_map()

    def _on_clear_path(self) -> None:
        self._highlighted_path_nodes.clear()
        self._highlighted_path_edges.clear()
        self.path_result_lbl.setText("")
        self._render_workbook_map()

    def _export_map_png(self) -> None:
        rect = self.map_scene.itemsBoundingRect()
        if rect.isEmpty():
            return
        dest, _ = QFileDialog.getSaveFileName(self, tr(self._lang, "export_png"), suggested_path("workbook_map.png"), "PNG (*.png)")
        if not dest:
            return
        img = QImage(1400, 860, QImage.Format.Format_ARGB32)
        pal = PALETTES.get(self._theme, PALETTES["light"])
        img.fill(QColor(pal["surface"]))
        painter = QPainter(img)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.map_scene.render(painter)
        painter.end()
        save_picture(self, self._lang, Path(dest), lambda path: img.save(str(path), "PNG"))

    def _export_map_svg(self) -> None:
        if not self._last_map_nodes:
            return
        dest, _ = QFileDialog.getSaveFileName(self, tr(self._lang, "export_svg"), suggested_path("workbook_map.svg"), "SVG (*.svg)")
        if not dest:
            return
        svg = render_graph_to_svg(
            self._last_map_nodes,
            self._last_map_edges_svg,
            title=f"ExcelLens Workbook Map — {self._overview.file_name if self._overview else ''}",
            theme=self._theme,
        )
        save_picture(self, self._lang, Path(dest), lambda path: path.write_text(svg, encoding="utf-8"))

    def focus_formula_lineage(self, sheet_name: str, row: int, col: int) -> None:
        """Open Formula Lineage sub-tab focused on a specific cell."""
        if self._overview is None or self._intel is None:
            return
        self.subtabs.setCurrentIndex(1)
        key = (sheet_name, row, col)
        if key in self._lineage_formula_keys:
            idx = self._lineage_formula_keys.index(key) + 1
            self.lin_combo.blockSignals(True)
            self.lin_combo.setCurrentIndex(idx)
            self.lin_combo.blockSignals(False)
        else:
            rec = self._intel.formula_records.get(key)
            lbl = f"{sheet_name}!{rec.coord if rec else f'R{row}C{col}'}"
            self.lin_combo.blockSignals(True)
            self.lin_combo.addItem(lbl, key)
            self._lineage_formula_keys.append(key)
            self.lin_combo.setCurrentIndex(self.lin_combo.count() - 1)
            self.lin_combo.blockSignals(False)
        self._build_and_show_lineage(sheet_name, row, col)

    def set_lineage_graph(self, lineage: LineageGraph) -> None:
        self._current_lineage = lineage
        self._selected_lineage_node = None
        self._render_lineage_graph()

    # ------------------------------------------------------------------ Workbook Map Rendering
    def _update_metrics_strip(self) -> None:
        if self._intel is None or self._intel.graph_metrics is None:
            return
        gm = self._intel.graph_metrics
        fa = self._intel.formula_analytics

        mr = f"{gm.most_referenced_sheet[0]} ({fmt_int(self._lang, gm.most_referenced_sheet[1])})" if gm.most_referenced_sheet else "—"
        md = f"{gm.most_dependent_sheet[0]} ({fmt_int(self._lang, gm.most_dependent_sheet[1])})" if gm.most_dependent_sheet else "—"
        grp_lbl = "grup" if self._lang == "tr" else "group(s)"
        cyc = f"{len(gm.scc_groups)} {grp_lbl}" if gm.scc_groups else ("0 (DAG)" if gm.edge_count else "0")
        hop_lbl = "adım" if self._lang == "tr" else "hop(s)"
        if gm.longest_chain_length and gm.longest_chain_path:
            chain = f"{gm.longest_chain_length} {hop_lbl}"
        else:
            chain = "0"
        ext_cnt = fa.external_ref_count if fa else 0
        unres_cnt = fa.dynamic_unresolved_count if fa else 0
        ext_txt = f"{fmt_int(self._lang, ext_cnt)} / {fmt_int(self._lang, unres_cnt)}"
        cov_txt = localize_coverage(self._lang, gm.coverage)

        vals = {
            "dep_metric_most_ref": mr,
            "dep_metric_most_dep": md,
            "dep_metric_cycles": cyc,
            "dep_metric_chain": chain,
            "dep_metric_ext": ext_txt,
            "dep_metric_cov": cov_txt,
        }
        for k, txt in vals.items():
            self.metric_labels[k][1].setText(txt)

    def _render_workbook_map(self) -> None:
        self.map_scene.clear()
        pal = PALETTES.get(self._theme, PALETTES["light"])
        self.map_scene.setBackgroundBrush(QBrush(QColor(pal["surface"])))

        if self._overview is None or self._intel is None:
            return

        filt = self.map_filter.currentData() or "all"
        term = self.map_search.text().strip().casefold()
        limit = self._edge_limit

        # Filter edges by relationship category
        all_matching: list[DependencyEdge] = []
        for e in self._intel.edges:
            if filt == "internal" and e.edge_kind not in ("cross_sheet", "named_range", "structured_table"):
                continue
            if filt == "objects" and e.edge_kind != "object_relationship":
                continue
            if filt == "external" and e.edge_kind != "external_ref":
                continue
            if filt == "unresolved" and e.edge_kind not in ("unresolved_or_dynamic", "restricted_ref"):
                continue
            if term and term not in e.source_sheet.casefold() and term not in e.target_sheet.casefold():
                continue
            all_matching.append(e)

        total = len(all_matching)
        focus = self.map_focus.currentData() if not (term or self._highlighted_path_nodes) else None
        if focus:
            all_matching = [e for e in all_matching if focus in (e.source_sheet, e.target_sheet)]
            all_matching.sort(key=lambda e: -e.ref_count)
        shown_edges = all_matching if limit == 0 else all_matching[:limit]
        self._filtered_map_edges = shown_edges
        self.map_count_lbl.setText(
            tr(self._lang, "dep_edge_count_status", shown=len(shown_edges), total=total)
        )
        if focus:
            self.map_count_lbl.setToolTip(("Odak" if self._lang == "tr" else "Focus") + f" · {focus}")
        self._populate_map_table(shown_edges)

        # Build visible node set (optionally hiding isolated sheets)
        sheet_by_name = {s.name: s for s in self._overview.sheets}
        sheet_by_alias = {s.alias: s for s in self._overview.sheets}
        connected_in_shown = {e.source_sheet for e in shown_edges} | {e.target_sheet for e in shown_edges}
        hide_iso = self.map_hide_iso_chk.isChecked()
        node_names: list[str] = []
        seen_nodes: set[str] = set()

        for sh in self._overview.sheets:
            label = sh.name if sh.accessible else f"{sh.alias} ({tr(self._lang, 'coverage_restricted')})"
            if term and term not in sh.name.casefold() and term not in label.casefold():
                continue
            key = sh.name if sh.accessible else sh.alias
            if (hide_iso or focus) and key != focus and key not in connected_in_shown:
                continue
            if key not in seen_nodes:
                seen_nodes.add(key)
                node_names.append(key)

        for e in shown_edges:
            for nm in (e.source_sheet, e.target_sheet):
                if nm not in seen_nodes:
                    seen_nodes.add(nm)
                    node_names.append(nm)

        if not node_names:
            txt = self.map_scene.addText(tr(self._lang, "dep_empty"))
            txt.setDefaultTextColor(QColor(pal["muted"]))
            return

        gm = self._intel.graph_metrics
        layers_map = gm.layers if gm else {}
        max_layer = max((layers_map.get(n, 0) for n in node_names if n in sheet_by_name), default=0)

        # Assign x/y positions deterministically
        layout_mode = self.map_layout_combo.currentData() or "hier"
        node_w, node_h = 196.0, 58.0
        h_gap, v_gap = 264.0, 84.0
        positions: dict[str, tuple[float, float]] = {}

        if focus and layout_mode != "grid":
            positions[focus] = (0.0, 0.0)
            upstream = {e.source_sheet for e in shown_edges if e.target_sheet == focus}
            for side in (-1, 1):
                peers = [nm for nm in node_names if nm != focus and (nm in upstream) == (side < 0)]
                for ix, nm in enumerate(peers):
                    positions[nm] = (side * h_gap, (ix - (len(peers) - 1) / 2) * v_gap)
        elif layout_mode == "grid" or (max_layer == 0 and len(shown_edges) == 0):
            cols = max(2, min(5, math.ceil(math.sqrt(len(node_names)))))
            for idx, nm in enumerate(node_names):
                r, c = divmod(idx, cols)
                positions[nm] = (c * 215.0, r * 86.0)
        else:
            buckets: dict[int, list[str]] = defaultdict(list)
            isolated: list[str] = []
            externals: list[str] = []
            for nm in node_names:
                if nm in sheet_by_name and sheet_by_name[nm].accessible:
                    has_conn = any(e.source_sheet == nm or e.target_sheet == nm for e in shown_edges)
                    if not has_conn:
                        isolated.append(nm)
                    else:
                        buckets[layers_map.get(nm, 0) + 1].append(nm)
                elif nm in sheet_by_alias and not sheet_by_alias[nm].accessible:
                    isolated.append(nm)
                else:
                    externals.append(nm)

            if externals:
                buckets[0] = externals
            col_keys = sorted(buckets.keys())
            for col_i, lk in enumerate(col_keys):
                members = sorted(buckets[lk])
                total_h = (len(members) - 1) * v_gap
                start_y = -total_h / 2.0
                for row_i, nm in enumerate(members):
                    positions[nm] = (col_i * h_gap, start_y + row_i * v_gap)

            if isolated:
                max_y = max((y for _, y in positions.values()), default=0.0) + 115.0
                for idx, nm in enumerate(isolated):
                    c = idx % 4
                    r = idx // 4
                    positions[nm] = (c * 215.0, max_y + r * 82.0)

        # Draw SCC cycle boxes behind nodes when in hierarchical mode
        if layout_mode == "hier" and gm and gm.scc_groups:
            for cyc in gm.scc_groups:
                pts = [positions[m] for m in cyc if m in positions]
                if len(pts) < 2:
                    continue
                min_x = min(x for x, _ in pts) - node_w / 2 - 14
                max_x = max(x for x, _ in pts) + node_w / 2 + 14
                min_y = min(y for _, y in pts) - node_h / 2 - 22
                max_y = max(y for _, y in pts) + node_h / 2 + 12
                box = QGraphicsRectItem(min_x, min_y, max_x - min_x, max_y - min_y)
                cyc_pen = QPen(QColor(pal["warn_fg"]), 1.3, Qt.PenStyle.DashLine)
                box.setPen(cyc_pen)
                box.setBrush(QBrush(QColor(pal["warn_bg"]).lighter(105) if self._theme == "light" else QColor(pal["warn_bg"])))
                box.setOpacity(0.35)
                box.setZValue(0.0)
                self.map_scene.addItem(box)
                c_lbl = self.map_scene.addText("Cycle Group (SCC)")
                c_lbl.setDefaultTextColor(QColor(pal["warn_fg"]))
                f = QFont()
                f.setPointSize(7)
                f.setBold(True)
                c_lbl.setFont(f)
                c_lbl.setPos(min_x + 6, min_y + 2)
                c_lbl.setZValue(0.1)

        # Determine connected / path highlight set
        sel_node = self._selected_map_node
        connected_nodes: set[str] = {sel_node} if sel_node else set()
        if sel_node:
            for e in shown_edges:
                if e.source_sheet == sel_node:
                    connected_nodes.add(e.target_sheet)
                elif e.target_sheet == sel_node:
                    connected_nodes.add(e.source_sheet)
        if self._highlighted_path_nodes:
            connected_nodes.update(self._highlighted_path_nodes)

        self._last_map_nodes = []
        self._last_map_edges_svg = []

        # Draw edges
        for idx, e in enumerate(shown_edges):
            if e.source_sheet not in positions or e.target_sheet not in positions:
                continue
            sx, sy = positions[e.source_sheet]
            tx, ty = positions[e.target_sheet]

            in_path = (e.source_sheet, e.target_sheet) in self._highlighted_path_edges
            is_hl = (
                in_path
                or (not self._highlighted_path_edges and sel_node is None)
                or e.source_sheet == sel_node
                or e.target_sheet == sel_node
                or self._selected_map_edge == e
            )
            if in_path:
                e_color = QColor(pal["teal"])
            elif e.edge_kind == "object_relationship":
                e_color = QColor(pal["lavender"])
            elif e.edge_kind == "external_ref":
                e_color = QColor(pal["orange"])
            elif e.edge_kind in ("unresolved_or_dynamic", "restricted_ref"):
                e_color = QColor(pal["err_fg"])
            elif is_hl and (sel_node or self._highlighted_path_nodes or self._selected_map_edge == e):
                e_color = QColor(pal["accent"])
            else:
                e_color = QColor(pal["border_strong"])

            if not is_hl:
                e_color.setAlpha(60)

            width = (2.8 if in_path else 1.4) + min(3.2, math.log1p(e.ref_count) * 0.65)
            pen = QPen(e_color, width)
            if e.edge_kind in ("external_ref", "unresolved_or_dynamic", "restricted_ref", "object_relationship"):
                pen.setStyle(Qt.PenStyle.DashLine)

            # Anchor on left/right edges of boxes when L->R, else center-offset
            if sx < tx - 20:
                p_start = QPointF(sx + node_w / 2, sy)
                p_end = QPointF(tx - node_w / 2 - 2, ty)
                dx = (p_end.x() - p_start.x()) * 0.45
                ctrl1 = QPointF(p_start.x() + dx, p_start.y())
                ctrl2 = QPointF(p_end.x() - dx, p_end.y())
                path = QPainterPath(p_start)
                path.cubicTo(ctrl1, ctrl2, p_end)
                arrow_prev = ctrl2
            elif sx > tx + 20:
                p_start = QPointF(sx - node_w / 2, sy)
                p_end = QPointF(tx + node_w / 2 + 2, ty)
                arc_y = min(sy, ty) - 48.0
                ctrl = QPointF((p_start.x() + p_end.x()) / 2.0, arc_y)
                path = QPainterPath(p_start)
                path.quadTo(ctrl, p_end)
                arrow_prev = ctrl
            else:
                p_start = QPointF(sx + node_w / 2, sy) if sy != ty else QPointF(sx, sy)
                p_end = QPointF(tx + node_w / 2 + 2, ty) if sy != ty else QPointF(tx, ty)
                ctrl = QPointF(max(sx, tx) + node_w / 2 + 56.0, (sy + ty) / 2.0)
                path = QPainterPath(p_start)
                path.quadTo(ctrl, p_end)
                arrow_prev = ctrl

            e_item = _InteractiveEdgeItem(path, idx, self._on_map_edge_clicked)
            e_item.setPen(pen)
            e_item.setZValue(1.5 if is_hl else 0.5)
            e_item.setToolTip(
                f"{e.source_sheet} → {e.target_sheet}\n"
                f"{e.ref_count:,} ref(s) · {e.edge_kind} · {e.resolution_status}"
            )
            self.map_scene.addItem(e_item)
            _draw_arrowhead(self.map_scene, p_end, arrow_prev, e_color, size=8.0, z_value=1.6 if is_hl else 0.6)
            self._last_map_edges_svg.append(
                (p_start.x(), p_start.y(), p_end.x(), p_end.y(), e_color.name(), "1" if pen.style() == Qt.PenStyle.DashLine else "")
            )

            if is_hl and len(shown_edges) <= 45:
                mid = path.pointAtPercent(0.5)
                cnt_lbl = self.map_scene.addText(f"{e.ref_count:,}")
                cnt_lbl.setDefaultTextColor(e_color)
                cf = QFont()
                cf.setPointSize(7)
                cf.setBold(True)
                cnt_lbl.setFont(cf)
                br = cnt_lbl.boundingRect()
                cnt_lbl.setPos(mid.x() - br.width() / 2, mid.y() - br.height() / 2)
                cnt_lbl.setZValue(2.0)

        # Draw node cards
        for nm in node_names:
            cx, cy = positions[nm]
            sh_obj = sheet_by_name.get(nm) or sheet_by_alias.get(nm)
            if sh_obj is not None:
                role_key = sh_obj.role if sh_obj.accessible else "restricted"
                sub_txt = (
                    tr(self._lang, f"role_{sh_obj.role}")
                    if sh_obj.accessible
                    else tr(self._lang, "coverage_restricted")
                )
                if sh_obj.accessible and sh_obj.formula_cells:
                    sub_txt += f" · {sh_obj.formula_cells:,}f"
                title = sh_obj.name if sh_obj.accessible else f"🔒 {sh_obj.alias}"
                tooltip = (
                    f"{sh_obj.name}\nRole (heuristic): {tr(self._lang, f'role_{sh_obj.role}')}\n"
                    f"Cells: {sh_obj.populated_cells:,} | Formulas: {sh_obj.formula_cells:,}\n"
                    f"Coverage: {sh_obj.coverage}"
                    if sh_obj.accessible
                    else f"{sh_obj.alias}: {sh_obj.restriction_reason}"
                )
            else:
                is_unres = nm.startswith("Dynamic / Unresolved")
                role_key = "unresolved" if is_unres else "external"
                title = nm
                sub_txt = "Dynamic / Unresolved" if is_unres else "External (unverified)"
                tooltip = f"{nm}\n{sub_txt}"

            bg_c, fg_c = _node_palette_colors(pal, role_key)
            is_selected = sel_node == nm or nm in self._highlighted_path_nodes
            dimmed = bool((sel_node or self._highlighted_path_nodes) and nm not in connected_nodes)
            self._last_map_nodes.append((title, cx - node_w / 2, cy - node_h / 2, node_w, node_h, bg_c.name(), fg_c.name()))

            rect_item = _InteractiveNodeItem(
                QRectF(cx - node_w / 2, cy - node_h / 2, node_w, node_h),
                nm,
                self._on_map_node_clicked,
            )
            pen_w = 2.6 if is_selected else 1.5
            pen_c = QColor(pal["ink"]) if is_selected else fg_c
            if dimmed:
                bg_c.setAlpha(95)
                pen_c.setAlpha(95)
            rect_item.setBrush(QBrush(bg_c))
            rect_item.setPen(QPen(pen_c, pen_w))
            rect_item.setToolTip(tooltip)
            rect_item.setZValue(3.0)
            self.map_scene.addItem(rect_item)

            tf = QFont("Segoe UI", 9, QFont.Weight.Bold)
            short_t = QFontMetrics(tf).elidedText(title, Qt.TextElideMode.ElideMiddle, int(node_w - 26))
            t_item = QGraphicsTextItem(short_t)
            t_item.setToolTip(title)
            t_item.setFont(tf)
            t_item.setDefaultTextColor(QColor(pal["ink"]))
            t_item.setPos(cx - node_w / 2 + 10, cy - node_h / 2 + 7)
            t_item.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
            t_item.setZValue(3.1)
            self.map_scene.addItem(t_item)

            short_s = sub_txt if len(sub_txt) <= 28 else sub_txt[:26] + "…"
            s_item = QGraphicsTextItem(short_s)
            sf = QFont("Segoe UI", 8)
            s_item.setFont(sf)
            s_item.setDefaultTextColor(fg_c)
            s_item.setPos(cx - node_w / 2 + 10, cy - node_h / 2 + 30)
            s_item.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
            s_item.setZValue(3.1)
            self.map_scene.addItem(s_item)

        self.map_scene.setSceneRect(self.map_scene.itemsBoundingRect().adjusted(-36, -36, 36, 36))
        if focus:
            self.map_view.centerOn(0.0, 0.0)

    def _populate_map_table(self, edges: list[DependencyEdge]) -> None:
        self._map_table_model.set_edges(edges)
        for col in range(5):
            hdr = self._map_table_model.headerData(col, Qt.Orientation.Horizontal)
            self.map_table.setColumnWidth(col, max(88, self.map_table.fontMetrics().horizontalAdvance(str(hdr or "")) + 32))

    def _on_map_node_clicked(self, node_key: str) -> None:
        self._selected_map_node = None if self._selected_map_node == node_key else node_key
        self._selected_map_edge = None
        self._update_map_selection_strip()
        self._render_workbook_map()

    def _on_map_edge_clicked(self, edge_idx: int) -> None:
        if 0 <= edge_idx < len(self._filtered_map_edges):
            self._selected_map_edge = self._filtered_map_edges[edge_idx]
            self._selected_map_node = None
            self._update_map_selection_strip()
            self._render_workbook_map()

    def _on_map_table_clicked(self, index: QModelIndex) -> None:
        if index.isValid():
            self._on_map_edge_clicked(index.row())

    def _on_map_table_double_clicked(self, index: QModelIndex) -> None:
        r = index.row() if index.isValid() else -1
        if 0 <= r < len(self._filtered_map_edges):
            e = self._filtered_map_edges[r]
            if self._overview:
                for smp in e.sample_refs:
                    m = _SAMPLE_COORD_RE.match(smp)
                    if m:
                        pos = _parse_coord(m.group(2))
                        if pos:
                            self.navigate_to_cell.emit(m.group(1), pos[0], pos[1])
                            return
                if any(s.name == e.target_sheet and s.accessible for s in self._overview.sheets):
                    self.navigate_to_sheet.emit(e.target_sheet)

    def _update_map_selection_strip(self) -> None:
        if self._overview is None or self._intel is None:
            return
        if self._selected_map_node:
            nm = self._selected_map_node
            sh = next((s for s in self._overview.sheets if s.name == nm or s.alias == nm), None)
            gm = self._intel.graph_metrics
            if sh is not None and sh.accessible:
                in_d = gm.in_degree.get(sh.name, 0) if gm else 0
                out_d = gm.out_degree.get(sh.name, 0) if gm else 0
                w_in = gm.weighted_in.get(sh.name, 0) if gm else 0
                w_out = gm.weighted_out.get(sh.name, 0) if gm else 0
                reach = gm.downstream_reach.get(sh.name, 0) if gm else 0
                ev = "; ".join(sh.role_evidence)
                self.map_detail_lbl.setText(
                    f"<b>{sh.name}</b> · {tr(self._lang, f'role_{sh.role}')} (heuristic: {ev}) · "
                    f"Upstream: {in_d} ({w_in:,} refs) · Downstream: {out_d} ({w_out:,} refs, reach {reach}) · "
                    f"Coverage: {tr(self._lang, f'coverage_{sh.coverage}')}"
                )
                self.map_open_sheet_btn.setVisible(True)
                self.map_inspect_btn.setVisible(sh.coverage in ("leading_region", "partial"))
            else:
                self.map_detail_lbl.setText(f"<b>{nm}</b> · External / Unresolved / Restricted reference node")
                self.map_open_sheet_btn.setVisible(False)
                self.map_inspect_btn.setVisible(False)
        elif self._selected_map_edge is not None:
            e = self._selected_map_edge
            samples = ", ".join(e.sample_refs[:4]) or "—"
            self.map_detail_lbl.setText(
                f"<b>{e.source_sheet} → {e.target_sheet}</b> · {e.ref_count:,} ref(s) · "
                f"Kind: {e.edge_kind} · Status: {e.resolution_status} · Examples: {samples}"
            )
            can_open = any(s.name == e.target_sheet and s.accessible for s in self._overview.sheets)
            self.map_open_sheet_btn.setVisible(can_open)
            self.map_inspect_btn.setVisible(False)
        else:
            self.map_detail_lbl.setText("—")
            self.map_open_sheet_btn.setVisible(False)
            self.map_inspect_btn.setVisible(False)

    def _on_map_open_sheet(self) -> None:
        if self._selected_map_node:
            self.navigate_to_sheet.emit(self._selected_map_node)
        elif self._selected_map_edge:
            self.navigate_to_sheet.emit(self._selected_map_edge.target_sheet)

    def _on_map_inspect_further(self) -> None:
        if self._selected_map_node:
            self.inspect_further_requested.emit(self._selected_map_node)

    # ------------------------------------------------------------------ Formula Lineage Rendering
    def _populate_lineage_selector(self) -> None:
        self._lineage_formula_keys.clear()
        self.lin_combo.blockSignals(True)
        self.lin_combo.clear()
        self.lin_combo.addItem(tr(self._lang, "dep_select_formula"), None)
        if self._intel is not None:
            for key, rec in list(self._intel.formula_records.items())[:400]:
                self._lineage_formula_keys.append(key)
                self.lin_combo.addItem(f"{rec.sheet_name}!{rec.coord}   {rec.formula[:44]}", key)
        self.lin_combo.blockSignals(False)

    def _on_lineage_combo_changed(self) -> None:
        key = self.lin_combo.currentData()
        if isinstance(key, tuple) and len(key) == 3:
            self._build_and_show_lineage(key[0], key[1], key[2])

    def _rebuild_current_lineage(self) -> None:
        if self._current_lineage is not None:
            pos = _parse_coord(self._current_lineage.focus_coord)
            if pos:
                self._build_and_show_lineage(self._current_lineage.focus_sheet, pos[0], pos[1])

    def _build_and_show_lineage(self, sheet_name: str, row: int, col: int) -> None:
        if self._overview is None or self._intel is None:
            return
        depth = self.lin_depth_combo.currentData() or 2
        lineage = build_cell_lineage(
            self._overview,
            self._intel,
            sheet_name,
            row,
            col,
            max_upstream_depth=depth,
            max_downstream_depth=depth,
        )
        self.set_lineage_graph(lineage)

    def _on_what_depends_clicked(self) -> None:
        if self._current_lineage is not None:
            pos = _parse_coord(self._current_lineage.focus_coord)
            if pos:
                self.reverse_lineage_requested.emit(self._current_lineage.focus_sheet, pos[0], pos[1])
        else:
            key = self.lin_combo.currentData()
            if isinstance(key, tuple) and len(key) == 3:
                self.reverse_lineage_requested.emit(key[0], key[1], key[2])

    def _on_lineage_open_sheet(self) -> None:
        if self._current_lineage is not None:
            pos = _parse_coord(self._current_lineage.focus_coord)
            if pos:
                self.navigate_to_cell.emit(self._current_lineage.focus_sheet, pos[0], pos[1])

    def _render_lineage_graph(self) -> None:
        self.lin_scene.clear()
        pal = PALETTES.get(self._theme, PALETTES["light"])
        self.lin_scene.setBackgroundBrush(QBrush(QColor(pal["surface"])))

        lin = self._current_lineage
        if lin is None or not lin.nodes:
            txt = self.lin_scene.addText(tr(self._lang, "dep_lineage_empty"))
            txt.setDefaultTextColor(QColor(pal["muted"]))
            self.lin_focus_node_btn.setVisible(False)
            self.lin_jump_btn.setVisible(False)
            return

        by_depth: dict[int, list[LineageNode]] = defaultdict(list)
        for nd in lin.nodes:
            by_depth[nd.depth].append(nd)

        node_w, node_h = 188.0, 54.0
        h_gap, v_gap = 248.0, 74.0
        positions: dict[str, tuple[float, float]] = {}
        depths = sorted(by_depth.keys())
        for col_idx, d in enumerate(depths):
            members = sorted(by_depth[d], key=lambda n: (n.sheet_name, n.coord_label))
            start_y = -((len(members) - 1) * v_gap) / 2.0
            for r_idx, nd in enumerate(members):
                positions[nd.node_id] = (col_idx * h_gap, start_y + r_idx * v_gap)

        for e in lin.edges:
            if e.source_id not in positions or e.target_id not in positions:
                continue
            sx, sy = positions[e.source_id]
            tx, ty = positions[e.target_id]
            p_start = QPointF(sx + node_w / 2, sy)
            p_end = QPointF(tx - node_w / 2 - 2, ty)
            dx = max(32.0, abs(p_end.x() - p_start.x()) * 0.45)
            c1 = QPointF(p_start.x() + dx, p_start.y())
            c2 = QPointF(p_end.x() - dx, p_end.y())
            path = QPainterPath(p_start)
            path.cubicTo(c1, c2, p_end)

            is_spec = e.resolution_status in ("external_unverified", "detected_unverified", "unresolved", "restricted", "dynamic")
            e_col = QColor(pal["warn_fg"] if e.resolution_status in ("external_unverified", "detected_unverified") else pal["err_fg"] if is_spec else pal["accent"])
            pen = QPen(e_col, 1.8)
            if is_spec:
                pen.setStyle(Qt.PenStyle.DashLine)
            item = QGraphicsPathItem(path)
            item.setPen(pen)
            item.setToolTip(f"{e.ref_kind} ({e.resolution_status})")
            item.setZValue(1.0)
            self.lin_scene.addItem(item)
            _draw_arrowhead(self.lin_scene, p_end, c2, e_col, size=8.0, z_value=1.1)

        node_by_id = {nd.node_id: nd for nd in lin.nodes}
        for nd in lin.nodes:
            cx, cy = positions[nd.node_id]
            bg_c, fg_c = _node_palette_colors(pal, nd.node_kind)
            is_sel = self._selected_lineage_node is not None and self._selected_lineage_node.node_id == nd.node_id
            rect = _InteractiveNodeItem(
                QRectF(cx - node_w / 2, cy - node_h / 2, node_w, node_h),
                nd.node_id,
                lambda nid, _map=node_by_id: self._on_lineage_node_clicked(_map.get(nid)),
            )
            rect.setBrush(QBrush(bg_c))
            rect.setPen(QPen(QColor(pal["ink"]) if (nd.is_focus or is_sel) else fg_c, 2.8 if (nd.is_focus or is_sel) else 1.5))
            rect.setToolTip(
                f"{nd.display_label}\nKind: {nd.node_kind} ({nd.resolution_status})"
                + (f"\nFormula: {nd.formula}" if nd.formula else "")
            )
            rect.setZValue(2.0)
            self.lin_scene.addItem(rect)

            t1 = nd.display_label if len(nd.display_label) <= 23 else nd.display_label[:21] + "…"
            lbl1 = QGraphicsTextItem(t1)
            f1 = QFont()
            f1.setBold(True)
            f1.setPointSize(8)
            lbl1.setFont(f1)
            lbl1.setDefaultTextColor(QColor(pal["ink"]))
            lbl1.setPos(cx - node_w / 2 + 8, cy - node_h / 2 + 6)
            lbl1.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
            lbl1.setZValue(2.1)
            self.lin_scene.addItem(lbl1)

            sub = (
                f"Val: {nd.cached_display}" if nd.formula and nd.has_cached_value and nd.cached_display
                else nd.node_kind
            )
            t2 = sub if len(sub) <= 26 else sub[:24] + "…"
            lbl2 = QGraphicsTextItem(t2)
            f2 = QFont()
            f2.setPointSize(7)
            lbl2.setFont(f2)
            lbl2.setDefaultTextColor(fg_c)
            lbl2.setPos(cx - node_w / 2 + 8, cy - node_h / 2 + 27)
            lbl2.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
            lbl2.setZValue(2.1)
            self.lin_scene.addItem(lbl2)

        self.lin_scene.setSceneRect(self.lin_scene.itemsBoundingRect().adjusted(-30, -30, 30, 30))

        # Update detail & impact summary
        focus_node = next((n for n in lin.nodes if n.is_focus), None)
        shown_node = self._selected_lineage_node or focus_node
        self._update_lineage_detail(shown_node)

        cycle_txt = (
            f" · ⚠ Confirmed cell cycle: {' → '.join(lin.cell_cycle_path)}"
            if lin.cell_cycle_detected
            else ""
        )
        imp_sheets = ", ".join(lin.impacted_sheets[:6]) if lin.impacted_sheets else "None observed"
        self.lin_impact_lbl.setText(
            f"Direct dependents: {len(lin.direct_dependents)} · Impacted sheets: {imp_sheets} · "
            f"{lin.coverage_note} ({tr(self._lang, 'dep_impact_disclaimer')}){cycle_txt}"
        )

    def _on_lineage_node_clicked(self, node: LineageNode | None) -> None:
        self._selected_lineage_node = node
        self._render_lineage_graph()

    def _update_lineage_detail(self, node: LineageNode | None) -> None:
        if node is None:
            self.lin_detail_lbl.setText(tr(self._lang, "dep_lineage_empty"))
            self.lin_focus_node_btn.setVisible(False)
            self.lin_jump_btn.setVisible(False)
            return
        f_txt = f" · Formula: <code>{node.formula}</code>" if node.formula else ""
        c_txt = (
            f" · Value: {node.cached_display}"
            if node.has_cached_value and node.cached_display
            else (" · [no cached value]" if node.formula and not node.has_cached_value else "")
        )
        self.lin_detail_lbl.setText(
            f"<b>{node.display_label}</b> ({node.node_kind} · {node.resolution_status}){f_txt}{c_txt}"
        )
        pos = _parse_coord(node.coord_label)
        can_jump = pos is not None and node.node_kind in ("focus", "input_cell", "formula_cell")
        self.lin_jump_btn.setVisible(can_jump)
        self.lin_focus_node_btn.setVisible(can_jump and not node.is_focus)

    def _on_focus_selected_lineage_node(self) -> None:
        if self._selected_lineage_node is None:
            return
        pos = _parse_coord(self._selected_lineage_node.coord_label)
        if pos:
            self.focus_formula_lineage(self._selected_lineage_node.sheet_name, pos[0], pos[1])

    def _on_jump_selected_lineage_node(self) -> None:
        nd = self._selected_lineage_node or (
            next((n for n in self._current_lineage.nodes if n.is_focus), None)
            if self._current_lineage
            else None
        )
        if nd is not None:
            pos = _parse_coord(nd.coord_label)
            if pos:
                self.navigate_to_cell.emit(nd.sheet_name, pos[0], pos[1])

    # ------------------------------------------------------------------ External Links Rendering
    def _render_external_links(self) -> None:
        self.ext_scene.clear()
        pal = PALETTES.get(self._theme, PALETTES["light"])
        self.ext_scene.setBackgroundBrush(QBrush(QColor(pal["surface"])))

        links = self._intel.external_links if self._intel else []
        self._ext_table_model.set_links(links)

        if not links or self._overview is None:
            txt = self.ext_scene.addText(tr(self._lang, "dep_ext_empty"))
            txt.setDefaultTextColor(QColor(pal["muted"]))
            return

        # Simple hub graph: External Inputs (left) -> Inspected Workbook (right)
        unique_ext = []
        seen = set()
        for it in links:
            key = (it.workbook_identity, it.link_type)
            if key not in seen:
                seen.add(key)
                unique_ext.append(it)
            if len(unique_ext) >= 12:
                break

        hub_x, hub_y = 320.0, 0.0
        hub_w, hub_h = 210.0, 62.0
        hub = _InteractiveNodeItem(QRectF(hub_x - hub_w / 2, hub_y - hub_h / 2, hub_w, hub_h), self._overview.file_name, None)
        hub.setBrush(QBrush(QColor(pal["accent_soft"])))
        hub.setPen(QPen(QColor(pal["accent"]), 2.0))
        self.ext_scene.addItem(hub)
        h_lbl = QGraphicsTextItem(self._overview.file_name[:26])
        hf = QFont()
        hf.setBold(True)
        h_lbl.setFont(hf)
        h_lbl.setDefaultTextColor(QColor(pal["ink"]))
        h_lbl.setPos(hub_x - hub_w / 2 + 10, hub_y - 14)
        self.ext_scene.addItem(h_lbl)

        v_gap = 68.0
        start_y = -((len(unique_ext) - 1) * v_gap) / 2.0
        node_w, node_h = 210.0, 48.0
        for idx, it in enumerate(unique_ext):
            nx, ny = 0.0, start_y + idx * v_gap
            p_start = QPointF(nx + node_w / 2, ny)
            p_end = QPointF(hub_x - hub_w / 2 - 2, hub_y)
            path = QPainterPath(p_start)
            c1 = QPointF(nx + node_w / 2 + 55, ny)
            c2 = QPointF(hub_x - hub_w / 2 - 55, hub_y)
            path.cubicTo(c1, c2, p_end)
            e_col = QColor(pal["node_external_fg"])
            p_item = QGraphicsPathItem(path)
            p_item.setPen(QPen(e_col, 1.7, Qt.PenStyle.DashLine))
            self.ext_scene.addItem(p_item)
            _draw_arrowhead(self.ext_scene, p_end, c2, e_col, size=8.0)

            bg_c, fg_c = _node_palette_colors(pal, "external")
            n_item = _InteractiveNodeItem(QRectF(nx - node_w / 2, ny - node_h / 2, node_w, node_h), it.workbook_identity, None)
            n_item.setBrush(QBrush(bg_c))
            n_item.setPen(QPen(fg_c, 1.5))
            n_item.setToolTip(f"{it.workbook_identity}\n{it.masked_target}\n{it.detail}")
            self.ext_scene.addItem(n_item)

            t1 = QGraphicsTextItem(it.workbook_identity[:24])
            tf = QFont()
            tf.setBold(True)
            tf.setPointSize(8)
            t1.setFont(tf)
            t1.setDefaultTextColor(QColor(pal["ink"]))
            t1.setPos(nx - node_w / 2 + 8, ny - node_h / 2 + 5)
            self.ext_scene.addItem(t1)

            t2 = QGraphicsTextItem(f"{it.link_type} · {it.resolution_status}".replace("_", " ")[:30])
            sf = QFont()
            sf.setPointSize(7)
            t2.setFont(sf)
            t2.setDefaultTextColor(fg_c)
            t2.setPos(nx - node_w / 2 + 8, ny - node_h / 2 + 24)
            self.ext_scene.addItem(t2)

        self.ext_scene.setSceneRect(self.ext_scene.itemsBoundingRect().adjusted(-30, -30, 30, 30))

    def _on_ext_table_double_clicked(self, index: QModelIndex) -> None:
        if self._intel is None or self._overview is None or not index.isValid():
            return
        r = index.row()
        if 0 <= r < len(self._intel.external_links):
            link = self._intel.external_links[r]
            if any(s.name == link.referring_sheet and s.accessible for s in self._overview.sheets):
                if link.sample_coords:
                    pos = _parse_coord(link.sample_coords[0])
                    if pos:
                        self.navigate_to_cell.emit(link.referring_sheet, pos[0], pos[1])
                        return
                self.navigate_to_sheet.emit(link.referring_sheet)

    # ------------------------------------------------------------------ Matrix Interactions
    def _on_matrix_filter_changed(self, text: str) -> None:
        self.matrix_model.apply_filter(text)

    def _on_matrix_cell_selected(self, current: QModelIndex, _prev: QModelIndex) -> None:
        if not current.isValid():
            self.mat_detail_lbl.setText("—")
            self.mat_jump_btn.setVisible(False)
            return
        info = self.matrix_model.entry_info(current.row(), current.column())
        if info is None:
            return
        src, tgt, cnt, samples = info
        smp_txt = ", ".join(samples[:3]) if samples else "—"
        self.mat_detail_lbl.setText(
            f"<b>{src.name} → {tgt.name}</b> · Observed refs: {cnt:,} · Examples: {smp_txt}"
        )
        self.mat_jump_btn.setVisible(tgt.accessible and src.name != tgt.name)

    def _on_matrix_jump(self) -> None:
        idx = self.matrix_table.currentIndex()
        if not idx.isValid():
            return
        info = self.matrix_model.entry_info(idx.row(), idx.column())
        if info is None:
            return
        _, tgt, _, samples = info
        for smp in samples:
            m = _SAMPLE_COORD_RE.match(smp)
            if m:
                pos = _parse_coord(m.group(2))
                if pos:
                    self.navigate_to_cell.emit(m.group(1), pos[0], pos[1])
                    return
        if tgt.accessible:
            self.navigate_to_sheet.emit(tgt.name)
