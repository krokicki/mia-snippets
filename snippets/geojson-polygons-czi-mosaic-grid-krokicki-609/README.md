# geojson-polygons-czi-mosaic-grid-krokicki-609

Fills the polygons of one **GeoJSON** file onto the pixel grid of the tiled **Zeiss CZI** mosaic they were drawn
on, as a `yx` `uint32` label of instance ids. Written for laser-microdissection contours exported with their
slide scans (S-BIAD2869: one FeatureCollection per cell type, features with `properties.name` `Shape_N` and
`well`, no class and no id).

`urls: [<one .geojson or .json>, <its .czi>]`, in any order (a glob that matches one file is taken), no params.

## What is read

- **The CZI, for the grid only.** The `ZISRAWFILE` header, the `ZISRAWDIRECTORY` subblock directory and the
  `ZISRAWMETADATA` XML, by byte range, at open (1 to 4 MiB a file here); never a pixel, so the tiles' compression
  and pixel type do not matter. The grid is the one the raw form of `czi-jxr-mosaic-halo-xml` stitches, computed
  the same way (the parser is that snippet's, without the tile decoding): the bounding box of the
  full-resolution subblocks (pyramid subblocks, which store fewer pixels than they cover, are skipped), so
  `shape` is that reader's y and x, and `voxel_size_nm` is `Metadata/Scaling/Items/Distance[@Id=X|Y]/Value`
  (metres) times 1e9. A file whose tiles span several scenes, z planes or time points is refused, as that reader
  refuses it.
- **The GeoJSON, whole, on the first `read`** (`io.fetch`), then decoded as a stream: 8 MiB of text at a time,
  one feature at a time, so a file of several hundred MB never becomes one string or one tree of objects. What is
  kept is the non-horizontal edges of the polygons (4 float64 an edge) and a bounding box per feature. Accepted:
  a `FeatureCollection` (its `features`, whatever keys stand before or after them), a bare list of features, or
  one `Feature`; `Polygon` and `MultiPolygon` geometries, with holes.
- **Access `chunk`.** After that first parse a read fills only the features whose boxes meet its region. The
  planes here hold 1.3e9 to 1.5e10 pixels: a reader that had to be asked for a whole plane could not be held.

## The label

- **Id = the feature's 1-based position in the file**, 0 where no feature covers the pixel. The files give no
  other identity (`name` is `Shape_<position>`). Where two features overlap, the later one is kept. Ids of
  several files on one slide are separate numberings: bind each file as its own label array with its own
  `label_key`.
- **Fill rule.** A pixel belongs to a feature when its centre lies inside the feature's polygon, even-odd over
  all its rings (a second ring is a hole). Vertex `[x, y]`: x to the right, y down, from the corner of the
  stitched mosaic, an integer coordinate being a pixel corner.
- **What a feature is** is the deposit's matter, not the format's: a single segmented cell in some files, in
  others a hand-drawn region or a piece of a larger structure cut to at most 1023 pixels a side for the
  microdissection (see "Tested on").

## The coordinate frame, and what is refused

A GeoJSON file does not say which image its numbers count pixels of, and this snippet has no param to move, scale
or transpose a file: it presents coordinates as pixels of the paired mosaic or not at all.

- **Refused at open: a CZI whose tiles do not start at 0, 0.** The frame was checked against pixels only on files
  whose tile corner and own origin are the same point; where they differ, which of the two contours count from
  is not known (here: `RVE_capillaries_stitched.czi`, tiles from x -113742, y 51610).
- **Refused at the first read: polygons that reach more than 1 pixel outside the grid**, with their extent and
  the grid's in the error. Such a file was drawn in another frame or on another slide (here:
  `SGL_largeducts.geojson`, x to 138376 on a mosaic 125130 wide).
- **Refused at the first read:** a feature that is not a `Feature`, a geometry that is not a `Polygon` or
  `MultiPolygon` (a point or a line encloses no pixels), a ring that is not 3 or more finite positions, a file
  that holds no polygon, text that is not JSON (with the character position).
- **Not caught: a file that lies inside the grid in another frame.** Extents cannot tell a contour that is 60
  pixels off, or one drawn on another scan of the same slide, from one that fits. **Bind a file only after its
  contours were compared with the pixels**, as under "Tested on": of the 27 files of the tested deposit, most of
  those compared were found NOT to sit on the deposited image, the record's sample among them.

## Known limits

- Tested on real data: `Polygon` features of one ring in GDAL-written FeatureCollections (one feature a line),
  float vertices. `MultiPolygon`, holes, the list and lone-Feature forms, compact and indented JSON and a byte
  order mark were run on synthetic input only.
- A polygon that crosses itself is filled even-odd: a loop inside the outline is a hole.
- The first read of a label costs the whole GeoJSON: its bytes, and about 1 s per 60 MB to decode.
- The frame check behind a binding is a correlation over windows of 1024 pixels: it resolves a few pixels, not
  half a pixel, and whether an integer vertex is a pixel corner or a pixel centre is not known.
