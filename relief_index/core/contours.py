import math
import processing
from qgis.PyQt.QtCore import QMetaType
from qgis.core import QgsFeature, QgsField, QgsFields, QgsGeometry, QgsVectorLayer


def _is_closed_loop(geom: QgsGeometry, tol: float = 1e-6) -> bool:
    """Sprawdza, czy pojedyncza linia tworzy zamkniętą pętlę."""
    if geom.isNull() or geom.isEmpty():
        return False
    pts = geom.asPolyline()
    if len(pts) < 3:
        return False
    return pts[0].distance(pts[-1]) <= tol


def _detect_user_nodata(dem_layer):
    """Jeśli raster nie ma wbudowanego NoData, sprawdza NoData zdefiniowane w QGIS."""
    provider = dem_layer.dataProvider()
    if provider is None:
        return None
    if provider.sourceHasNoDataValue(1):
        return None
    user_nodata = provider.userNoDataValues(1)
    if user_nodata:
        return float(user_nodata[0].min())
    return None


def generate_and_filter_contours(
    dem_layer,
    interval: float,
    resolution: float,
    multiplier_k: float = 1.0,
    custom_min_length: float = None,
    closed_only: bool = True,
    context=None,
    feedback=None,
) -> tuple:
    """
    Generuje poziomice z DEM, rozbija na singleparts i dzieli na:
    (kept_layer, rejected_layer, used_threshold_m).
    """
    threshold = (
        custom_min_length
        if custom_min_length is not None and custom_min_length > 0
        else multiplier_k * math.pi * resolution
    )

    nodata_override = _detect_user_nodata(dem_layer)

    contour_res = processing.run(
        "gdal:contour",
        {
            "INPUT": dem_layer,
            "BAND": 1,
            "INTERVAL": interval,
            "FIELD_NAME": "ELEV",
            "CREATE_3D": False,
            "IGNORE_NODATA": False,
            "NODATA": nodata_override,
            "OFFSET": 0.0,
            "EXTRA": "",
            "OUTPUT": "TEMPORARY_OUTPUT",
        },
        context=context,
        feedback=feedback,
    )

    single_res = processing.run(
        "native:multiparttosingleparts",
        {
            "INPUT": contour_res["OUTPUT"],
            "OUTPUT": "memory:",
        },
        context=context,
        feedback=feedback,
    )
    single_layer: QgsVectorLayer = single_res["OUTPUT"]

    out_fields = QgsFields(single_layer.fields())
    if out_fields.indexOf("length_m") == -1:
        out_fields.append(QgsField("length_m", QMetaType.Type.Double))

    crs_auth = dem_layer.crs().authid()
    kept = QgsVectorLayer(f"LineString?crs={crs_auth}", "contours_kept", "memory")
    rejected = QgsVectorLayer(f"LineString?crs={crs_auth}", "contours_rejected", "memory")

    kept.dataProvider().addAttributes(out_fields)
    kept.updateFields()
    rejected.dataProvider().addAttributes(out_fields)
    rejected.updateFields()

    kept_feats = []
    rejected_feats = []

    for feat in single_layer.getFeatures():
        geom = feat.geometry()
        length = geom.length()
        should_check = _is_closed_loop(geom) if closed_only else True

        out_feat = QgsFeature(out_fields)
        out_feat.setGeometry(geom)
        attrs = list(feat.attributes())
        if len(attrs) < len(out_fields):
            attrs.append(round(length, 4))
        else:
            attrs[out_fields.indexOf("length_m")] = round(length, 4)
        out_feat.setAttributes(attrs)

        if should_check and length <= threshold:
            rejected_feats.append(out_feat)
        else:
            kept_feats.append(out_feat)

    if kept_feats:
        kept.dataProvider().addFeatures(kept_feats)
    if rejected_feats:
        rejected.dataProvider().addFeatures(rejected_feats)

    return kept, rejected, threshold
