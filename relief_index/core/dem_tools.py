import math
import os
import tempfile
import numpy as np
import processing
from osgeo import gdal
from qgis.core import QgsRasterLayer

try:
    from scipy import ndimage as _ndimage
    HAS_SCIPY = True
except ImportError:
    HAS_SCIPY = False


FILTER_MEAN = 0
FILTER_MEDIAN = 1
FILTER_SD = 2
FILTER_GAUSSIAN = 3
FILTER_MIN = 4
FILTER_MAX = 5

FILTER_LABELS = [
    "Średnia (Mean)",
    "Mediana (Median)",
    "Odchylenie standardowe (SD)",
    "Filtr Gaussa (Gaussian)",
    "Minimum (Min)",
    "Maksimum (Max)",
]


def inspect_dem(layer: QgsRasterLayer) -> dict:
    """Zwraca kluczowe parametry modelu terenu dla walidacji i podpowiedzi UI."""
    crs = layer.crs()
    rx = abs(layer.rasterUnitsPerPixelX())
    ry = abs(layer.rasterUnitsPerPixelY())
    res = max(rx, ry)

    is_geographic = crs.isGeographic()
    ext = layer.extent()

    approx_res_m = res
    if is_geographic:
        lat_rad = math.radians(ext.center().y())
        approx_res_m = max(rx * 111320.0 * math.cos(lat_rad), ry * 110540.0)

    min_contour_len = math.pi * res
    min_stable_grid = 10.0 * res
    suggested_grid = 25.0 * res

    if approx_res_m <= 2.0:
        suggested_interval = 1.0
    elif approx_res_m <= 10.0:
        suggested_interval = 2.5
    else:
        suggested_interval = 10.0

    return {
        "crs_authid": crs.authid(),
        "is_geographic": is_geographic,
        "rx": rx,
        "ry": ry,
        "resolution": res,
        "approx_res_m": approx_res_m,
        "min_contour_len": min_contour_len,
        "min_stable_grid": min_stable_grid,
        "suggested_grid": suggested_grid,
        "suggested_interval": suggested_interval,
        "width": layer.width(),
        "height": layer.height(),
        "extent": ext,
    }


def window_to_odd_pixels(window_value: float, unit_is_meters: bool, pixel_size: float) -> int:
    """Przelicza rozmiar okna (piksele lub metry) na nieparzystą liczbę pikseli >= 3."""
    if unit_is_meters:
        if pixel_size <= 0:
            px = 3
        else:
            px = int(round(window_value / pixel_size))
    else:
        px = int(round(window_value))

    if px < 3:
        px = 3
    if px % 2 == 0:
        px += 1
    return px


def _gaussian_kernel_2d(size: int) -> np.ndarray:
    sigma = max(0.5, size / 4.0)
    half = size // 2
    ax = np.arange(-half, half + 1, dtype=np.float64)
    xx, yy = np.meshgrid(ax, ax)
    kernel = np.exp(-(xx ** 2 + yy ** 2) / (2.0 * sigma ** 2))
    kernel /= kernel.sum()
    return kernel


