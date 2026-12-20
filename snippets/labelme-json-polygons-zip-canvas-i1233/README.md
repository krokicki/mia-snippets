# labelme-json-polygons-zip-canvas-i1233

Reads [LabelMe](https://github.com/wkentaro/labelme) JSON annotation files, one `<stem>.json` beside each image
in a zip, for sets whose **images differ in height and width**: each file's polygons and rectangles are filled as
label ids, one file per z plane (`zyx`, `uint16`), **on the plane its image has in the raw array**. It is the
label that pairs with a raw bound through `jpeg-png-zip-sizes-glob-i565` (`size`, `canvas`) or
`jpeg-zip-colour-canvas-glob-i726` (`canvas`, `skip_larger`, `skip_fitting`).

`labelme-json-polygons-rectangles-i545` paints each file on its own `imageHeight` x `imageWidth` and requires one
size per array, so it cannot follow a raw on a canvas (`label 0 zyx [146, 2662, 2662] does not match raw 0 zcyx
[146, 3, 2827, 2826]`). This snippet fills shapes with the same code and the same pixel rule, and differs in how
the planes are chosen and where a file's shapes are put. It does not supersede i545, which reads what this one
does not: JSON files from an HTTP directory or plain URLs, with no image stored beside them.

## The label takes the raw's binding

**Give the label its raw's `urls`, `glob` and size params (`size`, or `canvas` with `skip_larger` and
`skip_fitting`), verbatim.** Nothing else has to be chosen, and nothing has to be looked up in the files.

- **URLs.** Each URL names one zip, as the raw's does: a plain `<zip url>`, or `<outer zip url>::<inner zip
  member>` for a zip nested in another (an outer member glob is expanded with `io.expand`). Several URLs are
  concatenated in binding order; a zip named twice, or a URL with two `::`, raises.
- **`glob` picks the images, not the JSON files**: the `fnmatch` pattern over member names that the raw has
  (`*` also crosses `/`). The matches, sorted by member name as strings within a zip, are the planes the array is
  chosen from, in the raw's order. Plane i is filled from the member that has image i's name with its extension
  replaced by `.json` (`images/1.jpg` -> `images/1.json`). So the label's plane i is the annotation of the raw's
  plane i **by construction**: the order never depends on how JSON names sort (`a.JPG` sorts before `a.b.jpg`,
  but `a.b.json` before `a.json`). Without `glob`, or with one that matches nothing, open raises and lists the
  zip's folders with the number of files of each extension: `alternaria_alternata/images/ (146 .json, 99 .jpg,
  47 .JPG); alternaria_alternata/ (3 .txt)`. A glob that matches `.json` members raises, and so does an image
  with no `.json` beside it, naming the images: an image without annotations is not read as an empty plane.
- **`size: [height, width]`**, where the raw has it: the images whose header states exactly this size, each
  plane the grid its LabelMe file draws on. Nothing is added.
- **`canvas: [height, width]`**, where the raw has it: every image, the shapes of each moved with their image to
  the centre of the plane, to row `(height - h) // 2` and column `(width - w) // 2`, with 0 around: exactly
  where both raw snippets put the image.
- **`skip_larger`, `skip_fitting`** with `canvas`, where the raw has them (`jpeg-zip-colour-canvas-glob-i726`):
  the images taller or wider than the canvas are left out, and those that fit one of the `skip_fitting` sizes.
