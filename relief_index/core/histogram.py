import csv
import math
import zipfile
def _xml_escape(text: str) -> str:
    """Escapes special XML characters without importing xml.sax."""
    return (
        str(text)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&apos;")
    )
import numpy as np

from .statistics import extract_raster_values

try:
    import openpyxl
    from openpyxl.chart import BarChart, Reference
    from openpyxl.styles import Alignment, Font, PatternFill
    HAS_OPENPYXL = True
except ImportError:
    HAS_OPENPYXL = False


def _fmt_edge(val: float, span: float) -> str:
    if span < 0.01:
        return f"{val:.5f}"
    if span < 1.0:
        return f"{val:.4f}"
    if span < 100.0:
        return f"{val:.2f}"
    return f"{val:.1f}"


def compute_raster_histogram(raster_path: str, bins: int = 20, title: str = "") -> dict:
    """Oblicza histogram dla rastra wynikowego RI (z pominięciem NoData/NaN)."""
    bins = max(2, min(200, int(bins)))
    arr = extract_raster_values(raster_path).ravel()
    vals = arr[np.isfinite(arr)]
    n = int(vals.size)

    if n == 0:
        raise ValueError("Raster nie zawiera żadnych prawidłowych (niepustych) pikseli do wyznaczenia histogramu.")

    vmin = float(np.min(vals))
    vmax = float(np.max(vals))
    vmean = float(np.mean(vals))
    vmed = float(np.median(vals))
    vsd = float(np.std(vals, ddof=1 if n > 1 else 0))

    if math.isclose(vmin, vmax):
        half = 0.5 if vmin == 0.0 else abs(vmin) * 0.05
        counts, edges = np.histogram(vals, bins=bins, range=(vmin - half, vmax + half))
    else:
        counts, edges = np.histogram(vals, bins=bins)

    counts_list = [int(c) for c in counts]
    edges_list = [float(e) for e in edges]
    span = edges_list[-1] - edges_list[0]

    labels = []
    centers = []
    pcts = []
    cum_pcts = []
    running = 0.0
    for i in range(len(counts_list)):
        lo = edges_list[i]
        hi = edges_list[i + 1]
        labels.append(f"{_fmt_edge(lo, span)} – {_fmt_edge(hi, span)}")
        centers.append(0.5 * (lo + hi))
        p = (counts_list[i] / n) * 100.0
        running += p
        pcts.append(p)
        cum_pcts.append(min(100.0, running))

    return {
        "raster_path": raster_path,
        "title": title or "Histogram rastra wynikowego Relief Index (RI)",
        "count": n,
        "min": vmin,
        "max": vmax,
        "mean": vmean,
        "median": vmed,
        "sd": vsd,
        "bins": len(counts_list),
        "edges": edges_list,
        "counts": counts_list,
        "centers": centers,
        "labels": labels,
        "pcts": pcts,
        "cum_pcts": cum_pcts,
    }


def export_histogram_csv(filepath: str, hist_data: dict):
    """Eksportuje dane histogramu do pliku CSV (UTF-8 BOM dla Excela)."""
    with open(filepath, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f, delimiter=";")
        writer.writerow([
            "Klasa",
            "Przedział",
            "Od",
            "Do",
            "Środek przedziału",
            "Liczba pikseli",
            "Udział [%]",
            "Udział skumulowany [%]",
        ])
        for i in range(hist_data["bins"]):
            writer.writerow([
                i + 1,
                hist_data["labels"][i],
                f"{hist_data['edges'][i]:.6f}",
                f"{hist_data['edges'][i + 1]:.6f}",
                f"{hist_data['centers'][i]:.6f}",
                hist_data["counts"][i],
                f"{hist_data['pcts'][i]:.4f}",
                f"{hist_data['cum_pcts'][i]:.4f}",
            ])


