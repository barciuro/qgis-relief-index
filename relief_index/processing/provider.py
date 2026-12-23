import os
from qgis.PyQt.QtGui import QIcon
from qgis.core import QgsProcessingProvider

from .alg_relief_index import ReliefIndexAlgorithm
from .alg_filter import FocalFilterAlgorithm
from .alg_compare_stats import CompareStatsAlgorithm
from .alg_gugik import GugikDownloadAlgorithm
from .alg_global_dem import GlobalDemDownloadAlgorithm


class ReliefIndexProvider(QgsProcessingProvider):
    def loadAlgorithms(self):
        self.addAlgorithm(ReliefIndexAlgorithm())
        self.addAlgorithm(FocalFilterAlgorithm())
        self.addAlgorithm(CompareStatsAlgorithm())
        self.addAlgorithm(GugikDownloadAlgorithm())
        self.addAlgorithm(GlobalDemDownloadAlgorithm())

    def id(self):
        return "relief_index"

    def name(self):
        return "Relief Index"

    def longName(self):
        return "Relief Index — Terrain Relief Analysis"

    def icon(self):
        icon_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "icon.svg")
        return QIcon(icon_path) if os.path.exists(icon_path) else super().icon()
