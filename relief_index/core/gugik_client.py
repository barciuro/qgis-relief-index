import math
import os
import tempfile
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

import processing
from qgis.PyQt.QtCore import QSettings
from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsProject,
    QgsRectangle,
)

SETTINGS_PREFIX = "relief_index"

DEFAULT_GUGIK_WCS_1M = (
    "https://mapy.geoportal.gov.pl/wss/service/PZGIK/NMT/GRID1/WCS/DigitalTerrainModelFormatTIFF"
)
DEFAULT_GUGIK_WCS_5M = (
    "https://mapy.geoportal.gov.pl/wss/service/PZGIK/NMT/GRID5/WCS/DigitalTerrainModelFormatTIFF"
)
DEFAULT_GUGIK_WFS_INDEX = (
    "https://mapy.geoportal.gov.pl/wss/service/PZGIK/NumerycznyModelTerenuEVRF2007/WFS/Skorowidze"
)

USER_AGENT = "QGIS-ReliefIndex-Plugin/1.0"


def get_gugik_urls() -> dict:
    s = QSettings()
    return {
        "wcs_1m": s.value(f"{SETTINGS_PREFIX}/gugik_wcs_1m", DEFAULT_GUGIK_WCS_1M) or DEFAULT_GUGIK_WCS_1M,
        "wcs_5m": s.value(f"{SETTINGS_PREFIX}/gugik_wcs_5m", DEFAULT_GUGIK_WCS_5M) or DEFAULT_GUGIK_WCS_5M,
        "wfs_index": s.value(f"{SETTINGS_PREFIX}/gugik_wfs_index", DEFAULT_GUGIK_WFS_INDEX) or DEFAULT_GUGIK_WFS_INDEX,
    }


def set_gugik_urls(wcs_1m: str, wcs_5m: str, wfs_index: str):
    s = QSettings()
    s.setValue(f"{SETTINGS_PREFIX}/gugik_wcs_1m", wcs_1m.strip() or DEFAULT_GUGIK_WCS_1M)
    s.setValue(f"{SETTINGS_PREFIX}/gugik_wcs_5m", wcs_5m.strip() or DEFAULT_GUGIK_WCS_5M)
    s.setValue(f"{SETTINGS_PREFIX}/gugik_wfs_index", wfs_index.strip() or DEFAULT_GUGIK_WFS_INDEX)


def transform_extent_to_2180(extent: QgsRectangle, src_crs: QgsCoordinateReferenceSystem) -> QgsRectangle:
    """Przelicza zasięg z dowolnego CRS do EPSG:2180 (PL-1992)."""
    dst_crs = QgsCoordinateReferenceSystem("EPSG:2180")
    if src_crs == dst_crs:
        return QgsRectangle(extent)
    xform = QgsCoordinateTransform(src_crs, dst_crs, QgsProject.instance())
    return xform.transformBoundingBox(extent)


def compute_wcs_tiles(xmin: float, ymin: float, xmax: float, ymax: float, max_tile_m: float) -> list:
    """Dzieli prostokąt zasięgu na kafelki o maksymalnym boku max_tile_m [m]."""
    width = xmax - xmin
    height = ymax - ymin
    if width <= 0 or height <= 0:
        raise ValueError("Nieprawidłowy zasięg pobierania (zerowa szerokość lub wysokość).")

    nx = max(1, int(math.ceil(width / max_tile_m)))
    ny = max(1, int(math.ceil(height / max_tile_m)))
    dx = width / nx
    dy = height / ny

    tiles = []
    for ix in range(nx):
        for iy in range(ny):
            tx0 = xmin + ix * dx
            tx1 = xmin + (ix + 1) * dx
            ty0 = ymin + iy * dy
            ty1 = ymin + (iy + 1) * dy
            tiles.append((tx0, ty0, tx1, ty1))
    return tiles


