# geojson-label-outlines-yup-zip-i949

A label only. Reads **GeoJSON files whose features are told apart by `properties.label` and whose y axis points
up**, one file per z plane, as instance ids of one label on the pixel grid the file's own `bbox` states.

```
Segmentation Dataset/CL4/49/channel0.tif .. channel3.tif      the images of a sample (the raw's reader)
Segmentation Dataset/CL4/49/annotation.json                   its outlines: one plane of this array
Segmentation Dataset/CL4/50/annotation.json                   the next plane (this one starts with a UTF-8 BOM)
```

Each file is a `FeatureCollection` with `bbox: [0, 0, width - 1, height - 1]` and one feature per object:
`properties: {label: "nuclei"}` or `{label: "cyto"}`, and a `Polygon` or `LineString` geometry in pixels.

Why a new snippet: `geojson-polygons-zip-glob-i546` selects by `properties.classification.name` (every feature
here is unclassified to it), pairs files by stem (every file here is `annotation.json`) and takes y as pointing
down, which puts these outlines upside down; `geojson-polygons-tiff-grid` reads one file per array.

## urls and params

`urls`: the annotation files, usually one member glob (`<zip>::Segmentation Dataset/CL4/*/annotation.json`);
plain urls work too. macOS sidecars (`__MACOSX/`, `._name`) that a glob also matches are left out.

| param | meaning |
|---|---|
| `label` | the value of `properties.label` this array holds: `nuclei`. One array holds one label, because the outlines of different labels overlap (a nucleus lies in its cell). |
| `other_labels` | every other value the files hold, left out: `[cyto]`. `null` stands for features without a label. |
| `key` | regular expression searched in each file's name (the member's name with its folders), the group `(?P<z>...)` around the part that names the plane: `CL4/(?P<z>\d+)/annotation\.json$`. Planes are ordered by key, digit runs as numbers. |
| `pair_urls`, `pair_key` | the raw array's urls and its `key`: `open_array` checks that the raw's plane keys are the annotation files' plane keys. |

**How they are chosen, without `harness describe`.**

- `label`: leave it out and `open_array` raises with the labels of the first file and their feature counts
  (`'cyto' (11), 'nuclei' (14)`).
- `other_labels`: a feature whose label is neither `label` nor listed raises at read, with the labels of that
  file and their counts. So a label spelt another way in some file is an error, not a plane without objects.
- `key`: leave it out and the error says how the chosen files are named (`'Segmentation Dataset/CLN/N/
  annotation.json' (50 files, ...)`). Write it as the raw's `key` is written, around the same part of the path:
  `tiff-zip-channel-files-krokicki-104` orders its planes by the same rule (key order, digits as numbers), so
  the label's plane k is the raw's plane k. A file without a key, or two files with one key, raise.
- `pair_urls`, `pair_key`: copied from the raw entry (`urls`, `params.key`). Optional; with them a sample folder
  that lacks its annotation file or its images is named at open instead of shifting the planes. It costs no
  bytes beyond the zip's directory.

No `shape` param: the grid is `[bbox[3] + 1, bbox[2] + 1]` of the first file, and every other file's bbox must
state the same frame (it raises naming both otherwise). A file without such a bbox is refused: the frame is what
fixes the grid and the origin of the y axis.

## The array

- `zyx` `uint32`, `access: plane`, `voxel_size_nm: None` (the files state pixels only). `open_array` reads the
  zip's directory and fetches the first file for its bbox; `read` fetches the file of each plane it is asked for
  (whole, with `io.fetch`; the outlines of the last 8 planes are kept) and fills only the features whose bounding
  boxes reach into the region.
- **Ids**: a pixel holds the **1-based position of its feature in its file**, counted over the features of all
  labels, 0 where there is none. Ids restart in every plane and are not consecutive; the nuclei and the cells of
  a plane have different ids. Bind it as `segmentation_type: instance`.
- **Coordinates**: x to the right, **y up from the image's lower edge**: the pixel of row r and column c is the
  point `x = c, y = height - r`. A pixel belongs to a feature when that point lies inside its outline (even-odd
  rule over all its rings). A pixel point exactly on an outline is in on the outline's left and upper sides (as
  the image is seen) and out on its right and lower sides.
- **`LineString`**: an outline the annotation tool left open; it is closed from its last point to its first and
  filled like a `Polygon`. A `Polygon`'s ring is closed whether or not the file repeats its first point.
  `MultiPolygon` and holes are read (even-odd); any other geometry of the asked label raises, naming the feature.
- **Outlines beyond the frame** are cut at it: the hand-drawn outlines of cells at the border run past it (to
  x = -111 and y = 601 on a 512 grid in one file), so there is no check of the outlines against the frame; the
  bbox is the check.
- **Overlaps** within a label: the feature of the smaller area is kept (the larger is painted first), of two
  equal areas the later in the file.
- A `FeatureCollection` without features is a plane of zeros. An empty file, invalid JSON, a document that is
  not a `FeatureCollection`, a feature without geometry or with positions that are not numbers raise at read,
  naming the file and the feature.

## Tested on

`figshare-21702068-multichannel-reporter-cell-seg` (examples/): one zip, six sets of sample folders. All 205
`annotation.json` were fetched and read (146 MB inflated, about 20 MB over the network; up to 725 kB each).