- A CZI of several scenes is refused, not read as one canvas.

## Tested on

`s-biad2869-human-protein-atlas-cell-contours` (examples/): 21 stitched CZI mosaics (2 to 4 channels, 33634 x
38294 to 122436 x 119708 px, 172.5 nm; tiles of 3008 x 4096 or 2236 x 2236 px, overlapping, JPEG XR in 5 files
and uncompressed in 16) and 27 contour GeoJSON files (1.4 to 567 MB), GDAL-written FeatureCollections of
one-ring Polygons with `properties` `name` (`Shape_N`) and `well`.

**Grid.** For every pair opened, `shape` and `voxel_size_nm` equal those of `czi-jxr-mosaic-halo-xml`'s raw
form on the same CZI. 20 of the 21 CZIs have their tiles at 0, 0; `RVE_capillaries_stitched.czi` has them at
x -113742, y 51610 and is refused.

**Large file.** `LIV_hepatocytes.geojson` (567,043,704 bytes): 26,022 polygons, 11.3 million edges, parsed in 9 s
after the fetch, 0.8 GB peak memory; reads of 256 x 256, 2048 x 2048 and 8192 x 8192 px in the densest area take
under 0.01 s, 0.04 s and 1.5 s (2,610 ids in the last).

**Frame check, per file.** The deposit does not state the contours' frame, and it is not one frame for all its
files, so each file was compared with pixels. In 2 windows of 1024 x 1024 px per file (each inside one tile, far
apart, where the file has most contours) the filled label and its outlines were cross-correlated with every
channel of the raw, both high-pass filtered (a 5 px mean minus an 81 px mean), over shifts of -200 to 200 px in y
and x. z is a peak's height over the standard deviation of that map. A file is bound when in both windows the
highest peak of all channels and both forms lies within 8 px of zero shift with z >= 6. The table gives that
peak per window, with the z at zero shift (the highest within 2 px of it), the form (`fill` or `edge`) and the
channel:

| GeoJSON | CZI stem (`_stitched.czi`) | polygons | median box (px) | highest peak (dy, dx) per window | |
|---|---|---|---|---|---|
| `BM_neutrophiles.geojson` | `BM_neutrophiles` | 7574 | 84 x 82 | z 10.8 at (4, -2), 10.6 at 0, 0 (edge, c0); z 11.4 at (-3, -2), 11.4 at 0, 0 (fill, c0) | **bound** |
| `CER_microglia.geojson` | `CER_microglia` | 2071 | 221 x 239 | z 7.7 at (-7, 1), 7.5 at 0, 0 (edge, c0); z 7.6 at (2, 0), 7.6 at 0, 0 (edge, c0) | **bound** |
| `CER_neurons.geojson` | `CER_neurons` | 4724 | 103 x 105 | z 8.4 at (-3, -1), 8.4 at 0, 0 (edge, c1); z 6.5 at (2, -7), 6.4 at 0, 0 (edge, c0) | **bound** |
| `K5_smoothmuscle.geojson` | `K5_smoothmuscle` | 4497 | 81 x 75 | z 11.9 at (-2, 1), 11.9 at 0, 0 (edge, c0); z 11.3 at (2, 2), 11.3 at 0, 0 (edge, c0) | **bound** |
| `KIR_distal.geojson` | `KIR_proximal_distal_collectingducts` | 2180 | 235 x 245 | z 10.8 at (-1, 0), 10.8 at 0, 0 (edge, c0); z 8.5 at (-7, -2), 7.6 at 0, 0 (edge, c0) | **bound** |
| `KIR_glomeruli.geojson` | `KIR_glomeruli` | 113 | 680 x 637 | z 10.4 at (0, 0), 10.4 at 0, 0 (fill, c0); z 9.1 at (0, -1), 9.1 at 0, 0 (fill, c0) | **bound** |
| `LN_B.geojson` | `LN_CD4_CD8_B` | 7345 | 74 x 74 | z 10.9 at (1, -2), 10.9 at 0, 0 (fill, c0); z 11.6 at (0, 0), 11.6 at 0, 0 (fill, c0) | **bound** |
| `LN_CD4.filtered.geojson` | `LN_CD4_CD8_B` | 6939 | 68 x 69 | z 6.1 at (4, -8), 5.6 at 0, 0 (edge, c2); z 6.9 at (-4, -3), 6.9 at 0, 0 (fill, c1) | **bound** |
| `LN_CD8.geojson` | `LN_CD4_CD8_B` | 6887 | 67 x 68 | z 12.5 at (-1, -4), 12.4 at 0, 0 (fill, c3); z 12.5 at (-1, -1), 12.5 at 0, 0 (fill, c3) | **bound** |
| `LN_macrophages.geojson` | `LN_macrophage` | 4558 | 100 x 103 | z 12.8 at (-6, 5), 12.0 at 0, 0 (edge, c0); z 13.3 at (-4, 1), 13.2 at 0, 0 (edge, c0) | **bound** |
| `Lung_alveolar1.geojson` | `LUN_alveolarT1` | 11894 | 62 x 67 | z 11.9 at (-3, 6), 11.5 at 0, 0 (fill, c0); z 11.9 at (-2, 5), 11.7 at 0, 0 (fill, c0) | **bound** |
| `CER_astrocytes.geojson` | `CER_astrocytes` | 413 | 349 x 406 | z 9.3 at (56, -6), 0.6 at 0, 0 (fill, c0); z 5.0 at (-107, 87), 0.3 at 0, 0 (edge, c1) | left out |
| `FTU_ciliated.geojson` | `FTU_ciliated_secretory` | 9229 | 77 x 82 | z 4.5 at (11, -55), 0.6 at 0, 0 (edge, c0); z 6.6 at (-199, 5), 0.3 at 0, 0 (fill, c0) | left out |
| `KIR_collectingducts.geojson` | `KIR_proximal_distal_collectingducts` | 148 | 306 x 433 | z 11.9 at (186, 200), 1.3 at 0, 0 (edge, c1); z 7.0 at (-89, -106), 1.1 at 0, 0 (edge, c1) | left out |
| `Lung_alveolar2.geojson` | `LUN_alveolarT2` | 9963 | 71 x 76 | z 10.9 at (-7, -1), 9.5 at 0, 0 (edge, c0); z 9.8 at (14, 5), 5.9 at 0, 0 (edge, c0) | left out |
| `OVA_granulosa.geojson` | `OVA_granulosa` | 30 | 305 x 320 | z 7.6 at (-59, 61), 0.3 at 0, 0 (fill, c0) (one window) | left out |
| `OVA_oocyte.geojson` | `OVA_oocyte_C` | 57 | 219 x 223 | z 7.3 at (-10, -10), 6.6 at 0, 0 (edge, c0); z 5.5 at (2, -16), 4.5 at 0, 0 (edge, c0) | left out |
| `PAN_islet.geojson` | `PAN_epithelial_islets` | 226 | 571 x 587 | z 5.4 at (40, -15), 3.9 at 0, 0 (edge, c1); z 4.3 at (144, 108), 0.6 at 0, 0 (edge, c3) | left out |
| `SKA_keratinocytes.geojson` | `SKA_keratinocytes_B` | 3637 | 62 x 67 | z 4.1 at (6, -82), 2.4 at 0, 0 (edge, c3); z 4.5 at (27, -159), 0.6 at 0, 0 (edge, c3) | left out |