def _http_get_bytes(url: str, timeout: int = 90) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _discover_wcs_coverage_id(wcs_url: str) -> str:
    """Odczytuje pierwszą nazwę CoverageId z GetCapabilities usługi WCS GUGiK."""
    cap_url = f"{wcs_url}?SERVICE=WCS&VERSION=2.0.1&REQUEST=GetCapabilities"
    try:
        raw = _http_get_bytes(cap_url, timeout=30)
        root = ET.fromstring(raw)
        for elem in root.iter():
            tag = elem.tag.split("}")[-1]
            if tag in ("CoverageId", "Identifier") and elem.text:
                return elem.text.strip()
    except Exception:
        pass
    return "DTM_PL-KRON86-NH_TIFF" if "KRON" in wcs_url else "DTM_PL-EVRF2007-NH_TIFF"


def download_gugik_wcs(
    extent_2180: QgsRectangle,
    resolution_m: float = 1.0,
    output_path: str = None,
    wcs_url: str = None,
    context=None,
    feedback=None,
) -> str:
    """
    Pobiera NMT z usługi WCS GUGiK (1×1 m lub 5×5 m, PL-EVRF2007-NH) w EPSG:2180.
    Automatycznie dzieli duże obszary na kafelki i łączy w jeden plik GeoTIFF.
    """
    urls = get_gugik_urls()
    if not wcs_url:
        wcs_url = urls["wcs_1m"] if resolution_m <= 2.5 else urls["wcs_5m"]

    # GUGiK WCS ma limit ok. 7 km2 na zapytanie (dla 1m bezpieczny kafelek to 2000x2000 m = 4 km2)
    max_tile_m = 2000.0 if resolution_m <= 2.5 else 10000.0
    tiles = compute_wcs_tiles(
        extent_2180.xMinimum(),
        extent_2180.yMinimum(),
        extent_2180.xMaximum(),
        extent_2180.yMaximum(),
        max_tile_m,
    )

    if len(tiles) > 64:
        raise RuntimeError(
            f"Wybrany obszar wymaga pobrania {len(tiles)} kafelków WCS (>64). "
            "Dla tak dużych obszarów użyj trybu WFS (skorowidze arkuszy) lub zmniejsz zasięg."
        )

    if feedback:
        feedback.pushInfo(f"Łączenie z GUGiK WCS ({resolution_m:.0f} m), liczba kafelków: {len(tiles)}...")

    coverage_id = _discover_wcs_coverage_id(wcs_url)
    tmp_dir = tempfile.mkdtemp(prefix="gugik_wcs_")
    tile_files = []

    for idx, (x0, y0, x1, y1) in enumerate(tiles, start=1):
        if feedback and feedback.isCanceled():
            raise RuntimeError("Pobieranie anulowane przez użytkownika.")

        w_px = max(2, int(round((x1 - x0) / resolution_m)))
        h_px = max(2, int(round((y1 - y0) / resolution_m)))

        # WCS 1.0.0 GetCoverage (najbardziej stabilny w Geoportalu GUGiK dla GeoTIFF)
        params_100 = urllib.parse.urlencode({
            "SERVICE": "WCS",
            "VERSION": "1.0.0",
            "REQUEST": "GetCoverage",
            "COVERAGE": coverage_id,
            "CRS": "EPSG:2180",
            "BBOX": f"{x0:.2f},{y0:.2f},{x1:.2f},{y1:.2f}",
            "WIDTH": w_px,
            "HEIGHT": h_px,
            "FORMAT": "image/tiff",
        })
        url_100 = f"{wcs_url}?{params_100}"

        # Fallback WCS 2.0.1
        url_201 = (
            f"{wcs_url}?SERVICE=WCS&VERSION=2.0.1&REQUEST=GetCoverage"
            f"&COVERAGEID={urllib.parse.quote(coverage_id)}"
            f"&FORMAT=image/tiff"
            f"&SUBSET=x({x0:.2f},{x1:.2f})&SUBSET=y({y0:.2f},{y1:.2f})"
            f"&SUBSETTINGCRS=http://www.opengis.net/def/crs/EPSG/0/2180"
        )

        data = None
        last_err = None
        for try_url in (url_100, url_201):
            try:
                raw = _http_get_bytes(try_url, timeout=90)
                if raw[:4] in (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+"):
                    data = raw
                    break
                last_err = raw[:300].decode("utf-8", errors="ignore")
            except Exception as exc:
                last_err = str(exc)

        if data is None:
            raise RuntimeError(
                f"Serwer GUGiK WCS nie zwrócił poprawnego pliku GeoTIFF dla kafelka {idx}/{len(tiles)}. "
                f"Odpowiedź serwera: {last_err}"
            )

        tile_path = os.path.join(tmp_dir, f"tile_{idx:03d}.tif")
        with open(tile_path, "wb") as fh:
            fh.write(data)
        tile_files.append(tile_path)

        if feedback:
            feedback.setProgress(int((idx / len(tiles)) * 85))
            feedback.pushInfo(f"Pobrano kafelek WCS {idx}/{len(tiles)}.")

    if not output_path or output_path == "TEMPORARY_OUTPUT":
        fd, output_path = tempfile.mkstemp(prefix="gugik_nmt_", suffix=".tif")
        os.close(fd)

    if len(tile_files) == 1:
        with open(tile_files[0], "rb") as src, open(output_path, "wb") as dst:
            dst.write(src.read())
    else:
        vrt_path = os.path.join(tmp_dir, "mosaic.vrt")
        processing.run(
            "gdal:buildvirtualraster",
            {
                "INPUT": tile_files,
                "RESOLUTION": 0,
                "SEPARATE": False,
                "PROJ_DIFFERENCE": False,
                "ADD_ALPHA": False,
                "ASSIGN_CRS": QgsCoordinateReferenceSystem("EPSG:2180"),
                "RESAMPLING": 0,
                "SRC_NODATA": "",
                "EXTRA": "",
                "OUTPUT": vrt_path,
            },
            context=context,
            feedback=feedback,
        )
        processing.run(
            "gdal:translate",
            {
                "INPUT": vrt_path,
                "TARGET_CRS": QgsCoordinateReferenceSystem("EPSG:2180"),
                "NODATA": None,
                "COPY_SUBDATASETS": False,
                "OPTIONS": "COMPRESS=LZW",
                "EXTRA": "",
                "DATA_TYPE": 0,
                "OUTPUT": output_path,
            },
            context=context,
            feedback=feedback,
        )

    if feedback:
        feedback.setProgress(100)
    return output_path


def parse_wfs_sheets_gml(gml_bytes: bytes) -> list:
    """
    Parsuje odpowiedź GML z usługi WFS Skorowidze GUGiK.
    Zwraca listę słowników: godlo, rok, uklad_wys, rozdzielczosc, format, url.
    """
    root = ET.fromstring(gml_bytes)
    sheets = []
    seen_urls = set()

    for member in root.iter():
        tag_local = member.tag.split("}")[-1].lower()
        if tag_local not in ("member", "featuremember"):
            continue
        for feature in member:
            props = {}
            for child in feature:
                key = child.tag.split("}")[-1].lower()
                if child.text and child.text.strip():
                    props[key] = child.text.strip()

            url = (
                props.get("url_do_pobrania")
                or props.get("url")
                or props.get("link")
                or ""
            )
            if not url or url in seen_urls:
                continue
            seen_urls.add(url)

            sheets.append({
                "godlo": props.get("godlo", props.get("arkusz", "—")),
                "rok": props.get("akt_rok", props.get("rok", "—")),
                "uklad_wys": props.get("uklad_wys", "PL-EVRF2007-NH"),
                "rozdzielczosc": props.get("char_przestrzenny", props.get("grid", "1.0 m")),
                "format": props.get("format", "ARC/INFO ASCII GRID"),
                "url": url,
            })

    sheets.sort(key=lambda s: (str(s["rok"]), str(s["godlo"])), reverse=True)
    return sheets


def query_gugik_wfs_sheets(extent_2180: QgsRectangle, wfs_url: str = None, feedback=None) -> list:
    """Odpytuje skorowidz WFS GUGiK o dostępne arkusze NMT dla zadanego zasięgu (EPSG:2180)."""
    if not wfs_url:
        wfs_url = get_gugik_urls()["wfs_index"]

    if feedback:
        feedback.pushInfo("Pobieranie listy warstw ze skorowidza WFS GUGiK...")

    cap_url = f"{wfs_url}?SERVICE=WFS&VERSION=2.0.0&REQUEST=GetCapabilities"
    cap_bytes = _http_get_bytes(cap_url, timeout=45)
    cap_root = ET.fromstring(cap_bytes)

    type_names = []
    for elem in cap_root.iter():
        if elem.tag.split("}")[-1] == "Name" and elem.text:
            name = elem.text.strip()
            if "skorowidz" in name.lower() or "nmt" in name.lower():
                type_names.append(name)

    # Sortuj malejąco po roku, sprawdzając maksymalnie 6 najnowszych warstw rocznikowych
    type_names = sorted(set(type_names), reverse=True)[:6]
    if not type_names:
        raise RuntimeError("Nie znaleziono warstw skorowidzów w usłudze WFS GUGiK.")

    bbox_str = (
        f"{extent_2180.yMinimum():.2f},{extent_2180.xMinimum():.2f},"
        f"{extent_2180.yMaximum():.2f},{extent_2180.xMaximum():.2f},urn:ogc:def:crs:EPSG::2180"
    )

    all_sheets = []
    seen = set()
    for tn in type_names:
        params = urllib.parse.urlencode({
            "SERVICE": "WFS",
            "VERSION": "2.0.0",
            "REQUEST": "GetFeature",
            "TYPENAMES": tn,
            "BBOX": bbox_str,
            "COUNT": 50,
        })
        try:
            gml = _http_get_bytes(f"{wfs_url}?{params}", timeout=45)
            found = parse_wfs_sheets_gml(gml)
            for item in found:
                if item["url"] not in seen:
                    seen.add(item["url"])
                    all_sheets.append(item)
        except Exception:
            continue

    return all_sheets


def download_and_merge_wfs_sheets(
    sheet_urls: list,
    output_path: str = None,
    context=None,
    feedback=None,
) -> str:
    """Pobiera wskazane pliki arkuszy NMT (.asc/.tif) z adresów WFS i scala je w GeoTIFF (EPSG:2180)."""
    if not sheet_urls:
        raise ValueError("Nie zaznaczono żadnych arkuszy WFS do pobrania.")

    tmp_dir = tempfile.mkdtemp(prefix="gugik_wfs_")
    downloaded = []

    for idx, url in enumerate(sheet_urls, start=1):
        if feedback and feedback.isCanceled():
            raise RuntimeError("Pobieranie anulowane przez użytkownika.")

        fname = os.path.basename(urllib.parse.urlparse(url).path) or f"sheet_{idx:03d}.asc"
        local_path = os.path.join(tmp_dir, fname)
        if feedback:
            feedback.pushInfo(f"Pobieranie arkusza {idx}/{len(sheet_urls)}: {fname}...")

        data = _http_get_bytes(url, timeout=180)
        with open(local_path, "wb") as fh:
            fh.write(data)
        downloaded.append(local_path)

        if feedback:
            feedback.setProgress(int((idx / len(sheet_urls)) * 80))

    if not output_path or output_path == "TEMPORARY_OUTPUT":
        fd, output_path = tempfile.mkstemp(prefix="gugik_wfs_merged_", suffix=".tif")
        os.close(fd)

    vrt_path = os.path.join(tmp_dir, "wfs_mosaic.vrt")
    processing.run(
        "gdal:buildvirtualraster",
        {
            "INPUT": downloaded,
            "RESOLUTION": 0,
            "SEPARATE": False,
            "PROJ_DIFFERENCE": False,
            "ADD_ALPHA": False,
            "ASSIGN_CRS": QgsCoordinateReferenceSystem("EPSG:2180"),
            "RESAMPLING": 0,
            "SRC_NODATA": "",
            "EXTRA": "",
            "OUTPUT": vrt_path,
        },
        context=context,
        feedback=feedback,
    )
    processing.run(
        "gdal:translate",
        {
            "INPUT": vrt_path,
            "TARGET_CRS": QgsCoordinateReferenceSystem("EPSG:2180"),
            "NODATA": None,
            "COPY_SUBDATASETS": False,
            "OPTIONS": "COMPRESS=LZW",
            "EXTRA": "",
            "DATA_TYPE": 0,
            "OUTPUT": output_path,
        },
        context=context,
        feedback=feedback,
    )

    if feedback:
        feedback.setProgress(100)
    return output_path
