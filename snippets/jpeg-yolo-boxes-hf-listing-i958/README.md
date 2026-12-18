# jpeg-yolo-boxes-hf-listing-i958

Reads the JPEG images of a Hugging Face dataset repository as one array, one image per z plane, or the **YOLO
box tables** that belong to them as a label array on the same grid. The files are found from **the repository's
file listing**, not from a directory index: Hugging Face has none (`.../resolve/main/train/images/` answers
404), so a glob url cannot be expanded there, and a repository of thousands of single files would otherwise be
bound by writing out every url.

- **The one url is the listing**: the JSON document the Hugging Face API gives for a repository,
  `https://huggingface.co/api/datasets/<owner>/<name>?blobs=true` (`?blobs=true` is not needed; with
  `/revision/<revision>` after the name it is the listing of that revision). Its `siblings[].rfilename` name
  every file of the repository. It is fetched once, whole (`io.fetch`; 0.9 MB for 4,215 files). A document
  that is not JSON, has no `siblings` list (an API error is `{"error": ...}`) or names something that is not a
  relative path raises. A glob url, a folder url or several urls raise.
- **`glob`** chooses the images: an `fnmatch` pattern over the paths as the listing writes them, **one segment
  per folder level** (`train/images/*.jpg`); `*`, `?` and `[...]` stay inside one name. Every match is one z
  plane, **in name order**, folder by folder (the order a glob url gives). It is needed. Without it, or when it
  matches nothing, the error lists what the listing names, as the glob that chooses each folder's files of one
  ending and the count it gives:
  `'train/images/*.jpg': 1482 files, the first '...'; 'train/labels/*.txt': 1482 files, ...`. Choose from that
  error; no other tool has to read the listing. A glob that matches `.txt` files raises: the glob chooses the
  images, for a label array too.
- **`count`**: the number of images the glob must choose; open fails on another number, naming the number
  found, the first and the last file and the commit the listing is of (its `sha`). Give raw and labels the same.
- **Where the files are (`base`).** Each path is resolved against the repository's file folder,
  `https://<host>/datasets/<owner>/<name>/resolve/<revision>/`, read from the listing's url: the revision the
  url names, `main` when it names none (a listing asked for without a revision is the listing of `main`). Every
  byte of a path that a url cannot hold as it is is percent-encoded. `base` gives the folder instead: needed
  for a listing url of another form (a model's or a space's `siblings` are read the same way, but their file
  folder is not derived; the error says so), and when a file's 404 shows that the paths are below another
  folder. A file the listing names and the host does not have raises `FileNotFoundError`, naming the folder the
  paths were resolved against.
- **Images**: 8-bit JPEG (`imagecodecs`, libjpeg). The samples are kept: a 3-component file is three `c` planes
  (`zcyx`, c = R, G, B), a grey file none (`zyx`). Returned **as stored**; an Exif orientation is never applied
  to pixels. A file whose first bytes are not a JPEG's raises (so does a glob that chooses something else).
