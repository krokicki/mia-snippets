# geojson-polygons-paired-zip-krokicki-236

Reads GeoJSON polygon annotations as label planes when the annotations and the images they annotate are in
**different zips**: one GeoJSON file per image, one file per z plane, painted on the pixel grid of its image. It
is for QuPath-style exports, a `FeatureCollection` whose features are `Polygon` or `MultiPolygon` outlines in the
image's own pixel coordinates, with the class in `properties.classification.name`, where the GeoJSON is named
after its image plus a suffix: `cell_geojsons.zip::cell_geojsons/<roi>_cell.geojson` and
`tissue_geojsons.zip::tissue_geojsons/<roi>_tissue.geojson` for `ROIs_png.zip::images/<roi>.png`. It reads labels
only; the images are read with `jpeg-png-zip-rgb-glob` (or another reader that takes a zip and a glob).

`geojson-polygons-png-grid` looks for the PNG in the GeoJSON's own zip under the GeoJSON's own name, and raises
here (`no member 'images/metastasis_image_101_cell.png' in .../cell_geojsons.zip`).

- **URLs.** Each URL is a zip that holds GeoJSON files, as a plain `<zip url>`. Several zips are pooled, and a zip
  named twice raises. A member url (`<zip url>::<member or glob>`) raises with the reason: the harness's `fetch`
  and `stage` fetch every binding URL, so a zip is one download where a member glob is one request per file,
  and Zenodo counts requests.
- **`glob`** (needed) picks the GeoJSON members of each zip: an `fnmatch` pattern over member names (`*` also
  crosses `/`), e.g. `cell_geojsons/*_cell.geojson`. Folder entries are left out. Missing, or matching nothing, it
  raises with the zip's folders and their file counts per extension
  (`{'tissue_geojsons/*.geojson': 200}`), from which it is written.
- **`image`** names the images, as `<zip url>::<fnmatch pattern over its member names>`: the zip and the glob the
  raw array is bound with (`https://zenodo.org/records/10940194/files/ROIs_png.zip::images/*.png`). It decides
  three things:
  - *the planes and their order*: every match is one z plane, sorted by member name as strings, which is how a
    reader of that zip and glob orders its planes. The order of the GeoJSON names plays no part (it can differ:
    `a_1_cell` sorts after `a_10_cell`, `a_1.png` before `a_10.png`);
  - *the pairing*: a plane is painted from the GeoJSON whose name, folders and extension aside, is the image's
    name followed by `suffix`. Every image must have one and every GeoJSON an image; otherwise open raises,
    counting and naming the images without a GeoJSON and the GeoJSON files without an image. A subset is bound by
    narrowing both patterns (`images/primary_*.png` with `cell_geojsons/primary_*`);
  - *the grid*: a plane's height and width are those in its image's PNG header (IHDR). Every image must have the
    first one's size; another size raises at `read`, naming the file.
- **`suffix`** is what the GeoJSON's name carries after the image's name: `_cell`, `_tissue`; `''` by default. A
  GeoJSON whose name does not end with it raises.
- **`shape`** `[height, width]` gives the grid instead, for GeoJSON files that have no PNG to take it from. The
  planes are then the GeoJSON files in the order of their names with `suffix` removed, and nothing checks them
  against the raw, so the binding's `reasons` must say why that is the raw's order. Exactly one of `image` and
  `shape` is given.
- **Rasterisation.** Coordinates are x, y in pixels with the origin at the image's top-left corner and pixel
  (row r, column c) covering x in [c, c+1), y in [r, r+1): QuPath's convention, so a vertex may lie on the right
  or bottom edge (x = width). A pixel belongs to a feature when its centre (c + 0.5, r + 0.5) is inside the
  outline by the even-odd rule over all the feature's rings, so inner rings are holes and the parts of a
  `MultiPolygon` share one id. Rings are closed whether or not the file repeats the first position. Where
  features overlap, the one covering fewer pixels is painted on top (the later one in the file on a tie).
- **The edge of the grid.** A feature that crosses it is cut there: the pixels outside do not exist. (One tissue
  outline of the example runs along x = -1.) A feature that lies wholly outside the grid raises, because then the
  coordinates are not that image's pixels (whole-slide coordinates, another scale).
- **Ids.** Without `classes`: instance ids, each feature's 1-based number in its file's `features` list (ids
  start again at 1 in every plane; a feature that covers no pixel centre, or is covered wholly by smaller ones,
  leaves its number unused). With **`classes`**: semantic ids, the 1-based position of the feature's
  `properties.classification.name` (or a plain string `classification`) in the list. A feature whose class is not
  listed, or that has none, raises, and the error lists the classes of that file's features with their counts
  (`{'tissue_necrosis': 1, 'tissue_tumor': 1}`); a listed class that no feature has is allowed. 0 is background:
  the pixels no feature covers. A file with an empty `features` list is an all-background plane.
- **Refusals** (`ValueError`). A file that is not a JSON `FeatureCollection`; a feature whose geometry is not
  `Polygon` / `MultiPolygon` (points and lines enclose no pixels); a ring with fewer than 3 positions or
  non-finite coordinates; more than 65,535 features in one file; an image that is not a PNG.
- **Axes / dtype.** `zyx` (`yx` when there is one file), `uint16`. z is a stack of independent images in name
  order, not depth. **Voxel size:** `None`; GeoJSON carries none.