- **With no size param**, a set of one size opens as it is (each plane its image's grid). A set of several sizes
  raises with what the images offer, as i565 does: `the 87 images have 4 different sizes [height, width]:
  [4080, 3072] has 47 (the first is ...); [1600, 1200] has 20 (...); [8160, 6144] has 12 (...); [1280, 960] has
  8 (...). The canvas that holds them all is [8160, 6144], of which 72% would be around the images`. A `size`
  that no image has raises with the same list; `size` together with `canvas` raises.
- **The images are chosen by their own headers**, the JPEG's frame header (SOF) or a PNG's IHDR, which is what
  the raw snippets choose by, never by a JSON's `imageHeight`/`imageWidth`: a label and its raw then hold the
  same images whatever a JSON says, and a JSON that says otherwise is an error (below), not a shifted plane.
- **`staged: true`**, where the raw has it: the zip is taken whole with one `io.fetch` at open (once per job,
  shared with the raw). Default: by range.
- **`ids`**: `instance` (the default) fills each shape with its 1-based number in its file's `shapes` list;
  ids restart in every plane. `semantic` fills it with the 1-based position of its `label` in **`classes`**,
  which is then required. It follows what the record says the shapes are: one outline per object is
  `instance`. `classes` comes from the record; `ids: semantic` without it raises with the labels of the file
  read, and with `classes` (either mode) a shape whose label is not listed raises with its file's labels.

## What is checked when a plane is read

These are photographs, and a raw snippet gives the pixels as the file stores them. For every plane read:

- **`imageHeight` x `imageWidth` of the JSON must be the size in its image's header.** A file that states
  another size raises, naming both, and says so when the two are swapped.
- **A JPEG with an EXIF orientation other than 1 raises.** labelme turns such a picture before it is annotated,
  so its shapes are in the turned picture's coordinates while the raw shows the stored one; for a square image
  the size check cannot see that. The shapes are not turned back.
- An image larger than `canvas` raises (with `canvas` alone, where open reads no header); nothing is cropped.
- `imagePath` is not checked: the JSON belongs to the image of its name.

## Shapes, pixels, ids

As `labelme-json-polygons-rectangles-i545`:

- `shape_type: polygon` (also a shape without `shape_type`) is its 3 or more `points`; `rectangle` is the
  axis-aligned box between its 2 corners. Any other type (`circle`, `line`, `linestrip`, `point`, `mask`)
  raises, naming the file and the shape, as do a polygon of fewer than 3 points, a rectangle without area and a
  non-finite coordinate. With `ids: instance` a shape with a `group_id` raises.
- `points` are x, y in image pixels, pixel (row r, column c) covering `[c, c+1) x [r, r+1)`. A pixel belongs to
  a shape when its centre `(c + 0.5, r + 0.5)` is inside the outline by the even-odd rule. labelme's own
  `shape_to_mask` also paints the outline pixels, so its masks can differ by about a pixel at the boundary.
- Shapes are painted largest first, so where two overlap the smaller is on top. Background, and the canvas
  around an image, is 0. More than 65,535 shapes in a file raise.
- **Array.** `zyx`, `z` there for one file too (the raws are `zcyx`); `uint16`; voxel size `None`.
- **Access** `plane`: a LabelMe file has no header, so a read costs its plane's JSON, and the header of its
  image where open did not read it. `open_array` reads each zip's directory, and with `size`, `skip_larger`,
  `skip_fitting` or no size param the header of every matched image (its first bytes are inflated, never the
  image); with `canvas` alone, the directory only. It parses no JSON. `read` paints only the region asked, and
  a region that lies on the canvas beside the image reads no JSON. The last parsed file is kept.

## Known limits

- The images must be in the zip beside their JSON files, named alike. A set whose annotations are in another
  folder or zip than the images, or whose JSON embeds the image (`imageData`), is not read by this snippet.
- The checks of a JSON (size, shape types, labels) happen when its plane is read, not at open: a file that
  fails is found by the job that reads it. With `canvas` alone that holds for the image's header too.
- EXIF-turned images are refused, not turned. A PNG's orientation (an `eXIf` chunk) is not read.
- Ids restart in every plane and an overlapped pixel carries one id; a larger shape cut by a smaller one can
  have more than one connected part. Self-intersecting outlines follow the even-odd rule.
- Shape `flags`, `description` and other keys, and the file's `version`, are not read. The real files are
  polygons only; rectangles, PNG images, semantic ids, `skip_larger`, `skip_fitting`, a set of one size and
  every refusal were tested on synthetic zips only.

## Example

`examples/zenodo-24371322-alternaria-conidia-instance-seg.yaml`: bright-field micrographs of fungal conidia
taken through the eyepiece with a smartphone (Zenodo 24371322), one polygon per conidium, label `conidia`.

| raw / label | zip | params | array | files |
| --- | --- | --- | --- | --- |
| 0 | `alternaria_alternata.zip` (147 MB) | `canvas: [2827, 2826]` | `(146, 2827, 2826)` | all 146, 86 sizes, 29% of the raw is fill |
| 1 | `hortaea_werneckii.zip` (303 MB) | `size: [4080, 3072]` | `(47, 4080, 3072)` | 47 of 87 |
| 2 | | `size: [1600, 1200]` | `(20, 1600, 1200)` | 20 |
| 3 | | `size: [8160, 6144]` | `(12, 8160, 6144)` | 12 |
| 4 | | `size: [1280, 960]` | `(8, 1280, 960)` | 8 |

The raws are `jpeg-png-zip-sizes-glob-i565` with the same urls, glob and size params. H. werneckii has four
sizes, so it is one array per size and no plane has fill.

What the files hold (from the downloaded zips, read without this snippet): every member is deflated; each of the
233 JPEGs has a JSON of its name and the reverse; `imageData` is null and `imagePath` is the JPEG's name in every
JSON; `imageHeight` x `imageWidth` is the JPEG's frame header size in every one; one JPEG states EXIF
orientation 1 and the others none. The A. alternata files (99 `.jpg`, 47 `.JPG`) hold 24,686 shapes, 17 to 693
per file, written by a labelme-compatible tool (`version` `0.1.0-revision-final-2`; 1,627 shapes carry extra
keys such as `score` and `difficult`); the H. werneckii files (labelme 5.0.1) hold 11,135, 16 to 368 per file.
Every shape is a `polygon` of 4 to 135 points labelled `conidia`, without `group_id`, inside its image.

What was tested:

- **All 233 planes of the five label arrays**, read through the snippet from the downloaded zips and compared
  with a separate fill of the same polygons (a ray-casting test of every pixel centre in each polygon's bounding
  box, placed by the JSON's own size): no pixel differs, and each of the 35,821 shapes is an id in its plane.
  932 random regions (with steps, and single rows) equal the same part of the whole plane.
- Label outlines drawn over the raw's planes (i565, same params) lie on the conidia: on canvas planes of
  A. alternata (planes 0, 70 and 145, read from the downloaded zip) and on a size plane of H. werneckii
  (`harness preview` of the crops below).
- `harness smoke` of the example binding from zenodo.org in an empty workspace: ok, the shapes above for the five
  raws and five labels, no error, 305,946,795 bytes fetched (the H. werneckii zip once, and 2.8 MB of the
  A. alternata zip by range) in 4 minutes. Its only warnings are `label N: dtype uint16 is not the record's
  ['unknown']`: the record states no type for polygons.
- `harness crop --n 12`: 12 crops made, none rejected (content, overlap, unlabelled), all from the
  H. werneckii arrays of 4080x3072 and 8160x6144, which hold most of the binding's pixels.
- Synthetic zips cover the rest: planes against both raw snippets' planes for `canvas`, `size`,
  `skip_larger` and `skip_fitting` (the same images in the same order, names chosen so that the JSON names sort
  differently from the images'); rectangles and shapes without `shape_type`; a PNG image; a JPEG whose frame
  header lies behind 90 KB of metadata; semantic ids; and every error, among them EXIF orientation 6 and 8, a
  swapped and a wrong `imageHeight`/`imageWidth`, a missing JSON and a glob over the JSON files.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
