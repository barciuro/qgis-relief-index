import math
import processing
from qgis.PyQt.QtCore import QMetaType
from qgis.core import (
    QgsFeature,
    QgsField,
    QgsFields,
    QgsRasterLayer,
    QgsSpatialIndex,
    QgsVectorLayer,
)


RI_FIELDS = [
    "RI_m_m2",    # m / m^2 (domyślna dla rastra)
    "RI_m_ar",    # m / ar (100 m^2)
    "RI_m_ha",    # m / ha (10 000 m^2)
    "RI_m_km2",   # m / km^2 (1 000 000 m^2)
    "RI_km_km2",  # km / km^2
]


def build_result_fields() -> QgsFields:
    """Pola wynikowe zgodne z limitem 10 znaków Shapefile i typami Qt6."""
    fields = QgsFields()
    fields.append(QgsField("grid_id", QMetaType.Type.Int))
    fields.append(QgsField("length_m", QMetaType.Type.Double))
    fields.append(QgsField("area_m2", QMetaType.Type.Double))
    fields.append(QgsField("dem_pixel", QMetaType.Type.Double))
    fields.append(QgsField("RI_m_m2", QMetaType.Type.Double))
    fields.append(QgsField("RI_m_ar", QMetaType.Type.Double))
    fields.append(QgsField("RI_m_ha", QMetaType.Type.Double))
    fields.append(QgsField("RI_m_km2", QMetaType.Type.Double))
    fields.append(QgsField("RI_km_km2", QMetaType.Type.Double))
    fields.append(QgsField("slope_mean", QMetaType.Type.Double))
    fields.append(QgsField("H_min_mx", QMetaType.Type.Double))
    return fields


def compute_all_ri_units(length_m: float, area_m2: float) -> dict:
    """Oblicza wskaźnik RI we wszystkich pięciu jednostkach."""
    if area_m2 <= 0:
        return {
            "RI_m_m2": 0.0,
            "RI_m_ar": 0.0,
            "RI_m_ha": 0.0,
            "RI_m_km2": 0.0,
            "RI_km_km2": 0.0,
        }
    return {
        "RI_m_m2": round(length_m / area_m2, 8),
        "RI_m_ar": round(length_m / (area_m2 / 100.0), 6),
        "RI_m_ha": round(length_m / (area_m2 / 10_000.0), 6),
        "RI_m_km2": round(length_m / (area_m2 / 1_000_000.0), 4),
        "RI_km_km2": round((length_m / 1000.0) / (area_m2 / 1_000_000.0), 6),
    }


def create_aligned_grid(
    dem_layer: QgsRasterLayer,
    grid_size: float,
    grid_type: int = 2,
    context=None,
    feedback=None,
) -> QgsVectorLayer:
    """Tworzy siatkę wyrównaną do lewego górnego narożnika rastra DEM."""
    ext = dem_layer.extent()
    extent_str = (
        f"{ext.xMinimum()},{ext.xMaximum()},{ext.yMinimum()},{ext.yMaximum()} "
        f"[{dem_layer.crs().authid()}]"
    )

    res = processing.run(
        "native:creategrid",
        {
            "TYPE": grid_type,
            "EXTENT": extent_str,
            "HSPACING": grid_size,
            "VSPACING": grid_size,
            "HOVERLAY": 0.0,
            "VOVERLAY": 0.0,
            "CRS": dem_layer.crs(),
            "OUTPUT": "memory:",
        },
        context=context,
        feedback=feedback,
    )
    return res["OUTPUT"]


