# geojson-polygons-zip-glob-i546

A label only. Reads **GeoJSON files of polygons, one file per image** (QuPath exports), as one z plane per
file on the pixel grid of the images they were drawn on: instance ids, or semantic ids when the binding lists the
classes. The images may lie in **another zip** than the GeoJSON files.

```
01_training_dataset_tif_ROIs.zip::01_training_dataset_tif_ROIs/training_set_metastatic_roi_001.tif     the image
01_training_dataset_geojson_nuclei.zip::training_set_metastatic_roi_001_nuclei.geojson                 its nuclei
01_training_dataset_geojson_tissue.zip::01_training_dataset_geojson_tissue/training_set_metastatic_roi_001_tissue.geojson
```

Each file is a `FeatureCollection` (a bare list of features or a single `Feature` is read too). A feature has a
`Polygon` or `MultiPolygon` geometry in pixels of its image and a class in `properties.classification.name`.

Why a new snippet: `geojson-polygons-tiff-grid` reads one GeoJSON and one TIFF per array and makes no semantic
ids; `geojson-polygons-png-grid` wants its grid image inside the GeoJSON's zip.

## urls and params

`urls`: the GeoJSON files, usually one member glob (`<zip>::<glob>`); plain urls and directory globs work too.

| param | meaning |
|---|---|
| `pair_urls` | the urls of the raw array the label pairs with, exactly as the raw's binding entry lists them (globs included). The planes are those images in the raw's order, and image `<stem>.<ext>` takes the GeoJSON named `<stem><suffix>.geojson` (or `.json`). Without `shape`, the first image must be a TIFF: its first page header gives the grid. |
| `suffix` | what a GeoJSON's stem adds to its image's stem: `_nuclei`. Default: nothing. |
| `shape` | `[y, x]`, the grid, when no TIFF gives it. No image is opened then. |
| `classes` | classification names in id order: the array becomes `uint8` semantic ids, a pixel holding the 1-based position of its feature's class in this list. `null` stands for features without a class. |
| `drop_classes` | classification names whose features are left out, in either form. |

One of `pair_urls` and `shape` must be set. With `shape` alone the planes are the GeoJSON files in the urls' own
order (each glob sorted by name).

**How they are chosen, without `harness describe`.**

- `pair_urls` is copied from the raw entry. Pairing is by stem, not by position, so the two zips need not sort
  alike. An image without a GeoJSON, or a GeoJSON without an image, raises at open and names them: a missing file
  is not read as an image without objects. Narrow the urls or `pair_urls` to the files that have a partner.
- `suffix`: leave it out and the error says what the GeoJSON stems add to the image stems they start with
  (`['_nuclei']`).
- `classes`: a feature whose class is neither in `classes` nor in `drop_classes` raises at read, and the error
  lists the names that file holds with their feature counts. A file that lacks some of the listed classes is not
  an error. The error speaks for one file only; the classes of all 205 files of the tested dataset are listed
  below.
- `shape`: the size of the raw's planes, as `harness smoke` reports it for the raw.

## The array

- `zyx` (`yx` for a single file), `access: plane`. `open_array` reads the zips' directories and, without `shape`,
  the first image. `read` fetches the GeoJSON of each plane it is asked for (whole, with `io.fetch`; the polygons
  of the last 8 planes are kept) and fills only the features whose bounding boxes reach into the region.
- **Instance form** (no `classes`): `uint32`; a pixel holds the **1-based position of its feature in its file**,
  0 where there is none. Ids restart in every plane. Bind it as `segmentation_type: instance`.
- **Semantic form** (`classes`): `uint8`; 0 where no feature lies.
- **Coordinates** are pixels of the image, x to the right, y down, an integer coordinate being a pixel corner
  (QuPath's convention; the tested files span 0 to 1024 on a 1024 grid). A pixel belongs to a feature when its
  **centre** lies inside, by the even-odd rule over all the feature's rings: a `Polygon`'s holes are holes, a
  `MultiPolygon` is the union of its parts. Rings are closed whether or not the file repeats the first point.
- **Overlaps**: the feature of the smaller area is kept (the larger is painted first), so an object lying inside
  another stays; of two equal areas the later in the file.
- **Frame check**: polygons that reach more than 1 pixel beyond the grid raise at read (a wrong pairing or
  `shape`, or coordinates of a larger slide).
- `voxel_size_nm`: what the first TIFF's `XResolution`, `YResolution` and `ResolutionUnit` (inch or centimetre)
  state, else `None`; `None` with `shape`. A TIFF written with a nominal resolution (72 dpi) states that, not the
  microscope's pixel size.
- Only the first image is opened. The size of the others is the raw reader's to check (`image-tiles-glob-*`
  raises on a file of another size); here the frame check is what notices a plane of another grid.

What raises at read, naming the file and the feature: an empty file, invalid JSON, an element that is not a
`Feature`, a kept feature without geometry or with a `Point`, `LineString` or other geometry (leave such classes
out with `drop_classes`), a ring of fewer than 3 positions. A `FeatureCollection` without features is a plane of
zeros: it says the image holds no object.

## Tested on