def _export_excel_openpyxl(filepath: str, hist_data: dict):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Histogram_RI"

    title_font = Font(name="Calibri", size=13, bold=True, color="1E3A5F")
    header_font = Font(name="Calibri", size=10, bold=True, color="FFFFFF")
    header_fill = PatternFill(start_color="1E3A5F", end_color="1E3A5F", fill_type="solid")
    meta_bold = Font(name="Calibri", size=10, bold=True)

    ws["A1"] = hist_data["title"]
    ws["A1"].font = title_font

    meta_rows = [
        ("Liczba pikseli (N)", hist_data["count"]),
        ("Minimum", round(hist_data["min"], 6)),
        ("Maksimum", round(hist_data["max"], 6)),
        ("Średnia", round(hist_data["mean"], 6)),
        ("Mediana", round(hist_data["median"], 6)),
        ("Odchylenie std. (SD)", round(hist_data["sd"], 6)),
    ]
    for idx, (lbl, val) in enumerate(meta_rows, start=2):
        ws.cell(row=idx, column=1, value=lbl).font = meta_bold
        ws.cell(row=idx, column=2, value=val)

    start_row = 9
    headers = [
        "Klasa",
        "Przedział",
        "Od",
        "Do",
        "Środek",
        "Liczba pikseli",
        "Udział [%]",
        "Skumulowany [%]",
    ]
    for col_idx, h in enumerate(headers, start=1):
        cell = ws.cell(row=start_row, column=col_idx, value=h)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal="center")

    n_bins = hist_data["bins"]
    for i in range(n_bins):
        r = start_row + 1 + i
        ws.cell(row=r, column=1, value=i + 1)
        ws.cell(row=r, column=2, value=hist_data["labels"][i])
        ws.cell(row=r, column=3, value=round(hist_data["edges"][i], 6))
        ws.cell(row=r, column=4, value=round(hist_data["edges"][i + 1], 6))
        ws.cell(row=r, column=5, value=round(hist_data["centers"][i], 6))
        ws.cell(row=r, column=6, value=int(hist_data["counts"][i]))
        ws.cell(row=r, column=7, value=round(hist_data["pcts"][i], 4))
        ws.cell(row=r, column=8, value=round(hist_data["cum_pcts"][i], 4))

    col_widths = [8, 22, 13, 13, 13, 16, 13, 16]
    for col_idx, width in enumerate(col_widths, start=1):
        col_letter = openpyxl.utils.get_column_letter(col_idx)
        ws.column_dimensions[col_letter].width = width

    chart = BarChart()
    chart.type = "col"
    chart.style = 10
    chart.title = hist_data["title"]
    chart.y_axis.title = "Liczba pikseli"
    chart.x_axis.title = "Przedział wartości RI"
    chart.legend = None
    chart.gapWidth = 20

    data_ref = Reference(ws, min_col=6, min_row=start_row, max_row=start_row + n_bins)
    cats_ref = Reference(ws, min_col=2, min_row=start_row + 1, max_row=start_row + n_bins)
    chart.add_data(data_ref, titles_from_data=True)
    chart.set_categories(cats_ref)
    chart.width = 20
    chart.height = 12
    ws.add_chart(chart, "J2")

    wb.save(filepath)


