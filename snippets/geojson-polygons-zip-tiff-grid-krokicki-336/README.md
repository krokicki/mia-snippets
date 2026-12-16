# geojson-polygons-zip-tiff-grid-krokicki-336

Reads GeoJSON polygon annotations as label planes: one GeoJSON file per image, one file per z plane (no z axis
for a single file), filled onto the pixel grid of the TIFF image the file annotates. It is for QuPath-style
exports, a `FeatureCollection` whose features are `Polygon` or `MultiPolygon` outlines in the image's own pixel
coordinates, with the class in `properties.classification.name`. It reads labels only; the TIFFs themselves are
read by a raw snippet such as `image-tiles-glob-krokicki-9`.

It differs from the two GeoJSON snippets before it in three ways:

- the images may lie **in another zip** than the GeoJSONs (`geojson-polygons-png-grid` takes a path inside the
  GeoJSONs' own container, and PNGs);
- it takes **a glob of files**, one per plane (`geojson-polygons-tiff-grid` takes one GeoJSON and one TIFF per
  array);
- with `classes` it gives **semantic ids in which a file may lack a class**, and checks the list against every
  file when the array is opened.

## What it reads

- **URLs.** Each url is a zip member `<zip url>::<member>`, a zip member glob `<zip url>::<pattern>`, a glob over
  an HTTP directory index `<dir url>/::<pattern>` (`fnmatch` syntax; `*` also crosses `/`) or a plain file. A
  glob is expanded with `io.expand`; a file named twice raises.
- **`image`** (needed by every array). The TIFF images, written as a binding url of their own, usually the glob
  the raw is bound with: `https://host/images.zip::images/*.tif*`. It may name another zip, or another folder of
  the same one. Only the first page header of a TIFF is used (ImageLength, ImageWidth). A file that is not a
  TIFF raises.
- **`suffix`.** A GeoJSON belongs to the image of its name: the file name without folder and extension, less
  `suffix`. With `suffix: _nuclei`, `<roi>_nuclei.geojson` pairs with `<roi>.tif`, and with `<roi>.tiff` just the
  same, since the extension is not part of the name. Without `suffix` the two files have one name. Every GeoJSON
  must have an image; an image without a GeoJSON is not a plane of the array.
- **Plane order.** The planes are in the order **the images** sort in (`io.expand` of `image`), not the
  GeoJSONs: that is the order of a raw bound by the same glob, and the two orders can differ (`roi_1.tif` sorts
  before `roi_10.tif`, `roi_10_nuclei.geojson` before `roi_1_nuclei.geojson`). When every image has a GeoJSON,
  plane k of this array is plane k of that raw. The snippet does not see the raw array, so the binding's
  `reasons` must say that the raw is bound by the same files.
- **Rasterisation.** Coordinates are x, y in pixels with the origin at the image's top-left corner and pixel
  (row r, column c) covering x in [c, c+1), y in [r, r+1): QuPath's convention, so a vertex may lie on the right
  or bottom edge (x = width). A pixel belongs to a feature when its centre (c + 0.5, r + 0.5) is inside the
  outline by the even-odd rule over all the feature's rings, so inner rings are holes and the parts of a
  `MultiPolygon` share one id. Rings are closed whether or not the file repeats the first position.
- **Overlaps.** Features are filled largest first (by the area of their outlines less their holes), so where two
  overlap the smaller one is on top; of two equal ones the later in the file. An overlapped pixel carries one
  value, and the other feature's claim to it is lost.
- **Ids.** Without `classes`: instance ids, `uint32`, each feature's 1-based number in its file's `features`
  list. Ids start again at 1 in every plane, and a feature that covers no pixel centre leaves its number unused.
  With **`classes`**: semantic ids, `uint8`, the 1-based position of the feature's
  `properties.classification.name` (or a plain string `classification`) in the list; `null` in the list stands
  for features without classification. A listed class that a file lacks is fine: that plane simply has no pixel
  of it. 0 is background, the pixels no feature covers. A file with an empty `features` list is an
  all-background plane.
- **The frame is checked.** An outline may reach 1 pixel beyond its image (annotations drawn to the border do:
  one feature of the example starts at x = -1) and is cut there. One that reaches further raises: the
  coordinates are then not that image's pixels (whole-slide coordinates, another downsample). No offset or scale
  is applied.
- **Refusals** (`ValueError`). A file that is not JSON, or not a `FeatureCollection`, a list of features or a
  `Feature`; a feature whose geometry is not `Polygon` / `MultiPolygon` (points and lines enclose no pixels); a
  ring with fewer than 3 positions or non-finite coordinates; an image whose size is not the first image's (at
  `read` of its plane); two images of one name, or two GeoJSONs for one image.
