import math
import os
import tempfile
import time
from qgis.PyQt.QtCore import Qt, QCoreApplication
from qgis.PyQt.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)
from qgis.core import (
    QgsCoordinateTransformContext,
    QgsProcessingContext,
    QgsProcessingFeedback,
    QgsProject,
    QgsRasterLayer,
    QgsVectorFileWriter,
    QgsVectorLayer,
)

from ..core.contours import generate_and_filter_contours
from ..core.dem_tools import (
    FILTER_LABELS,
    apply_focal_filter,
    compute_slope,
    configure_gdal_performance,
    inspect_dem,
    resample_dem,
)
from ..core.global_dem_client import (
    GLOBAL_DATASET_LABELS,
    download_global_dem,
    reproject_dem_to_metric,
    transform_extent_to_4326,
)
from ..core.grid_ri import (
    RI_FIELDS,
    compute_ri_grid,
    compute_ri_square_direct,
    estimate_grid_cell_count,
    rasterize_ri_grid,
)
from ..core.gugik_client import (
    download_and_merge_wfs_sheets,
    download_gugik_wcs,
    query_gugik_wfs_sheets,
    transform_extent_to_2180,
)
from ..core.i18n import get_language, set_language, tr
from ..core.statistics import (
    COMP_LABELS,
    DESC_LABELS,
    compare_raster_files,
    compare_vector_layers,
    compute_descriptive_stats,
    export_stats_csv,
    extract_raster_values,
    extract_vector_field_values,
)
from .histogram_dialog import HistogramDialog
from .settings_dialog import SettingsDialog


class _DialogFeedback(QgsProcessingFeedback):
    """Przekazuje postęp i komunikaty z silnika obliczeniowego do okna dialogowego (z ograniczaniem odświeżania UI)."""

    def __init__(self, progress_bar: QProgressBar, log_widget: QPlainTextEdit):
        super().__init__()
        self._bar = progress_bar
        self._log = log_widget
        self._last_pct = -1
        self._last_flush = 0.0

    def _maybe_flush(self, force: bool = False):
        now = time.monotonic()
        if force or (now - self._last_flush) >= 0.15:
            self._last_flush = now
            QCoreApplication.processEvents()

    def setProgress(self, progress):
        pct = max(0, min(100, int(progress)))
        if pct != self._last_pct:
            self._last_pct = pct
            self._bar.setValue(pct)
            self._maybe_flush(force=(pct in (0, 100)))

    def pushInfo(self, info):
        self._log.appendPlainText(f"[INFO] {info}")
        self._maybe_flush()

    def pushWarning(self, warning):
        self._log.appendPlainText(f"[UWAGA] {warning}")
        self._maybe_flush(force=True)

    def reportError(self, error, fatalError=False):
        self._log.appendPlainText(f"[BŁĄD] {error}")
        self._maybe_flush(force=True)


