import csv
import math
import numpy as np
from osgeo import gdal


def _rankdata_average(arr: np.ndarray) -> np.ndarray:
    """Wyznacza rangi ze średnią dla remisów (czysta implementacja NumPy dla Spearmana)."""
    n = len(arr)
    order = np.argsort(arr, kind="mergesort")
    ranks = np.empty(n, dtype=np.float64)
    sorted_arr = arr[order]

    i = 0
    while i < n:
        j = i
        while j + 1 < n and sorted_arr[j + 1] == sorted_arr[i]:
            j += 1
        avg_rank = 0.5 * (i + j) + 1.0
        ranks[order[i : j + 1]] = avg_rank
        i = j + 1
    return ranks


def _estimate_mode(arr: np.ndarray) -> float:
    """Wyznacza dominantę (modalną) dla danych ciągłych."""
    if len(arr) == 0:
        return float("nan")
    max_abs = float(np.max(np.abs(arr)))
    decimals = 4 if max_abs < 1.0 else (3 if max_abs < 100.0 else 2)
    rounded = np.round(arr, decimals)
    vals, counts = np.unique(rounded, return_counts=True)
    max_count = int(np.max(counts))
    if max_count > 1:
        return float(vals[int(np.argmax(counts))])
    bins = min(50, max(5, int(math.sqrt(len(arr)))))
    hist, edges = np.histogram(arr, bins=bins)
    idx = int(np.argmax(hist))
    return float(0.5 * (edges[idx] + edges[idx + 1]))


def compute_descriptive_stats(values) -> dict:
    """Oblicza pełny zestaw statystyk opisowych dla serii wartości liczbowych."""
    arr = np.asarray([v for v in values if v is not None], dtype=np.float64)
    arr = arr[np.isfinite(arr)]
    n = int(arr.size)

    if n == 0:
        return {
            "count": 0,
            "min": float("nan"),
            "max": float("nan"),
            "mean": float("nan"),
            "median": float("nan"),
            "mode": float("nan"),
            "sd": float("nan"),
            "variance": float("nan"),
            "q1": float("nan"),
            "q2": float("nan"),
            "q3": float("nan"),
            "iqr": float("nan"),
            "p5": float("nan"),
            "p10": float("nan"),
            "p90": float("nan"),
            "p95": float("nan"),
        }

    q1, q2, q3 = np.percentile(arr, [25, 50, 75])
    p5, p10, p90, p95 = np.percentile(arr, [5, 10, 90, 95])
    ddof = 1 if n > 1 else 0

    return {
        "count": n,
        "min": float(np.min(arr)),
        "max": float(np.max(arr)),
        "mean": float(np.mean(arr)),
        "median": float(q2),
        "mode": _estimate_mode(arr),
        "sd": float(np.std(arr, ddof=ddof)),
        "variance": float(np.var(arr, ddof=ddof)),
        "q1": float(q1),
        "q2": float(q2),
        "q3": float(q3),
        "iqr": float(q3 - q1),
        "p5": float(p5),
        "p10": float(p10),
        "p90": float(p90),
        "p95": float(p95),
    }


def compute_comparison_stats(ref_values, test_values) -> dict:
    """
    Oblicza statystyki błędów i zgodności między serią referencyjną a testową:
    ME, MAE, RMSE, R2 (determinacji), Pearson r, Spearman rho.
    """
    r = np.asarray(ref_values, dtype=np.float64)
    t = np.asarray(test_values, dtype=np.float64)
    mask = np.isfinite(r) & np.isfinite(t)
    r = r[mask]
    t = t[mask]
    n = int(r.size)

    if n == 0:
        return {
            "count": 0,
            "me": float("nan"),
            "mae": float("nan"),
            "rmse": float("nan"),
            "r2": float("nan"),
            "pearson_r": float("nan"),
            "spearman_rho": float("nan"),
        }

    diff = t - r
    me = float(np.mean(diff))
    mae = float(np.mean(np.abs(diff)))
    rmse = float(np.sqrt(np.mean(diff ** 2)))

    ss_res = float(np.sum((r - t) ** 2))
    ss_tot = float(np.sum((r - np.mean(r)) ** 2))
    r2 = 1.0 - (ss_res / ss_tot) if ss_tot > 1e-15 else float("nan")

    if n > 1 and np.std(r) > 1e-15 and np.std(t) > 1e-15:
        pearson_r = float(np.corrcoef(r, t)[0, 1])
        rr = _rankdata_average(r)
        rt = _rankdata_average(t)
        spearman_rho = (
            float(np.corrcoef(rr, rt)[0, 1])
            if (np.std(rr) > 1e-15 and np.std(rt) > 1e-15)
            else float("nan")
        )
    else:
        pearson_r = float("nan")
        spearman_rho = float("nan")

    return {
        "count": n,
        "me": me,
        "mae": mae,
        "rmse": rmse,
        "r2": r2,
        "pearson_r": pearson_r,
        "spearman_rho": spearman_rho,
    }


def extract_raster_values(raster_path: str) -> np.ndarray:
    """Odczytuje tablicę wartości z pasma 1 rastra, zamieniając NoData na NaN."""
    ds = gdal.Open(raster_path, gdal.GA_ReadOnly)
    if ds is None:
        raise RuntimeError(f"Nie można otworzyć rastra: {raster_path}")
    band = ds.GetRasterBand(1)
    nodata = band.GetNoDataValue()
    arr = band.ReadAsArray().astype(np.float64)
    if nodata is not None and not math.isnan(nodata):
        arr[np.isclose(arr, nodata)] = np.nan
    ds = None
    return arr