- **Access.** `plane`: any region of a plane costs its whole GeoJSON. The zips are opened with `io.open` and read
  by range with `zipfile` (members are inflated and CRC-checked by it), in `io`'s 1 MiB blocks: a plane costs the
  blocks its GeoJSON lies in and, with `image`, the one block that holds the first bytes of its PNG, which is a
  block the raw reader's read of that plane fetches too. Neighbouring files share blocks. A zip that is already
  in the cache whole (after `harness fetch`) is read in place; one that `io.open` cannot read by range
  (`NeedsFetch`) is staged whole with `io.fetch`. `open_array` reads the directory of every zip and the first
  plane's GeoJSON and PNG header; the last painted plane is kept.

## Choosing params

Nothing here needs `harness describe`.

- `glob`: bind without it and read the folders from the error, or `harness list <zip url>`.
- `image`: the raw's zip url, `::`, the raw's glob. `suffix`: compare one GeoJSON name with its image's name; a
  wrong one raises with the names that do not fit.
- `shape`: only when there is no PNG; from the record's shape of the raw.
- `classes`: the record's class ids in the record's order, when they are the names in the files. An error names
  the classes of the first file that holds another, with counts; a class that appears only in later files raises
  when its plane is read, so the full list comes from the record or from reading the files. Leave `classes` out
  for one id per polygon.

## Known limits

- The grid comes from a PNG header or from `shape`, not from a JPEG or TIFF, and the outlines must already be in
  the image's pixels: no offset, scale or downsample factor is applied.
- Only `properties.classification` is read. Other QuPath properties (`objectType`, `name`, measurements) and the
  feature `id` are ignored, so annotations and detections are painted alike.
- With `classes`, touching polygons of one class merge into one region, and where two classes overlap the
  smaller polygon wins; there is no class priority.
- `GeometryCollection`, points and lines raise instead of being skipped, and so does a class that is not listed:
  there is no way to leave a class as background.
- Instance ids are per file, not unique across planes.
- A polygon thinner than a pixel can miss every pixel centre and paint nothing.
- The pairing is by name only. Images or GeoJSON files in several folders with the same name raise.
- `shape`, several zips in one array, a zip that needs `io.fetch`, a single file (`yx`) and the refusals were
  exercised on local copies of the example's zips and on synthetic zips only; the example binds `image`.

## Example

`examples/zenodo-10940194-puma-melanoma-nuclei-tissue.yaml`: the PUMA melanoma training set on Zenodo
(record 10940194). `ROIs_png.zip` holds 200 H&E regions `images/{metastasis,primary}_image_<nnn>.png`
(1024x1024 RGBA), `cell_geojsons.zip` their nuclei (`cell_geojsons/<roi>_cell.geojson`, 95,311 features) and
`tissue_geojsons.zip` their tissue regions (`tissue_geojsons/<roi>_tissue.geojson`, 1,254 features). Bound as the
raw `zcyx (200, 3, 1024, 1024)` with two labels `zyx (200, 1024, 1024)`: the nuclei as instances, the tissue as
six classes.

What the files hold, read from all 400 of them: every document is a `FeatureCollection`; the nuclei are 95,150
`Polygon` and 161 `MultiPolygon` features, the tissue 1,160 and 94, all with `objectType` `annotation` and a
`classification.name`. The names are the record's class ids: `cell_tumor` 56,466, `cell_lymphocyte` 21,393,
`cell_histiocyte` 7,074, `cell_stroma` 3,805, `cell_epithelium` 1,847, `cell_endothelium` 1,641, `cell_apoptosis`
1,518, `cell_melanophage` 683, `cell_plasma_cell` 519, `cell_neutrophil` 365; `tissue_tumor` 626, `tissue_stroma`
288, `tissue_blood_vessel` 273, `tissue_epidermis` 43, `tissue_white_background` 15, `tissue_necrosis` 9.
Coordinates span 0..1024 in x and y, except one tissue outline (`metastasis_image_118`, feature 5) with five
vertices at x = -1, which is cut at the edge. A file holds 168 to 1,118 nuclei, or 1 to 36 tissue features.

Tested:

- *Against a second rasteriser.* Every plane of both zips was read through the snippet from local copies (the
  tissue classes and the nucleus instances with `image`, the ten nucleus classes with `shape`) and compared
  with a separate implementation that counts, row by row, the edge crossings to the right of each pixel centre:
  0 of 3 x 209,715,200 pixels differ. The tissue polygons leave 6,059 pixels of the 200 planes at 0; the nuclei
  cover 22.5%, and one of the 95,311 nuclei has no pixel of its own.
- *On Zenodo.* `harness smoke`: ok, raw `[200, 3, 1024, 1024]`, labels `[200, 1024, 1024]` twice, 8.2 MB fetched.
  `harness crop --n 4`: 4 of 4 crops (planes 35 and 139, `metastasis_image_136` and `primary_image_040`), none
  rejected for content or for lacking labels, 19.8 MB. `harness verify` found the PNGs, boxes and checksums in
  order; its one complaint, `crop.json has no licence`, is about the record block the test was run with.
- *Alignment.* In the four crops the mean raw value inside the painted nuclei is 0.43, 0.42, 0.68 and 0.66 of
  the crop's mean (H&E nuclei are dark), and 0.93 to 1.04 of it with the label flipped in y, flipped in x or
  transposed; shifted by 8 pixels it is already 0.64 to 0.84. The outlines of `harness preview` lie on the
  nuclei. The two planes are far apart in the stack, so the pairing by name holds as well.
- Zenodo answered many requests with 429 while this was tested (its limit counts every job behind one address);
  the harness waits those out, and a smoke took two to five minutes for a few seconds of work.

The example's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit that
adds it); a binding written by the worker names a commit that contains the snippet.
