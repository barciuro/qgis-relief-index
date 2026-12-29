from concurrent.futures import ThreadPoolExecutor
import math
import os
import numpy as np
from osgeo import gdal
import processing
from qgis.PyQt.QtCore import QMetaType
from qgis.core import (
    QgsCoordinateTransformContext,
    QgsFeature,
    QgsField,
    QgsFields,
    QgsGeometry,
    QgsRasterLayer,
    QgsRectangle,
    QgsSpatialIndex,
    QgsVectorFileWriter,
    QgsVectorLayer,
    QgsWkbTypes,
)


RI_FIELDS = [
    "RI_m_m2",    # m / m^2 (domyślna dla rastra)
    "RI_m_ar",    # m / ar (100 m^2)
    "RI_m_ha",    # m / ha (10 000 m^2)
    "RI_m_km2",   # m / km^2 (1 000 000 m^2)
    "RI_km_km2",  # km / km^2
]

RI_UNIT_MULTIPLIERS = {
    "RI_m_m2": 1.0,
    "RI_m_ar": 100.0,
    "RI_m_ha": 10_000.0,
    "RI_m_km2": 1_000_000.0,
    "RI_km_km2": 1_000.0,
}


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


def estimate_grid_cell_count(dem_layer: QgsRasterLayer, grid_size: float) -> tuple:
    """Zwraca (n_cols, n_rows, n_cells) dla danego DEM i rozmiaru oczka siatki."""
    ext = dem_layer.extent()
    n_cols = max(1, int(math.ceil(ext.width() / grid_size)))
    n_rows = max(1, int(math.ceil(ext.height() / grid_size)))
    return n_cols, n_rows, n_cols * n_rows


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


# ==============================================================================
# WIELOWĄTKOWY, BEZPIECZNY PAMIĘCIOWO SILNIK NUMPY DLA SIATKI KWADRATOWEJ (v1.0.10)
# ==============================================================================

def _zonal_square_band(
    dem_arr: np.ndarray,
    slp_arr: np.ndarray,
    row_ranges: list,
    col_starts: np.ndarray,
    col_cell_ids: np.ndarray,
    n_cols: int,
    compute_minmax: bool,
):
    """Przetwarza paczkę wierszy siatki kwadratowej w jednym wątku (zwalnia GIL w NumPy)."""
    results = []
    for r, py0, py1 in row_ranges:
        cnt_row = np.zeros(n_cols, dtype=np.uint32)
        min_row = np.full(n_cols, np.nan, dtype=np.float32) if compute_minmax else None
        max_row = np.full(n_cols, np.nan, dtype=np.float32) if compute_minmax else None
        slp_row = np.zeros(n_cols, dtype=np.float32) if slp_arr is not None else None

        if py1 > py0:
            d_blk = dem_arr[py0:py1, :]
            vm = np.isfinite(d_blk)

            col_cnt = vm.sum(axis=0, dtype=np.uint32)
            red_cnt = np.add.reduceat(col_cnt, col_starts).astype(np.uint32)
            cnt_row[col_cell_ids] = red_cnt

            if compute_minmax:
                d_for_min = np.where(vm, d_blk, np.inf)
                d_for_max = np.where(vm, d_blk, -np.inf)
                red_min = np.minimum.reduceat(d_for_min.min(axis=0), col_starts)
                red_max = np.maximum.reduceat(d_for_max.max(axis=0), col_starts)
                valid_c = red_cnt > 0
                min_row[col_cell_ids[valid_c]] = red_min[valid_c].astype(np.float32)
                max_row[col_cell_ids[valid_c]] = red_max[valid_c].astype(np.float32)

            if slp_arr is not None:
                s_blk = slp_arr[py0:py1, :]
                svm = np.isfinite(s_blk)
                s_cnt = np.add.reduceat(svm.sum(axis=0, dtype=np.uint32), col_starts)
                s_sum = np.add.reduceat(np.where(svm, s_blk, 0.0).sum(axis=0, dtype=np.float64), col_starts)
                s_ok = s_cnt > 0
                slp_vals = np.zeros(len(col_cell_ids), dtype=np.float32)
                slp_vals[s_ok] = (s_sum[s_ok] / s_cnt[s_ok]).astype(np.float32)
                slp_row[col_cell_ids] = slp_vals

        results.append((r, cnt_row, min_row, max_row, slp_row))
    return results


