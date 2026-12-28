import os
import tempfile
from qgis.core import (
    QgsFeatureSink,
    QgsProcessing,
    QgsProcessingAlgorithm,
    QgsProcessingException,
    QgsProcessingParameterBoolean,
    QgsProcessingParameterEnum,
    QgsProcessingParameterFeatureSink,
    QgsProcessingParameterFileDestination,
    QgsProcessingParameterNumber,
    QgsProcessingParameterRasterDestination,
    QgsProcessingParameterRasterLayer,
    QgsRasterLayer,
    QgsWkbTypes,
)

from ..core.dem_tools import (
    FILTER_LABELS,
    apply_focal_filter,
    compute_slope,
    configure_gdal_performance,
    inspect_dem,
    resample_dem,
)
from ..core.contours import generate_and_filter_contours
from ..core.grid_ri import RI_FIELDS, compute_ri_grid, rasterize_ri_grid
from ..core.statistics import (
    compute_descriptive_stats,
    export_stats_csv,
    format_stats_html,
)


class ReliefIndexAlgorithm(QgsProcessingAlgorithm):
    INPUT_DEM = "INPUT_DEM"
    TARGET_RES = "TARGET_RES"
    STAGE_A_ENABLE = "STAGE_A_ENABLE"
    STAGE_A_FILTER = "STAGE_A_FILTER"
    STAGE_A_WINDOW = "STAGE_A_WINDOW"
    STAGE_A_IN_METERS = "STAGE_A_IN_METERS"
    CONTOUR_INTERVAL = "CONTOUR_INTERVAL"
    MULTIPLIER_K = "MULTIPLIER_K"
    CLOSED_ONLY = "CLOSED_ONLY"
    GRID_TYPE = "GRID_TYPE"
    GRID_SIZE = "GRID_SIZE"
    MIN_COVERAGE = "MIN_COVERAGE"
    RASTER_RI_FIELD = "RASTER_RI_FIELD"
    STAGE_B_ENABLE = "STAGE_B_ENABLE"
    STAGE_B_FILTER = "STAGE_B_FILTER"
    STAGE_B_WINDOW = "STAGE_B_WINDOW"
    STAGE_B_IN_METERS = "STAGE_B_IN_METERS"
    SLOPE_PERCENT = "SLOPE_PERCENT"
    OUTPUT_GRID = "OUTPUT_GRID"
    OUTPUT_RASTER = "OUTPUT_RASTER"
    OUTPUT_CONTOURS = "OUTPUT_CONTOURS"
    OUTPUT_SLOPE = "OUTPUT_SLOPE"
    OUTPUT_REJECTED = "OUTPUT_REJECTED"
    OUTPUT_STATS_HTML = "OUTPUT_STATS_HTML"
    OUTPUT_STATS_CSV = "OUTPUT_STATS_CSV"

    def name(self):
        return "calculate_relief_index"

    def displayName(self):
        return "Oblicz Relief Index (RI)"

    def group(self):
        return "Analiza rzeźby"

    def groupId(self):
        return "terrain_analysis"

    def createInstance(self):
        return ReliefIndexAlgorithm()

    def initAlgorithm(self, config=None):
        self.addParameter(
            QgsProcessingParameterRasterLayer(self.INPUT_DEM, "Model terenu (DEM / NMT)")
        )
        self.addParameter(
            QgsProcessingParameterNumber(
                self.TARGET_RES,
                "Przelicz rozdzielczość DEM [m] (0 = zachowaj oryginalną)",
                type=QgsProcessingParameterNumber.Type.Double,
                defaultValue=0.0,
                minValue=0.0,
            )
        )
        self.addParameter(
            QgsProcessingParameterBoolean(
                self.STAGE_A_ENABLE,
                "Etap A: Wygładź wejściowy DEM przed generowaniem poziomic",
                defaultValue=True,
            )
        )
        self.addParameter(
            QgsProcessingParameterEnum(
                self.STAGE_A_FILTER,
                "Etap A: Typ filtru strefowego (DEM)",
                options=FILTER_LABELS,
                defaultValue=0,
            )
        )
        self.addParameter(
            QgsProcessingParameterNumber(
                self.STAGE_A_WINDOW,
                "Etap A: Rozmiar okna filtru (DEM)",
                type=QgsProcessingParameterNumber.Type.Double,
                defaultValue=3.0,
                minValue=1.0,
            )
        )
        self.addParameter(
            QgsProcessingParameterBoolean(
                self.STAGE_A_IN_METERS,
                "Etap A: Rozmiar okna podany w metrach (odznaczone = piksele)",
                defaultValue=False,
            )
        )
        self.addParameter(
            QgsProcessingParameterNumber(
                self.CONTOUR_INTERVAL,
                "Cięcie poziomicowe [m]",
                type=QgsProcessingParameterNumber.Type.Double,
                defaultValue=1.0,
                minValue=0.01,
            )
        )
        self.addParameter(
            QgsProcessingParameterNumber(
                self.MULTIPLIER_K,
                "Mnożnik k progu długości poziomicy (k × π × rozdzielczość)",
                type=QgsProcessingParameterNumber.Type.Double,
                defaultValue=1.0,
                minValue=0.1,
            )
        )
        self.addParameter(
            QgsProcessingParameterBoolean(
                self.CLOSED_ONLY,
                "Filtruj długość minimalną tylko dla zamkniętych pętli",
                defaultValue=True,
            )
        )
        self.addParameter(
            QgsProcessingParameterEnum(
                self.GRID_TYPE,
                "Typ siatki pól podstawowych",
                options=["Kwadratowa", "Heksagonalna"],
                defaultValue=0,
            )
        )
        self.addParameter(
            QgsProcessingParameterNumber(
                self.GRID_SIZE,
                "Rozmiar oczka siatki [m]",
                type=QgsProcessingParameterNumber.Type.Double,
                defaultValue=50.0,
                minValue=1.0,
            )
        )
        self.addParameter(
            QgsProcessingParameterNumber(
                self.MIN_COVERAGE,
                "Minimalne pokrycie oczka danymi DEM (dem_pixel, np. 0.75)",
                type=QgsProcessingParameterNumber.Type.Double,
                defaultValue=0.75,
                minValue=0.01,
                maxValue=1.0,
            )
        )
        self.addParameter(
            QgsProcessingParameterEnum(
                self.RASTER_RI_FIELD,
                "Jednostka RI zapisywana w rastrze GeoTIFF (w tabeli wektorowej są wszystkie)",
                options=[
                    "RI_m_m2 (m/m² — domyślna)",
                    "RI_m_ar (m/ar)",
                    "RI_m_ha (m/ha)",
                    "RI_m_km2 (m/km²)",
                    "RI_km_km2 (km/km²)",
                ],
                defaultValue=0,
            )
        )
        self.addParameter(
            QgsProcessingParameterBoolean(
                self.STAGE_B_ENABLE,
                "Etap B: Wygładź wynikowy raster RI filtrem strefowym",
                defaultValue=True,
            )
        )
        self.addParameter(
            QgsProcessingParameterEnum(
                self.STAGE_B_FILTER,
                "Etap B: Typ filtru strefowego (raster RI)",
                options=FILTER_LABELS,
                defaultValue=0,
            )
        )
        self.addParameter(
            QgsProcessingParameterNumber(
                self.STAGE_B_WINDOW,
                "Etap B: Rozmiar okna filtru (raster RI)",
                type=QgsProcessingParameterNumber.Type.Double,
                defaultValue=3.0,
                minValue=1.0,
            )
        )
        self.addParameter(
            QgsProcessingParameterBoolean(
                self.STAGE_B_IN_METERS,
                "Etap B: Rozmiar okna podany w metrach (odznaczone = piksele)",
                defaultValue=False,
            )
        )
        self.addParameter(
            QgsProcessingParameterBoolean(
                self.SLOPE_PERCENT,
                "Nachylenie w procentach (odznaczone = stopnie)",
                defaultValue=False,
            )
        )
        self.addParameter(
            QgsProcessingParameterFeatureSink(
                self.OUTPUT_GRID,
                "Siatka wynikowa RI (SHP / GPKG)",
                type=QgsProcessing.SourceType.TypeVectorPolygon,
            )
        )
        self.addParameter(
            QgsProcessingParameterRasterDestination(
                self.OUTPUT_RASTER,
                "Raster wynikowy RI (GeoTIFF)",
                optional=True,
                createByDefault=True,
            )
        )
        self.addParameter(
            QgsProcessingParameterFeatureSink(
                self.OUTPUT_CONTOURS,
                "Wygenerowane poziomice (po filtracji)",
                type=QgsProcessing.SourceType.TypeVectorLine,
                optional=True,
                createByDefault=True,
            )
        )
        self.addParameter(
            QgsProcessingParameterRasterDestination(
                self.OUTPUT_SLOPE,
                "Raster nachyleń (GeoTIFF)",
                optional=True,
                createByDefault=False,
            )
        )
        self.addParameter(
            QgsProcessingParameterFeatureSink(
                self.OUTPUT_REJECTED,
                "Odrzucone poziomice (opcjonalnie)",
                type=QgsProcessing.SourceType.TypeVectorLine,
                optional=True,
                createByDefault=False,
            )
        )
        self.addParameter(
            QgsProcessingParameterFileDestination(
                self.OUTPUT_STATS_HTML,
                "Raport statystyk opisowych (HTML)",
                fileFilter="Pliki HTML (*.html)",
                optional=True,
                createByDefault=True,
            )
        )
        self.addParameter(
            QgsProcessingParameterFileDestination(
                self.OUTPUT_STATS_CSV,
                "Statystyki opisowe (CSV)",
                fileFilter="Pliki CSV (*.csv)",
                optional=True,
                createByDefault=False,
            )
        )

    def processAlgorithm(self, parameters, context, feedback):
        configure_gdal_performance(feedback)
        dem_layer = self.parameterAsRasterLayer(parameters, self.INPUT_DEM, context)
        if dem_layer is None or not dem_layer.isValid():
            raise QgsProcessingException("Nieprawidłowa warstwa wejściowa DEM.")

        meta = inspect_dem(dem_layer)
        if meta["is_geographic"]:
            raise QgsProcessingException(
                f"Warstwa DEM ma układ geograficzny ({meta['crs_authid']}, stopnie). "
                "Zreprojektuj ją najpierw do układu metrycznego (np. EPSG:2180 lub UTM)."
            )

        feedback.pushInfo(
            f"Wykryto DEM: {meta['crs_authid']} | Piksel: {meta['rx']:.3f} × {meta['ry']:.3f} m | "
            f"Domyślny próg π×r: {meta['min_contour_len']:.2f} m | Sugerowana siatka: {meta['suggested_grid']:.1f} m"
        )

        target_res = self.parameterAsDouble(parameters, self.TARGET_RES, context)
        work_dem = dem_layer
        if target_res > 0 and abs(target_res - meta["resolution"]) > 1e-4:
            if target_res < meta["resolution"]:
                feedback.pushWarning(
                    "UWAGA: Wybrano upsampling (zagęszczenie pikseli). "
                    "Interpolacja nie zwiększa realnej dokładności rzeźby terenu."
                )
                method = 1
            else:
                method = 5
            feedback.pushInfo(f"Przeliczanie rozdzielczości DEM do {target_res} m...")
            work_dem = resample_dem(dem_layer, target_res, method, context, feedback)
            meta = inspect_dem(work_dem)

        if self.parameterAsBool(parameters, self.STAGE_A_ENABLE, context):
            flt_a = self.parameterAsEnum(parameters, self.STAGE_A_FILTER, context)
            win_a = self.parameterAsDouble(parameters, self.STAGE_A_WINDOW, context)
            in_m_a = self.parameterAsBool(parameters, self.STAGE_A_IN_METERS, context)
            smoothed_path, _ = apply_focal_filter(
                work_dem, flt_a, win_a, in_m_a, None, feedback
            )
            work_dem = QgsRasterLayer(smoothed_path, "dem_stage_a")

        grid_size = self.parameterAsDouble(parameters, self.GRID_SIZE, context)
        if grid_size < meta["min_stable_grid"]:
            feedback.pushWarning(
                f"OSTRZEŻENIE STATYSTYCZNE: Oczko siatki ({grid_size} m) jest mniejsze niż 10× "
                f"rozdzielczość DEM ({meta['min_stable_grid']:.1f} m). Wyniki RI mogą być niestabilne."
            )

        slope_percent = self.parameterAsBool(parameters, self.SLOPE_PERCENT, context)
        slope_out = self.parameterAsOutputLayer(parameters, self.OUTPUT_SLOPE, context)
        slope_target = slope_out if slope_out else "TEMPORARY_OUTPUT"
        slope_path = compute_slope(work_dem, slope_percent, slope_target, context, feedback)

        interval = self.parameterAsDouble(parameters, self.CONTOUR_INTERVAL, context)
        mult_k = self.parameterAsDouble(parameters, self.MULTIPLIER_K, context)
        closed_only = self.parameterAsBool(parameters, self.CLOSED_ONLY, context)

        kept_contours, rejected_contours, used_thresh = generate_and_filter_contours(
            work_dem, interval, meta["resolution"], mult_k, None, closed_only, context, feedback
        )
        feedback.pushInfo(
            f"Poziomice: zachowano {kept_contours.featureCount()}, "
            f"odrzucono {rejected_contours.featureCount()} (próg: {used_thresh:.2f} m)."
        )

        grid_type_idx = self.parameterAsEnum(parameters, self.GRID_TYPE, context)
        grid_type = 2 if grid_type_idx == 0 else 4
        min_cov = self.parameterAsDouble(parameters, self.MIN_COVERAGE, context)
        raster_field_idx = self.parameterAsEnum(parameters, self.RASTER_RI_FIELD, context)
        raster_field_name = RI_FIELDS[raster_field_idx]

        features, fields = compute_ri_grid(
            work_dem, kept_contours, slope_path, grid_size, grid_type, min_cov, context, feedback
        )

        (sink, dest_id) = self.parameterAsSink(
            parameters,
            self.OUTPUT_GRID,
            context,
            fields,
            QgsWkbTypes.Type.Polygon,
            work_dem.crs(),
        )
        sink.addFeatures(features, QgsFeatureSink.Flag.FastInsert)

        results = {self.OUTPUT_GRID: dest_id}

        (contours_sink, contours_id) = self.parameterAsSink(
            parameters,
            self.OUTPUT_CONTOURS,
            context,
            kept_contours.fields(),
            QgsWkbTypes.Type.LineString,
            work_dem.crs(),
        )
        if contours_sink:
            contours_sink.addFeatures(
                list(kept_contours.getFeatures()), QgsFeatureSink.Flag.FastInsert
            )
            results[self.OUTPUT_CONTOURS] = contours_id

        (rej_sink, rej_id) = self.parameterAsSink(
            parameters,
            self.OUTPUT_REJECTED,
            context,
            rejected_contours.fields(),
            QgsWkbTypes.Type.LineString,
            work_dem.crs(),
        )
        if rej_sink:
            rej_sink.addFeatures(
                list(rejected_contours.getFeatures()), QgsFeatureSink.Flag.FastInsert
            )
            results[self.OUTPUT_REJECTED] = rej_id

        raster_out = self.parameterAsOutputLayer(parameters, self.OUTPUT_RASTER, context)
        if raster_out:
            del sink
            stage_b_enable = self.parameterAsBool(parameters, self.STAGE_B_ENABLE, context)
            if stage_b_enable:
                fd, raw_raster = tempfile.mkstemp(prefix="ri_raw_", suffix=".tif")
                os.close(fd)
                rasterize_ri_grid(
                    dest_id, work_dem, grid_size, grid_type, raw_raster,
                    field_name=raster_field_name, context=context, feedback=feedback
                )
                flt_b = self.parameterAsEnum(parameters, self.STAGE_B_FILTER, context)
                win_b = self.parameterAsDouble(parameters, self.STAGE_B_WINDOW, context)
                in_m_b = self.parameterAsBool(parameters, self.STAGE_B_IN_METERS, context)
                raster_path, _ = apply_focal_filter(
                    raw_raster, flt_b, win_b, in_m_b, raster_out, feedback
                )
            else:
                raster_path = rasterize_ri_grid(
                    dest_id, work_dem, grid_size, grid_type, raster_out,
                    field_name=raster_field_name, context=context, feedback=feedback
                )
            results[self.OUTPUT_RASTER] = raster_path

        if slope_out:
            results[self.OUTPUT_SLOPE] = slope_path

        field_idx = fields.indexOf(raster_field_name)
        ri_vals = [f.attributes()[field_idx] for f in features]
        desc_stats = compute_descriptive_stats(ri_vals)

        html_out = self.parameterAsFileOutput(parameters, self.OUTPUT_STATS_HTML, context)
        if html_out:
            html_content = format_stats_html(
                desc_stats, None, title=f"Statystyki opisowe — {raster_field_name}"
            )
            with open(html_out, "w", encoding="utf-8") as fh:
                fh.write(html_content)
            results[self.OUTPUT_STATS_HTML] = html_out

        csv_out = self.parameterAsFileOutput(parameters, self.OUTPUT_STATS_CSV, context)
        if csv_out:
            export_stats_csv(csv_out, desc_stats, None, field_label=raster_field_name)
            results[self.OUTPUT_STATS_CSV] = csv_out

        return results
