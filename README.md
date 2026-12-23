# qgis-relief-index
QGIS 4.x plugin for calculating the Relief Index (RI) terrain intensity metric from DEM/DTM data.
# Relief Index (QGIS Plugin)

**Relief Index (RI)** is a QGIS 4.x plugin for quantitative geomorphometric analysis of terrain relief intensity from Digital Elevation Models (DEM/DTM).

It calculates the **Relief Index**:

$$RI = \frac{\sum L}{A}$$

defined as the total length of filtered contour lines ($\sum L$) per unit of valid DEM/DTM area ($A$) within a regular square or hexagonal grid.

## Key Features

- **Hybrid Architecture:**
  - Intuitive 5-tab GUI dialog accessible from the toolbar icon and `Raster -> Relief Index`.
  - 5 standalone **Processing Toolbox** algorithms for batch processing and the Graphical Modeler (`Calculate Relief Index`, `Focal Filter`, `Compare Statistics`, `Download GUGiK DEM`, and `Download Global DEM`).
- **Flexible Elevation Data Input:**
  - Load local DEM/DTM rasters (`.tif`, `.asc`, `.img`, `.vrt`).
  - Download Polish **GUGiK** DTM data (WCS 1 m / 5 m with automatic tiling and WFS Index sheet search/download/merge, EPSG:2180, PL-EVRF2007-NH).
  - Download 30 m global DEMs (**SRTM GL1**, **ALOS AW3D30**, **ASTER GDEM v3**, **Copernicus DEM GLO-30**) with one-click reprojection to a metric CRS (auto-UTM / EPSG:2180) and optional DEM resampling.
- **Contour Generation & Noise Filtering:**
  - Automatic removal of small contour artifacts using the $k \cdot \pi \cdot r$ threshold (where $r$ is pixel resolution) or a custom length threshold, optionally restricted to closed loops.
- **Basic Grid & Terrain Metrics:**
  - Square or hexagonal grids aligned to the DEM extent, with configurable minimum valid DEM coverage (`dem_pixel`).
  - Simultaneous calculation of 5 RI units (`RI_m_m2`, `RI_m_ar`, `RI_m_ha`, `RI_m_km2`, `RI_km_km2`), mean slope (`slope_mean`), and local relief (`H_min_mx`).
- **Two-Stage Focal Filtering & Comparison Mode:**
  - Apply moving-window focal filters (*Mean, Median, Gaussian, SD, Min, Max*) to the input DEM (**Stage A**) and/or the output RI raster (**Stage B**).
  - **Dual Run (Comparison Mode):** compare raw vs. smoothed results quantitatively using ME, MAE, RMSE, $R^2$, Pearson $r$, and Spearman $\rho$.
- **Outputs & Visualization:**
  - Export to GeoPackage (`.gpkg`), Shapefile (`.shp`), GeoTIFF (`.tif`, Float32, LZW), and CSV statistics reports.
  - Interactive histogram viewer with export to Excel (`.xlsx` with embedded chart), CSV, and PNG.
- **Bilingual Interface:** English (ENG) and Polish (PL).

## Requirements

- **QGIS 4.0** or newer (Qt6 / Python 3)

## Installation

### From the Official QGIS Plugin Repository
1. In QGIS, open **Plugins -> Manage and Install Plugins...**
2. Search for **Relief Index**.
3. Click **Install Plugin**.

### From ZIP File
1. Download the latest release `.zip` archive.
2. In QGIS, go to **Plugins -> Manage and Install Plugins... -> Install from ZIP**.
3. Select the `.zip` file and click **Install Plugin**.

## Usage

1. Open the plugin via the toolbar icon or **Raster -> Relief Index** (or use the algorithms in the **Processing Toolbox -> Relief Index**).
2. **Tab 1 (Input Data):** Select a local DEM layer/file or download elevation data from GUGiK / Global DEM services. Ensure the DEM uses a metric CRS.
3. **Tab 2 (Contours & Grid):** Set the contour interval, noise-filtering threshold, grid type (square/hexagonal), cell size, and minimum DEM coverage.
4. **Tab 3 (Focal Filters):** Optionally configure Stage A (input DEM smoothing), Stage B (output RI raster smoothing), and Comparison Mode.
5. **Tab 4 (Outputs & Save):** Choose output file paths (or leave empty for temporary layers) and optionally enable the histogram preview.
6. **Tab 5 (Statistics Report):** Review descriptive and comparison statistics and export them to CSV.

## Author & Contact

- **Author:** Bartłomiej Szypuła
- **Email:** bartlomiej.szypula@us.edu.pl
- **Issues & Bug Reports:** [GitHub Issues](https://github.com/barciuro/qgis-relief-index/issues)

## License

This plugin is free software; you can redistribute it and/or modify it under the terms of the **GNU General Public License v3.0 (GPL-3.0)**.