def _compute_square_zonal_multithreaded(
    dem_arr: np.ndarray,
    slp_arr: np.ndarray,
    gt: tuple,
    x_min: float,
    y_max: float,
    grid_size: float,
    n_rows: int,
    n_cols: int,
    compute_minmax: bool = True,
    max_workers: int = None,
) -> tuple:
    """
    Wielowątkowo oblicza (dem_count [uint32], dem_min [float32|None], dem_max [float32|None],
    slope_mean [float32|None]) bezpośrednio z macierzy DEM i nachyleń.
    """
    h, w = dem_arr.shape
    inv_gs = 1.0 / grid_size

    x_centers = gt[0] + (np.arange(w, dtype=np.float64) + 0.5) * gt[1]
    px_cols = np.floor((x_centers - x_min) * inv_gs).astype(np.int64)
    in_x = (px_cols >= 0) & (px_cols < n_cols)
    if not np.any(in_x):
        z_i = np.zeros((n_rows, n_cols), dtype=np.uint32)
        z_f = np.full((n_rows, n_cols), np.nan, dtype=np.float32) if compute_minmax else None
        z_s = np.zeros((n_rows, n_cols), dtype=np.float32) if slp_arr is not None else None
        return z_i, z_f, (z_f.copy() if z_f is not None else None), z_s

    x_first = int(np.argmax(in_x))
    x_last = int(w - np.argmax(in_x[::-1]))
    if x_first > 0 or x_last < w:
        dem_arr = dem_arr[:, x_first:x_last]
        if slp_arr is not None:
            slp_arr = slp_arr[:, x_first:x_last]
        px_cols = px_cols[x_first:x_last]

    col_changes = np.flatnonzero(np.diff(px_cols) != 0) + 1
    col_starts = np.concatenate(([0], col_changes))
    col_cell_ids = px_cols[col_starts]

    y_centers = gt[3] + (np.arange(h, dtype=np.float64) + 0.5) * gt[5]
    px_rows = np.floor((y_max - y_centers) * inv_gs).astype(np.int64)

    left_idx = np.searchsorted(px_rows, np.arange(n_rows, dtype=np.int64), side="left")
    right_idx = np.searchsorted(px_rows, np.arange(n_rows, dtype=np.int64), side="right")
    row_ranges = [(r, int(left_idx[r]), int(right_idx[r])) for r in range(n_rows)]

    dem_count = np.zeros((n_rows, n_cols), dtype=np.uint32)
    dem_min = np.full((n_rows, n_cols), np.nan, dtype=np.float32) if compute_minmax else None
    dem_max = np.full((n_rows, n_cols), np.nan, dtype=np.float32) if compute_minmax else None
    slp_mean = np.zeros((n_rows, n_cols), dtype=np.float32) if slp_arr is not None else None

    n_workers = max_workers or max(1, os.cpu_count() or 1)
    if h * w < 250_000:
        n_workers = 1

    n_chunks = min(len(row_ranges), max(1, n_workers * 2))
    chunk_size = max(1, int(math.ceil(len(row_ranges) / n_chunks)))
    chunks = [row_ranges[i : i + chunk_size] for i in range(0, len(row_ranges), chunk_size)]

    def _store(batch_res):
        for r, cnt_r, min_r, max_r, slp_r in batch_res:
            dem_count[r] = cnt_r
            if compute_minmax:
                dem_min[r] = min_r
                dem_max[r] = max_r
            if slp_mean is not None:
                slp_mean[r] = slp_r

    if n_workers == 1 or len(chunks) == 1:
        for ch in chunks:
            _store(_zonal_square_band(dem_arr, slp_arr, ch, col_starts, col_cell_ids, n_cols, compute_minmax))
    else:
        def _worker(ch):
            return _zonal_square_band(dem_arr, slp_arr, ch, col_starts, col_cell_ids, n_cols, compute_minmax)

        with ThreadPoolExecutor(max_workers=n_workers) as pool:
            for batch_res in pool.map(_worker, chunks):
                _store(batch_res)

    return dem_count, dem_min, dem_max, slp_mean


