import os
from qgis.PyQt.QtGui import QIcon
try:
    from qgis.PyQt.QtGui import QAction
except ImportError:
    from qgis.PyQt.QtWidgets import QAction
from qgis.core import QgsApplication

from .processing.provider import ReliefIndexProvider
from .gui.main_dialog import ReliefIndexDialog


class ReliefIndexPlugin:
    def __init__(self, iface):
        self.iface = iface
        self.plugin_dir = os.path.dirname(__file__)
        self.provider = None
        self.action = None
        self.dialog = None

    def initProcessing(self):
        self.provider = ReliefIndexProvider()
        QgsApplication.processingRegistry().addProvider(self.provider)

    def initGui(self):
        self.initProcessing()
        icon_path = os.path.join(self.plugin_dir, "icon.svg")
        icon = QIcon(icon_path) if os.path.exists(icon_path) else QIcon()

        self.action = QAction(icon, "Relief Index (RI)", self.iface.mainWindow())
        self.action.setStatusTip("Otwórz okno wtyczki Relief Index (5 zakładek)")
        self.action.triggered.connect(self.run_dialog)

        self.iface.addToolBarIcon(self.action)
        self.iface.addPluginToRasterMenu("&Relief Index", self.action)

    def run_dialog(self):
        if self.dialog is None:
            self.dialog = ReliefIndexDialog(self.iface, self.iface.mainWindow())
        self.dialog.refresh_layers()
        self.dialog.show()
        self.dialog.raise_()
        self.dialog.activateWindow()

    def unload(self):
        if self.action:
            self.iface.removeToolBarIcon(self.action)
            self.iface.removePluginRasterMenu("&Relief Index", self.action)
            self.action = None
        if self.dialog:
            self.dialog.close()
            self.dialog = None
        if self.provider:
            QgsApplication.processingRegistry().removeProvider(self.provider)
            self.provider = None