- **The files.** All are `FeatureCollection`s with keys `type`, `features`, `bbox`; every feature has
  `properties.label` and nothing else. 24,353 features: 11,692 `nuclei`, 12,661 `cyto`, no other label. 60 files
  start with a UTF-8 BOM (all of CL2 and CL3, 10 of CL4, CL4/50 among them), 2 are indented. 19,381 features are
  `Polygon`s of one ring (459 not closed in the file, most of them mask-derived nuclei cut by the image border)
  and 4,972 are
  `LineString`s: all 1,110 of CL1_A2 and 3,862 in 20 files of CL4. A LineString's ends lie 2 px apart at the
  median and 14 px at the 90th percentile; 37 are open by more than half their extent (cells at the border, and a
  few stray strokes, which fill a sliver). `CL4/35` has no features (its images are dim), so that plane is zeros.
- **bbox.** `[0, 0, 511, 511]` in CL1_A1, CL4, CL5, `[0, 0, 1023, 1023]` in CL2, CL3, `[0, 0, 2043, 2047]` in
  CL1_A2, whose TIFFs are 2048 rows by 2044 columns: width - 1 first, as GeoJSON orders x, y.
- **Frame: y points up.** The match report took the coordinates for image pixels as written. Filled that way
  the masks do not lie on the cells. Correlation of the filled mask with the log intensity of the best channel,
  one sample per set, y as written against y up: CL4/50 cyto 0.02 / 0.59, CL1_A1/00 cyto 0.13 / 0.73, CL1_A2/03
  cyto -0.02 / 0.48, CL2/03 nuclei 0.01 / 0.57, CL3/10 cyto 0.05 / 0.29, CL5/20 cyto 0.00 / 0.47; mirrored in x,
  in both, or with x and y exchanged it stays below 0.07.
- **Frame: the offset.** The nuclei of CL2 and CL3 (4,121 features) are contours taken from a mask, all at
  integer positions: their x spans 0..1023 and their y 1..1024, which is the pixel indices 0..1023 in both axes
  only for `column = x, row = height - y`. That is the reading used. A scan of shifts in half pixels on 14
  samples of five sets agrees within its resolution: the cyto correlation of CL4 (4 samples) is 0.726 at this
  reading, 0.728 half a pixel up, 0.715 half a pixel down, 0.705 for `row = height - 1 - y`, 0.65 at 2.5 px;
  CL1_A1, CL5, CL2 and CL3 peak within one pixel of it, on a top that is flat over that pixel. For CL1_A2 a
  flip by the width (4 px less) scores
  lower than by the height (0.492 against 0.494 on one sample), a weak test on cells hundreds of pixels across;
  the bbox's y extent is what says height.
- **The fill**, every plane of the 12 labels of the example binding (410 planes, 225 M pixels) read through the
  loader, against a second fill written separately (the crossing count of every pixel point against every edge,
  feature by feature): 0 pixels differ. Three random crops of every plane, read by themselves, equal that part
  of the whole plane. The planes are read in order through one array, so the BOM file CL4/50 is read after
  CL4/49, which has none.
- **Coverage.** 9 of the 24,353 features keep no pixel (they enclose no pixel point or lie wholly under smaller
  ones; 2 polygons have 3 positions). Up to 410 ids in a plane.
- `harness smoke` on the example binding from an empty cache: ok, raw `[50,3,512,512]`, `[5,3,2048,2044]`,
  `[22,4,1024,1024]`, `[28,4,1024,1024]`, `[50,4,512,512]`, `[50,3,512,512]`, each with two labels of its z, y,
  x; no errors, 10.6 MB fetched. Warnings: `dtype uint32 is not the record's ['unknown']`, the record giving no
  dtype for polygon files. `harness crop --n 4`: 4 made; `harness verify` finds only `crop.json has no licence`,
  the issue's record block carrying none. The `harness preview` overlay of a CL2 crop, looked at, shows the
  nucleus outlines on the nuclei and the cell outlines around them.
- Run on zips made for the purpose, through the loader and the range server, against a brute-force fill in plain
  Python on a 40 x 60 grid: the y flip, integer and fractional outlines, closed and open rings, `LineString`s,
  an outline reaching beyond the frame, a `MultiPolygon` with a hole, a BOM file after an ordinary one, an
  indented file, a file without features, plane order 2 before 10, unlabelled features (`null`), sidecars in the
  glob, reads of sub-regions (int and slice indices, negative steps, empty ranges), and every error named above.

## Limits

- One annotation file per plane and one label per array. A dataset whose labels do not overlap still gets one
  array per label; there are no semantic ids.
- All files of one array state one frame; the sets of this dataset differ in size and are bound one by one.
- The direction of y and the offset are this dataset's (its annotation tool's), found as described above; a
  GeoJSON file with y down is another reader's (`geojson-polygons-zip-glob-i546`).
- The mask-derived nuclei of CL2 and CL3 are coarse contours (steps of 3 to 4 px) through pixel positions; which
  side of such a contour a pixel on it belongs to is this fill's rule, not the dataset's statement.
- A stray open stroke is filled as the sliver it closes to; a feature that encloses no pixel point draws
  nothing, and one lying wholly under smaller features of its label keeps no pixel.
- `MultiPolygon`, holes, `null` labels and plain (non-zip) urls were run on synthetic input only.