`zenodo-14869398-melanoma-he-nuclei-tissue` (examples/): 205 H&E ROIs of 1024 x 1024, each with a nuclei and a
tissue GeoJSON, in three zips. Every file of both GeoJSON zips was fetched and read (410 files, 346 MB inflated).

- **Pairing.** The 205 stems of the three zips are the same set, and the nuclei zip's directory is not in name
  order (it starts with `..._roi_100`). The label's planes follow the raw's 205 files, checked stem by stem.
- **The files.** All are `FeatureCollection`s whose features have `objectType: annotation` and a
  `classification.name`. Nuclei: 97,193 features, 168 to 1118 per file, 163 of them `MultiPolygon`, some with
  holes. Tissue: 1,288 features, 1 to 36 per file, 95 `MultiPolygon`, up to 31 holes in a polygon. Coordinates
  span 0 to 1024 (the tissue files reach x = -1); 10 % of the tissue numbers and 0.1 % of the nuclei
  numbers are fractional. No file is empty.
- **Classes found** (features): `nuclei_tumor` 57,234, `nuclei_lymphocyte` 21,643, `nuclei_histiocyte` 7,168,
  `nuclei_stroma` 3,856, `nuclei_epithelium` 2,211, `nuclei_apoptosis` 1,804, `nuclei_endothelium` 1,696,
  `nuclei_melanophage` 695, `nuclei_plasma_cell` 520, `nuclei_neutrophil` 366. Tissue (share of all pixels):
  `tissue_tumor` 69.7 %, `tissue_stroma` 25.1 %, `tissue_epidermis` 2.4 %, `tissue_blood_vessel` 1.5 %,
  `tissue_necrosis` 1.1 %, `tissue_white_background` 0.3 %; 15 different class sets among the 205 files, 32 files
  holding `tissue_tumor` alone. The record wrote the names it had not seen without their prefix; these are the
  strings in the files.
- **The fill**, all 205 planes of the three labels of the example binding, against a second fill written
  separately (the crossing count of every pixel centre against every edge, feature by feature): 0 pixels differ
  (215 M pixels per label).
- **Coverage.** The tissue polygons tile the image: 6,060 pixels in 22 planes lie in no feature (0.003 %) and
  45,740 under more than one (0.02 %). Nuclei overlap on 50,195 of 48.1 M labelled pixels (0.1 %). Every nucleus
  keeps pixels of its own but one of the 97,193, which encloses no pixel centre.
- **Frame**, on 6 ROIs against the raw (darkness = 255 - mean of R, G, B): 150.0 inside the nucleus label where
  the files put it and 101.3 outside; 144.6 to 148.6 with the label moved 3 pixels up, down, left or right, 119.9
  and 124.7 moved 15 pixels, 113.1 and 113.9 flipped in y or x, 114.5 with x and y exchanged. The `harness preview`
  overlay of a crop, looked at, shows the outlines on the nuclei.
- **The TIFF.** Each ROI is a deflated zip member (so it is fetched whole, the same fetch the raw reader makes):
  one page, 1024 x 1024, 4 samples of uint8, the 4th an alpha of 255 everywhere on the 6 planes read. Its tags
  state 44186 and 44185 pixels per centimetre: 226.3 nm, which the label reports; the record's 230 nm is the
  deposit's rounded text.
- `harness smoke` on the example binding from an empty cache: ok, raw `[205, 4, 1024, 1024]`, labels
  `[205, 1024, 1024]` three times, no errors, 4.4 MB fetched (about 3.3 MB of it the first TIFF). Warnings: `dtype
  uint32` / `uint8 is not the record's ['unknown']`, the record giving no dtype for polygons. `harness crop --n 4`:
  4 made, none rejected; `harness verify` finds only `crop.json has no licence`, the issue's record block
  carrying none.
- Run on zips made for the purpose, through the loader and the range server, against a brute-force fill in plain
  Python: fractional and integer outlines, holes, `MultiPolygon`s, rings closed and not, a polygon 1 pixel beyond
  the frame, `null` classes, `drop_classes`, images listed in another order than the GeoJSON files, `shape` with
  and without `pair_urls`, a single file, bare-list, single-`Feature` and old string-classification files, reads
  of sub-regions (int and slice indices, negative steps, empty ranges), and every error named above.

Cost: a plane costs its GeoJSON, one request (the nuclei files are 0.3 to 3.0 MB inflated, the tissue files up
to 2.9 MB). zenodo.org answered about half of the requests of this test with 429, which the harness waits
out: the 410 files took about half an hour.

## Limits

- One GeoJSON per image, paired by stem. A file that holds the objects of many images is not read.
- All images of one array have one size; images of differing size need a canvas reader.
- A feature that encloses no pixel centre draws nothing, and one lying wholly under smaller features keeps no
  pixel.
- Semantic ids hold up to 255 classes. Classification names are matched exactly; a derived class ("A: B") is
  one name.
- QuPath's own labelled-image export rounds edges with Java2D; this fill (pixel centre inside) can differ from
  it on outline pixels.
- `drop_classes`, the `shape` param and a TIFF resolution in inches were run on synthetic input only.
