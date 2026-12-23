from qgis.core import (
    QgsProcessing,
    QgsProcessingAlgorithm,
    QgsProcessingException,
    QgsProcessingParameterEnum,
    QgsProcessingParameterField,
    QgsProcessingParameterFileDestination,
    QgsProcessingParameterRasterLayer,
    QgsProcessingParameterVectorLayer,
)

from ..core.statistics import (
    compare_raster_files,
    compare_vector_layers,
    compute_descriptive_stats,
    export_stats_csv,
    extract_raster_values,
    extract_vector_field_values,
    format_stats_html,
)


class CompareStatsAlgorithm(QgsProcessingAlgorithm):
    MODE = "MODE"
    REF_VECTOR = "REF_VECTOR"
    TEST_VECTOR = "TEST_VECTOR"
    VALUE_FIELD = "VALUE_FIELD"
    REF_RASTER = "REF_RASTER"
    TEST_RASTER = "TEST_RASTER"
    OUTPUT_HTML = "OUTPUT_HTML"
    OUTPUT_CSV = "OUTPUT_CSV"

    def name(self):
        return "compare_ri_stats"

    def displayName(self):
        return "Statystyki opisowe i porównanie błędów (ME, MAE, RMSE, R²)"

    def group(self):
        return "Statystyki"

    def groupId(self):
        return "statistics"

    def createInstance(self):
        return CompareStatsAlgorithm()

    def initAlgorithm(self, config=None):
        self.addParameter(
            QgsProcessingParameterEnum(
                self.MODE,
                "Typ porównywanych warstw",
                options=["Warstwy wektorowe (siatka RI)", "Rastry (GeoTIFF RI)"],
                defaultValue=0,
            )
        )
        self.addParameter(
            QgsProcessingParameterVectorLayer(
                self.REF_VECTOR,
                "Warstwa wektorowa referencyjna (np. bez wygładzania / 1×1 m)",
                types=[QgsProcessing.SourceType.TypeVectorAnyGeometry],
                optional=True,
            )
        )
        self.addParameter(
            QgsProcessingParameterVectorLayer(
                self.TEST_VECTOR,
                "Warstwa wektorowa testowa (np. po wygładzaniu / 10×10 m)",
                types=[QgsProcessing.SourceType.TypeVectorAnyGeometry],
                optional=True,
            )
        )
        self.addParameter(
            QgsProcessingParameterField(
                self.VALUE_FIELD,
                "Pole do analizy (dla warstw wektorowych)",
                parentLayerParameterName=self.REF_VECTOR,
                defaultValue="RI_m_m2",
                optional=True,
            )
        )
        self.addParameter(
            QgsProcessingParameterRasterLayer(
                self.REF_RASTER,
                "Raster referencyjny (opcjonalnie dla trybu rastrowego)",
                optional=True,
            )
        )
        self.addParameter(
            QgsProcessingParameterRasterLayer(
                self.TEST_RASTER,
                "Raster testowy (opcjonalnie dla trybu rastrowego)",
                optional=True,
            )
        )
        self.addParameter(
            QgsProcessingParameterFileDestination(
                self.OUTPUT_HTML,
                "Raport statystyk (HTML)",
                fileFilter="Pliki HTML (*.html)",
                optional=True,
                createByDefault=True,
            )
        )
        self.addParameter(
            QgsProcessingParameterFileDestination(
                self.OUTPUT_CSV,
                "Raport statystyk (CSV)",
                fileFilter="Pliki CSV (*.csv)",
                optional=True,
                createByDefault=False,
            )
        )

    def processAlgorithm(self, parameters, context, feedback):
        mode = self.parameterAsEnum(parameters, self.MODE, context)
        desc_stats = None
        comp_stats = None
        label = ""

        if mode == 0:
            ref_v = self.parameterAsVectorLayer(parameters, self.REF_VECTOR, context)
            test_v = self.parameterAsVectorLayer(parameters, self.TEST_VECTOR, context)
            field = self.parameterAsString(parameters, self.VALUE_FIELD, context) or "RI_m_m2"
            if ref_v is None:
                raise QgsProcessingException("Wskaż przynajmniej wektorową warstwę referencyjną.")
            label = f"{ref_v.name()} [{field}]"
            ref_vals = list(extract_vector_field_values(ref_v, field).values())
            desc_stats = compute_descriptive_stats(ref_vals)
            if test_v is not None:
                comp_stats = compare_vector_layers(ref_v, test_v, field)
                label = f"{ref_v.name()} vs {test_v.name()} [{field}]"
        else:
            ref_r = self.parameterAsRasterLayer(parameters, self.REF_RASTER, context)
            test_r = self.parameterAsRasterLayer(parameters, self.TEST_RASTER, context)
            if ref_r is None:
                raise QgsProcessingException("Wskaż przynajmniej rastrową warstwę referencyjną.")
            label = ref_r.name()
            desc_stats = compute_descriptive_stats(extract_raster_values(ref_r.source()).ravel())
            if test_r is not None:
                try:
                    comp_stats = compare_raster_files(ref_r.source(), test_r.source())
                except ValueError as exc:
                    raise QgsProcessingException(str(exc))
                label = f"{ref_r.name()} vs {test_r.name()}"

        results = {}
        html_out = self.parameterAsFileOutput(parameters, self.OUTPUT_HTML, context)
        if html_out:
            with open(html_out, "w", encoding="utf-8") as fh:
                fh.write(format_stats_html(desc_stats, comp_stats, title=f"Raport: {label}"))
            results[self.OUTPUT_HTML] = html_out

        csv_out = self.parameterAsFileOutput(parameters, self.OUTPUT_CSV, context)
        if csv_out:
            export_stats_csv(csv_out, desc_stats, comp_stats, field_label=label)
            results[self.OUTPUT_CSV] = csv_out

        return results