class ReliefIndexDialog(QDialog):
    def __init__(self, iface, parent=None):
        super().__init__(parent)
        self.iface = iface
        self.resize(840, 700)

        self._current_meta = None
        self._last_desc_stats = None
        self._last_comp_stats = None
        self._last_stats_label = ""
        self._last_raster_path = None
        self._last_ri_field = "RI_m_m2"
        self._wfs_sheets = []

        self._build_ui()
        self.refresh_layers()

    def _build_ui(self):
        self.setWindowTitle(tr("plugin_title"))

        main_layout = QVBoxLayout(self)

        # Górny pasek: przełącznik języka PL/ENG + Ustawienia API/URL
        top_bar = QHBoxLayout()
        top_bar.addWidget(QLabel(tr("lang_label")))
        self.cmb_lang = QComboBox()
        self.cmb_lang.addItem("Polski (PL)", "pl")
        self.cmb_lang.addItem("English (ENG)", "en")
        idx_lang = 0 if get_language() == "pl" else 1
        self.cmb_lang.setCurrentIndex(idx_lang)
        self.cmb_lang.currentIndexChanged.connect(self._on_language_changed)
        top_bar.addWidget(self.cmb_lang)
        top_bar.addStretch()

        self.btn_settings = QPushButton(tr("btn_settings"))
        self.btn_settings.clicked.connect(self._open_settings)
        top_bar.addWidget(self.btn_settings)
        main_layout.addLayout(top_bar)

        self.tabs = QTabWidget()
        main_layout.addWidget(self.tabs)

        self._build_tab_input()
        self._build_tab_grid_contours()
        self._build_tab_filters()
        self._build_tab_outputs()
        self._build_tab_stats()

        self.progress_bar = QProgressBar()
        self.progress_bar.setValue(0)
        main_layout.addWidget(self.progress_bar)

        self.log_box = QPlainTextEdit()
        self.log_box.setReadOnly(True)
        self.log_box.setMaximumHeight(95)
        self.log_box.setPlaceholderText(tr("log_placeholder"))
        main_layout.addWidget(self.log_box)

        btn_row = QHBoxLayout()
        self.btn_run = QPushButton(tr("btn_run"))
        self.btn_run.setStyleSheet(
            "QPushButton { background-color: #1e3a5f; color: #ffffff; font-weight: bold; border: 1px solid #162d4a; border-radius: 4px; padding: 8px 16px; } QPushButton:hover { background-color: #2b5080; } QPushButton:pressed { background-color: #162d4a; } QPushButton:disabled { background-color: #a0aec0; color: #edf2f7; border: 1px solid #a0aec0; }"
        )
        self.btn_run.clicked.connect(self.run_pipeline)

        self.btn_close = QPushButton(tr("btn_close"))
        self.btn_close.clicked.connect(self.close)

        btn_row.addStretch()
        btn_row.addWidget(self.btn_run)
        btn_row.addWidget(self.btn_close)
        main_layout.addLayout(btn_row)

    def _on_language_changed(self):
        new_lang = self.cmb_lang.currentData()
        if new_lang and new_lang != get_language():
            set_language(new_lang)
            QMessageBox.information(
                self,
                "Language / Język",
                "Zapisano język / Language saved.\nZamknij i otwórz ponownie okno wtyczki, aby zastosować pełne tłumaczenie.\nReopen the plugin window to apply the full translation.",
            )

    def _open_settings(self):
        dlg = SettingsDialog(self)
        dlg.exec()

    # ------------------------------------------------------------------
    # ZAKŁADKA 1: Dane wejściowe (Lokalne + GUGiK WCS/WFS + Globalne 30m)
    # ------------------------------------------------------------------
    def _build_tab_input(self):
        tab = QWidget()
        layout = QVBoxLayout(tab)

        src_group = QGroupBox(tr("grp_source"))
        src_v = QVBoxLayout(src_group)

        mode_row = QHBoxLayout()
        self.cmb_src_mode = QComboBox()
        self.cmb_src_mode.addItems([tr("src_local"), tr("src_gugik"), tr("src_global")])
        mode_row.addWidget(self.cmb_src_mode, 1)
        src_v.addLayout(mode_row)

        self.src_stack = QStackedWidget()
        self.cmb_src_mode.currentIndexChanged.connect(self.src_stack.setCurrentIndex)
        src_v.addWidget(self.src_stack)

        # --- Strona 0: Lokalny DEM ---
        p_local = QWidget()
        f_local = QFormLayout(p_local)
        layer_row = QHBoxLayout()
        self.cmb_dem_layer = QComboBox()
        self.cmb_dem_layer.currentIndexChanged.connect(self._on_dem_changed)
        self.btn_refresh_layers = QPushButton(tr("btn_refresh"))
        self.btn_refresh_layers.clicked.connect(self.refresh_layers)
        layer_row.addWidget(self.cmb_dem_layer, 1)
        layer_row.addWidget(self.btn_refresh_layers)
        f_local.addRow(tr("lbl_qgis_layer"), layer_row)

        file_row = QHBoxLayout()
        self.txt_dem_file = QLineEdit()
        self.txt_dem_file.setPlaceholderText(tr("ph_disk_file"))
        self.txt_dem_file.textChanged.connect(self._on_dem_changed)
        btn_browse_dem = QPushButton(tr("btn_browse"))
        btn_browse_dem.clicked.connect(self._browse_dem_file)
        file_row.addWidget(self.txt_dem_file, 1)
        file_row.addWidget(btn_browse_dem)
        f_local.addRow(tr("lbl_disk_file"), file_row)
        self.src_stack.addWidget(p_local)

        # --- Strona 1: GUGiK (WCS + WFS) ---
        p_gugik = QWidget()
        f_gugik = QFormLayout(p_gugik)

        ext_row_g = QHBoxLayout()
        self.cmb_gugik_ext = QComboBox()
        self.cmb_gugik_ext.addItems([tr("ext_canvas"), tr("ext_layer")])
        self.cmb_gugik_mask = QComboBox()
        ext_row_g.addWidget(self.cmb_gugik_ext, 1)
        ext_row_g.addWidget(self.cmb_gugik_mask, 1)
        f_gugik.addRow(tr("gugik_extent"), ext_row_g)

        wcs_row = QHBoxLayout()
        self.cmb_gugik_res = QComboBox()
        self.cmb_gugik_res.addItems(["1×1 m (PL-EVRF2007-NH)", "5×5 m (PL-EVRF2007-NH)"])
        btn_wcs = QPushButton(tr("btn_gugik_wcs"))
        btn_wcs.clicked.connect(self._download_gugik_wcs_ui)
        wcs_row.addWidget(self.cmb_gugik_res, 1)
        wcs_row.addWidget(btn_wcs)
        f_gugik.addRow(tr("gugik_res"), wcs_row)

        wfs_btn_row = QHBoxLayout()
        btn_wfs_search = QPushButton(tr("btn_gugik_wfs_search"))
        btn_wfs_search.clicked.connect(self._search_gugik_wfs_ui)
        btn_wfs_dl = QPushButton(tr("btn_gugik_wfs_dl"))
        btn_wfs_dl.clicked.connect(self._download_gugik_wfs_ui)
        wfs_btn_row.addWidget(btn_wfs_search)
        wfs_btn_row.addWidget(btn_wfs_dl)
        f_gugik.addRow("WFS Skorowidze:", wfs_btn_row)

        self.tbl_wfs = QTableWidget(0, 4)
        self.tbl_wfs.setHorizontalHeaderLabels(["Godło", "Rok", "Układ wys.", "Rozdzielczość"])
        self.tbl_wfs.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tbl_wfs.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl_wfs.setSelectionMode(QAbstractItemView.SelectionMode.MultiSelection)
        self.tbl_wfs.setMaximumHeight(95)
        f_gugik.addRow(self.tbl_wfs)
        self.src_stack.addWidget(p_gugik)

        # --- Strona 2: Modele globalne (30 m) ---
        p_glob = QWidget()
        f_glob = QFormLayout(p_glob)

        ext_row_gl = QHBoxLayout()
        self.cmb_glob_ext = QComboBox()
        self.cmb_glob_ext.addItems([tr("ext_canvas"), tr("ext_layer")])
        self.cmb_glob_mask = QComboBox()
        ext_row_gl.addWidget(self.cmb_glob_ext, 1)
        ext_row_gl.addWidget(self.cmb_glob_mask, 1)
        f_glob.addRow(tr("gugik_extent"), ext_row_gl)

        self.cmb_glob_ds = QComboBox()
        self.cmb_glob_ds.addItems(GLOBAL_DATASET_LABELS)
        f_glob.addRow(tr("global_dataset"), self.cmb_glob_ds)

        reproj_row = QHBoxLayout()
        self.cmb_glob_crs = QComboBox()
        self.cmb_glob_crs.addItems([tr("crs_auto_utm"), tr("crs_2180"), tr("crs_none")])
        btn_glob_dl = QPushButton(tr("btn_global_dl"))
        btn_glob_dl.clicked.connect(self._download_global_ui)
        reproj_row.addWidget(self.cmb_glob_crs, 1)
        reproj_row.addWidget(btn_glob_dl)
        f_glob.addRow(tr("global_crs_mode"), reproj_row)
        self.src_stack.addWidget(p_glob)

        layout.addWidget(src_group)

        # Panel automatycznej inspekcji rastra
        meta_group = QGroupBox(tr("grp_meta"))
        meta_form = QFormLayout(meta_group)
        self.lbl_crs = QLabel("—")
        self.lbl_res = QLabel("—")
        self.lbl_thresh = QLabel("—")
        self.lbl_suggest = QLabel("—")
        self.btn_reproject = QPushButton(tr("btn_reproject"))
        self.btn_reproject.setVisible(False)
        self.btn_reproject.clicked.connect(self._reproject_current_dem)

        crs_row = QHBoxLayout()
        crs_row.addWidget(self.lbl_crs, 1)
        crs_row.addWidget(self.btn_reproject)
        meta_form.addRow(tr("lbl_crs"), crs_row)
        meta_form.addRow(tr("lbl_res"), self.lbl_res)
        meta_form.addRow(tr("lbl_thresh"), self.lbl_thresh)
        meta_form.addRow(tr("lbl_suggest"), self.lbl_suggest)
        layout.addWidget(meta_group)

        # Resampling
        resamp_group = QGroupBox(tr("grp_resamp"))
        resamp_form = QFormLayout(resamp_group)

        self.chk_resample = QCheckBox(tr("chk_resample"))
        self.chk_resample.toggled.connect(self._update_grid_warnings)
        resamp_form.addRow(self.chk_resample)

        self.spn_target_res = QDoubleSpinBox()
        self.spn_target_res.setRange(0.1, 1000.0)
        self.spn_target_res.setDecimals(2)
        self.spn_target_res.setValue(10.0)
        self.spn_target_res.setSuffix(" m")
        self.spn_target_res.valueChanged.connect(self._update_grid_warnings)
        resamp_form.addRow(tr("lbl_target_res"), self.spn_target_res)

        self.lbl_upsample_warn = QLabel("")
        self.lbl_upsample_warn.setWordWrap(True)
        self.lbl_upsample_warn.setStyleSheet("color: #b7791f; font-weight: bold;")
        resamp_form.addRow(self.lbl_upsample_warn)

        layout.addWidget(resamp_group)
        layout.addStretch()
        self.tabs.addTab(tab, tr("tab_input"))

    # ------------------------------------------------------------------
    # ZAKŁADKA 2: Poziomice i Siatka
    # ------------------------------------------------------------------
    def _build_tab_grid_contours(self):
        tab = QWidget()
        layout = QVBoxLayout(tab)

        cnt_group = QGroupBox(tr("grp_contours"))
        cnt_form = QFormLayout(cnt_group)

        self.spn_interval = QDoubleSpinBox()
        self.spn_interval.setRange(0.01, 500.0)
        self.spn_interval.setDecimals(2)
        self.spn_interval.setValue(1.0)
        self.spn_interval.setSuffix(" m")
        cnt_form.addRow(tr("lbl_interval"), self.spn_interval)

        self.lbl_mult_k = QLabel(tr("lbl_mult_k"))
        self.spn_mult_k = QDoubleSpinBox()
        self.spn_mult_k.setRange(0.1, 20.0)
        self.spn_mult_k.setDecimals(2)
        self.spn_mult_k.setValue(1.0)
        self.spn_mult_k.valueChanged.connect(self._update_grid_warnings)
        cnt_form.addRow(self.lbl_mult_k, self.spn_mult_k)

        self.chk_custom_thresh = QCheckBox(tr("chk_custom_thresh"))
        self.lbl_custom_thresh = QLabel(tr("lbl_custom_thresh"))
        self.lbl_custom_thresh.setEnabled(False)
        self.spn_custom_thresh = QDoubleSpinBox()
        self.spn_custom_thresh.setRange(0.01, 10000.0)
        self.spn_custom_thresh.setDecimals(2)
        self.spn_custom_thresh.setValue(3.14)
        self.spn_custom_thresh.setSuffix(" m")
        self.spn_custom_thresh.setEnabled(False)
        self.spn_custom_thresh.valueChanged.connect(self._update_grid_warnings)
        self.chk_custom_thresh.toggled.connect(self._on_custom_thresh_toggled)
        cnt_form.addRow(self.chk_custom_thresh)
        cnt_form.addRow(self.lbl_custom_thresh, self.spn_custom_thresh)

        self.chk_closed_only = QCheckBox(tr("chk_closed_only"))
        self.chk_closed_only.setChecked(True)
        cnt_form.addRow(self.chk_closed_only)
        layout.addWidget(cnt_group)

        grid_group = QGroupBox(tr("grp_grid"))
        grid_form = QFormLayout(grid_group)

        self.cmb_grid_type = QComboBox()
        self.cmb_grid_type.addItems([tr("grid_sq"), tr("grid_hex")])
        grid_form.addRow(tr("lbl_grid_type"), self.cmb_grid_type)

        grid_size_row = QHBoxLayout()
        self.spn_grid_size = QDoubleSpinBox()
        self.spn_grid_size.setRange(1.0, 100000.0)
        self.spn_grid_size.setDecimals(2)
        self.spn_grid_size.setValue(50.0)
        self.spn_grid_size.setSuffix(" m")
        self.spn_grid_size.valueChanged.connect(self._update_grid_warnings)
        btn_apply_suggest = QPushButton(tr("btn_use_suggest"))
        btn_apply_suggest.clicked.connect(self._apply_suggested_grid)
        grid_size_row.addWidget(self.spn_grid_size, 1)
        grid_size_row.addWidget(btn_apply_suggest)
        grid_form.addRow(tr("lbl_grid_size"), grid_size_row)

        self.lbl_grid_warn = QLabel("")
        self.lbl_grid_warn.setWordWrap(True)
        grid_form.addRow(self.lbl_grid_warn)

        self.spn_min_cov = QDoubleSpinBox()
        self.spn_min_cov.setRange(0.01, 1.0)
        self.spn_min_cov.setSingleStep(0.05)
        self.spn_min_cov.setDecimals(2)
        self.spn_min_cov.setValue(0.75)
        grid_form.addRow(tr("lbl_min_cov"), self.spn_min_cov)

        self.cmb_raster_field = QComboBox()
        self.cmb_raster_field.addItems([
            "RI_m_m2 (m/m²)",
            "RI_m_ar (m/ar)",
            "RI_m_ha (m/ha)",
            "RI_m_km2 (m/km²)",
            "RI_km_km2 (km/km²)",
        ])
        grid_form.addRow(tr("lbl_raster_unit"), self.cmb_raster_field)

        self.chk_slope_pct = QCheckBox(tr("chk_slope_pct"))
        grid_form.addRow(self.chk_slope_pct)

        layout.addWidget(grid_group)
        layout.addStretch()
        self.tabs.addTab(tab, tr("tab_grid"))

    # ------------------------------------------------------------------
    # ZAKŁADKA 3: Filtry strefowe
    # ------------------------------------------------------------------
    def _build_tab_filters(self):
        tab = QWidget()
        layout = QVBoxLayout(tab)

        grp_a = QGroupBox(tr("grp_stage_a"))
        form_a = QFormLayout(grp_a)
        self.chk_stage_a = QCheckBox(tr("chk_stage_a"))
        self.chk_stage_a.setChecked(True)
        form_a.addRow(self.chk_stage_a)

        self.cmb_flt_a = QComboBox()
        self.cmb_flt_a.addItems(FILTER_LABELS)
        form_a.addRow(tr("lbl_flt_stat"), self.cmb_flt_a)

        row_a = QHBoxLayout()
        self.spn_win_a = QDoubleSpinBox()
        self.spn_win_a.setRange(1.0, 5000.0)
        self.spn_win_a.setDecimals(1)
        self.spn_win_a.setValue(3.0)
        self.cmb_unit_a = QComboBox()
        self.cmb_unit_a.addItems([tr("unit_px"), tr("unit_m")])
        row_a.addWidget(self.spn_win_a, 1)
        row_a.addWidget(self.cmb_unit_a)
        form_a.addRow(tr("lbl_flt_win"), row_a)
        layout.addWidget(grp_a)

        grp_b = QGroupBox(tr("grp_stage_b"))
        form_b = QFormLayout(grp_b)
        self.chk_stage_b = QCheckBox(tr("chk_stage_b"))
        self.chk_stage_b.setChecked(True)
        form_b.addRow(self.chk_stage_b)

        self.cmb_flt_b = QComboBox()
        self.cmb_flt_b.addItems(FILTER_LABELS)
        form_b.addRow(tr("lbl_flt_stat"), self.cmb_flt_b)

        row_b = QHBoxLayout()
        self.spn_win_b = QDoubleSpinBox()
        self.spn_win_b.setRange(1.0, 50000.0)
        self.spn_win_b.setDecimals(1)
        self.spn_win_b.setValue(3.0)
        self.cmb_unit_b = QComboBox()
        self.cmb_unit_b.addItems([tr("unit_px"), tr("unit_m")])
        row_b.addWidget(self.spn_win_b, 1)
        row_b.addWidget(self.cmb_unit_b)
        form_b.addRow(tr("lbl_flt_win"), row_b)
        layout.addWidget(grp_b)

        grp_dual = QGroupBox(tr("grp_dual"))
        v_dual = QVBoxLayout(grp_dual)
        self.chk_dual_run = QCheckBox(tr("chk_dual"))
        self.chk_dual_run.setChecked(False)
        v_dual.addWidget(self.chk_dual_run)

        self.lbl_dual_warn = QLabel("")
        self.lbl_dual_warn.setWordWrap(True)
        self.lbl_dual_warn.setStyleSheet("color: #c53030; font-weight: bold;")
        self.lbl_dual_warn.setVisible(False)
        v_dual.addWidget(self.lbl_dual_warn)

        self.chk_stage_a.toggled.connect(self._update_dual_warning)
        self.chk_stage_b.toggled.connect(self._update_dual_warning)
        self.chk_dual_run.toggled.connect(self._update_dual_warning)
        layout.addWidget(grp_dual)

        layout.addStretch()
        self.tabs.addTab(tab, tr("tab_filters"))

    # ------------------------------------------------------------------
    # ZAKŁADKA 4: Wyniki i Zapis + Histogram
    # ------------------------------------------------------------------
    def _build_tab_outputs(self):
        tab = QWidget()
        layout = QVBoxLayout(tab)

        out_group = QGroupBox(tr("grp_out_paths"))
        form = QFormLayout(out_group)

        self.txt_out_grid = self._make_save_row(form, tr("lbl_out_grid"), "GeoPackage (*.gpkg);;Shapefile (*.shp)")
        self.txt_out_raster = self._make_save_row(form, tr("lbl_out_raster"), "GeoTIFF (*.tif)")
        self.txt_out_contours = self._make_save_row(form, tr("lbl_out_contours"), "GeoPackage (*.gpkg);;Shapefile (*.shp)")
        self.txt_out_slope = self._make_save_row(form, tr("lbl_out_slope"), "GeoTIFF (*.tif)")
        self.txt_out_rejected = self._make_save_row(form, tr("lbl_out_rejected"), "GeoPackage (*.gpkg);;Shapefile (*.shp)")
        layout.addWidget(out_group)

        load_group = QGroupBox(tr("grp_load"))
        v_load = QVBoxLayout(load_group)
        self.chk_load_grid = QCheckBox(tr("chk_load_grid"))
        self.chk_load_grid.setChecked(True)
        self.chk_load_raster = QCheckBox(tr("chk_load_raster"))
        self.chk_load_raster.setChecked(True)
        self.chk_load_contours = QCheckBox(tr("chk_load_contours"))
        self.chk_load_contours.setChecked(True)
        self.chk_load_slope = QCheckBox(tr("chk_load_slope"))
        self.chk_load_slope.setChecked(False)
        self.chk_load_rejected = QCheckBox(tr("chk_load_rejected"))
        self.chk_load_rejected.setChecked(False)

        for chk in (
            self.chk_load_grid,
            self.chk_load_raster,
            self.chk_load_contours,
            self.chk_load_slope,
            self.chk_load_rejected,
        ):
            v_load.addWidget(chk)
        layout.addWidget(load_group)

        hist_group = QGroupBox(tr("grp_hist"))
        hist_layout = QVBoxLayout(hist_group)

        self.chk_show_histogram = QCheckBox(tr("chk_show_hist"))
        self.chk_show_histogram.setChecked(False)
        hist_layout.addWidget(self.chk_show_histogram)

        hist_layer_row = QHBoxLayout()
        hist_layer_row.addWidget(QLabel(tr("lbl_hist_layer")))
        self.cmb_hist_layer = QComboBox()
        hist_layer_row.addWidget(self.cmb_hist_layer, 1)
        hist_layout.addLayout(hist_layer_row)

        hist_row = QHBoxLayout()
        hist_row.addWidget(QLabel(tr("lbl_hist_bins")))
        self.spn_hist_bins = QSpinBox()
        self.spn_hist_bins.setRange(2, 100)
        self.spn_hist_bins.setValue(20)
        hist_row.addWidget(self.spn_hist_bins)
        hist_row.addStretch()

        self.btn_open_histogram = QPushButton(tr("btn_open_hist"))
        self.btn_open_histogram.clicked.connect(self._open_histogram_manual)
        hist_row.addWidget(self.btn_open_histogram)
        hist_layout.addLayout(hist_row)

        layout.addWidget(hist_group)
        layout.addStretch()
        self.tabs.addTab(tab, tr("tab_outputs"))

    def _make_save_row(self, form_layout, label_text, file_filter):
        row = QHBoxLayout()
        line = QLineEdit()
        line.setPlaceholderText(tr("ph_temp"))
        btn = QPushButton(tr("btn_save_as"))
        btn.clicked.connect(lambda: self._browse_save_file(line, file_filter))
        row.addWidget(line, 1)
        row.addWidget(btn)
        form_layout.addRow(label_text, row)
        return line

    # ------------------------------------------------------------------
    # ZAKŁADKA 5: Raport Statystyk
    # ------------------------------------------------------------------
    def _build_tab_stats(self):
        tab = QWidget()
        layout = QVBoxLayout(tab)

        cmp_group = QGroupBox(tr("grp_cmp"))
        cmp_form = QFormLayout(cmp_group)
        self.cmb_cmp_ref = QComboBox()
        self.cmb_cmp_test = QComboBox()
        self.cmb_cmp_field = QComboBox()
        self.cmb_cmp_field.addItems(RI_FIELDS + ["slope_mean", "H_min_mx"])

        cmp_row = QHBoxLayout()
        btn_cmp = QPushButton(tr("btn_cmp"))
        btn_cmp.clicked.connect(self._run_manual_comparison)
        cmp_row.addWidget(self.cmb_cmp_field, 1)
        cmp_row.addWidget(btn_cmp)

        cmp_form.addRow(tr("lbl_ref_layer"), self.cmb_cmp_ref)
        cmp_form.addRow(tr("lbl_test_layer"), self.cmb_cmp_test)
        cmp_form.addRow(tr("lbl_cmp_field"), cmp_row)
        layout.addWidget(cmp_group)

        tables_row = QHBoxLayout()

        self.tbl_desc = QTableWidget(0, 2)
        self.tbl_desc.setHorizontalHeaderLabels([tr("col_desc_stat"), tr("col_value")])
        self.tbl_desc.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tbl_desc.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl_desc.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)

        self.tbl_comp = QTableWidget(0, 2)
        self.tbl_comp.setHorizontalHeaderLabels([tr("col_comp_stat"), tr("col_value")])
        self.tbl_comp.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tbl_comp.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl_comp.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)

        tables_row.addWidget(self.tbl_desc, 1)
        tables_row.addWidget(self.tbl_comp, 1)
        layout.addLayout(tables_row, 1)

        stats_btn_row = QHBoxLayout()
        btn_export = QPushButton(tr("btn_export_csv"))
        btn_export.clicked.connect(self._export_csv)
        btn_hist_ref = QPushButton(tr("btn_open_hist_ref"))
        btn_hist_ref.clicked.connect(self._open_ref_layer_histogram)
        stats_btn_row.addWidget(btn_export, 1)
        stats_btn_row.addWidget(btn_hist_ref, 1)
        layout.addLayout(stats_btn_row)

        self.tabs.addTab(tab, tr("tab_stats"))

    # ------------------------------------------------------------------
    # Obsługa warstw i pobierania online (GUGiK / Global DEM)
    # ------------------------------------------------------------------
    def refresh_layers(self):
        prev_hist_id = self.cmb_hist_layer.currentData() if hasattr(self, "cmb_hist_layer") else None
        prev_ref_id = self.cmb_cmp_ref.currentData() if hasattr(self, "cmb_cmp_ref") else None
        prev_test_id = self.cmb_cmp_test.currentData() if hasattr(self, "cmb_cmp_test") else None

        self.cmb_dem_layer.blockSignals(True)
        self.cmb_dem_layer.clear()
        self.cmb_cmp_ref.clear()
        self.cmb_cmp_test.clear()
        self.cmb_gugik_mask.clear()
        self.cmb_glob_mask.clear()
        self.cmb_hist_layer.clear()

        for layer in QgsProject.instance().mapLayers().values():
            if not layer.isValid():
                continue
            self.cmb_gugik_mask.addItem(layer.name(), layer.id())
            self.cmb_glob_mask.addItem(layer.name(), layer.id())
            if isinstance(layer, QgsRasterLayer):
                self.cmb_dem_layer.addItem(layer.name(), layer.id())
                self.cmb_hist_layer.addItem(layer.name(), layer.id())
                self.cmb_cmp_ref.addItem(f"[Raster] {layer.name()}", layer.id())
                self.cmb_cmp_test.addItem(f"[Raster] {layer.name()}", layer.id())
            elif isinstance(layer, QgsVectorLayer):
                self.cmb_cmp_ref.addItem(f"[Wektor] {layer.name()}", layer.id())
                self.cmb_cmp_test.addItem(f"[Wektor] {layer.name()}", layer.id())

        self.cmb_hist_layer.addItem(tr("hist_from_disk"), "__DISK__")

        if prev_hist_id:
            idx = self.cmb_hist_layer.findData(prev_hist_id)
            if idx >= 0:
                self.cmb_hist_layer.setCurrentIndex(idx)
        if prev_ref_id:
            idx = self.cmb_cmp_ref.findData(prev_ref_id)
            if idx >= 0:
                self.cmb_cmp_ref.setCurrentIndex(idx)
        if prev_test_id:
            idx = self.cmb_cmp_test.findData(prev_test_id)
            if idx >= 0:
                self.cmb_cmp_test.setCurrentIndex(idx)

        self.cmb_dem_layer.blockSignals(False)
        self._on_dem_changed()

    def _get_extent_and_crs(self, mode_combo: QComboBox, mask_combo: QComboBox):
        if mode_combo.currentIndex() == 1:
            lid = mask_combo.currentData()
            lyr = QgsProject.instance().mapLayer(lid) if lid else None
            if lyr is None:
                raise RuntimeError("Wybierz warstwę maski/zasięgu z projektu QGIS.")
            return lyr.extent(), lyr.crs()
        canvas = self.iface.mapCanvas()
        return canvas.extent(), canvas.mapSettings().destinationCrs()

    def _load_downloaded_dem(self, filepath: str, layer_name: str):
        lyr = QgsRasterLayer(filepath, layer_name)
        if not lyr.isValid():
            raise RuntimeError(f"Pobrany plik jest nieprawidłowy: {filepath}")
        QgsProject.instance().addMapLayer(lyr)
        self.txt_dem_file.setText("")
        self.refresh_layers()
        idx = self.cmb_dem_layer.findData(lyr.id())
        if idx >= 0:
            self.cmb_dem_layer.setCurrentIndex(idx)
        self.cmb_src_mode.setCurrentIndex(0)

    def _download_gugik_wcs_ui(self):
        self.log_box.clear()
        context = QgsProcessingContext()
        feedback = _DialogFeedback(self.progress_bar, self.log_box)
        try:
            ext, crs = self._get_extent_and_crs(self.cmb_gugik_ext, self.cmb_gugik_mask)
            ext_2180 = transform_extent_to_2180(ext, crs)
            res_m = 1.0 if self.cmb_gugik_res.currentIndex() == 0 else 5.0
            out_path = download_gugik_wcs(ext_2180, res_m, None, None, context, feedback)
            self._load_downloaded_dem(out_path, f"GUGiK_NMT_{int(res_m)}m")
            feedback.pushInfo(f"Wczytano NMT z GUGiK WCS ({int(res_m)} m).")
        except Exception as exc:
            feedback.reportError(str(exc), fatalError=True)
            QMessageBox.critical(self, "Błąd GUGiK WCS", str(exc))

    def _search_gugik_wfs_ui(self):
        self.log_box.clear()
        feedback = _DialogFeedback(self.progress_bar, self.log_box)
        try:
            ext, crs = self._get_extent_and_crs(self.cmb_gugik_ext, self.cmb_gugik_mask)
            ext_2180 = transform_extent_to_2180(ext, crs)
            self._wfs_sheets = query_gugik_wfs_sheets(ext_2180, None, feedback)
            self.tbl_wfs.setRowCount(len(self._wfs_sheets))
            for i, s in enumerate(self._wfs_sheets):
                self.tbl_wfs.setItem(i, 0, QTableWidgetItem(str(s["godlo"])))
                self.tbl_wfs.setItem(i, 1, QTableWidgetItem(str(s["rok"])))
                self.tbl_wfs.setItem(i, 2, QTableWidgetItem(str(s["uklad_wys"])))
                self.tbl_wfs.setItem(i, 3, QTableWidgetItem(str(s["rozdzielczosc"])))
            feedback.pushInfo(f"Znaleziono {len(self._wfs_sheets)} arkuszy w skorowidzu WFS.")
        except Exception as exc:
            feedback.reportError(str(exc), fatalError=True)
            QMessageBox.critical(self, "Błąd GUGiK WFS", str(exc))

    def _download_gugik_wfs_ui(self):
        selected_rows = sorted({idx.row() for idx in self.tbl_wfs.selectedIndexes()})
        if not selected_rows:
            QMessageBox.warning(self, "WFS", "Zaznacz co najmniej jeden arkusz na liście WFS.")
            return
        urls = [self._wfs_sheets[r]["url"] for r in selected_rows if r < len(self._wfs_sheets)]
        context = QgsProcessingContext()
        feedback = _DialogFeedback(self.progress_bar, self.log_box)
        try:
            out_path = download_and_merge_wfs_sheets(urls, None, context, feedback)
            self._load_downloaded_dem(out_path, f"GUGiK_WFS_NMT_{len(urls)}ark")
            feedback.pushInfo("Pobrano i połączono arkusze WFS GUGiK.")
        except Exception as exc:
            feedback.reportError(str(exc), fatalError=True)
            QMessageBox.critical(self, "Błąd pobierania WFS", str(exc))

    def _download_global_ui(self):
        self.log_box.clear()
        context = QgsProcessingContext()
        feedback = _DialogFeedback(self.progress_bar, self.log_box)
        try:
            ext, crs = self._get_extent_and_crs(self.cmb_glob_ext, self.cmb_glob_mask)
            ext_4326 = transform_extent_to_4326(ext, crs)
            ds_idx = self.cmb_glob_ds.currentIndex()
            crs_mode = self.cmb_glob_crs.currentIndex()
            out_path, used_crs = download_global_dem(
                ext_4326, ds_idx, crs_mode, None, None, None, context, feedback
            )
            ds_short = ["SRTM_30m", "ALOS_AW3D30", "ASTER_30m", "COP30"][ds_idx]
            self._load_downloaded_dem(out_path, f"{ds_short}_{used_crs.replace(':', '')}")
            feedback.pushInfo(f"Wczytano model globalny {ds_short} ({used_crs}).")
        except Exception as exc:
            feedback.reportError(str(exc), fatalError=True)
            QMessageBox.critical(self, "Błąd pobierania modelu globalnego", str(exc))

    def _reproject_current_dem(self):
        dem = self._get_selected_dem()
        if dem is None:
            return
        context = QgsProcessingContext()
        feedback = _DialogFeedback(self.progress_bar, self.log_box)
        try:
            out_path, used_epsg = reproject_dem_to_metric(dem.source(), None, None, context, feedback)
            self._load_downloaded_dem(out_path, f"{dem.name()}_{used_epsg.replace(':', '')}")
            feedback.pushInfo(f"Zreprojektowano DEM do {used_epsg}.")
        except Exception as exc:
            QMessageBox.critical(self, "Błąd reprojekcji", str(exc))

    def _get_selected_dem(self):
        file_path = self.txt_dem_file.text().strip()
        if file_path and os.path.exists(file_path):
            lyr = QgsRasterLayer(file_path, os.path.basename(file_path))
            if lyr.isValid():
                return lyr
        layer_id = self.cmb_dem_layer.currentData()
        if layer_id:
            lyr = QgsProject.instance().mapLayer(layer_id)
            if isinstance(lyr, QgsRasterLayer) and lyr.isValid():
                return lyr
        return None

    def _on_dem_changed(self):
        dem = self._get_selected_dem()
        if dem is None:
            self._current_meta = None
            self.lbl_crs.setText("—")
            self.lbl_res.setText("—")
            self.lbl_thresh.setText("—")
            self.lbl_suggest.setText("—")
            self.btn_reproject.setVisible(False)
            return

        meta = inspect_dem(dem)
        self._current_meta = meta

        if meta["is_geographic"]:
            self.lbl_crs.setText(
                f"<span style='color:#c53030; font-weight:bold;'>{meta['crs_authid']} (STOPNIE / DEG)</span>"
            )
            self.btn_reproject.setVisible(True)
            self.lbl_res.setText(f"{meta['rx']:.6f}° × {meta['ry']:.6f}° (~{meta['approx_res_m']:.1f} m)")
            self.lbl_thresh.setText("—")
            self.lbl_suggest.setText("—")
        else:
            self.btn_reproject.setVisible(False)
            self.lbl_crs.setText(f"{meta['crs_authid']} (m)")
            self.lbl_res.setText(
                f"<b>{meta['rx']:.3f} × {meta['ry']:.3f} m</b> ({meta['width']} × {meta['height']} px)"
            )
            self.lbl_thresh.setText(f"<b>{meta['min_contour_len']:.2f} m</b> (k = 1.0)")
            self.lbl_suggest.setText(
                f"Grid: <b>{meta['suggested_grid']:.1f} m</b> (min: {meta['min_stable_grid']:.1f} m) | "
                f"Δh: {meta['suggested_interval']} m"
            )

        self._update_grid_warnings()

    def _apply_suggested_grid(self):
        if self._current_meta and not self._current_meta["is_geographic"]:
            eff_res = self.spn_target_res.value() if self.chk_resample.isChecked() else self._current_meta["resolution"]
            self.spn_grid_size.setValue(round(25.0 * eff_res, 2))

    def _on_custom_thresh_toggled(self, checked: bool):
        self.spn_custom_thresh.setEnabled(checked)
        self.lbl_custom_thresh.setEnabled(checked)
        self.spn_mult_k.setEnabled(not checked)
        self.lbl_mult_k.setEnabled(not checked)
        self._update_grid_warnings()

    def _update_dual_warning(self):
        needs_filter = self.chk_dual_run.isChecked() and not (
            self.chk_stage_a.isChecked() or self.chk_stage_b.isChecked()
        )
        self.lbl_dual_warn.setText(tr("warn_dual_needs_filter") if needs_filter else "")
        self.lbl_dual_warn.setVisible(needs_filter)

    def _update_grid_warnings(self):
        if not self._current_meta or self._current_meta["is_geographic"]:
            self.lbl_grid_warn.setText("")
            self.lbl_upsample_warn.setText("")
            return

        orig_res = self._current_meta["resolution"]
        eff_res = self.spn_target_res.value() if self.chk_resample.isChecked() else orig_res

        if self.chk_resample.isChecked() and eff_res < orig_res - 1e-4:
            self.lbl_upsample_warn.setText(
                f"UWAGA / WARNING (Upsampling {orig_res:.2f} m → {eff_res:.2f} m): interpolacja nie dodaje nowej informacji o rzeźbie!"
            )
        else:
            self.lbl_upsample_warn.setText("")

        if self.chk_custom_thresh.isChecked():
            c_val = self.spn_custom_thresh.value()
            self.lbl_thresh.setText(f"<b>{c_val:.2f} m</b> (własny próg / custom)")
        else:
            k = self.spn_mult_k.value()
            self.lbl_thresh.setText(f"<b>{k * math.pi * eff_res:.2f} m</b> (k = {k:.2f}, px = {eff_res:.2f} m)")

        grid_size = self.spn_grid_size.value()
        min_stable = 10.0 * eff_res
        rem = abs((grid_size / eff_res) - round(grid_size / eff_res)) if eff_res > 0 else 0.0

        warnings = []
        if grid_size < min_stable:
            warnings.append(
                f"OSTRZEŻENIE / WARNING: Oczko ({grid_size:.1f} m) < 10× piksel ({min_stable:.1f} m)!"
            )
        if rem > 1e-3:
            warnings.append(
                f"Oczko ({grid_size:.2f} m) nie jest wielokrotnością piksela ({eff_res:.2f} m)."
            )

        if warnings:
            self.lbl_grid_warn.setStyleSheet("color: #c53030; font-weight: bold;")
            self.lbl_grid_warn.setText(" ".join(warnings))
        else:
            self.lbl_grid_warn.setStyleSheet("color: #2f855a;")
            self.lbl_grid_warn.setText("OK — rozmiar siatki jest stabilny / Grid size is stable.")

    def _browse_dem_file(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "DEM", "", "Rastry (*.tif *.tiff *.asc *.img *.vrt);;All (*.*)"
        )
        if path:
            self.txt_dem_file.setText(path)

    def _browse_save_file(self, line_edit: QLineEdit, file_filter: str):
        path, _ = QFileDialog.getSaveFileName(self, tr("btn_save_as"), "", file_filter)
        if path:
            line_edit.setText(path)

    def _save_vector_features(self, features, fields, crs, geom_wkb_str, out_path, layer_name):
        mem = QgsVectorLayer(f"{geom_wkb_str}?crs={crs.authid()}", layer_name, "memory")
        mem.dataProvider().addAttributes(fields)
        mem.updateFields()
        if features:
            mem.dataProvider().addFeatures(features)

        if not out_path:
            return mem, None

        driver = "ESRI Shapefile" if out_path.lower().endswith(".shp") else "GPKG"
        opts = QgsVectorFileWriter.SaveVectorOptions()
        opts.driverName = driver
        opts.fileEncoding = "UTF-8"
        QgsVectorFileWriter.writeAsVectorFormatV3(
            mem, out_path, QgsCoordinateTransformContext(), opts
        )
        saved = QgsVectorLayer(out_path, layer_name, "ogr")
        return saved if saved.isValid() else mem, out_path

    def _execute_single_run(
        self,
        base_dem,
        use_stage_a: bool,
        use_stage_b: bool,
        suffix: str,
        context,
        feedback,
        save_outputs: bool = True,
        raster_suffix: str = None,
        force_raster_only: bool = False,
    ):
        r_suf = suffix if raster_suffix is None else raster_suffix
        work_dem = base_dem
        meta = inspect_dem(work_dem)

        if use_stage_a:
            flt_a = self.cmb_flt_a.currentIndex()
            win_a = self.spn_win_a.value()
            in_m_a = self.cmb_unit_a.currentIndex() == 1
            smoothed_path, _ = apply_focal_filter(work_dem, flt_a, win_a, in_m_a, None, feedback)
            work_dem = QgsRasterLayer(smoothed_path, f"dem_smooth{suffix}")

        grid_type = 2 if self.cmb_grid_type.currentIndex() == 0 else 4
        grid_size = self.spn_grid_size.value()
        min_cov = self.spn_min_cov.value()
        ri_field = RI_FIELDS[self.cmb_raster_field.currentIndex()]

        grid_out_path = self.txt_out_grid.text().strip() if save_outputs else ""
        if grid_out_path and suffix:
            root, ext = os.path.splitext(grid_out_path)
            grid_out_path = f"{root}{suffix}{ext}"

        need_vector = (not force_raster_only) and (
            self.chk_load_grid.isChecked() or bool(grid_out_path) or grid_type != 2
        )

        slope_out = self.txt_out_slope.text().strip() if save_outputs else ""
        if slope_out and suffix:
            root, ext = os.path.splitext(slope_out)
            slope_out = f"{root}{suffix}{ext}"

        need_slope = need_vector or self.chk_load_slope.isChecked() or bool(slope_out)
        slope_path = ""
        if need_slope:
            slope_path = compute_slope(
                work_dem,
                self.chk_slope_pct.isChecked(),
                slope_out if slope_out else "TEMPORARY_OUTPUT",
                context,
                feedback,
            )

        custom_len = self.spn_custom_thresh.value() if self.chk_custom_thresh.isChecked() else None
        kept_cnt, rej_cnt, used_thresh = generate_and_filter_contours(
            work_dem,
            self.spn_interval.value(),
            meta["resolution"],
            self.spn_mult_k.value(),
            custom_len,
            self.chk_closed_only.isChecked(),
            context,
            feedback,
        )
        feedback.pushInfo(
            f"[{suffix or 'RI'}] Contours: kept={kept_cnt.featureCount()}, "
            f"rejected={rej_cnt.featureCount()} (threshold={used_thresh:.2f} m)."
        )

        raster_out_path = self.txt_out_raster.text().strip() if save_outputs else ""
        if raster_out_path and r_suf:
            root, ext = os.path.splitext(raster_out_path)
            raster_out_path = f"{root}{r_suf}{ext}"
        if not raster_out_path:
            fd, raster_out_path = tempfile.mkstemp(prefix=f"ri_raster{r_suf}_", suffix=".tif")
            os.close(fd)

        raw_raster_target = raster_out_path
        if use_stage_b:
            fd, raw_raster_target = tempfile.mkstemp(prefix="ri_raw_", suffix=".tif")
            os.close(fd)

        grid_layer = None
        direct_res = None
        if grid_type == 2:
            try:
                direct_res = compute_ri_square_direct(
                    dem_layer=work_dem,
                    contours_layer=kept_cnt,
                    slope_raster_path=slope_path,
                    grid_size=grid_size,
                    min_coverage=min_cov,
                    ri_field=ri_field,
                    raster_out_path=raw_raster_target,
                    need_vector=need_vector,
                    vector_out_path=grid_out_path if need_vector else "",
                    vector_layer_name=f"Relief_Index_Grid{suffix}",
                    feedback=feedback,
                )
            except Exception as exc:
                feedback.pushWarning(f"Fallback na ścieżkę wektorową ({exc})...")
                direct_res = None

        if direct_res is not None:
            grid_layer = direct_res["grid_layer"]
            if use_stage_b:
                flt_b = self.cmb_flt_b.currentIndex()
                win_b = self.spn_win_b.value()
                in_m_b = self.cmb_unit_b.currentIndex() == 1
                final_raster_path, _ = apply_focal_filter(
                    raw_raster_target, flt_b, win_b, in_m_b, raster_out_path, feedback
                )
            else:
                final_raster_path = direct_res["raster_path"]
        else:
            features, fields = compute_ri_grid(
                work_dem, kept_cnt, slope_path, grid_size, grid_type, min_cov, context, feedback
            )
            grid_layer, saved_grid_path = self._save_vector_features(
                features, fields, work_dem.crs(), "Polygon", grid_out_path, f"Relief_Index_Grid{suffix}"
            )
            raster_src_vec = saved_grid_path
            if not raster_src_vec:
                fd, tmp_gpkg = tempfile.mkstemp(prefix="ri_grid_", suffix=".gpkg")
                os.close(fd)
                os.remove(tmp_gpkg)
                _, raster_src_vec = self._save_vector_features(
                    features, fields, work_dem.crs(), "Polygon", tmp_gpkg, "tmp_grid"
                )
            if use_stage_b:
                rasterize_ri_grid(
                    raster_src_vec, work_dem, grid_size, grid_type, raw_raster_target,
                    field_name=ri_field, context=context, feedback=feedback
                )
                flt_b = self.cmb_flt_b.currentIndex()
                win_b = self.spn_win_b.value()
                in_m_b = self.cmb_unit_b.currentIndex() == 1
                final_raster_path, _ = apply_focal_filter(
                    raw_raster_target, flt_b, win_b, in_m_b, raster_out_path, feedback
                )
            else:
                final_raster_path = rasterize_ri_grid(
                    raster_src_vec, work_dem, grid_size, grid_type, raster_out_path,
                    field_name=ri_field, context=context, feedback=feedback
                )

        if save_outputs:
            if not force_raster_only and self.chk_load_grid.isChecked() and grid_layer is not None:
                QgsProject.instance().addMapLayer(grid_layer)
            if (self.chk_load_raster.isChecked() or force_raster_only) and final_raster_path and os.path.exists(final_raster_path):
                r_lyr = QgsRasterLayer(final_raster_path, f"Relief_Index_Raster{r_suf}")
                if r_lyr.isValid():
                    QgsProject.instance().addMapLayer(r_lyr)
            if self.chk_load_contours.isChecked():
                cnt_out = self.txt_out_contours.text().strip()
                if cnt_out and suffix:
                    root, ext = os.path.splitext(cnt_out)
                    cnt_out = f"{root}{suffix}{ext}"
                cnt_lyr, _ = self._save_vector_features(
                    list(kept_cnt.getFeatures()), kept_cnt.fields(), work_dem.crs(),
                    "LineString", cnt_out, f"Poziomice{suffix}"
                )
                QgsProject.instance().addMapLayer(cnt_lyr)
            if self.chk_load_slope.isChecked() and slope_path and os.path.exists(slope_path):
                s_lyr = QgsRasterLayer(slope_path, f"Nachylenia{suffix}")
                if s_lyr.isValid():
                    QgsProject.instance().addMapLayer(s_lyr)
            if self.chk_load_rejected.isChecked():
                rej_out = self.txt_out_rejected.text().strip()
                if rej_out and suffix:
                    root, ext = os.path.splitext(rej_out)
                    rej_out = f"{root}{suffix}{ext}"
                rej_lyr, _ = self._save_vector_features(
                    list(rej_cnt.getFeatures()), rej_cnt.fields(), work_dem.crs(),
                    "LineString", rej_out, f"Odrzucone_Poziomice{suffix}"
                )
                QgsProject.instance().addMapLayer(rej_lyr)

        return {
            "grid_layer": grid_layer,
            "raster_path": final_raster_path,
            "ri_field": ri_field,
        }

    def _compute_run_desc_stats(self, run_res: dict) -> dict:
        if run_res.get("grid_layer") is not None:
            vals = list(extract_vector_field_values(run_res["grid_layer"], run_res["ri_field"]).values())
            return compute_descriptive_stats(vals)
        r_path = run_res.get("raster_path")
        if r_path and os.path.exists(r_path):
            return compute_descriptive_stats(extract_raster_values(r_path))
        return compute_descriptive_stats([])

    def run_pipeline(self):
        dem = self._get_selected_dem()
        if dem is None:
            QMessageBox.warning(self, "DEM", tr("msg_no_dem"))
            return

        meta = inspect_dem(dem)
        if meta["is_geographic"]:
            QMessageBox.critical(self, "CRS", tr("msg_geo_crs", crs=meta["crs_authid"]))
            return

        if self.chk_dual_run.isChecked() and not (
            self.chk_stage_a.isChecked() or self.chk_stage_b.isChecked()
        ):
            QMessageBox.warning(self, tr("grp_dual"), tr("msg_dual_needs_filter"))
            self.tabs.setCurrentIndex(2)
            return

        # Zabezpieczenie RAM przed uruchomieniem (Pre-flight check dla milionów poligonów)
        grid_type = 2 if self.cmb_grid_type.currentIndex() == 0 else 4
        grid_size = self.spn_grid_size.value()
        n_cols, n_rows, n_cells = estimate_grid_cell_count(dem, grid_size)
        want_vector = self.chk_load_grid.isChecked() or bool(self.txt_out_grid.text().strip())
        force_raster_only = False

        if want_vector and n_cells > 2_000_000:
            est_vec_gb = (n_cells * 500.0) / (1024.0 ** 3)
            est_ras_gb = (n_cells * 4.0) / (1024.0 ** 3)
            box = QMessageBox(self)
            box.setIcon(QMessageBox.Icon.Warning)
            box.setWindowTitle("Ostrzeżenie pamięci RAM / RAM Safety Warning")
            box.setText(
                f"Wybrana siatka ({n_cols:,} × {n_rows:,} = {n_cells:,} oczek przy boku {grid_size:.2f} m) "
                f"jest bardzo duża dla warstwy wektorowej poligonów!\n\n"
                f"• Szacowane zużycie RAM dla wektora poligonów: ~{est_vec_gb:.1f} GB (ryzyko zawieszenia QGIS / Windows).\n"
                f"• Tryb 'Tylko raster GeoTIFF' (bez poligonów): ~{max(0.2, est_ras_gb):.1f} GB RAM — szybki i bezpieczny.\n\n"
                f"Wybierz tryb wykonania:"
            )
            btn_raster = box.addButton(
                "Tylko raster GeoTIFF (zalecane)" if grid_type == 2 else "Zapisz jako raster (tylko kwadratowa)",
                QMessageBox.ButtonRole.AcceptRole,
            )
            if grid_type != 2:
                btn_raster.setEnabled(False)
            btn_vec = box.addButton("Kontynuuj z siatką wektorową", QMessageBox.ButtonRole.DestructiveRole)
            btn_cancel = box.addButton("Anuluj", QMessageBox.ButtonRole.RejectRole)
            box.setDefaultButton(btn_raster if grid_type == 2 else btn_cancel)
            box.exec()

            clicked = box.clickedButton()
            if clicked == btn_cancel or clicked is None:
                return
            if clicked == btn_raster:
                force_raster_only = True
            elif clicked == btn_vec and not self.txt_out_grid.text().strip() and n_cells > 5_000_000:
                QMessageBox.critical(
                    self,
                    "Brak ścieżki zapisu / Missing output path",
                    f"Warstwa pamięciowa z {n_cells:,} poligonami przekroczy pamięć RAM i zamknie QGIS.\n"
                    "Wskaż w zakładce 4 ścieżkę zapisu do pliku .gpkg (zapis strumieniowy) albo wybierz tryb 'Tylko raster GeoTIFF'.",
                )
                self.tabs.setCurrentIndex(3)
                return

        self.log_box.clear()
        self.progress_bar.setValue(0)
        self.btn_run.setEnabled(False)

        context = QgsProcessingContext()
        feedback = _DialogFeedback(self.progress_bar, self.log_box)

        try:
            configure_gdal_performance(feedback)
            if force_raster_only:
                feedback.pushInfo(
                    f"Aktywowano bezpieczny tryb 'Tylko raster GeoTIFF' dla {n_cells:,} oczek "
                    "(pominięto generowanie warstwy wektorowej poligonów)."
                )

            base_dem = dem
            if self.chk_resample.isChecked():
                target_res = self.spn_target_res.value()
                if abs(target_res - meta["resolution"]) > 1e-4:
                    method = 1 if target_res < meta["resolution"] else 5
                    feedback.pushInfo(f"Resampling DEM -> {target_res} m...")
                    base_dem = resample_dem(dem, target_res, method, context, feedback)

            dual_mode = self.chk_dual_run.isChecked()
            use_a = self.chk_stage_a.isChecked()
            use_b = self.chk_stage_b.isChecked()

            if dual_mode:
                if use_b and not use_a:
                    feedback.pushInfo("=== TRYB PORÓWNAWCZY (Etap B): Obliczanie bazy (poziomice, siatka/raster surowy) ===")
                    res_raw = self._execute_single_run(
                        base_dem, False, False, "", context, feedback,
                        save_outputs=True, raster_suffix="_bez_wygl",
                        force_raster_only=force_raster_only,
                    )
                    feedback.pushInfo("=== TRYB PORÓWNAWCZY (Etap B): Wygładzanie wynikowego rastra RI ===")
                    smoothed_raster_path = self.txt_out_raster.text().strip()
                    if smoothed_raster_path:
                        root, ext = os.path.splitext(smoothed_raster_path)
                        smoothed_raster_path = f"{root}_wygladzony{ext}"
                    else:
                        fd, smoothed_raster_path = tempfile.mkstemp(prefix="ri_raster_wygladzony_", suffix=".tif")
                        os.close(fd)

                    flt_b = self.cmb_flt_b.currentIndex()
                    win_b = self.spn_win_b.value()
                    in_m_b = self.cmb_unit_b.currentIndex() == 1
                    smoothed_raster_path, _ = apply_focal_filter(
                        res_raw["raster_path"], flt_b, win_b, in_m_b, smoothed_raster_path, feedback
                    )
                    if (self.chk_load_raster.isChecked() or force_raster_only) and os.path.exists(smoothed_raster_path):
                        r_flt_lyr = QgsRasterLayer(smoothed_raster_path, "Relief_Index_Raster_wygladzony")
                        if r_flt_lyr.isValid():
                            QgsProject.instance().addMapLayer(r_flt_lyr)

                    ri_field = res_raw["ri_field"]
                    self._last_raster_path = smoothed_raster_path
                    self._last_ri_field = ri_field
                    self._last_desc_stats = self._compute_run_desc_stats(res_raw)
                    self._last_comp_stats = compare_raster_files(res_raw["raster_path"], smoothed_raster_path)
                    self._last_stats_label = f"Raster {ri_field} (bez wygładzania vs Etap B)"
                else:
                    feedback.pushInfo("=== DUAL RUN 1/2 (RAW) ===")
                    res_raw = self._execute_single_run(
                        base_dem, False, False, "_bez_wygl", context, feedback,
                        save_outputs=True, force_raster_only=force_raster_only,
                    )
                    feedback.pushInfo("=== DUAL RUN 2/2 (SMOOTHED) ===")
                    res_flt = self._execute_single_run(
                        base_dem, use_a, use_b, "_wygladzony", context, feedback,
                        save_outputs=True, force_raster_only=force_raster_only,
                    )
                    ri_field = res_flt["ri_field"]
                    self._last_raster_path = res_flt["raster_path"]
                    self._last_ri_field = ri_field
                    self._last_desc_stats = self._compute_run_desc_stats(res_flt)

                    if use_b or force_raster_only or res_raw["grid_layer"] is None or res_flt["grid_layer"] is None:
                        self._last_comp_stats = compare_raster_files(res_raw["raster_path"], res_flt["raster_path"])
                        self._last_stats_label = f"Raster {ri_field} (raw vs smoothed)"
                    else:
                        self._last_comp_stats = compare_vector_layers(res_raw["grid_layer"], res_flt["grid_layer"], ri_field)
                        self._last_stats_label = f"Grid {ri_field} (raw vs smoothed)"
            else:
                res = self._execute_single_run(
                    base_dem, use_a, use_b, "", context, feedback,
                    save_outputs=True, force_raster_only=force_raster_only,
                )
                ri_field = res["ri_field"]
                self._last_raster_path = res["raster_path"]
                self._last_ri_field = ri_field
                self._last_desc_stats = self._compute_run_desc_stats(res)
                self._last_comp_stats = None
                self._last_stats_label = f"Raster {ri_field}" if res["grid_layer"] is None else f"Grid {ri_field}"

            self._populate_stats_tables(self._last_desc_stats, self._last_comp_stats)
            self.progress_bar.setValue(100)
            feedback.pushInfo(tr("msg_done"))
            self.refresh_layers()
            if self._last_raster_path:
                for i in range(self.cmb_hist_layer.count()):
                    lid = self.cmb_hist_layer.itemData(i)
                    if lid and lid != "__DISK__":
                        lyr = QgsProject.instance().mapLayer(lid)
                        if isinstance(lyr, QgsRasterLayer) and lyr.source() == self._last_raster_path:
                            self.cmb_hist_layer.setCurrentIndex(i)
                            break
            self.tabs.setCurrentIndex(4)

            if self.chk_show_histogram.isChecked() and self._last_raster_path and os.path.exists(self._last_raster_path):
                self._show_histogram_window(self._last_raster_path, f"Histogram RI ({self._last_ri_field})")
        except Exception as exc:
            feedback.reportError(str(exc), fatalError=True)
            QMessageBox.critical(self, "Error / Błąd", str(exc))
        finally:
            self.btn_run.setEnabled(True)

    def _populate_stats_tables(self, desc_stats, comp_stats):
        self.tbl_desc.setRowCount(0)
        if desc_stats:
            self.tbl_desc.setRowCount(len(DESC_LABELS))
            for row, (key, label) in enumerate(DESC_LABELS):
                val = desc_stats.get(key)
                txt = str(val) if isinstance(val, int) else ("—" if val is None or not math.isfinite(val) else f"{val:.6f}")
                self.tbl_desc.setItem(row, 0, QTableWidgetItem(label))
                self.tbl_desc.setItem(row, 1, QTableWidgetItem(txt))

        self.tbl_comp.setRowCount(0)
        if comp_stats:
            self.tbl_comp.setRowCount(len(COMP_LABELS))
            for row, (key, label) in enumerate(COMP_LABELS):
                val = comp_stats.get(key)
                txt = str(val) if isinstance(val, int) else ("—" if val is None or not math.isfinite(val) else f"{val:.6f}")
                self.tbl_comp.setItem(row, 0, QTableWidgetItem(label))
                self.tbl_comp.setItem(row, 1, QTableWidgetItem(txt))

    def _run_manual_comparison(self):
        ref_id = self.cmb_cmp_ref.currentData()
        test_id = self.cmb_cmp_test.currentData()
        if not ref_id or not test_id:
            return
        ref_lyr = QgsProject.instance().mapLayer(ref_id)
        test_lyr = QgsProject.instance().mapLayer(test_id)
        if ref_lyr is None or test_lyr is None:
            return

        try:
            if isinstance(ref_lyr, QgsVectorLayer) and isinstance(test_lyr, QgsVectorLayer):
                field = self.cmb_cmp_field.currentText()
                ref_vals = list(extract_vector_field_values(ref_lyr, field).values())
                self._last_desc_stats = compute_descriptive_stats(ref_vals)
                self._last_comp_stats = compare_vector_layers(ref_lyr, test_lyr, field)
                self._last_stats_label = f"{ref_lyr.name()} vs {test_lyr.name()} [{field}]"
            elif isinstance(ref_lyr, QgsRasterLayer) and isinstance(test_lyr, QgsRasterLayer):
                self._last_desc_stats = compute_descriptive_stats(extract_raster_values(ref_lyr.source()).ravel())
                self._last_comp_stats = compare_raster_files(ref_lyr.source(), test_lyr.source())
                self._last_stats_label = f"{ref_lyr.name()} vs {test_lyr.name()}"
                self._last_raster_path = ref_lyr.source()
                self._last_ri_field = ref_lyr.name()
                h_idx = self.cmb_hist_layer.findData(ref_lyr.id())
                if h_idx >= 0:
                    self.cmb_hist_layer.setCurrentIndex(h_idx)
            else:
                QMessageBox.warning(self, "Error", "Compare two vector layers OR two raster layers.")
                return
            self._populate_stats_tables(self._last_desc_stats, self._last_comp_stats)
        except Exception as exc:
            QMessageBox.critical(self, "Error", str(exc))

    def _export_csv(self):
        if not self._last_desc_stats and not self._last_comp_stats:
            return
        path, _ = QFileDialog.getSaveFileName(self, "CSV", "relief_index_stats.csv", "CSV (*.csv)")
        if path:
            export_stats_csv(path, self._last_desc_stats, self._last_comp_stats, self._last_stats_label)
            QMessageBox.information(self, "CSV", f"Saved:\n{path}")

    def _show_histogram_window(self, raster_path: str, title: str = ""):
        hist_dlg = HistogramDialog(
            raster_path,
            bins=self.spn_hist_bins.value(),
            title=title,
            parent=self,
        )
        hist_dlg.exec()

    def _open_histogram_manual(self):
        selected_id = self.cmb_hist_layer.currentData()
        if selected_id and selected_id != "__DISK__":
            lyr = QgsProject.instance().mapLayer(selected_id)
            if isinstance(lyr, QgsRasterLayer) and lyr.isValid():
                src = lyr.source()
                if os.path.exists(src):
                    self._show_histogram_window(src, f"Histogram — {lyr.name()}")
                    return
                QMessageBox.warning(
                    self,
                    "Histogram",
                    f"Warstwa '{lyr.name()}' nie jest lokalnym plikiem rastrowym (np. usługa sieciowa WMS/XYZ). Wybierz wynikowy raster RI (GeoTIFF).",
                )
                return

        path, _ = QFileDialog.getOpenFileName(
            self, "GeoTIFF", "", "GeoTIFF (*.tif *.tiff);;All (*.*)"
        )
        if not path:
            return
        self._show_histogram_window(path, f"Histogram — {os.path.basename(path)}")

    def _open_ref_layer_histogram(self):
        ref_id = self.cmb_cmp_ref.currentData()
        ref_lyr = QgsProject.instance().mapLayer(ref_id) if ref_id else None
        if isinstance(ref_lyr, QgsRasterLayer) and ref_lyr.isValid() and os.path.exists(ref_lyr.source()):
            self._show_histogram_window(ref_lyr.source(), f"Histogram — {ref_lyr.name()}")
            return
        QMessageBox.warning(
            self,
            "Histogram",
            "Wybierz lokalną warstwę rastrową (np. wynikowy raster RI) w polu 'Warstwa referencyjna'.",
        )