- **Axes / dtype.** `zyx` (or `yx`), `uint32` or `uint8`. **Voxel size:** `None`. A GeoJSON carries none, and
  the resolution tags of the TIFF are the raw's to report.
- **Access.** `plane`: any region of a plane costs its whole GeoJSON. `read` fills only the features whose
  bounding box reaches the region asked for, and keeps the last file parsed.

## What is read when

A host that limits requests makes a job wait for each one. Zenodo answered 2 of 3 requests with 429 while this
snippet was written, and `io.fetch` of some 80 GeoJSON members, one request each, took 10 minutes. So GeoJSONs that
are members of a zip are read from the zip itself, by range through `io.open(<zip url>)`: the snippet reads the
zip's directory, groups the wanted members into runs (members within 1 MiB of each other, up to 16 MiB a run),
and the first read of a member reads its whole run in one piece. `io` keeps the piece in its 1 MiB block cache,
and `zipfile` inflates the members from it and checks their CRC-32.

- **Open** reads the zip directories (the GeoJSONs' and the images'), the first GeoJSON, which brings its run,
  and the first image's header. With `classes` it reads **every** GeoJSON: the class list must hold every class
  of every file, and the error says what the files offer.
- **`read`** of a plane reads its GeoJSON (already there when its run was read) and the header of its image.
- **The images are deflated members in the example**, and their IFD is at the end of the file, so a header costs
  the whole TIFF (3.3 MB, one request) through `io.fetch`: the cache entry that the raw's read of the same plane
  uses, so a plane read as raw and label costs its TIFF once. A stored member or a plain url is read by range.
- **A job without network** (a stage from the raw cache) cannot read the zip by range; the snippet then reads
  each GeoJSON through `io`, member by member, from the cache `harness fetch` filled. The same holds for a zip
  that cannot be read by range (a deflated inner zip, a server without Range), and for plain urls.
- A zip whose GeoJSONs each lie beside a large image gives runs of one member, so one request per plane.

In the example the tissue zip is 3.1 MB and the nuclei zip 16.0 MB, one run each: `harness smoke` of the whole
binding on an empty cache made 11 requests for 23.4 MB (three HEADs, three directories, the two zips' GeoJSONs
and one TIFF) and took 17 s. Opening the semantic array parses all 206 tissue files (76 MB of JSON) in 2 s.
Bound with `classes`, the nuclei array parses 270 MB of JSON (97,429 features) and takes 22 s to open.

## Choosing params

Every choice can be made from this snippet's own errors (`harness smoke` shows them) and from `harness list` of
the zips; no tool has to look into the files.

- `image`: the raw's url. A pattern that matches nothing raises with what the zip holds, as patterns with file
  counts: `'01_training_dataset_tif_ROIs/*.tif' (205), '01_training_dataset_tif_ROIs/*.tiff' (1)`.
- `suffix`: bind without it. If the names differ the error shows both sides: `206 of the 206 GeoJSON files have
  no image of their name ...: training_set_metastatic_roi_001_tissue.geojson, ... The images are named
  training_set_metastatic_roi_001.tif, ...`. The suffix is what the GeoJSON's name has more.
- `classes`: leave it out for instance ids. For semantic ids bind `classes: []`: the error lists every class of
  every file with its counts, `'tissue_blood_vessel' (286 features in 117 files), 'tissue_epidermis' (48
  features in 28 files), ...`. The order of the list is the class ids, which the files do not give: take it
  from the dataset's documentation and say in `reasons` where it comes from. Give the full list, however few
  classes one file holds.

## Known limits

- The grid comes from a TIFF only, from its first page, and the outlines must already be in that image's pixels.
- Only `properties.classification` is read. Other QuPath properties (`objectType`, `name`, measurements) and the
  feature `id` are ignored, so annotations and detections are filled alike, and no feature is left out by its
  class: an array holds all the features of its files.
- `GeometryCollection`, points and lines raise instead of being skipped.
- Instance ids are per file, not unique across planes.
- A polygon thinner than a pixel can miss every pixel centre and fill nothing (2 of the example's 1,292 tissue
  features).
- With `classes`, open reads every GeoJSON of the array. That is cheap where they lie together in a zip of
  their own; an array of thousands of large files opens slowly.
- At most 255 classes.
