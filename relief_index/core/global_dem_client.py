import json
import math
import os
import tempfile
import urllib.parse

import processing
from qgis.PyQt.QtCore import QByteArray, QSettings, QUrl
from qgis.PyQt.QtNetwork import QNetworkRequest
from qgis.core import (
    QgsBlockingNetworkRequest,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsProject,
    QgsRasterLayer,
    QgsRectangle,
)

SETTINGS_PREFIX = "relief_index"
USER_AGENT = "QGIS-ReliefIndex-Plugin/1.0"

OPENTOPO_API_URL = "https://portal.opentopography.org/API/globaldem"
MPC_STAC_SEARCH_URL = "https://planetarycomputer.microsoft.com/api/stac/v1/search"
MPC_SIGN_URL = "https://planetarycomputer.microsoft.com/api/sas/v1/sign"
LPDAAC_ASTER_BASE = "https://data.lpdaac.earthdatacloud.nasa.gov/lp-prod-protected/ASTGTM.003"

DATASET_SRTM = 0
DATASET_ALOS = 1
DATASET_ASTER = 2
DATASET_COP30 = 3

GLOBAL_DATASET_LABELS = [
    "SRTM GL1 (30 m — OpenTopography API)",
    "ALOS AW3D30 (30 m — OpenTopography API)",
    "ASTER GDEM v3 (30 m — NASA Earthdata / Planetary Computer)",
    "Copernicus DEM GLO-30 (30 m — OpenTopography / Planetary Computer)",
]


def _http_get(url: str, extra_headers: dict = None) -> bytes:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError(f"Niedozwolony protokół URL: {parsed.scheme}")
    req = QNetworkRequest(QUrl(url))
    req.setRawHeader(b"User-Agent", USER_AGENT.encode("utf-8"))
    if extra_headers:
        for k, v in extra_headers.items():
            req.setRawHeader(k.encode("utf-8"), v.encode("utf-8"))
    net = QgsBlockingNetworkRequest()
    err = net.get(req)
    if err != QgsBlockingNetworkRequest.ErrorCode.NoError:
        raise RuntimeError(net.errorMessage() or f"Błąd HTTP ({err})")
    return bytes(net.reply().content())


def _http_post_json(url: str, payload: bytes) -> bytes:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError(f"Niedozwolony protokół URL: {parsed.scheme}")
    req = QNetworkRequest(QUrl(url))
    req.setRawHeader(b"User-Agent", USER_AGENT.encode("utf-8"))
    req.setRawHeader(b"Content-Type", b"application/json")
    net = QgsBlockingNetworkRequest()
    err = net.post(req, QByteArray(payload))
    if err != QgsBlockingNetworkRequest.ErrorCode.NoError:
        raise RuntimeError(net.errorMessage() or f"Błąd HTTP POST ({err})")
    return bytes(net.reply().content())


def get_api_keys() -> dict:
    s = QSettings()
    return {
        "opentopo_key": s.value(f"{SETTINGS_PREFIX}/opentopo_api_key", "") or "",
        "earthdata_token": s.value(f"{SETTINGS_PREFIX}/earthdata_token", "") or "",
    }


def set_api_keys(opentopo_key: str, earthdata_token: str):
    s = QSettings()
    s.setValue(f"{SETTINGS_PREFIX}/opentopo_api_key", opentopo_key.strip())
    s.setValue(f"{SETTINGS_PREFIX}/earthdata_token", earthdata_token.strip())


def compute_utm_epsg(lon: float, lat: float) -> str:
    """Wyznacza kod EPSG strefy UTM (WGS84) na podstawie środka obszaru."""
    zone = int(math.floor((lon + 180.0) / 6.0)) + 1
    zone = max(1, min(60, zone))
    base = 32600 if lat >= 0.0 else 32700
    return f"EPSG:{base + zone}"


def transform_extent_to_4326(extent: QgsRectangle, src_crs: QgsCoordinateReferenceSystem) -> QgsRectangle:
    dst_crs = QgsCoordinateReferenceSystem("EPSG:4326")
    if src_crs == dst_crs:
        return QgsRectangle(extent)
    xform = QgsCoordinateTransform(src_crs, dst_crs, QgsProject.instance())
    return xform.transformBoundingBox(extent)


