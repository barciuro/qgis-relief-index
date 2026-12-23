from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsProcessingAlgorithm,
    QgsProcessingException,
    QgsProcessingParameterEnum,
    QgsProcessingParameterExtent,
    QgsProcessingParameterRasterDestination,
)

from ..core.gugik_client import (
    download_and_merge_wfs_sheets,
    download_gugik_wcs,
    query_gugik_wfs_sheets,
    transform_extent_to_2180,
)


class GugikDownloadAlgorithm(QgsProcessingAlgorithm):
    EXTENT = "EXTENT"
    MODE = "MODE"
    OUTPUT_DEM = "OUTPUT_DEM"

    def name(self):
        return "download_gugik_dem"

    def displayName(self):
        return "Pobierz NMT z GUGiK (WCS 1m / 5m lub WFS)"

    def group(self):
        return "Pobieranie danych (DEM)"

    def groupId(self):
        return "download_dem"

    def createInstance(self):
        return GugikDownloadAlgorithm()

    def initAlgorithm(self, config=None):
        self.addParameter(
            QgsProcessingParameterExtent(self.EXTENT, "Zasięg pobierania NMT")
        )
        self.addParameter(
            QgsProcessingParameterEnum(
                self.MODE,
                "Usługa i rozdzielczość GUGiK (PL-EVRF2007-NH)",
                options=[
                    "WCS — NMT 1×1 m (GeoTIFF, auto-kafelkowanie)",
                    "WCS — NMT 5×5 m (GeoTIFF, auto-kafelkowanie)",
                    "WFS — Skorowidze (pobierz arkusze źródłowe i połącz)",
                ],
                defaultValue=0,
            )
        )
        self.addParameter(
            QgsProcessingParameterRasterDestination(
                self.OUTPUT_DEM, "Pobrany NMT z GUGiK (GeoTIFF, EPSG:2180)"
            )
        )

    def processAlgorithm(self, parameters, context, feedback):
        ext_2180 = self.parameterAsExtent(
            parameters, self.EXTENT, context, QgsCoordinateReferenceSystem("EPSG:2180")
        )
        if ext_2180.isEmpty():
            raise QgsProcessingException("Wskaż prawidłowy zasięg pobierania.")

        mode = self.parameterAsEnum(parameters, self.MODE, context)
        out_path = self.parameterAsOutputLayer(parameters, self.OUTPUT_DEM, context)

        try:
            if mode == 0:
                res_path = download_gugik_wcs(ext_2180, 1.0, out_path, None, context, feedback)
            elif mode == 1:
                res_path = download_gugik_wcs(ext_2180, 5.0, out_path, None, context, feedback)
            else:
                sheets = query_gugik_wfs_sheets(ext_2180, None, feedback)
                if not sheets:
                    raise QgsProcessingException("Nie znaleziono arkuszy NMT w skorowidzu WFS dla tego zasięgu.")
                urls = [s["url"] for s in sheets[:8]]
                feedback.pushInfo(f"Znaleziono {len(sheets)} arkuszy WFS; pobieram {len(urls)} najnowszych...")
                res_path = download_and_merge_wfs_sheets(urls, out_path, context, feedback)
        except QgsProcessingException:
            raise
        except Exception as exc:
            raise QgsProcessingException(str(exc))

        return {self.OUTPUT_DEM: res_path}