def compute_ri_grid(
    dem_layer: QgsRasterLayer,
    contours_layer: QgsVectorLayer,
    slope_raster_path: str,
    grid_size: float,
    grid_type: int = 2,
    min_coverage: float = 0.75,
    context=None,
    feedback=None,
) -> tuple:
    """
    Oblicza wskaźnik RI na siatce pól podstawowych we wszystkich jednostkach.
    Zwraca listę QgsFeature gotowych do zapisu w sinku oraz QgsFields.
    """
    grid_layer = create_aligned_grid(dem_layer, grid_size, grid_type, context, feedback)

    zonal_dem = processing.run(
        "native:zonalstatisticsfb",
        {
            "INPUT": grid_layer,
            "INPUT_RASTER": dem_layer,
            "RASTER_BAND": 1,
            "COLUMN_PREFIX": "_dem_",
            "STATISTICS": [0, 5, 6],
            "OUTPUT": "memory:",
        },
        context=context,
        feedback=feedback,
    )["OUTPUT"]

    zonal_all = processing.run(
        "native:zonalstatisticsfb",
        {
            "INPUT": zonal_dem,
            "INPUT_RASTER": slope_raster_path,
            "RASTER_BAND": 1,
            "COLUMN_PREFIX": "_slp_",
            "STATISTICS": [2],
            "OUTPUT": "memory:",
        },
        context=context,
        feedback=feedback,
    )["OUTPUT"]

    contour_index = QgsSpatialIndex(contours_layer.getFeatures())
    contour_geoms = {f.id(): f.geometry() for f in contours_layer.getFeatures()}

    pixel_area = abs(dem_layer.rasterUnitsPerPixelX()) * abs(dem_layer.rasterUnitsPerPixelY())
    out_fields = build_result_fields()
    out_features = []

    grid_id = 1
    total = zonal_all.featureCount() or 1

    for idx, cell in enumerate(zonal_all.getFeatures()):
        if feedback and feedback.isCanceled():
            break

        cell_geom = cell.geometry()
        full_area = cell_geom.area()
        valid_count = cell["_dem_count"] or 0
        valid_area = min(full_area, float(valid_count) * pixel_area)
        cov_ratio = valid_area / full_area if full_area > 0 else 0.0

        if cov_ratio < min_coverage or valid_area <= 0:
            continue

        total_len = 0.0
        candidate_ids = contour_index.intersects(cell_geom.boundingBox())
        for cid in candidate_ids:
            c_geom = contour_geoms[cid]
            if cell_geom.intersects(c_geom):
                clipped = cell_geom.intersection(c_geom)
                if clipped and not clipped.isEmpty():
                    total_len += clipped.length()

        ri_vals = compute_all_ri_units(total_len, valid_area)
        slope_mean = cell["_slp_mean"]
        slope_val = float(slope_mean) if slope_mean is not None else 0.0

        dem_min = cell["_dem_min"]
        dem_max = cell["_dem_max"]
        try:
            f_min = float(dem_min)
            f_max = float(dem_max)
            h_diff = max(0.0, f_max - f_min) if (math.isfinite(f_min) and math.isfinite(f_max)) else 0.0
        except (TypeError, ValueError):
            h_diff = 0.0

        out_feat = QgsFeature(out_fields)
        out_feat.setGeometry(cell_geom)
        out_feat.setAttributes([
            grid_id,
            round(total_len, 4),
            round(valid_area, 4),
            round(cov_ratio, 4),
            ri_vals["RI_m_m2"],
            ri_vals["RI_m_ar"],
            ri_vals["RI_m_ha"],
            ri_vals["RI_m_km2"],
            ri_vals["RI_km_km2"],
            round(slope_val, 4),
            round(h_diff, 4),
        ])
        out_features.append(out_feat)
        grid_id += 1

        if feedback:
            feedback.setProgress(int((idx / total) * 100))

    return out_features, out_fields


def rasterize_ri_grid(
    vector_layer_path: str,
    dem_layer: QgsRasterLayer,
    grid_size: float,
    grid_type: int,
    output_raster_path: str,
    field_name: str = "RI_m_m2",
    context=None,
    feedback=None,
) -> str:
    """Rasteryzuje wybrane pole RI z wynikowej siatki do GeoTIFF (Float32, NoData=-9999)."""
    ext = dem_layer.extent()
    extent_str = (
        f"{ext.xMinimum()},{ext.xMaximum()},{ext.yMinimum()},{ext.yMaximum()} "
        f"[{dem_layer.crs().authid()}]"
    )

    pixel_size = grid_size if grid_type == 2 else max(
        abs(dem_layer.rasterUnitsPerPixelX()),
        abs(dem_layer.rasterUnitsPerPixelY()),
    )

    res = processing.run(
        "gdal:rasterize",
        {
            "INPUT": vector_layer_path,
            "FIELD": field_name,
            "BURN": 0.0,
            "USE_Z": False,
            "UNITS": 1,
            "WIDTH": pixel_size,
            "HEIGHT": pixel_size,
            "EXTENT": extent_str,
            "NODATA": -9999.0,
            "OPTIONS": "COMPRESS=LZW",
            "DATA_TYPE": 5,
            "INIT": -9999.0,
            "INVERT": False,
            "EXTRA": "",
            "OUTPUT": output_raster_path,
        },
        context=context,
        feedback=feedback,
    )
    return res["OUTPUT"]
