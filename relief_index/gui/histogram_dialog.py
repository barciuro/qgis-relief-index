import os
from qgis.PyQt.QtCore import QPointF, QRectF, Qt
from qgis.PyQt.QtGui import QBrush, QColor, QFont, QPainter, QPen
from qgis.PyQt.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from ..core.histogram import (
    compute_raster_histogram,
    export_histogram_csv,
    export_histogram_excel,
)


class HistogramCanvas(QWidget):
    """Lekki, natywny widget Qt6 rysujący słupkowy wykres histogramu z podpowiedziami po najechaniu."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.hist_data = None
        self._bar_rects = []
        self._hover_idx = -1
        self.setMinimumSize(620, 340)
        self.setMouseTracking(True)

    def set_histogram_data(self, hist_data: dict):
        self.hist_data = hist_data
        self._hover_idx = -1
        self.update()

    def _plot_rect(self) -> QRectF:
        return QRectF(72, 42, max(100, self.width() - 96), max(80, self.height() - 122))

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.fillRect(self.rect(), QColor("#ffffff"))

        if not self.hist_data:
            painter.setPen(QColor("#718096"))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "Brak danych histogramu")
            return

        hd = self.hist_data
        plot = self._plot_rect()
        counts = hd["counts"]
        n_bins = hd["bins"]
        max_c = max(counts) if counts else 1
        if max_c <= 0:
            max_c = 1

        title_font = QFont("Sans", 11, QFont.Weight.Bold)
        painter.setFont(title_font)
        painter.setPen(QColor("#1e3a5f"))
        painter.drawText(
            QRectF(12, 8, self.width() - 24, 26),
            Qt.AlignmentFlag.AlignCenter,
            hd["title"],
        )

        axis_font = QFont("Sans", 8)
        painter.setFont(axis_font)
        grid_pen = QPen(QColor("#e2e8f0"), 1, Qt.PenStyle.DashLine)
        axis_pen = QPen(QColor("#4a5568"), 1.2)

        y_ticks = 5
        for i in range(y_ticks + 1):
            frac = i / y_ticks
            y = plot.bottom() - frac * plot.height()
            val = int(round(frac * max_c))
            painter.setPen(grid_pen)
            painter.drawLine(QPointF(plot.left(), y), QPointF(plot.right(), y))
            painter.setPen(QColor("#2d3748"))
            painter.drawText(
                QRectF(4, y - 9, plot.left() - 10, 18),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                str(val),
            )

        self._bar_rects = []
        bar_slot = plot.width() / max(1, n_bins)
        gap = max(1.0, min(4.0, bar_slot * 0.14))

        for i, c in enumerate(counts):
            h = (c / max_c) * plot.height()
            x = plot.left() + i * bar_slot + gap * 0.5
            w = max(2.0, bar_slot - gap)
            y = plot.bottom() - h
            rect = QRectF(x, y, w, h)
            self._bar_rects.append(rect)

            fill_color = QColor("#1e3a5f") if i == self._hover_idx else QColor("#2b6cb0")
            painter.setBrush(QBrush(fill_color))
            painter.setPen(QPen(QColor("#1a365d"), 0.7))
            painter.drawRect(rect)

        e_min, e_max = hd["edges"][0], hd["edges"][-1]
        span = e_max - e_min
        if span > 0:
            for val, color in [
                (hd["mean"], QColor("#c53030")),
                (hd["median"], QColor("#2f855a")),
            ]:
                if e_min <= val <= e_max:
                    lx = plot.left() + ((val - e_min) / span) * plot.width()
                    painter.setPen(QPen(color, 1.8, Qt.PenStyle.DashLine))
                    painter.drawLine(QPointF(lx, plot.top()), QPointF(lx, plot.bottom()))

        painter.setPen(axis_pen)
        painter.drawLine(QPointF(plot.left(), plot.top()), QPointF(plot.left(), plot.bottom()))
        painter.drawLine(QPointF(plot.left(), plot.bottom()), QPointF(plot.right(), plot.bottom()))

        step = max(1, int(n_bins / 8))
        painter.setPen(QColor("#2d3748"))
        painter.setFont(QFont("Sans", 7))
        for i in range(0, n_bins, step):
            cx = plot.left() + (i + 0.5) * bar_slot
            painter.save()
            painter.translate(cx, plot.bottom() + 6)
            painter.rotate(32)
            painter.drawText(QRectF(0, 0, 110, 16), Qt.AlignmentFlag.AlignLeft, hd["labels"][i])
            painter.restore()

        painter.save()
        painter.setFont(QFont("Sans", 9, QFont.Weight.Bold))
        painter.setPen(QColor("#2d3748"))
        painter.translate(16, plot.center().y() + 40)
        painter.rotate(-90)
        painter.drawText(0, 0, "Liczba pikseli")
        painter.restore()

        leg_x = plot.right() - 145
        leg_y = plot.top() + 6
        painter.setFont(QFont("Sans", 8))
        painter.setPen(QPen(QColor("#c53030"), 2, Qt.PenStyle.DashLine))
        painter.drawLine(QPointF(leg_x, leg_y + 6), QPointF(leg_x + 18, leg_y + 6))
        painter.setPen(QColor("#2d3748"))
        painter.drawText(int(leg_x + 24), int(leg_y + 10), f"Średnia: {hd['mean']:.4f}")

        painter.setPen(QPen(QColor("#2f855a"), 2, Qt.PenStyle.DashLine))
        painter.drawLine(QPointF(leg_x, leg_y + 22), QPointF(leg_x + 18, leg_y + 22))
        painter.setPen(QColor("#2d3748"))
        painter.drawText(int(leg_x + 24), int(leg_y + 26), f"Mediana: {hd['median']:.4f}")

    def mouseMoveEvent(self, event):
        if not self.hist_data or not self._bar_rects:
            return
        pos = event.position() if hasattr(event, "position") else event.localPos()
        found = -1
        for i, rect in enumerate(self._bar_rects):
            hit = QRectF(rect.left(), self._plot_rect().top(), rect.width(), self._plot_rect().height())
            if hit.contains(pos):
                found = i
                break

        if found != self._hover_idx:
            self._hover_idx = found
            self.update()

        if found >= 0:
            hd = self.hist_data
            tip = (
                f"Klasa {found + 1}: {hd['labels'][found]}\n"
                f"Liczba pikseli: {hd['counts'][found]}\n"
                f"Udział: {hd['pcts'][found]:.2f}% (skumulowany: {hd['cum_pcts'][found]:.2f}%)"
            )
            gpos = event.globalPosition().toPoint() if hasattr(event, "globalPosition") else event.globalPos()
            QToolTip.showText(gpos, tip, self)
        else:
            QToolTip.hideText()


class HistogramDialog(QDialog):
    """Okno podglądu histogramu rastra wynikowego RI z eksportem do Excela (.xlsx), CSV i PNG."""

    def __init__(self, raster_path: str, bins: int = 20, title: str = "", parent=None):
        super().__init__(parent)
        self.raster_path = raster_path
        self.title_text = title or f"Histogram — {os.path.basename(raster_path)}"
        self.hist_data = None

        self.setWindowTitle(f"Histogram rastra RI — {os.path.basename(raster_path)}")
        self.resize(820, 560)

        layout = QVBoxLayout(self)

        top_row = QHBoxLayout()
        top_row.addWidget(QLabel("Liczba przedziałów (klas):"))
        self.spn_bins = QSpinBox()
        self.spn_bins.setRange(2, 100)
        self.spn_bins.setValue(max(2, min(100, int(bins))))
        top_row.addWidget(self.spn_bins)

        btn_recalc = QPushButton("Przelicz histogram")
        btn_recalc.clicked.connect(self.recompute)
        top_row.addWidget(btn_recalc)
        top_row.addStretch()

        self.lbl_summary = QLabel("")
        self.lbl_summary.setStyleSheet("color: #1e3a5f; font-weight: bold;")
        top_row.addWidget(self.lbl_summary)
        layout.addLayout(top_row)

        self.tabs = QTabWidget()
        self.canvas = HistogramCanvas()
        self.tabs.addTab(self.canvas, "Podgląd wykresu słupkowego")

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels([
            "Klasa", "Przedział RI", "Od", "Do", "Liczba pikseli", "Udział [%]"
        ])
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tabs.addTab(self.table, "Tabela przedziałów")
        layout.addWidget(self.tabs, 1)

        btn_row = QHBoxLayout()
        self.btn_excel = QPushButton("Eksportuj do Excela (.xlsx — dane + wykres)")
        self.btn_excel.setStyleSheet(
            "QPushButton { background-color: #217346; color: #ffffff; font-weight: bold; border: 1px solid #185734; border-radius: 4px; padding: 6px 14px; } QPushButton:hover { background-color: #2a8c57; } QPushButton:pressed { background-color: #185734; }"
        )
        self.btn_excel.clicked.connect(self._export_excel)

        self.btn_csv = QPushButton("Eksportuj dane (CSV)")
        self.btn_csv.clicked.connect(self._export_csv)

        self.btn_png = QPushButton("Zapisz wykres (PNG)")
        self.btn_png.clicked.connect(self._export_png)

        self.btn_close = QPushButton("Zamknij")
        self.btn_close.clicked.connect(self.close)

        btn_row.addWidget(self.btn_excel)
        btn_row.addWidget(self.btn_csv)
        btn_row.addWidget(self.btn_png)
        btn_row.addStretch()
        btn_row.addWidget(self.btn_close)
        layout.addLayout(btn_row)

        self.recompute()

    def recompute(self):
        try:
            self.hist_data = compute_raster_histogram(
                self.raster_path, bins=self.spn_bins.value(), title=self.title_text
            )
        except Exception as exc:
            QMessageBox.critical(self, "Błąd histogramu", str(exc))
            return

        hd = self.hist_data
        self.lbl_summary.setText(
            f"N = {hd['count']} | Min = {hd['min']:.4f} | Max = {hd['max']:.4f} | SD = {hd['sd']:.4f}"
        )
        self.canvas.set_histogram_data(hd)

        self.table.setRowCount(hd["bins"])
        for i in range(hd["bins"]):
            self.table.setItem(i, 0, QTableWidgetItem(str(i + 1)))
            self.table.setItem(i, 1, QTableWidgetItem(hd["labels"][i]))
            self.table.setItem(i, 2, QTableWidgetItem(f"{hd['edges'][i]:.6f}"))
            self.table.setItem(i, 3, QTableWidgetItem(f"{hd['edges'][i + 1]:.6f}"))
            self.table.setItem(i, 4, QTableWidgetItem(str(hd["counts"][i])))
            self.table.setItem(i, 5, QTableWidgetItem(f"{hd['pcts'][i]:.2f}%"))

    def _export_excel(self):
        if not self.hist_data:
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Eksportuj histogram do Excela", "histogram_RI.xlsx", "Skoroszyt Excel (*.xlsx)"
        )
        if not path:
            return
        try:
            saved = export_histogram_excel(path, self.hist_data)
            QMessageBox.information(
                self,
                "Eksport do Excela zakończony",
                f"Zapisano dane oraz wykres histogramu w pliku:\n{saved}",
            )
        except Exception as exc:
            QMessageBox.critical(self, "Błąd eksportu Excel", str(exc))

    def _export_csv(self):
        if not self.hist_data:
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Eksportuj dane histogramu do CSV", "histogram_RI.csv", "Pliki CSV (*.csv)"
        )
        if not path:
            return
        try:
            export_histogram_csv(path, self.hist_data)
            QMessageBox.information(self, "Eksport CSV zakończony", f"Zapisano dane histogramu:\n{path}")
        except Exception as exc:
            QMessageBox.critical(self, "Błąd eksportu CSV", str(exc))

    def _export_png(self):
        path, _ = QFileDialog.getSaveFileName(
            self, "Zapisz wykres histogramu jako PNG", "histogram_RI.png", "Obrazy PNG (*.png)"
        )
        if not path:
            return
        pixmap = self.canvas.grab()
        if pixmap.save(path, "PNG"):
            QMessageBox.information(self, "Zapisano wykres", f"Zapisano obraz wykresu:\n{path}")
        else:
            QMessageBox.warning(self, "Błąd zapisu", "Nie udało się zapisać pliku PNG.")