def _export_excel_pure_ooxml(filepath: str, hist_data: dict):
    """
    Tworzy pełnoprawny plik Excel .xlsx z tabelą danych oraz natywnym wykresem słupkowym
    bez jakichkolwiek zewnętrznych bibliotek (fallback gdy brak openpyxl w QGIS).
    """
    sheet_name = "Histogram_RI"
    n_bins = hist_data["bins"]
    start_row = 9
    last_row = start_row + n_bins

    def _str_cell(ref: str, text: str) -> str:
        return f'<c r="{ref}" t="inlineStr"><is><t>{_xml_escape(str(text))}</t></is></c>'

    def _num_cell(ref: str, num) -> str:
        return f'<c r="{ref}"><v>{num}</v></c>'

    rows_xml = [f'<row r="1">{_str_cell("A1", hist_data["title"])}</row>']

    meta_rows = [
        (2, "Liczba pikseli (N)", hist_data["count"]),
        (3, "Minimum", round(hist_data["min"], 6)),
        (4, "Maksimum", round(hist_data["max"], 6)),
        (5, "Średnia", round(hist_data["mean"], 6)),
        (6, "Mediana", round(hist_data["median"], 6)),
        (7, "Odchylenie std. (SD)", round(hist_data["sd"], 6)),
    ]
    for rnum, lbl, val in meta_rows:
        rows_xml.append(f'<row r="{rnum}">{_str_cell(f"A{rnum}", lbl)}{_num_cell(f"B{rnum}", val)}</row>')

    headers = [
        ("A", "Klasa"),
        ("B", "Przedział"),
        ("C", "Od"),
        ("D", "Do"),
        ("E", "Środek"),
        ("F", "Liczba pikseli"),
        ("G", "Udział [%]"),
        ("H", "Skumulowany [%]"),
    ]
    hdr_cells = "".join(_str_cell(f"{col}{start_row}", txt) for col, txt in headers)
    rows_xml.append(f'<row r="{start_row}">{hdr_cells}</row>')

    for i in range(n_bins):
        r = start_row + 1 + i
        cells = "".join([
            _num_cell(f"A{r}", i + 1),
            _str_cell(f"B{r}", hist_data["labels"][i]),
            _num_cell(f"C{r}", round(hist_data["edges"][i], 6)),
            _num_cell(f"D{r}", round(hist_data["edges"][i + 1], 6)),
            _num_cell(f"E{r}", round(hist_data["centers"][i], 6)),
            _num_cell(f"F{r}", int(hist_data["counts"][i])),
            _num_cell(f"G{r}", round(hist_data["pcts"][i], 4)),
            _num_cell(f"H{r}", round(hist_data["cum_pcts"][i], 4)),
        ])
        rows_xml.append(f'<row r="{r}">{cells}</row>')

    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<cols>'
        '<col min="1" max="1" width="10" customWidth="1"/>'
        '<col min="2" max="2" width="24" customWidth="1"/>'
        '<col min="3" max="5" width="14" customWidth="1"/>'
        '<col min="6" max="8" width="16" customWidth="1"/>'
        '</cols>'
        f'<sheetData>{"".join(rows_xml)}</sheetData>'
        '<drawing r:id="rId1"/>'
        '</worksheet>'
    )

    cat_pts = "".join(
        f'<c:pt idx="{i}"><c:v>{_xml_escape(hist_data["labels"][i])}</c:v></c:pt>'
        for i in range(n_bins)
    )
    val_pts = "".join(
        f'<c:pt idx="{i}"><c:v>{int(hist_data["counts"][i])}</c:v></c:pt>'
        for i in range(n_bins)
    )
    chart_title = _xml_escape(hist_data["title"])
    chart_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<c:chartSpace xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<c:chart>'
        f'<c:title><c:tx><c:rich><a:bodyPr/><a:lstStyle/><a:p><a:r><a:t>{chart_title}</a:t></a:r></a:p></c:rich></c:tx><c:overlay val="0"/></c:title>'
        '<c:plotArea><c:layout/>'
        '<c:barChart><c:barDir val="col"/><c:grouping val="clustered"/><c:gapWidth val="20"/>'
        '<c:ser><c:idx val="0"/><c:order val="0"/>'
        f'<c:tx><c:strRef><c:f>{sheet_name}!$F${start_row}</c:f></c:strRef></c:tx>'
        '<c:spPr><a:solidFill><a:srgbClr val="2B6CB0"/></a:solidFill></c:spPr>'
        f'<c:cat><c:strRef><c:f>{sheet_name}!$B${start_row + 1}:$B${last_row}</c:f>'
        f'<c:strCache><c:ptCount val="{n_bins}"/>{cat_pts}</c:strCache></c:strRef></c:cat>'
        f'<c:val><c:numRef><c:f>{sheet_name}!$F${start_row + 1}:$F${last_row}</c:f>'
        f'<c:numCache><c:formatCode>General</c:formatCode><c:ptCount val="{n_bins}"/>{val_pts}</c:numCache></c:numRef></c:val>'
        '</c:ser><c:axId val="1001"/><c:axId val="1002"/></c:barChart>'
        '<c:catAx><c:axId val="1001"/><c:scaling><c:orientation val="minMax"/></c:scaling><c:delete val="0"/><c:axPos val="b"/>'
        '<c:title><c:tx><c:rich><a:bodyPr/><a:lstStyle/><a:p><a:r><a:t>Przedział wartości RI</a:t></a:r></a:p></c:rich></c:tx><c:overlay val="0"/></c:title>'
        '<c:tickLblPos val="nextTo"/><c:crossAx val="1002"/><c:crosses val="autoZero"/></c:catAx>'
        '<c:valAx><c:axId val="1002"/><c:scaling><c:orientation val="minMax"/></c:scaling><c:delete val="0"/><c:axPos val="l"/><c:majorGridlines/>'
        '<c:title><c:tx><c:rich><a:bodyPr/><a:lstStyle/><a:p><a:r><a:t>Liczba pikseli</a:t></a:r></a:p></c:rich></c:tx><c:overlay val="0"/></c:title>'
        '<c:tickLblPos val="nextTo"/><c:crossAx val="1001"/><c:crosses val="autoZero"/></c:valAx>'
        '</c:plotArea><c:plotVisOnly val="1"/></c:chart></c:chartSpace>'
    )

    drawing_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<xdr:wsDr xmlns:xdr="http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<xdr:twoCellAnchor>'
        '<xdr:from><xdr:col>9</xdr:col><xdr:colOff>0</xdr:colOff><xdr:row>1</xdr:row><xdr:rowOff>0</xdr:rowOff></xdr:from>'
        '<xdr:to><xdr:col>21</xdr:col><xdr:colOff>0</xdr:colOff><xdr:row>24</xdr:row><xdr:rowOff>0</xdr:rowOff></xdr:to>'
        '<xdr:graphicFrame macro=""><xdr:nvGraphicFramePr><xdr:cNvPr id="2" name="Wykres Histogram RI"/><xdr:cNvGraphicFramePr/></xdr:nvGraphicFramePr>'
        '<xdr:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/></xdr:xfrm>'
        '<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/chart">'
        '<c:chart xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart" r:id="rId1"/>'
        '</a:graphicData></a:graphic></xdr:graphicFrame><xdr:clientData/></xdr:twoCellAnchor></xdr:wsDr>'
    )

    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '<Override PartName="/xl/drawings/drawing1.xml" ContentType="application/vnd.openxmlformats-officedocument.drawing+xml"/>'
        '<Override PartName="/xl/charts/chart1.xml" ContentType="application/vnd.openxmlformats-officedocument.drawingml.chart+xml"/>'
        '</Types>'
    )

    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        '</Relationships>'
    )

    workbook_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f'<sheets><sheet name="{sheet_name}" sheetId="1" r:id="rId1"/></sheets>'
        '</workbook>'
    )

    workbook_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
        '</Relationships>'
    )

    sheet_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/drawing" Target="../drawings/drawing1.xml"/>'
        '</Relationships>'
    )

    drawing_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/chart" Target="../charts/chart1.xml"/>'
        '</Relationships>'
    )

    with zipfile.ZipFile(filepath, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types.encode("utf-8"))
        zf.writestr("_rels/.rels", root_rels.encode("utf-8"))
        zf.writestr("xl/workbook.xml", workbook_xml.encode("utf-8"))
        zf.writestr("xl/_rels/workbook.xml.rels", workbook_rels.encode("utf-8"))
        zf.writestr("xl/worksheets/sheet1.xml", sheet_xml.encode("utf-8"))
        zf.writestr("xl/worksheets/_rels/sheet1.xml.rels", sheet_rels.encode("utf-8"))
        zf.writestr("xl/drawings/drawing1.xml", drawing_xml.encode("utf-8"))
        zf.writestr("xl/drawings/_rels/drawing1.xml.rels", drawing_rels.encode("utf-8"))
        zf.writestr("xl/charts/chart1.xml", chart_xml.encode("utf-8"))


def export_histogram_excel(filepath: str, hist_data: dict):
    """Eksportuje dane i natywny wykres słupkowy histogramu do pliku Excel (.xlsx)."""
    if not filepath.lower().endswith(".xlsx"):
        filepath = filepath + ".xlsx"
    if HAS_OPENPYXL:
        _export_excel_openpyxl(filepath, hist_data)
    else:
        _export_excel_pure_ooxml(filepath, hist_data)
    return filepath
