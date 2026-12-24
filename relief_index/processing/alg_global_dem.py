from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsProcessingAlgorithm,
    QgsProcessingException,
    QgsProcessingParameterEnum,
    QgsProcessingParameterExtent,
    QgsProcessingParameterRasterDestination,
    QgsProcessingParameterString,
)

from ..core.global_dem_client import (
    GLOBAL_DATASET_LABELS,
    download_global_dem,
)


class GlobalDemDownloadAlgorithm(QgsProcessingAlgorithm):
    EXTENT = "EXTENT"
    DATASET = "DATASET"
    REPROJECT_MODE = "REPROJECT_MODE"
    SERVICE_PARAM = "SERVICE_PARAM"
    OUTPUT_DEM = "OUTPUT_DEM"

    def name(self):
        return "download_global_dem"

    def displayName(self):
        return "Pobierz model globalny DEM 30m (SRTM / ALOS / ASTER / COP30)"

    def group(self):
        return "Pobieranie danych (DEM)"

    def groupId(self):
        return "download_dem"

    def createInstance(self):
        return GlobalDemDownloadAlgorithm()

    def initAlgorithm(self, config=None):
        self.addParameter(
            QgsProcessingParameterExtent(self.EXTENT, "Zasięg pobierania DEM")
        )
        self.addParameter(
            QgsProcessingParameterEnum(
                self.DATASET,
                "Model globalny (30×30 m)",
                options=GLOBAL_DATASET_LABELS,
                defaultValue=0,
            )
        )
        self.addParameter(
            QgsProcessingParameterEnum(
                self.REPROJECT_MODE,
                "Automatyczna reprojekcja do układu metrycznego",
                options=[
                    "Automatyczna strefa UTM (metry)",
                    "EPSG:2180 (PL-1992, Polska)",
                    "Brak (zostaw EPSG:4326)",
                ],
                defaultValue=0,
            )
        )
        self.addParameter(
            QgsProcessingParameterString(
                self.SERVICE_PARAM,
                "Klucz API OpenTopography lub Token Earthdata (opcjonalnie — domyślnie z ustawień wtyczki)",
                defaultValue="",
                optional=True,
            )
        )
        self.addParameter(
            QgsProcessingParameterRasterDestination(
                self.OUTPUT_DEM, "Pobrany model globalny DEM (GeoTIFF)"
            )
        )

    def processAlgorithm(self, parameters, context, feedback):
        ext_4326 = self.parameterAsExtent(
            parameters, self.EXTENT, context, QgsCoordinateReferenceSystem("EPSG:4326")
        )
        if ext_4326.isEmpty():
            raise QgsProcessingException("Wskaż prawidłowy zasięg pobierania.")

        dataset_idx = self.parameterAsEnum(parameters, self.DATASET, context)
        reproj_mode = self.parameterAsEnum(parameters, self.REPROJECT_MODE, context)
        key_override = self.parameterAsString(parameters, self.SERVICE_PARAM, context).strip()
        out_path = self.parameterAsOutputLayer(parameters, self.OUTPUT_DEM, context)

        ot_key = key_override if (key_override and dataset_idx in (0, 1, 3)) else None
        ed_tok = key_override if (key_override and dataset_idx == 2) else None

        try:
            res_path, used_crs = download_global_dem(
                ext_4326, dataset_idx, reproj_mode, out_path, ot_key, ed_tok, context, feedback
            )
            feedback.pushInfo(f"Pobrano model globalny ({used_crs}): {res_path}")
        except Exception as exc:
            raise QgsProcessingException(str(exc))

        return {self.OUTPUT_DEM: res_path}
