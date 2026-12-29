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


def _empty_desc_stats() -> dict:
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


def compute_descriptive_stats(values) -> dict:
    """
    Oblicza pełny zestaw statystyk opisowych dla serii wartości liczbowych.
    Zoptymalizowane pod duże rastry (>100 mln pikseli): unika konwersji do listy Pythona
    oraz używa deterministycznej próbki 2 mln elementów wyłącznie dla percentyli i modalnej.
    """
    if isinstance(values, np.ndarray):
        flat = values.ravel()
        if np.issubdtype(flat.dtype, np.floating):
            arr = flat[np.isfinite(flat)]
        else:
            arr = flat.astype(np.float64)
            arr = arr[np.isfinite(arr)]
    else:
        arr = np.asarray([v for v in values if v is not None], dtype=np.float64)
        arr = arr[np.isfinite(arr)]

    n = int(arr.size)
    if n == 0:
        return _empty_desc_stats()

    v_min = float(np.min(arr))
    v_max = float(np.max(arr))
    v_mean = float(np.mean(arr, dtype=np.float64))
    ddof = 1 if n > 1 else 0
    v_var = float(np.var(arr, dtype=np.float64, ddof=ddof))
    v_sd = math.sqrt(max(0.0, v_var))

    max_exact = 2_000_000
    if n > max_exact:
        step = max(1, n // max_exact)
        sample = arr[::step].astype(np.float64, copy=False)
    else:
        sample = arr.astype(np.float64, copy=False)

    q1, q2, q3 = np.percentile(sample, [25, 50, 75])
    p5, p10, p90, p95 = np.percentile(sample, [5, 10, 90, 95])
    mode_val = _estimate_mode(sample)

    return {
        "count": n,
        "min": v_min,
        "max": v_max,
        "mean": v_mean,
        "median": float(q2),
        "mode": mode_val,
        "sd": v_sd,
        "variance": v_var,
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
    Bezpieczne pamięciowo dla bardzo dużych rastrów (np. 225 mln pikseli).
    """
    r_in = np.asarray(ref_values).ravel()
    t_in = np.asarray(test_values).ravel()
    mask = np.isfinite(r_in) & np.isfinite(t_in)
    r = r_in[mask]
    t = t_in[mask]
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

    chunk_sz = 4_000_000
    sum_diff = 0.0
    sum_abs = 0.0
    sum_sq = 0.0
    sum_r = 0.0
    sum_t = 0.0
    sum_r2 = 0.0
    sum_t2 = 0.0
    sum_rt = 0.0

    for i0 in range(0, n, chunk_sz):
        i1 = min(n, i0 + chunk_sz)
        rc = r[i0:i1].astype(np.float64, copy=False)
        tc = t[i0:i1].astype(np.float64, copy=False)
        dc = tc - rc
        sum_diff += float(np.sum(dc))
        sum_abs += float(np.sum(np.abs(dc)))
        sum_sq += float(np.sum(dc * dc))
        sum_r += float(np.sum(rc))
        sum_t += float(np.sum(tc))
        sum_r2 += float(np.sum(rc * rc))
        sum_t2 += float(np.sum(tc * tc))
        sum_rt += float(np.sum(rc * tc))

    me = sum_diff / n
    mae = sum_abs / n
    rmse = math.sqrt(max(0.0, sum_sq / n))

    mean_r = sum_r / n
    mean_t = sum_t / n
    ss_tot = max(0.0, sum_r2 - n * mean_r * mean_r)
    r2 = 1.0 - (sum_sq / ss_tot) if ss_tot > 1e-18 else float("nan")

    var_t = max(0.0, sum_t2 - n * mean_t * mean_t)
    denom = math.sqrt(ss_tot * var_t)
    if denom > 1e-18:
        cov_rt = sum_rt - n * mean_r * mean_t
        pearson_r = max(-1.0, min(1.0, cov_rt / denom))
    else:
        pearson_r = float("nan")

    max_spearman = 1_000_000
    if n > max_spearman:
        step = max(1, n // max_spearman)
        rs = r[::step].astype(np.float64, copy=False)
        ts = t[::step].astype(np.float64, copy=False)
    else:
        rs = r.astype(np.float64, copy=False)
        ts = t.astype(np.float64, copy=False)

    if rs.size > 1 and np.std(rs) > 1e-15 and np.std(ts) > 1e-15:
        rank_r = _rankdata_average(rs)
        rank_t = _rankdata_average(ts)
        spearman_rho = float(np.corrcoef(rank_r, rank_t)[0, 1])
    else:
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
    """Wczytuje tablicę wartości rastra (float32), zamieniając NoData na NaN."""
    ds = gdal.Open(raster_path, gdal.GA_ReadOnly)
    if ds is None:
        raise RuntimeError(f"Nie można otworzyć rastra: {raster_path}")
    band = ds.GetRasterBand(1)
    nodata = band.GetNoDataValue()
    arr = band.ReadAsArray().astype(np.float32)
    ds = None
    if nodata is not None and not math.isnan(nodata):
        arr[np.isclose(arr, float(nodata))] = np.nan
    return arr


def compare_raster_files(ref_raster_path: str, test_raster_path: str) -> dict:
    """Porównuje piksel po pikselu dwa rastry o identycznych wymiarach."""
    ref_arr = extract_raster_values(ref_raster_path)
    test_arr = extract_raster_values(test_raster_path)
    if ref_arr.shape != test_arr.shape:
        raise ValueError(
            f"Różne wymiary rastrów: referencyjny {ref_arr.shape} vs testowy {test_arr.shape}."
        )
    return compute_comparison_stats(ref_arr, test_arr)


def extract_vector_field_values(layer, field_name: str, id_field: str = "grid_id") -> dict:
    """Zwraca słownik {grid_id: wartość} dla wskazanego pola warstwy wektorowej."""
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


def compare_vector_layers(ref_layer, test_layer, field_name: str) -> dict:
    """Porównuje dwie warstwy siatki po wspólnym grid_id."""
    ref_map = extract_vector_field_values(ref_layer, field_name)
    test_map = extract_vector_field_values(test_layer, field_name)
    common_keys = sorted(set(ref_map.keys()) & set(test_map.keys()))
    if not common_keys:
        return compute_comparison_stats([], [])
    r_vals = [ref_map[k] for k in common_keys]
    t_vals = [test_map[k] for k in common_keys]
    return compute_comparison_stats(r_vals, t_vals)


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
    ("iqr", "Rozstęp ćwiartkowy (IQR)"),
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


def _fmt_num(val) -> str:
    if isinstance(val, int):
        return str(val)
    if val is None or (isinstance(val, float) and not math.isfinite(val)):
        return "—"
    return f"{val:.6f}"


def export_stats_csv(output_csv_path: str, desc_stats: dict = None, comp_stats: dict = None, label: str = ""):
    """Zapisuje raport statystyk opisowych i porównawczych do pliku CSV (UTF-8 BOM dla Excela)."""
    with open(output_csv_path, "w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.writer(fh, delimiter=";")
        writer.writerow(["Sekcja", "Statystyka", "Wartość", "Opis / Warstwa"])
        if desc_stats:
            for key, title in DESC_LABELS:
                writer.writerow(["Opisowe", title, _fmt_num(desc_stats.get(key)), label])
        if comp_stats:
            for key, title in COMP_LABELS:
                writer.writerow(["Porównawcze", title, _fmt_num(comp_stats.get(key)), label])


def format_stats_html(desc_stats: dict = None, comp_stats: dict = None, title: str = "Raport Relief Index") -> str:
    """Generuje czytelny raport HTML dla wyników Processing Toolbox."""
    parts = [
        "<html><head><meta charset='utf-8'><style>",
        "body{font-family:Segoe UI,Arial,sans-serif;margin:16px;color:#222;}",
        "h2{color:#1b4f72;} table{border-collapse:collapse;width:480px;margin-bottom:20px;}",
        "th,td{border:1px solid #ccc;padding:6px 10px;text-align:left;}",
        "th{background:#eaf2f8;}</style></head><body>",
        f"<h2>{title}</h2>",
    ]
    if desc_stats:
        parts.append("<h3>Statystyki opisowe</h3><table><tr><th>Miara</th><th>Wartość</th></tr>")
        for key, label in DESC_LABELS:
            parts.append(f"<tr><td>{label}</td><td>{_fmt_num(desc_stats.get(key))}</td></tr>")
        parts.append("</table>")
    if comp_stats:
        parts.append("<h3>Statystyki błędów i zgodności (porównawcze)</h3><table><tr><th>Miara</th><th>Wartość</th></tr>")
        for key, label in COMP_LABELS:
            parts.append(f"<tr><td>{label}</td><td>{_fmt_num(comp_stats.get(key))}</td></tr>")
        parts.append("</table>")
    parts.append("</body></html>")
    return "".join(parts)