def _focal_filter_array(data: np.ndarray, filter_type: int, win_px: int) -> np.ndarray:
    """
    Stosuje filtr strefowy (moving window) na tablicy 2D float64 z wartościami NaN jako NoData.
    Zachowuje NaN na pozycjach wejściowych NoData.
    """
    valid_mask = np.isfinite(data)
    out = np.full(data.shape, np.nan, dtype=np.float64)
    if not np.any(valid_mask):
        return out

    if HAS_SCIPY and filter_type in (FILTER_MEAN, FILTER_SD, FILTER_GAUSSIAN):
        filled = np.where(valid_mask, data, 0.0)
        weights = valid_mask.astype(np.float64)

        if filter_type == FILTER_GAUSSIAN:
            sigma = max(0.5, win_px / 4.0)
            num = _ndimage.gaussian_filter(filled, sigma=sigma, mode="nearest")
            den = _ndimage.gaussian_filter(weights, sigma=sigma, mode="nearest")
            with np.errstate(invalid="ignore", divide="ignore"):
                res = np.where(den > 1e-12, num / den, np.nan)
        elif filter_type == FILTER_MEAN:
            num = _ndimage.uniform_filter(filled, size=win_px, mode="nearest")
            den = _ndimage.uniform_filter(weights, size=win_px, mode="nearest")
            with np.errstate(invalid="ignore", divide="ignore"):
                res = np.where(den > 1e-12, num / den, np.nan)
        else:
            mean_v = _ndimage.uniform_filter(filled, size=win_px, mode="nearest")
            den = _ndimage.uniform_filter(weights, size=win_px, mode="nearest")
            with np.errstate(invalid="ignore", divide="ignore"):
                mean_arr = np.where(den > 1e-12, mean_v / den, np.nan)
            sq = np.where(valid_mask, data ** 2, 0.0)
            mean_sq = _ndimage.uniform_filter(sq, size=win_px, mode="nearest")
            with np.errstate(invalid="ignore", divide="ignore"):
                var = np.where(den > 1e-12, (mean_sq / den) - (mean_arr ** 2), np.nan)
            res = np.sqrt(np.maximum(var, 0.0))

        out[valid_mask] = res[valid_mask]
        return out

    pad = win_px // 2
    padded = np.pad(data, pad_width=pad, mode="constant", constant_values=np.nan)
    rows, cols = data.shape
    chunk_rows = max(1, min(rows, int(4_000_000 // max(1, cols * win_px * win_px))))
    kernel = _gaussian_kernel_2d(win_px) if filter_type == FILTER_GAUSSIAN else None

    for r0 in range(0, rows, chunk_rows):
        r1 = min(rows, r0 + chunk_rows)
        sub = padded[r0 : r1 + 2 * pad, :]
        windows = np.lib.stride_tricks.sliding_window_view(sub, (win_px, win_px))

        with np.errstate(all="ignore"):
            if filter_type == FILTER_MEAN:
                block = np.nanmean(windows, axis=(-2, -1))
            elif filter_type == FILTER_MEDIAN:
                block = np.nanmedian(windows, axis=(-2, -1))
            elif filter_type == FILTER_SD:
                block = np.nanstd(windows, axis=(-2, -1))
            elif filter_type == FILTER_MIN:
                block = np.nanmin(windows, axis=(-2, -1))
            elif filter_type == FILTER_MAX:
                block = np.nanmax(windows, axis=(-2, -1))
            elif filter_type == FILTER_GAUSSIAN:
                w_valid = np.isfinite(windows)
                w_num = np.nansum(windows * kernel, axis=(-2, -1))
                w_den = np.sum(w_valid * kernel, axis=(-2, -1))
                block = np.where(w_den > 1e-12, w_num / w_den, np.nan)
            else:
                block = np.nanmean(windows, axis=(-2, -1))

        out[r0:r1, :] = block

    out[~valid_mask] = np.nan
    return out


def apply_focal_filter(
    raster_source,
    filter_type: int = FILTER_MEAN,
    window_value: float = 3.0,
    unit_is_meters: bool = False,
    output_path: str = None,
    feedback=None,
) -> tuple:
    """
    Stosuje filtr strefowy (moving window) do rastra (DEM lub RI).
    Zwraca (sciezka_wyjsciowa, uzyty_rozmiar_okna_w_pikselach).
    """
    src_path = raster_source.source() if isinstance(raster_source, QgsRasterLayer) else str(raster_source)
    ds = gdal.Open(src_path, gdal.GA_ReadOnly)
    if ds is None:
        raise RuntimeError(f"Nie można otworzyć rastra do filtracji: {src_path}")

    gt = ds.GetGeoTransform()
    proj = ds.GetProjection()
    band = ds.GetRasterBand(1)
    nodata = band.GetNoDataValue()
    arr = band.ReadAsArray().astype(np.float64)

    pixel_size = max(abs(gt[1]), abs(gt[5]))
    win_px = window_to_odd_pixels(window_value, unit_is_meters, pixel_size)

    if feedback:
        feedback.pushInfo(
            f"Filtr strefowy: {FILTER_LABELS[filter_type]} | okno: {win_px}×{win_px} px "
            f"(~{win_px * pixel_size:.2f} m)"
        )

    if nodata is not None and not math.isnan(nodata):
        arr[np.isclose(arr, nodata)] = np.nan

    filtered = _focal_filter_array(arr, filter_type, win_px)

    out_nodata = -9999.0 if (nodata is None or math.isnan(nodata)) else float(nodata)
    out_arr = np.where(np.isfinite(filtered), filtered, out_nodata).astype(np.float32)

    if not output_path or output_path == "TEMPORARY_OUTPUT":
        fd, output_path = tempfile.mkstemp(prefix="ri_filtered_", suffix=".tif")
        os.close(fd)

    driver = gdal.GetDriverByName("GTiff")
    out_ds = driver.Create(
        output_path,
        ds.RasterXSize,
        ds.RasterYSize,
        1,
        gdal.GDT_Float32,
        options=["COMPRESS=LZW"],
    )
    out_ds.SetGeoTransform(gt)
    out_ds.SetProjection(proj)
    out_band = out_ds.GetRasterBand(1)
    out_band.WriteArray(out_arr)
    out_band.SetNoDataValue(out_nodata)
    out_band.FlushCache()
    out_ds = None
    ds = None

    return output_path, win_px


def resample_dem(
    dem_layer: QgsRasterLayer,
    target_resolution: float,
    resampling_method: int = 5,
    context=None,
    feedback=None,
) -> QgsRasterLayer:
    """Zmienia rozdzielczość modelu DEM (downsampling/upsampling) przez GDAL Warp."""
    params = {
        "INPUT": dem_layer,
        "SOURCE_CRS": dem_layer.crs(),
        "TARGET_CRS": dem_layer.crs(),
        "RESAMPLING": resampling_method,
        "NODATA": None,
        "TARGET_RESOLUTION": target_resolution,
        "OPTIONS": "",
        "DATA_TYPE": 0,
        "TARGET_EXTENT": None,
        "TARGET_EXTENT_CRS": None,
        "MULTITHREADING": True,
        "EXTRA": "",
        "OUTPUT": "TEMPORARY_OUTPUT",
    }
    res = processing.run("gdal:warpreproject", params, context=context, feedback=feedback)
    return QgsRasterLayer(res["OUTPUT"], "dem_resampled")


def compute_slope(
    dem_layer: QgsRasterLayer,
    as_percent: bool = False,
    output_path: str = "TEMPORARY_OUTPUT",
    context=None,
    feedback=None,
) -> str:
    """Oblicza raster nachyleń w stopniach lub procentach."""
    params = {
        "INPUT": dem_layer,
        "BAND": 1,
        "SCALE": 1.0,
        "AS_PERCENT": as_percent,
        "COMPUTE_EDGES": True,
        "ZEVENBERGEN": False,
        "OPTIONS": "",
        "EXTRA": "",
        "OUTPUT": output_path,
    }
    res = processing.run("gdal:slope", params, context=context, feedback=feedback)
    return res["OUTPUT"]