def extract_vector_field_values(layer, field_name: str, id_field: str = "grid_id") -> dict:
    """Zwraca słownik {grid_id: wartość} z warstwy wektorowej."""
    out = {}
    has_id = layer.fields().indexOf(id_field) != -1
    for feat in layer.getFeatures():
        val = feat[field_name]
        if val is None:
            continue
        try:
            fval = float(val)
        except (TypeError, ValueError):
            fval = None
        if fval is not None and math.isfinite(fval):
            key = feat[id_field] if has_id else feat.id()
            out[key] = fval
    return out


def compare_vector_layers(ref_layer, test_layer, field_name: str, id_field: str = "grid_id") -> dict:
    """Porównuje dwie warstwy wektorowe siatki RI po wspólnym polu ID."""
    ref_map = extract_vector_field_values(ref_layer, field_name, id_field)
    test_map = extract_vector_field_values(test_layer, field_name, id_field)
    common_keys = sorted(set(ref_map.keys()) & set(test_map.keys()))
    ref_vals = [ref_map[k] for k in common_keys]
    test_vals = [test_map[k] for k in common_keys]
    return compute_comparison_stats(ref_vals, test_vals)


def compare_raster_files(ref_path: str, test_path: str) -> dict:
    """Porównuje dwa rastry o tych samych wymiarach piksel po pikselu."""
    r = extract_raster_values(ref_path)
    t = extract_raster_values(test_path)
    if r.shape != t.shape:
        raise ValueError(
            f"Rastry mają różne wymiary: referencyjny {r.shape} vs testowy {t.shape}. "
            "Do porównania rastrów wymagana jest ta sama siatka pikseli."
        )
    return compute_comparison_stats(r.ravel(), t.ravel())


DESC_LABELS = [
    ("count", "Liczba obserwacji (N)"),
    ("min", "Minimum"),
    ("max", "Maksimum"),
    ("mean", "Średnia (Mean)"),
    ("median", "Mediana (Q2)"),
    ("mode", "Modalna (Dominanta)"),
    ("sd", "Odchylenie standardowe (SD)"),
    ("variance", "Wariancja"),
    ("q1", "Kwartyl 1 (Q1 / P25)"),
    ("q3", "Kwartyl 3 (Q3 / P75)"),
    ("iqr", "Rozstęp międzykwartylowy (IQR)"),
    ("p5", "Percentyl 5 (P5)"),
    ("p10", "Percentyl 10 (P10)"),
    ("p90", "Percentyl 90 (P90)"),
    ("p95", "Percentyl 95 (P95)"),
]

COMP_LABELS = [
    ("count", "Liczba wspólnych par (N)"),
    ("me", "Mean Error (ME)"),
    ("mae", "Mean Absolute Error (MAE)"),
    ("rmse", "Root Mean Square Error (RMSE)"),
    ("r2", "Współczynnik determinacji (R²)"),
    ("pearson_r", "Korelacja Pearsona (r)"),
    ("spearman_rho", "Korelacja Spearmana (ρ)"),
]


def _fmt(val) -> str:
    if isinstance(val, int):
        return str(val)
    if val is None or (isinstance(val, float) and not math.isfinite(val)):
        return "—"
    return f"{val:.6f}"


def export_stats_csv(filepath: str, desc_stats: dict = None, comp_stats: dict = None, field_label: str = ""):
    """Eksportuje statystyki opisowe i/lub porównawcze do pliku CSV (UTF-8 BOM dla Excela)."""
    with open(filepath, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f, delimiter=";")
        writer.writerow(["Sekcja", "Metryka", "Wartość", "Pole/Opis"])
        if desc_stats:
            for key, label in DESC_LABELS:
                writer.writerow(["Statystyki opisowe", label, _fmt(desc_stats.get(key)), field_label])
        if comp_stats:
            for key, label in COMP_LABELS:
                writer.writerow(["Statystyki błędów (porównawcze)", label, _fmt(comp_stats.get(key)), field_label])


def format_stats_html(desc_stats: dict = None, comp_stats: dict = None, title: str = "Raport Relief Index") -> str:
    """Generuje czytelny raport HTML (dla Processing Viewer w QGIS)."""
    parts = [
        "<html><head><meta charset='utf-8'><style>",
        "body { font-family: sans-serif; margin: 16px; }",
        "h2 { color: #1e3a5f; } table { border-collapse: collapse; width: 100%; margin-bottom: 20px; }",
        "th, td { border: 1px solid #cbd5e0; padding: 6px 10px; text-align: left; }",
        "th { background-color: #edf2f7; }",
        "</style></head><body>",
        f"<h2>{title}</h2>",
    ]
    if desc_stats:
        parts.append("<h3>Statystyki opisowe</h3><table><tr><th>Metryka</th><th>Wartość</th></tr>")
        for key, label in DESC_LABELS:
            parts.append(f"<tr><td>{label}</td><td>{_fmt(desc_stats.get(key))}</td></tr>")
        parts.append("</table>")

    if comp_stats:
        parts.append("<h3>Statystyki błędów i zgodności (porównawcze)</h3><table><tr><th>Metryka</th><th>Wartość</th></tr>")
        for key, label in COMP_LABELS:
            parts.append(f"<tr><td>{label}</td><td>{_fmt(comp_stats.get(key))}</td></tr>")
        parts.append("</table>")

    parts.append("</body></html>")
    return "".join(parts)