- **Label array: `boxes` and `classes`** (both, or neither for a raw). The array is then the box tables of the
  images the glob chooses: **same url, same `glob`, same `count` as the raw**, so plane k of the labels is the
  table of plane k of the raw. The table of `<folder>/images/<stem>.<ext>` is `<folder>/labels/<stem>.txt`: the
  YOLO layout, the last `images` folder of the path as `labels`, the extension as `.txt`
  (`train/images/a_jpg.rf.1.jpg` -> `train/labels/a_jpg.rf.1.txt`). **Every image must have its table in the
  listing**; open fails otherwise, naming the first table it looked for and the listing's folders that hold
  `.txt` files. A table is a text file with one row per box, `class x_center y_center width height`, the class
  an integer id from 0 and the four numbers fractions of the image width and height. It is rasterised (`zyx`,
  `uint16`) on the grid of its image, whose header is read for it. An empty table is an all-background plane.
  The boxes are painted as `jpeg-yolo-boxes-2` paints them:
  - `classes`: the class names in class id order, the first is id 0 (a deposit's `data.yaml` gives them as
    `names`). The tables hold ids only; the list says what they mean and how many there are. A row whose id is
    past the list raises, naming the list.
  - `boxes: instance`: each box is filled with its 1-based row number in its table; ids restart in every
    plane. `boxes: semantic`: each box is filled with class id + 1 (its position in `classes`, from 1).
  - Background is 0. A box covers every pixel it touches: its edges `(centre ± size/2) * image size` are moved
    outwards to pixel boundaries (an edge within 1e-6 px of a boundary is on it, since the fractions are
    rounded decimals). Boxes are painted largest first, so where two overlap the smaller one is on top (file
    order breaks ties).
  - A row that is not five fields (a YOLO polygon row has more), a class that is not a whole number, or a
    number that is not finite raises, naming file and line.
  - **`overhang`** (default 0): how many pixels a box may reach beyond the image edge; such a box is clipped. A
    box further out raises, naming the box, its pixels and how far it is over, which is the number to set;
    not higher, since boxes far outside mean the fractions are of another grid.
  - **`drawn_on`**: only for images with an Exif orientation of 2..8, whose table with boxes raises without it,
    naming the orientation. `displayed`: the fractions are of the picture as a viewer shows it and each box is
    turned back onto the stored pixels; `stored`: they are of the stored grid. An image without the tag, or
    with 0 or 1, is the same either way.
- **The labels are boxes, not masks**: where a box was drawn, not the object's outline. Whether a binding may
  call that `instance` or `semantic` is a human's decision (see the example binding's `reasons`).
- **Access.** `plane`: one file is one plane (all of its `c`), decoded whole. Every file is staged whole with
  `io.fetch` (a HEAD and a GET), so it lies in the dataset cache for a later job. `open_array` reads the
  listing, the first image (header only, nothing decoded) and, for labels, the first table. Reading a label
  plane gets its table and its image (for shape and orientation); `io` keeps the image, so the raw plane of the
  same crop costs no more. The last decoded plane is kept, so its three `c` planes decode once.
- **dtype.** `uint8` for images, `uint16` for boxes. **Voxel size:** `None` (a JPEG's density is a print size,
  and one array is many files).

No param needs `harness describe`: `glob` and `count` come from the snippet's own error, `classes` from the
deposit's `data.yaml` (a text file) and the record, `overhang` and `drawn_on` from the errors that ask for them.

## Known limits

- All images of one array must have the first image's stored shape and sample count; another shape raises at
  `read`, naming the file. Shapes, orientations and tables beyond the first are checked at `read`, not at open
  (the listing gives names and sizes in bytes, not image shapes).
- The listing is asked for again by every job and the files by `main` (or the revision the url names): a
  repository that changed between the binding and a job is noticed by `count`, by a missing table or by a 404,
  not by a commit pinned in the binding. To pin one, give the listing url with `/revision/<commit>`.
- An image whose table is not in the listing raises at open; the YOLO habit of leaving out the table of an
  image without objects is not read as background (an empty table is). Tables are found by the `images` ->
  `labels` folder rule only, not beside the image.
- Only the listing of the Hugging Face API (`siblings[].rfilename`) is read: not the paged `tree` API, not a
  text file list, no directory index.
- YOLO polygon (segmentation), oriented-box and pose rows are not read. More than 65,535 boxes in a table raise.
- JPEG only: 8-bit, 1 or 3 components; no CMYK, no 12-bit, no PNG or TIFF.
- A clipped box is shown as its part inside the image, and overlapping boxes hide each other (smaller on top).
- Hugging Face allows an address 3,000 `/resolve/` requests in five minutes (`ratelimit-policy: "fixed
  window";"resolvers";q=3000;w=300`, shared by every job of a deployment). Each file is a HEAD and a GET, and
  the host redirects both: an image's to its CDN (2 requests to huggingface.co), a table's to another url of
  huggingface.co (4 requests, as counted while testing: 4,233 answers of 307 and as many of 200 for the 2,105
  tables). A
  label plane and its raw plane so cost about six, and a job that reads every plane of the example waits out
  several windows. Past the limit the host answers 429 with a `Retry-After`, which the harness waits for (the
  tests here met 56 such answers and went on after each wait); this snippet adds no retry of its own.