def aster_tile_names(west: float, south: float, east: float, north: float) -> list:
    """Wyznacza nazwy kafelków 1°×1° ASTER GDEM v3 pokrywających zadany zasięg WGS84."""
    lat_min = int(math.floor(south))
    lat_max = int(math.floor(north))
    lon_min = int(math.floor(west))
    lon_max = int(math.floor(east))

    names = []
    for lat in range(lat_min, lat_max + 1):
        ns = "N" if lat >= 0 else "S"
        for lon in range(lon_min, lon_max + 1):
            ew = "E" if lon >= 0 else "W"
            names.append(f"ASTGTMV003_{ns}{abs(lat):02d}{ew}{abs(lon):03d}")
    return names


def reproject_dem_to_metric(
    input_raster_path: str,
    target_crs_authid: str = None,
    output_path: str = None,
    context=None,
    feedback=None,
) -> tuple:
    """
    Reprojektuje raster z układu geograficznego (np. EPSG:4326) do układu metrycznego
    (automatyczna strefa UTM lub wskazany EPSG, np. EPSG:2180) z resamplingiem Bilinear.
    Zwraca (sciezka_wyjsciowa, docelowy_epsg).
    """
    lyr = QgsRasterLayer(input_raster_path, "dem_src")
    if not lyr.isValid():
        raise RuntimeError(f"Nie można otworzyć rastra do reprojekcji: {input_raster_path}")

    if not target_crs_authid:
        ext_4326 = transform_extent_to_4326(lyr.extent(), lyr.crs())
        center = ext_4326.center()
        target_crs_authid = compute_utm_epsg(center.x(), center.y())

    if not output_path or output_path == "TEMPORARY_OUTPUT":
        fd, output_path = tempfile.mkstemp(prefix="dem_metric_", suffix=".tif")
        os.close(fd)

    if feedback:
        feedback.pushInfo(f"Reprojekcja DEM do układu metrycznego {target_crs_authid} (Bilinear)...")

    processing.run(
        "gdal:warpreproject",
        {
            "INPUT": input_raster_path,
            "SOURCE_CRS": lyr.crs(),
            "TARGET_CRS": QgsCoordinateReferenceSystem(target_crs_authid),
            "RESAMPLING": 1,  # Bilinear
            "NODATA": -9999.0,
            "TARGET_RESOLUTION": None,
            "OPTIONS": "COMPRESS=LZW",
            "DATA_TYPE": 6,  # Float32
            "TARGET_EXTENT": None,
            "TARGET_EXTENT_CRS": None,
            "MULTITHREADING": True,
            "EXTRA": "",
            "OUTPUT": output_path,
        },
        context=context,
        feedback=feedback,
    )
    return output_path, target_crs_authid


