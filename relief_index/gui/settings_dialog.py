from qgis.PyQt.QtWidgets import (
    QDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
)

from ..core.global_dem_client import get_api_keys, set_api_keys
from ..core.gugik_client import (
    DEFAULT_GUGIK_WCS_1M,
    DEFAULT_GUGIK_WCS_5M,
    DEFAULT_GUGIK_WFS_INDEX,
    get_gugik_urls,
    set_gugik_urls,
)
from ..core.i18n import tr


class SettingsDialog(QDialog):
    """Okno konfiguracji kluczy API (OpenTopography, NASA Earthdata) i adresów usług GUGiK."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(tr("settings_title"))
        self.resize(620, 360)

        layout = QVBoxLayout(self)

        # Klucze API modeli globalnych
        api_group = QGroupBox("Klucze API — Modele globalne (30 m)")
        api_form = QFormLayout(api_group)

        keys = get_api_keys()
        self.txt_opentopo = QLineEdit(keys["opentopo_key"])
        self.txt_opentopo.setPlaceholderText("Klucz z portal.opentopography.org (dla SRTM GL1, ALOS AW3D30, COP30)")
        self.txt_earthdata = QLineEdit(keys["earthdata_token"])
        self.txt_earthdata.setEchoMode(QLineEdit.EchoMode.Password)
        self.txt_earthdata.setPlaceholderText("Opcjonalny Bearer Token z urs.earthdata.nasa.gov (dla ASTER GDEM v3)")

        api_form.addRow("OpenTopography API Key:", self.txt_opentopo)
        api_form.addRow("NASA Earthdata Token:", self.txt_earthdata)
        api_form.addRow(
            QLabel("<i>Copernicus GLO-30 i NASADEM działają również bez klucza (Planetary Computer STAC).</i>")
        )
        layout.addWidget(api_group)

        # Adresy usług GUGiK (edytowalne na wypadek zmian w Geoportalu)
        gugik_group = QGroupBox("Adresy URL usług GUGiK (Geoportal.gov.pl)")
        gugik_form = QFormLayout(gugik_group)

        urls = get_gugik_urls()
        self.txt_wcs_1m = QLineEdit(urls["wcs_1m"])
        self.txt_wcs_5m = QLineEdit(urls["wcs_5m"])
        self.txt_wfs = QLineEdit(urls["wfs_index"])

        gugik_form.addRow("WCS NMT 1×1 m:", self.txt_wcs_1m)
        gugik_form.addRow("WCS NMT 5×5 m:", self.txt_wcs_5m)
        gugik_form.addRow("WFS Skorowidze:", self.txt_wfs)
        layout.addWidget(gugik_group)

        btn_row = QHBoxLayout()
        btn_defaults = QPushButton("Przywróć domyślne URL GUGiK")
        btn_defaults.clicked.connect(self._restore_defaults)

        btn_save = QPushButton("Zapisz ustawienia")
        btn_save.setStyleSheet("QPushButton { background-color: #1e3a5f; color: #ffffff; font-weight: bold; border: 1px solid #162d4a; border-radius: 4px; padding: 6px 14px; } QPushButton:hover { background-color: #2b5080; } QPushButton:pressed { background-color: #162d4a; }")
        btn_save.clicked.connect(self._save)

        btn_cancel = QPushButton(tr("btn_close"))
        btn_cancel.clicked.connect(self.reject)

        btn_row.addWidget(btn_defaults)
        btn_row.addStretch()
        btn_row.addWidget(btn_save)
        btn_row.addWidget(btn_cancel)
        layout.addLayout(btn_row)

    def _restore_defaults(self):
        self.txt_wcs_1m.setText(DEFAULT_GUGIK_WCS_1M)
        self.txt_wcs_5m.setText(DEFAULT_GUGIK_WCS_5M)
        self.txt_wfs.setText(DEFAULT_GUGIK_WFS_INDEX)

    def _save(self):
        set_api_keys(self.txt_opentopo.text(), self.txt_earthdata.text())
        set_gugik_urls(self.txt_wcs_1m.text(), self.txt_wcs_5m.text(), self.txt_wfs.text())
        QMessageBox.information(self, "Zapisano", "Ustawienia usług online zostały zapisane.")
        self.accept()
