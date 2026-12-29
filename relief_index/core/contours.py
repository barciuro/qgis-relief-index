import math
import processing
from qgis.PyQt.QtCore import QMetaType
from qgis.core import QgsFeature, QgsField, QgsFields, QgsGeometry, QgsVectorLayer


def _is_closed_loop(geom: QgsGeometry, tol: float = 1e-6) -> bool:
    """Szybkie sprawdzenie (O(1) bez kopiowania wierzchołków), czy linia tworzy zamkniętą pętlę."""
    if geom.isNull() or geom.isEmpty():
        return False
    abstract = geom.constGet()
    if abstract is not None and hasattr(abstract, "numPoints") and hasattr(abstract, "pointN"):
        n_pts = abstract.numPoints()
        if n_pts < 3:
            return False
        p0 = abstract.pointN(0)
        p1 = abstract.pointN(n_pts - 1)
        return math.hypot(p0.x() - p1.x(), p0.y() - p1.y()) <= tol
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
    Zoptymalizowane pod duże modele: test zamkniętej pętli wykonywany tylko dla linii <= próg.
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
    len_idx = out_fields.indexOf("length_m")
    append_len = len_idx == -1
    if append_len:
        out_fields.append(QgsField("length_m", QMetaType.Type.Double))
        len_idx = len(out_fields) - 1

    crs_auth = dem_layer.crs().authid()
    kept = QgsVectorLayer(f"LineString?crs={crs_auth}", "contours_kept", "memory")
    rejected = QgsVectorLayer(f"LineString?crs={crs_auth}", "contours_rejected", "memory")

    kept_dp = kept.dataProvider()
    rej_dp = rejected.dataProvider()
    kept_dp.addAttributes(out_fields)
    kept.updateFields()
    rej_dp.addAttributes(out_fields)
    rejected.updateFields()

    kept_batch = []
    rej_batch = []
    batch_size = 10000

    total = single_layer.featureCount() or 1
    last_pct = -1

    for idx, feat in enumerate(single_layer.getFeatures()):
        if feedback and feedback.isCanceled():
            break

        geom = feat.geometry()
        length = geom.length()

        # Kluczowa optymalizacja: najpierw tani test długości, dopiero potem test zamkniętej pętli!
        is_rejected = False
        if length <= threshold:
            is_rejected = _is_closed_loop(geom) if closed_only else True

        out_feat = QgsFeature(out_fields)
        out_feat.setGeometry(geom)
        attrs = feat.attributes()
        r_len = round(length, 4)
        if append_len:
            attrs.append(r_len)
        else:
            attrs[len_idx] = r_len
        out_feat.setAttributes(attrs)

        if is_rejected:
            rej_batch.append(out_feat)
            if len(rej_batch) >= batch_size:
                rej_dp.addFeatures(rej_batch)
                rej_batch.clear()
        else:
            kept_batch.append(out_feat)
            if len(kept_batch) >= batch_size:
                kept_dp.addFeatures(kept_batch)
                kept_batch.clear()

        if feedback:
            pct = int((idx / total) * 100)
            if pct != last_pct:
                last_pct = pct
                feedback.setProgress(pct)

    if kept_batch:
        kept_dp.addFeatures(kept_batch)
    if rej_batch:
        rej_dp.addFeatures(rej_batch)

    # Budowa indeksu przestrzennego w pamięci (kluczowe dla szybkości native:sumlinelengths)
    if kept.featureCount() > 0:
        kept_dp.createSpatialIndex()

    return kept, rejected, threshold