So 11 of the 19 files compared sit on their image, with no offset that this check resolves (about 8 px, 1.4 um:
the peaks of cell-sized contours are that broad). The others:

- `SKA_keratinocytes.geojson`, the record's sample, fits `SKA_keratinocytes_B_stitched.czi` nowhere: no peak in
  the two windows above, none in three windows of 2048 px searched to 600 px, and in an overlay the outlines of a
  sheet of cells lie across unrelated tissue. The file itself shows why: its vertices are integer pixel outlines
  passed through an affine map (one pixel step is 0.999393 along x and 1.000007 along y, with shear 0.00018 and
  0.00038, the same for every edge), so the contours were moved from the image they were segmented on to another
  one by a 3-point fit. The slide's `calibration_points.csv` (napari points, `axis-0` = y) reaches row 34172 of
  a mosaic 33634 rows high, where the other slides' points lie inside their mosaics. Which image the contours
  fit is not in the deposit.
- `OVA_granulosa` is about (-60, 65) px off (a second window of 2048 px gave (-66, 71)); `CER_astrocytes` 56 px
  in one window; `KIR_collectingducts` and `FTU_ciliated` show nothing at zero shift; `Lung_alveolar2` fits in one
  window and is 14 px off in the other.
- `PAN_islet` and `OVA_oocyte` are not established: large hand-drawn regions give this check no sharp peak.
- `SGL_largeducts.geojson` is refused by the snippet (x 20835..138376, y -59..98171 on 125130 x 107576 px).
- Not compared with pixels: `FTU_secretory`, `ICM_skeletalmyofibers`, `KIR_proximal`, `PAN_epi`,
  `RVE_cardiomyocytes`, `LIV_hepatocytes`, and `RVE_capillaries` (refused at open).

**Fill and parser**, on synthetic input: 60 polygons (float and integer vertices, 3 to 40 corners, holes,
MultiPolygons, overlaps) against a per-pixel even-odd test of pixel centres: equal on every pixel, for the whole
grid and for 300 random sub-regions (strided, in small batches); the stream parser returns the same features as
`json.loads` for GDAL-style, compact and indented text, a bare list and a byte order mark, with the text cut
into chunks of 1, 7, 64 and 1000 characters; truncated text, text that is not JSON, a Point feature, a file
without polygons, a bare geometry and a polygon outside the grid are each refused with the reason.