def _accumulate_segments_into_band(
    x0: np.ndarray,
    y0: np.ndarray,
    x1: np.ndarray,
    y1: np.ndarray,
    x_min: float,
    y_max: float,
    grid_size: float,
    row_offset: int,
    band_rows: int,
    n_rows: int,
    n_cols: int,
    band_acc_2d: np.ndarray,
):
    """
    Zlicza długości odcinków bezpośrednio do przypisanego wycinka wierszy [row_offset : row_offset + band_rows)
    wspólnej tablicy (zero kopii całej siatki per wątek!).
    """
    if len(x0) == 0:
        return

    dx = x1 - x0
    dy = y1 - y0
    seg_len = np.hypot(dx, dy)
    nonzero = seg_len > 0.0
    if not np.all(nonzero):
        x0, y0, x1, y1 = x0[nonzero], y0[nonzero], x1[nonzero], y1[nonzero]
        dx, dy, seg_len = dx[nonzero], dy[nonzero], seg_len[nonzero]
    if len(x0) == 0:
        return

    inv_gs = 1.0 / grid_size
    c0 = np.floor((x0 - x_min) * inv_gs).astype(np.int64)
    r0 = np.floor((y_max - y0) * inv_gs).astype(np.int64)
    c1 = np.floor((x1 - x_min) * inv_gs).astype(np.int64)
    r1 = np.floor((y_max - y1) * inv_gs).astype(np.int64)

    r_end = row_offset + band_rows
    band_flat = band_acc_2d.ravel()

    same = (c0 == c1) & (r0 == r1)
    if np.any(same):
        cs = c0[same]
        rs = r0[same]
        ls = seg_len[same]
        inb = (cs >= 0) & (cs < n_cols) & (rs >= row_offset) & (rs < r_end)
        if np.any(inb):
            idx = (rs[inb] - row_offset) * n_cols + cs[inb]
            np.add.at(band_flat, idx, ls[inb].astype(np.float32))

    cross = ~same
    if not np.any(cross):
        return

    x0, y0, x1, y1 = x0[cross], y0[cross], x1[cross], y1[cross]
    dx, dy, seg_len = dx[cross], dy[cross], seg_len[cross]
    c0, r0, c1, r1 = c0[cross], r0[cross], c1[cross], r1[cross]

    vert1 = (np.abs(c1 - c0) == 1) & (r0 == r1)
    if np.any(vert1):
        xb = x_min + np.maximum(c0[vert1], c1[vert1]) * grid_size
        t = np.clip((xb - x0[vert1]) / dx[vert1], 0.0, 1.0)
        l_v = seg_len[vert1]
        r_v = r0[vert1]
        c0_v = c0[vert1]
        c1_v = c1[vert1]
        in0 = (c0_v >= 0) & (c0_v < n_cols) & (r_v >= row_offset) & (r_v < r_end)
        if np.any(in0):
            idx0 = (r_v[in0] - row_offset) * n_cols + c0_v[in0]
            np.add.at(band_flat, idx0, (t[in0] * l_v[in0]).astype(np.float32))
        in1 = (c1_v >= 0) & (c1_v < n_cols) & (r_v >= row_offset) & (r_v < r_end)
        if np.any(in1):
            idx1 = (r_v[in1] - row_offset) * n_cols + c1_v[in1]
            np.add.at(band_flat, idx1, ((1.0 - t[in1]) * l_v[in1]).astype(np.float32))

    horiz1 = (np.abs(r1 - r0) == 1) & (c0 == c1)
    if np.any(horiz1):
        yb = y_max - np.maximum(r0[horiz1], r1[horiz1]) * grid_size
        t = np.clip((yb - y0[horiz1]) / dy[horiz1], 0.0, 1.0)
        l_h = seg_len[horiz1]
        c_h = c0[horiz1]
        r0_h = r0[horiz1]
        r1_h = r1[horiz1]
        in0 = (c_h >= 0) & (c_h < n_cols) & (r0_h >= row_offset) & (r0_h < r_end)
        if np.any(in0):
            idx0 = (r0_h[in0] - row_offset) * n_cols + c_h[in0]
            np.add.at(band_flat, idx0, (t[in0] * l_h[in0]).astype(np.float32))
        in1 = (c_h >= 0) & (c_h < n_cols) & (r1_h >= row_offset) & (r1_h < r_end)
        if np.any(in1):
            idx1 = (r1_h[in1] - row_offset) * n_cols + c_h[in1]
            np.add.at(band_flat, idx1, ((1.0 - t[in1]) * l_h[in1]).astype(np.float32))

    rem = ~(vert1 | horiz1)
    if np.any(rem):
        rx0, ry0 = x0[rem], y0[rem]
        rdx, rdy = dx[rem], dy[rem]
        rlen = seg_len[rem]
        rc0, rr0, rc1, rr1 = c0[rem], r0[rem], c1[rem], r1[rem]

        for i in range(len(rx0)):
            ax0, ay0 = float(rx0[i]), float(ry0[i])
            adx, ady = float(rdx[i]), float(rdy[i])
            alen = float(rlen[i])
            sc0, sr0, sc1, sr1 = int(rc0[i]), int(rr0[i]), int(rc1[i]), int(rr1[i])

            ts = [0.0, 1.0]
            if sc0 != sc1 and adx != 0.0:
                c_lo, c_hi = (sc0 + 1, sc1) if sc1 > sc0 else (sc1 + 1, sc0)
                c_lo = max(0, c_lo)
                c_hi = min(n_cols, c_hi)
                for c_line in range(c_lo, c_hi + 1):
                    t = (x_min + c_line * grid_size - ax0) / adx
                    if 0.0 < t < 1.0:
                        ts.append(t)
            if sr0 != sr1 and ady != 0.0:
                r_lo, r_hi = (sr0 + 1, sr1) if sr1 > sr0 else (sr1 + 1, sr0)
                r_lo = max(0, r_lo)
                r_hi = min(n_rows, r_hi)
                for r_line in range(r_lo, r_hi + 1):
                    t = (y_max - r_line * grid_size - ay0) / ady
                    if 0.0 < t < 1.0:
                        ts.append(t)

            ts.sort()
            for k in range(len(ts) - 1):
                dt = ts[k + 1] - ts[k]
                if dt <= 1e-12:
                    continue
                t_mid = 0.5 * (ts[k] + ts[k + 1])
                xm = ax0 + t_mid * adx
                ym = ay0 + t_mid * ady
                cm = int(math.floor((xm - x_min) * inv_gs))
                rm = int(math.floor((y_max - ym) * inv_gs))
                if 0 <= cm < n_cols and row_offset <= rm < r_end:
                    band_acc_2d[rm - row_offset, cm] += np.float32(dt * alen)


