from qgis.core import (
    QgsProcessingAlgorithm,
    QgsProcessingException,
    QgsProcessingParameterBoolean,
    QgsProcessingParameterEnum,
    QgsProcessingParameterNumber,
    QgsProcessingParameterRasterDestination,
    QgsProcessingParameterRasterLayer,
)

from ..core.dem_tools import FILTER_LABELS, apply_focal_filter


class FocalFilterAlgorithm(QgsProcessingAlgorithm):
    INPUT_RASTER = "INPUT_RASTER"
    FILTER_TYPE = "FILTER_TYPE"
    WINDOW_SIZE = "WINDOW_SIZE"
    UNIT_METERS = "UNIT_METERS"
    OUTPUT_RASTER = "OUTPUT_RASTER"

    def name(self):
        return "focal_filter"

    def displayName(self):
        return "Filtr strefowy (DEM lub raster RI)"

    def group(self):
        return "Analiza rzeźby"

    def groupId(self):
        return "terrain_analysis"

    def createInstance(self):
        return FocalFilterAlgorithm()

    def initAlgorithm(self, config=None):
        self.addParameter(
            QgsProcessingParameterRasterLayer(
                self.INPUT_RASTER, "Raster wejściowy (DEM lub wynikowy RI)"
            )
        )
        self.addParameter(
            QgsProcessingParameterEnum(
                self.FILTER_TYPE,
                "Statystyka filtru strefowego",
                options=FILTER_LABELS,
                defaultValue=0,
            )
        )
        self.addParameter(
            QgsProcessingParameterNumber(
                self.WINDOW_SIZE,
                "Rozmiar okna przeszukiwania",
                type=QgsProcessingParameterNumber.Type.Double,
                defaultValue=3.0,
                minValue=1.0,
            )
        )
        self.addParameter(
            QgsProcessingParameterBoolean(
                self.UNIT_METERS,
                "Rozmiar okna podany w metrach (odznaczone = piksele)",
                defaultValue=False,
            )
        )
        self.addParameter(
            QgsProcessingParameterRasterDestination(
                self.OUTPUT_RASTER, "Raster wygładzony (GeoTIFF)"
            )
        )

    def processAlgorithm(self, parameters, context, feedback):
        layer = self.parameterAsRasterLayer(parameters, self.INPUT_RASTER, context)
        if layer is None or not layer.isValid():
            raise QgsProcessingException("Nieprawidłowa warstwa rastrowa.")

        flt_type = self.parameterAsEnum(parameters, self.FILTER_TYPE, context)
        win_val = self.parameterAsDouble(parameters, self.WINDOW_SIZE, context)
        in_meters = self.parameterAsBool(parameters, self.UNIT_METERS, context)
        out_path = self.parameterAsOutputLayer(parameters, self.OUTPUT_RASTER, context)

        result_path, used_px = apply_focal_filter(
            layer, flt_type, win_val, in_meters, out_path, feedback
        )
        feedback.pushInfo(f"Zakończono filtrację (okno {used_px}×{used_px} px).")
        return {self.OUTPUT_RASTER: result_path}