## Example

`examples/hf-libreyolo-rf100-stomata-open-close.yaml`: Roboflow 100 "stomata cells" on Hugging Face
(`LibreYOLO/stomata-cells`), 2,105 RGB JPEGs of 640 x 640 in `train/`, `valid/` and `test/` with one YOLO table
each, classes `close` and `open`. Three raws (1482 / 414 / 209 planes, `zcyx` uint8), each with a
`boxes: instance` and a `boxes: semantic` label, all nine arrays on the one listing url.

Tested on the real files:

- `harness smoke` on the example binding: ok, raw `[1482, 3, 640, 640]`, `[414, 3, 640, 640]`,
  `[209, 3, 640, 640]`, labels `[1482, 640, 640]` x 2, `[414, 640, 640]` x 2, `[209, 640, 640]` x 2; the only
  warnings are the label dtype (uint16 ids against the record's nominal float32 of the table's numbers).
- **The first and the last image of each split and their tables** (the six files of the issue's draft binding,
  which names them by plain urls): planes 0 and N-1 of each raw are those urls, and are equal, sample for
  sample, to `jpeg-yolo-boxes-2` reading the same six urls and to `imagecodecs.imread` of the staged files; the
  label planes are equal to `jpeg-yolo-boxes-2`'s in both `boxes` modes and to a separate painting of the
  tables' rows (3 to 7 boxes per plane; the first `valid` table has both classes, ids 1 and 2 in the semantic
  plane). Regions (`c`, `y`, `x` slices, a z slice) are the same cuts of the whole planes.
- **Every plane of the `test` split** (209 images, 209 tables) through the snippet, raw and both labels: no
  error, every image 640 x 640 x 3 uint8 with values 0..255, 1,355 boxes (336 `close`, 1,019 `open`), no empty
  table, and every box has pixels of its own in the instance plane.
- **Every table of `valid` and `train`** (414 and 1,482), fetched through the urls the snippet resolves and
  painted by its `_rows` and `_paint` on a 640 x 640 grid in both modes: no error, 2,660 boxes (704 `close`,
  1,956 `open`) and 9,497 boxes (2,589 `close`, 6,908 `open`), no empty table, every box inside its image
  (`overhang` 0) with pixels of its own. With `test` that is all 2,105 tables and 13,512 boxes. The images of
  `valid` and `train` beyond the first and last were not fetched (the host's request limit, below), so that
  each of them is 640 x 640 is the record's statement, checked on 213 files.
- **Looked at**: plane 0 of `valid` drawn with the outlines of its semantic plane: each of the four boxes
  surrounds one stoma, the three `open` ones (value 2) stomata with a visible aperture, the `close` one
  (value 1) a closed stoma at the right edge.
- `harness crop --n 4`, `harness verify` and `harness preview` on the example binding: 4 crops made and ok
  (with the licence added to the copy of the record used here, which the issue's excerpt leaves out).
- The errors on the real listing: without `glob`, the ten groups of the listing with their counts
  (`'test/images/*.jpg': 209 files`, `'train/labels/*.txt': 1482 files`, ...); with `count: 1480`, "matches 1482
  files ... first ..., last ...".
- On synthetic files over the harness's range server (not part of this directory): name order of a listing
  given in another order, a glob across folders, grey JPEGs, names with spaces, a second image of another
  shape, a non-JPEG, a listing that is not one (HTML, an API error, no `rfilename`, `..`), each param's refusal,
  the base derived from the url forms (`?blobs=true`, `/revision/<rev>`, a name without owner; a model's url
  asks for `base`), a missing table, an image below no `images` folder, a listed file the host answers 404
  for, a class id past `classes`, and equality with `jpeg-yolo-boxes-2` for Exif orientations none, 0, 1, 3, 6
  and 8 with both `drawn_on` values and an `overhang` of 2.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