def _extract_contour_segments(contours_layer: QgsVectorLayer, feedback=None) -> tuple:
    """Wydobywa wszystkie odcinki (x0, y0, x1, y1) z warstwy poziomic jako tablice NumPy float64."""
    x0_parts = []
    y0_parts = []
    x1_parts = []
    y1_parts = []

    for feat in contours_layer.getFeatures():
        if feedback and feedback.isCanceled():
            break
        geom = feat.geometry()
        if geom.isNull() or geom.isEmpty():
            continue
        if geom.isMultipart():
            lines = geom.asMultiPolyline()
        else:
            pts = geom.asPolyline()
            lines = [pts] if len(pts) >= 2 else []

        for pts in lines:
            if len(pts) < 2:
                continue
            xs = np.fromiter((p.x() for p in pts), dtype=np.float64, count=len(pts))
            ys = np.fromiter((p.y() for p in pts), dtype=np.float64, count=len(pts))
            x0_parts.append(xs[:-1])
            y0_parts.append(ys[:-1])
            x1_parts.append(xs[1:])
            y1_parts.append(ys[1:])

    if not x0_parts:
        empty = np.empty(0, dtype=np.float64)
        return empty, empty, empty, empty

    return (
        np.concatenate(x0_parts),
        np.concatenate(y0_parts),
        np.concatenate(x1_parts),
        np.concatenate(y1_parts),
    )