def _download_opentopography(demtype: str, ext4326: QgsRectangle, api_key: str, out_tif: str, feedback=None) -> str:
    if not api_key:
        raise RuntimeError(
            f"Model {demtype} wymaga darmowego klucza API OpenTopography. "
            "Zarejestruj się na portal.opentopography.org i wklej klucz w oknie 'Ustawienia API / URL'."
        )

    params = urllib.parse.urlencode({
        "demtype": demtype,
        "south": f"{ext4326.yMinimum():.6f}",
        "north": f"{ext4326.yMaximum():.6f}",
        "west": f"{ext4326.xMinimum():.6f}",
        "east": f"{ext4326.xMaximum():.6f}",
        "outputFormat": "GTiff",
        "API_Key": api_key,
    })
    url = f"{OPENTOPO_API_URL}?{params}"
    if feedback:
        feedback.pushInfo(f"Pobieranie {demtype} z OpenTopography API...")

    raw = _http_get(url)
    if raw[:4] not in (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+"):
        msg = raw[:300].decode("utf-8", errors="ignore")
        raise RuntimeError(f"Błąd OpenTopography API ({demtype}): {msg}")

    with open(out_tif, "wb") as fh:
        fh.write(raw)
    return out_tif


def _download_mpc_stac_cog(collection: str, ext4326: QgsRectangle, out_tif: str, context=None, feedback=None) -> str:
    """Pobiera i przycina kafelki COG z Microsoft Planetary Computer STAC (bez logowania)."""
    payload = json.dumps({
        "collections": [collection],
        "bbox": [ext4326.xMinimum(), ext4326.yMinimum(), ext4326.xMaximum(), ext4326.yMaximum()],
        "limit": 16,
    }).encode("utf-8")

    data = json.loads(_http_post_json(MPC_STAC_SEARCH_URL, payload).decode("utf-8"))
    features = data.get("features", [])
    if not features:
        raise RuntimeError(f"Brak kafelków w kolekcji Planetary Computer '{collection}' dla zadanego zasięgu.")

    signed_urls = []
    for feat in features:
        assets = feat.get("assets", {})
        asset = assets.get("data") or assets.get("elevation") or assets.get("dem")
        if not asset or "href" not in asset:
            continue
        href = asset["href"]
        sign_url = f"{MPC_SIGN_URL}?href={urllib.parse.quote(href, safe='')}"
        signed_href = json.loads(_http_get(sign_url).decode("utf-8")).get("href", href)
        signed_urls.append(f"/vsicurl/{signed_href}")

    if not signed_urls:
        raise RuntimeError(f"Nie znaleziono zasobów rastrowych w kolekcji '{collection}'.")

    if feedback:
        feedback.pushInfo(f"Pobieranie i przycinanie {len(signed_urls)} kafelków z Planetary Computer ({collection})...")

    tmp_dir = tempfile.mkdtemp(prefix="mpc_dem_")
    vrt_path = os.path.join(tmp_dir, "stac.vrt")
    processing.run(
        "gdal:buildvirtualraster",
        {
            "INPUT": signed_urls,
            "RESOLUTION": 0,
            "SEPARATE": False,
            "PROJ_DIFFERENCE": False,
            "ADD_ALPHA": False,
            "ASSIGN_CRS": None,
            "RESAMPLING": 0,
            "SRC_NODATA": "",
            "EXTRA": "",
            "OUTPUT": vrt_path,
        },
        context=context,
        feedback=feedback,
    )
    extent_str = (
        f"{ext4326.xMinimum()},{ext4326.xMaximum()},{ext4326.yMinimum()},{ext4326.yMaximum()} [EPSG:4326]"
    )
    processing.run(
        "gdal:cliprasterbyextent",
        {
            "INPUT": vrt_path,
            "PROJWIN": extent_str,
            "OVERCRS": False,
            "NODATA": -9999.0,
            "OPTIONS": "COMPRESS=LZW",
            "DATA_TYPE": 0,
            "EXTRA": "",
            "OUTPUT": out_tif,
        },
        context=context,
        feedback=feedback,
    )
    return out_tif


def _download_aster_earthdata(ext4326: QgsRectangle, token: str, out_tif: str, context=None, feedback=None) -> str:
    """Pobiera kafelki ASTER GDEM v3 (ASTGTM.003) z NASA Earthdata przy użyciu Bearer Tokena."""
    tiles = aster_tile_names(
        ext4326.xMinimum(), ext4326.yMinimum(), ext4326.xMaximum(), ext4326.yMaximum()
    )
    if len(tiles) > 12:
        raise RuntimeError(f"Obszar obejmuje {len(tiles)} arkuszy 1°×1° ASTER (>12). Zmniejsz zasięg.")

    tmp_dir = tempfile.mkdtemp(prefix="aster_gdem_")
    local_tiles = []
    for idx, tname in enumerate(tiles, start=1):
        url = f"{LPDAAC_ASTER_BASE}/{tname}_dem.tif"
        if feedback:
            feedback.pushInfo(f"Pobieranie kafelka ASTER GDEM v3 ({idx}/{len(tiles)}): {tname}...")
        raw = _http_get(url, extra_headers={"Authorization": f"Bearer {token}"})
        if raw[:4] not in (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+"):
            raise RuntimeError(
                f"NASA Earthdata odrzuciła token lub kafelek {tname} nie istnieje (np. ocean)."
            )
        tpath = os.path.join(tmp_dir, f"{tname}_dem.tif")
        with open(tpath, "wb") as fh:
            fh.write(raw)
        local_tiles.append(tpath)

    vrt_path = os.path.join(tmp_dir, "aster.vrt")
    processing.run(
        "gdal:buildvirtualraster",
        {
            "INPUT": local_tiles,
            "RESOLUTION": 0,
            "SEPARATE": False,
            "PROJ_DIFFERENCE": False,
            "ADD_ALPHA": False,
            "ASSIGN_CRS": QgsCoordinateReferenceSystem("EPSG:4326"),
            "RESAMPLING": 0,
            "SRC_NODATA": "",
            "EXTRA": "",
            "OUTPUT": vrt_path,
        },
        context=context,
        feedback=feedback,
    )
    extent_str = (
        f"{ext4326.xMinimum()},{ext4326.xMaximum()},{ext4326.yMinimum()},{ext4326.yMaximum()} [EPSG:4326]"
    )
    processing.run(
        "gdal:cliprasterbyextent",
        {
            "INPUT": vrt_path,
            "PROJWIN": extent_str,
            "OVERCRS": False,
            "NODATA": -9999.0,
            "OPTIONS": "COMPRESS=LZW",
            "DATA_TYPE": 0,
            "EXTRA": "",
            "OUTPUT": out_tif,
        },
        context=context,
        feedback=feedback,
    )
    return out_tif


def download_global_dem(
    extent_4326: QgsRectangle,
    dataset_idx: int = DATASET_SRTM,
    reproject_mode: int = 0,  # 0 = Auto UTM, 1 = EPSG:2180, 2 = Keep EPSG:4326
    output_path: str = None,
    opentopo_key: str = None,
    earthdata_token: str = None,
    context=None,
    feedback=None,
) -> tuple:
    """
    Pobiera wybrany model globalny (30 m) i opcjonalnie reprojektuje go do układu metrycznego.
    Zwraca (sciezka_wyjsciowa, epsg_wyjsciowy).
    """
    keys = get_api_keys()
    ot_key = opentopo_key if opentopo_key is not None else keys["opentopo_key"]
    ed_tok = earthdata_token if earthdata_token is not None else keys["earthdata_token"]

    fd, raw_tif = tempfile.mkstemp(prefix="global_dem_4326_", suffix=".tif")
    os.close(fd)

    if dataset_idx == DATASET_SRTM:
        _download_opentopography("SRTMGL1", extent_4326, ot_key, raw_tif, feedback)
    elif dataset_idx == DATASET_ALOS:
        _download_opentopography("AW3D30", extent_4326, ot_key, raw_tif, feedback)
    elif dataset_idx == DATASET_ASTER:
        if ed_tok:
            _download_aster_earthdata(extent_4326, ed_tok, raw_tif, context, feedback)
        else:
            if feedback:
                feedback.pushWarning(
                    "Brak tokenu NASA Earthdata dla ASTER GDEM v3 — używam otwartej kolekcji NASADEM (30 m) z Planetary Computer."
                )
            _download_mpc_stac_cog("nasadem", extent_4326, raw_tif, context, feedback)
    elif dataset_idx == DATASET_COP30:
        if ot_key:
            _download_opentopography("COP30", extent_4326, ot_key, raw_tif, feedback)
        else:
            _download_mpc_stac_cog("cop-dem-glo-30", extent_4326, raw_tif, context, feedback)
    else:
        raise ValueError(f"Nieznany indeks modelu globalnego: {dataset_idx}")

    if not output_path or output_path == "TEMPORARY_OUTPUT":
        fd, output_path = tempfile.mkstemp(prefix="global_dem_out_", suffix=".tif")
        os.close(fd)

    if reproject_mode == 2:
        with open(raw_tif, "rb") as src, open(output_path, "wb") as dst:
            dst.write(src.read())
        return output_path, "EPSG:4326"

    target_epsg = "EPSG:2180" if reproject_mode == 1 else None
    out_path, used_epsg = reproject_dem_to_metric(raw_tif, target_epsg, output_path, context, feedback)
    return out_path, used_epsg