def _sum_contours_square_multithreaded(
    contours_layer: QgsVectorLayer,
    x_min: float,
    y_max: float,
    grid_size: float,
    n_rows: int,
    n_cols: int,
    max_workers: int = None,
    feedback=None,
) -> np.ndarray:
    """
    Wielowątkowe, bezkopiowe (zero per-thread grid copies!) sumowanie długości poziomic
    w oczkach siatki kwadratowej. Zwraca jedną macierz float32 (n_rows, n_cols).
    """
    cell_lengths = np.zeros((n_rows, n_cols), dtype=np.float32)
    if contours_layer is None or contours_layer.featureCount() == 0:
        return cell_lengths

    x0, y0, x1, y1 = _extract_contour_segments(contours_layer, feedback)
    n_seg = len(x0)
    if n_seg == 0:
        return cell_lengths

    n_workers = max_workers or max(1, os.cpu_count() or 1)
    if n_seg < 50_000 or n_rows < 4:
        n_workers = 1

    if feedback:
        feedback.pushInfo(
            f"Zliczanie długości {n_seg:,} odcinków poziomic (pasmowy silnik NumPy, {n_workers} CPU, bez duplikacji RAM)..."
        )

    if n_workers == 1:
        _accumulate_segments_into_band(
            x0, y0, x1, y1, x_min, y_max, grid_size, 0, n_rows, n_rows, n_cols, cell_lengths
        )
        return cell_lengths

    n_bands = min(n_workers, n_rows)
    band_h = int(math.ceil(n_rows / n_bands))
    inv_gs = 1.0 / grid_size
    r0_all = np.floor((y_max - y0) * inv_gs).astype(np.int64)
    r1_all = np.floor((y_max - y1) * inv_gs).astype(np.int64)
    b0 = np.clip(r0_all // band_h, 0, n_bands - 1)
    b1 = np.clip(r1_all // band_h, 0, n_bands - 1)
    same_band = (b0 == b1) & (r0_all >= 0) & (r0_all < n_rows) & (r1_all >= 0) & (r1_all < n_rows)

    band_tasks = []
    for b in range(n_bands):
        rs = b * band_h
        re_ = min(n_rows, rs + band_h)
        if rs >= re_:
            continue
        idxs = np.flatnonzero(same_band & (b0 == b))
        if idxs.size > 0:
            band_tasks.append((rs, re_ - rs, idxs))

    def _run_band(task):
        rs, bh, idxs = task
        _accumulate_segments_into_band(
            x0[idxs], y0[idxs], x1[idxs], y1[idxs],
            x_min, y_max, grid_size,
            rs, bh, n_rows, n_cols,
            cell_lengths[rs : rs + bh, :],
        )

    with ThreadPoolExecutor(max_workers=n_workers) as pool:
        list(pool.map(_run_band, band_tasks))

    cross_band = ~same_band
    if np.any(cross_band):
        _accumulate_segments_into_band(
            x0[cross_band], y0[cross_band], x1[cross_band], y1[cross_band],
            x_min, y_max, grid_size, 0, n_rows, n_rows, n_cols, cell_lengths,
        )

    return cell_lengths


def write_ri_array_to_geotiff(
    ri_arr: np.ndarray,
    x_min: float,
    y_max: float,
    grid_size: float,
    crs_wkt: str,
    output_raster_path: str,
) -> str:
    """Zapisuje macierz RI (float32, NaN -> -9999.0) bezpośrednio do GeoTIFF (LZW, TILED, ALL_CPUS)."""
    n_rows, n_cols = ri_arr.shape
    out_arr = np.where(np.isfinite(ri_arr), ri_arr, -9999.0).astype(np.float32, copy=False)

    driver = gdal.GetDriverByName("GTiff")
    out_ds = driver.Create(
        output_raster_path,
        n_cols,
        n_rows,
        1,
        gdal.GDT_Float32,
        options=["COMPRESS=LZW", "TILED=YES", "NUM_THREADS=ALL_CPUS", "BIGTIFF=IF_SAFER"],
    )
    if out_ds is None:
        raise RuntimeError(f"Nie można utworzyć pliku GeoTIFF: {output_raster_path}")
    out_ds.SetGeoTransform((x_min, grid_size, 0.0, y_max, 0.0, -grid_size))
    out_ds.SetProjection(crs_wkt)
    band = out_ds.GetRasterBand(1)
    band.WriteArray(out_arr)
    band.SetNoDataValue(-9999.0)
    band.FlushCache()
    out_ds = None
    return output_raster_path


def compute_ri_square_direct(
    dem_layer: QgsRasterLayer,
    contours_layer: QgsVectorLayer,
    slope_raster_path: str,
    grid_size: float,
    min_coverage: float,
    ri_field: str = "RI_m_m2",
    raster_out_path: str = None,
    need_vector: bool = True,
    vector_out_path: str = "",
    vector_layer_name: str = "Relief_Index_Grid",
    feedback=None,
) -> dict:
    """
    Ultraszybki, bezpieczny pamięciowo silnik dla siatki kwadratowej (v1.0.10):
    - Bezpośrednio zapisuje wynikowy GeoTIFF z macierzy NumPy (bez pośredniego GPKG / gdal:rasterize).
    - Gdy need_vector=False (tryb 'Tylko raster GeoTIFF'), pomija tworzenie milionów obiektów QgsFeature
      (225 mln oczek 10×10 m na 150×150 km mieści się w ~2,5 GB RAM!).
    - Gdy need_vector=True i podano vector_out_path na dysku, zapisuje obiekty strumieniowo
      przez QgsVectorFileWriter (bez trzymania całej listy w pamięci).
    """
    dem_ds = gdal.Open(dem_layer.source(), gdal.GA_ReadOnly)
    if dem_ds is None:
        return None
    gt = dem_ds.GetGeoTransform()
    crs_wkt = dem_ds.GetProjection()
    if gt[2] != 0 or gt[4] != 0 or gt[1] <= 0 or gt[5] >= 0:
        dem_ds = None
        return None

    w, h = dem_ds.RasterXSize, dem_ds.RasterYSize
    if w * h > 600_000_000:
        dem_ds = None
        return None

    n_cpus = max(1, os.cpu_count() or 1)
    mode_lbl = "Tylko raster GeoTIFF" if not need_vector else ("Strumieniowy wektor + raster" if vector_out_path else "Wektor + raster")
    if feedback:
        feedback.pushInfo(f"Silnik siatki kwadratowej v1.0.10 ({mode_lbl}, {n_cpus} CPU, {w}×{h} px)...")

    dem_band = dem_ds.GetRasterBand(1)
    dem_nd = dem_band.GetNoDataValue()
    dem_arr = dem_band.ReadAsArray().astype(np.float32)
    dem_ds = None

    if dem_nd is not None and not math.isnan(dem_nd):
        dem_arr[np.isclose(dem_arr, float(dem_nd))] = np.nan
    prov = dem_layer.dataProvider()
    if prov is not None and not prov.sourceHasNoDataValue(1):
        u_nd = prov.userNoDataValues(1)
        if u_nd:
            dem_arr[np.isclose(dem_arr, float(u_nd[0].min()))] = np.nan

    slp_arr = None
    if need_vector and slope_raster_path and os.path.exists(slope_raster_path):
        slp_ds = gdal.Open(slope_raster_path, gdal.GA_ReadOnly)
        if slp_ds is not None and slp_ds.RasterXSize == w and slp_ds.RasterYSize == h:
            slp_band = slp_ds.GetRasterBand(1)
            slp_nd = slp_band.GetNoDataValue()
            slp_arr = slp_band.ReadAsArray().astype(np.float32)
            if slp_nd is not None and not math.isnan(slp_nd):
                slp_arr[np.isclose(slp_arr, float(slp_nd))] = np.nan
        slp_ds = None

    ext = dem_layer.extent()
    x_min = ext.xMinimum()
    y_max = ext.yMaximum()
    n_cols = max(1, int(math.ceil((ext.xMaximum() - x_min) / grid_size)))
    n_rows = max(1, int(math.ceil((y_max - ext.yMinimum()) / grid_size)))

    if feedback:
        feedback.pushInfo(f"Statystyki strefowe dla siatki {n_cols}×{n_rows} ({n_cols * n_rows:,} oczek)...")
        feedback.setProgress(15)

    dem_count, dem_min, dem_max, slp_mean = _compute_square_zonal_multithreaded(
        dem_arr, slp_arr, gt, x_min, y_max, grid_size, n_rows, n_cols,
        compute_minmax=need_vector, max_workers=n_cpus
    )
    del dem_arr, slp_arr

    pixel_area = float(abs(gt[1]) * abs(gt[5]))
    full_area = float(grid_size * grid_size)
    valid_area_mat = np.minimum(full_area, dem_count.astype(np.float32) * np.float32(pixel_area))
    del dem_count
    cov_mat = valid_area_mat / np.float32(full_area) if full_area > 0 else np.zeros_like(valid_area_mat)
    valid_mask = (cov_mat >= np.float32(min_coverage)) & (valid_area_mat > 0.0)
    n_valid = int(np.sum(valid_mask))

    out_fields = build_result_fields()
    if feedback:
        feedback.pushInfo(f"Ważne oczka siatki (pokrycie >= {min_coverage:.2f}): {n_valid:,}.")
        feedback.setProgress(40)

    len_mat = _sum_contours_square_multithreaded(
        contours_layer, x_min, y_max, grid_size, n_rows, n_cols, max_workers=n_cpus, feedback=feedback
    )

    mult = float(RI_UNIT_MULTIPLIERS.get(ri_field, 1.0))
    if raster_out_path:
        if feedback:
            feedback.pushInfo(f"Zapis rastra wynikowego GeoTIFF bezpośrednio z macierzy ({n_cols}×{n_rows} px, {ri_field})...")
            feedback.setProgress(65)
        with np.errstate(divide="ignore", invalid="ignore"):
            ri_mat = np.where(valid_mask, (len_mat / valid_area_mat) * np.float32(mult), np.nan).astype(np.float32)
        write_ri_array_to_geotiff(ri_mat, x_min, y_max, grid_size, crs_wkt, raster_out_path)
        del ri_mat

    if not need_vector:
        del valid_area_mat, cov_mat, valid_mask, len_mat
        if feedback:
            feedback.setProgress(100)
        return {
            "raster_path": raster_out_path,
            "grid_layer": None,
            "saved_grid_path": None,
            "valid_count": n_valid,
            "fields": out_fields,
        }

    valid_r, valid_c = np.nonzero(valid_mask)
    del valid_mask

    if vector_out_path:
        if feedback:
            feedback.pushInfo(f"Strumieniowy zapis {n_valid:,} poligonów siatki do pliku {os.path.basename(vector_out_path)}...")
            feedback.setProgress(75)
        driver = "ESRI Shapefile" if vector_out_path.lower().endswith(".shp") else "GPKG"
        opts = QgsVectorFileWriter.SaveVectorOptions()
        opts.driverName = driver
        opts.fileEncoding = "UTF-8"
        writer = QgsVectorFileWriter.create(
            vector_out_path,
            out_fields,
            QgsWkbTypes.Polygon,
            dem_layer.crs(),
            QgsCoordinateTransformContext(),
            opts,
        )
        if writer.hasError() != QgsVectorFileWriter.NoError:
            err_msg = writer.errorMessage()
            del writer
            raise RuntimeError(f"Błąd tworzenia pliku wektorowego {vector_out_path}: {err_msg}")

        last_pct = 75
        for idx in range(n_valid):
            if feedback and feedback.isCanceled():
                break
            r = int(valid_r[idx])
            c = int(valid_c[idx])
            v_area = float(valid_area_mat[r, c])
            cov = float(cov_mat[r, c])
            t_len = float(len_mat[r, c])
            s_val = float(slp_mean[r, c]) if slp_mean is not None else 0.0
            d_min = float(dem_min[r, c]) if dem_min is not None else float("nan")
            d_max = float(dem_max[r, c]) if dem_max is not None else float("nan")
            h_diff = max(0.0, d_max - d_min) if (math.isfinite(d_min) and math.isfinite(d_max)) else 0.0
            ri_vals = compute_all_ri_units(t_len, v_area)

            cx0 = x_min + c * grid_size
            cy1 = y_max - r * grid_size
            feat = QgsFeature(out_fields)
            feat.setGeometry(QgsGeometry.fromRect(QgsRectangle(cx0, cy1 - grid_size, cx0 + grid_size, cy1)))
            feat.setAttributes([
                idx + 1,
                round(t_len, 4),
                round(v_area, 4),
                round(cov, 4),
                ri_vals["RI_m_m2"],
                ri_vals["RI_m_ar"],
                ri_vals["RI_m_ha"],
                ri_vals["RI_m_km2"],
                ri_vals["RI_km_km2"],
                round(s_val, 4),
                round(h_diff, 4),
            ])
            writer.addFeature(feat)

            if feedback and n_valid > 0:
                pct = 75 + int((idx / n_valid) * 25)
                if pct != last_pct:
                    last_pct = pct
                    feedback.setProgress(pct)

        del writer
        grid_layer = QgsVectorLayer(vector_out_path, vector_layer_name, "ogr")
        saved_path = vector_out_path
    else:
        if feedback:
            feedback.pushInfo(f"Tworzenie warstwy pamięciowej dla {n_valid:,} oczek siatki...")
            feedback.setProgress(75)
        grid_layer = QgsVectorLayer(f"Polygon?crs={dem_layer.crs().authid()}", vector_layer_name, "memory")
        dp = grid_layer.dataProvider()
        dp.addAttributes(out_fields)
        grid_layer.updateFields()

        batch = []
        last_pct = 75
        for idx in range(n_valid):
            if feedback and feedback.isCanceled():
                break
            r = int(valid_r[idx])
            c = int(valid_c[idx])
            v_area = float(valid_area_mat[r, c])
            cov = float(cov_mat[r, c])
            t_len = float(len_mat[r, c])
            s_val = float(slp_mean[r, c]) if slp_mean is not None else 0.0
            d_min = float(dem_min[r, c]) if dem_min is not None else float("nan")
            d_max = float(dem_max[r, c]) if dem_max is not None else float("nan")
            h_diff = max(0.0, d_max - d_min) if (math.isfinite(d_min) and math.isfinite(d_max)) else 0.0
            ri_vals = compute_all_ri_units(t_len, v_area)

            cx0 = x_min + c * grid_size
            cy1 = y_max - r * grid_size
            feat = QgsFeature(out_fields)
            feat.setGeometry(QgsGeometry.fromRect(QgsRectangle(cx0, cy1 - grid_size, cx0 + grid_size, cy1)))
            feat.setAttributes([
                idx + 1,
                round(t_len, 4),
                round(v_area, 4),
                round(cov, 4),
                ri_vals["RI_m_m2"],
                ri_vals["RI_m_ar"],
                ri_vals["RI_m_ha"],
                ri_vals["RI_m_km2"],
                ri_vals["RI_km_km2"],
                round(s_val, 4),
                round(h_diff, 4),
            ])
            batch.append(feat)
            if len(batch) >= 50000:
                dp.addFeatures(batch)
                batch.clear()

            if feedback and n_valid > 0:
                pct = 75 + int((idx / n_valid) * 25)
                if pct != last_pct:
                    last_pct = pct
                    feedback.setProgress(pct)

        if batch:
            dp.addFeatures(batch)
            batch.clear()
        saved_path = None

    if feedback:
        feedback.setProgress(100)

    return {
        "raster_path": raster_out_path,
        "grid_layer": grid_layer,
        "saved_grid_path": saved_path,
        "valid_count": n_valid,
        "fields": out_fields,
    }


def _compute_ri_square_fast(
    dem_layer: QgsRasterLayer,
    contours_layer: QgsVectorLayer,
    slope_raster_path: str,
    grid_size: float,
    min_coverage: float,
    feedback=None,
):
    """Kompatybilny wrapper zwracający (out_features, out_fields) dla Processing Toolbox."""
    res = compute_ri_square_direct(
        dem_layer=dem_layer,
        contours_layer=contours_layer,
        slope_raster_path=slope_raster_path,
        grid_size=grid_size,
        min_coverage=min_coverage,
        ri_field="RI_m_m2",
        raster_out_path=None,
        need_vector=True,
        vector_out_path="",
        vector_layer_name="ri_tmp_grid",
        feedback=feedback,
    )
    if res is None:
        return None
    lyr = res["grid_layer"]
    feats = list(lyr.getFeatures()) if lyr is not None else []
    return feats, res["fields"]


def _fallback_sum_contour_lengths(
    valid_layer: QgsVectorLayer,
    contours_layer: QgsVectorLayer,
    feedback=None,
) -> dict:
    """Awaryjne zliczanie długości poziomic w oczkach z użyciem przygotowanej geometrii GEOS."""
    contour_index = QgsSpatialIndex(contours_layer.getFeatures())
    contour_geoms = {f.id(): f.geometry() for f in contours_layer.getFeatures()}
    lengths = {}
    total = valid_layer.featureCount() or 1
    last_pct = -1

    for idx, cell in enumerate(valid_layer.getFeatures()):
        if feedback and feedback.isCanceled():
            break
        cell_geom = cell.geometry()
        total_len = 0.0
        candidate_ids = contour_index.intersects(cell_geom.boundingBox())
        if candidate_ids:
            engine = QgsGeometry.createGeometryEngine(cell_geom.constGet())
            engine.prepareGeometry()
            for cid in candidate_ids:
                c_geom = contour_geoms[cid]
                if engine.intersects(c_geom.constGet()):
                    clipped = cell_geom.intersection(c_geom)
                    if clipped and not clipped.isEmpty():
                        total_len += clipped.length()
        lengths[cell.id()] = total_len
        if feedback:
            pct = int((idx / total) * 100)
            if pct != last_pct:
                last_pct = pct
                feedback.setProgress(pct)
    return lengths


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
    Dla siatki kwadratowej (grid_type == 2) używa pasmowego wielowątkowego silnika NumPy (v1.0.10).
    Dla siatki heksagonalnej (lub obróconych rastrów) używa zoptymalizowanej ścieżki C++ R-tree.
    """
    if grid_type == 2:
        try:
            fast_res = _compute_ri_square_fast(
                dem_layer, contours_layer, slope_raster_path, grid_size, min_coverage, feedback
            )
            if fast_res is not None:
                return fast_res
        except Exception as exc:
            if feedback:
                feedback.pushWarning(f"Przełączam na standardowy silnik QGIS ({exc})...")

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

    pixel_area = abs(dem_layer.rasterUnitsPerPixelX()) * abs(dem_layer.rasterUnitsPerPixelY())
    crs_auth = dem_layer.crs().authid()

    valid_fields = QgsFields()
    valid_fields.append(QgsField("_uid", QMetaType.Type.Int))
    valid_fields.append(QgsField("_area", QMetaType.Type.Double))
    valid_fields.append(QgsField("_cov", QMetaType.Type.Double))
    valid_fields.append(QgsField("_hdiff", QMetaType.Type.Double))

    valid_grid = QgsVectorLayer(f"Polygon?crs={crs_auth}", "ri_valid_grid", "memory")
    valid_dp = valid_grid.dataProvider()
    valid_dp.addAttributes(valid_fields)
    valid_grid.updateFields()

    idx_cnt = zonal_dem.fields().indexOf("_dem_count")
    idx_min = zonal_dem.fields().indexOf("_dem_min")
    idx_max = zonal_dem.fields().indexOf("_dem_max")

    valid_batch = []
    uid = 1
    for cell in zonal_dem.getFeatures():
        if feedback and feedback.isCanceled():
            break
        cell_geom = cell.geometry()
        full_area = cell_geom.area()
        valid_count = cell[idx_cnt] or 0
        valid_area = min(full_area, float(valid_count) * pixel_area)
        cov_ratio = valid_area / full_area if full_area > 0 else 0.0
        if cov_ratio < min_coverage or valid_area <= 0:
            continue

        dem_min = cell[idx_min]
        dem_max = cell[idx_max]
        try:
            f_min = float(dem_min)
            f_max = float(dem_max)
            h_diff = max(0.0, f_max - f_min) if (math.isfinite(f_min) and math.isfinite(f_max)) else 0.0
        except (TypeError, ValueError):
            h_diff = 0.0

        vf = QgsFeature(valid_fields)
        vf.setGeometry(cell_geom)
        vf.setAttributes([uid, valid_area, cov_ratio, h_diff])
        valid_batch.append(vf)
        uid += 1

        if len(valid_batch) >= 10000:
            valid_dp.addFeatures(valid_batch)
            valid_batch.clear()

    if valid_batch:
        valid_dp.addFeatures(valid_batch)
        valid_batch.clear()

    out_fields = build_result_fields()
    if valid_grid.featureCount() == 0:
        return [], out_fields

    if feedback:
        feedback.pushInfo(f"Ważne oczka siatki (pokrycie >= {min_coverage:.2f}): {valid_grid.featureCount()}.")

    zonal_slp = processing.run(
        "native:zonalstatisticsfb",
        {
            "INPUT": valid_grid,
            "INPUT_RASTER": slope_raster_path,
            "RASTER_BAND": 1,
            "COLUMN_PREFIX": "_slp_",
            "STATISTICS": [2],
            "OUTPUT": "memory:",
        },
        context=context,
        feedback=feedback,
    )["OUTPUT"]

    has_contours = contours_layer is not None and contours_layer.featureCount() > 0
    summed_layer = zonal_slp
    fallback_lengths = None

    if has_contours:
        lines_for_sum = contours_layer
        try:
            if feedback:
                feedback.pushInfo("Indeksowanie i segmentacja poziomic dla szybkiego zliczania (R-tree)...")
            sub_res = processing.run(
                "native:subdivide",
                {
                    "INPUT": contours_layer,
                    "MAX_NODES": 64,
                    "OUTPUT": "memory:",
                },
                context=context,
                feedback=feedback,
            )["OUTPUT"]
            lines_for_sum = processing.run(
                "native:multiparttosingleparts",
                {
                    "INPUT": sub_res,
                    "OUTPUT": "memory:",
                },
                context=context,
                feedback=feedback,
            )["OUTPUT"]
        except Exception as exc:
            if feedback:
                feedback.pushInfo(f"Pominięto segmentację poziomic ({exc}) — używam warstwy źródłowej.")
            lines_for_sum = contours_layer

        if lines_for_sum.dataProvider() is not None:
            lines_for_sum.dataProvider().createSpatialIndex()
        if zonal_slp.dataProvider() is not None:
            zonal_slp.dataProvider().createSpatialIndex()

        try:
            if feedback:
                feedback.pushInfo("Zliczanie długości poziomic w oczkach (silnik C++ native:sumlinelengths)...")
            summed_layer = processing.run(
                "native:sumlinelengths",
                {
                    "POLYGONS": zonal_slp,
                    "LINES": lines_for_sum,
                    "LEN_FIELD": "_ri_len",
                    "COUNT_FIELD": "_ri_cnt",
                    "OUTPUT": "memory:",
                },
                context=context,
                feedback=feedback,
            )["OUTPUT"]
        except Exception as exc:
            if feedback:
                feedback.pushWarning(f"Fallback zliczania poziomic ({exc})...")
            fallback_lengths = _fallback_sum_contour_lengths(zonal_slp, lines_for_sum, feedback)

    f_idx_area = summed_layer.fields().indexOf("_area")
    f_idx_cov = summed_layer.fields().indexOf("_cov")
    f_idx_hdiff = summed_layer.fields().indexOf("_hdiff")
    f_idx_slp = summed_layer.fields().indexOf("_slp_mean")
    f_idx_len = summed_layer.fields().indexOf("_ri_len")

    out_features = []
    grid_id = 1
    total = summed_layer.featureCount() or 1
    last_pct = -1

    for idx, cell in enumerate(summed_layer.getFeatures()):
        if feedback and feedback.isCanceled():
            break

        valid_area = float(cell[f_idx_area])
        cov_ratio = float(cell[f_idx_cov])
        h_diff = float(cell[f_idx_hdiff])

        slope_mean = cell[f_idx_slp]
        slope_val = float(slope_mean) if slope_mean is not None else 0.0

        if not has_contours:
            total_len = 0.0
        elif fallback_lengths is not None:
            total_len = fallback_lengths.get(cell.id(), 0.0)
        else:
            raw_len = cell[f_idx_len] if f_idx_len != -1 else 0.0
            total_len = float(raw_len) if raw_len is not None else 0.0

        ri_vals = compute_all_ri_units(total_len, valid_area)

        out_feat = QgsFeature(out_fields)
        out_feat.setGeometry(cell.geometry())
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
            pct = int((idx / total) * 100)
            if pct != last_pct:
                last_pct = pct
                feedback.setProgress(pct)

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
            "OPTIONS": "COMPRESS=LZW|TILED=YES|NUM_THREADS=ALL_CPUS|BIGTIFF=IF_SAFER",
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
