# jpeg-yolo-boxes-hf-listing-krokicki-275

Reads a set of images kept as **single files in a Hugging Face dataset repository** as one array, one image per
z plane (`z` is kept for a single image too), or the **YOLO box tables** that belong to them as a label array
on the same grid. The files are named by the repository's **repo-info JSON** and chosen from it by pattern.

It is for a repository that the glob snippets cannot bind: `huggingface.co` serves no directory index under
`resolve/<revision>/<folder>/` (`io.list` and a `<dir url>/::<glob>` url answer 404), and a binding of plain
urls would hold one url per file, thousands of them. What it reads from the files, and how, is what
`jpeg-yolo-boxes-2` reads: the same images, the same tables, the same box painting, `overhang`, `drawn_on` and
`count`. Only where the file names come from differs.

The array is either

- **images** (`images` alone): 8-bit JPEG (`imagecodecs`, libjpeg) or 8-bit PNG (grey or RGB, with or without
  alpha; no palette, no 16-bit); a file is what its first bytes say it is, whatever its name. The samples are
  kept: an RGB file is three `c` planes (`zcyx`, c = R, G, B), a grey file none (`zyx`). A PNG's alpha channel
  is left out when it is 255 everywhere, and raises otherwise; or
- **box tables** (`images` and `tables`): one text file per image, one row per box, `class x_center y_center
  width height`, the class an integer id from 0 and the four numbers fractions of the image width and height
  (the YOLO detection format). Each table is rasterised (`zyx`, `uint16`) on the grid of **the image with the
  same file name stem** (`<split>/labels/<stem>.txt` -> `<split>/images/<stem>.jpg`, any folder, any
  extension), whose header is read for it. An empty table is an all-background plane.

## URL

Exactly one, the same for every array of the repository: its repo-info document,

```
https://huggingface.co/api/datasets/<owner>/<repo>                       the default branch
https://huggingface.co/api/datasets/<owner>/<repo>/revision/<revision>   a branch, tag or commit
```

optionally with `?blobs=true`. It is a JSON object, on one line, whose `siblings` are
`{"rfilename": <path in the repository>}`, one per file of the repository, all in one response, and whose `sha`
is the commit they were listed at. With `?blobs=true` each sibling also has its `size` in bytes (for a file
kept in LFS, the size of the file, not of its pointer); the document is then about twice as long (1.7 MB
instead of 0.7 MB for the example's 7,957 files).

- The document is staged whole with `io.fetch` and kept by `io`, so the other arrays of a binding cost no
  more network for it.
- **Each chosen file is read at `<origin>/datasets/<owner>/<repo>/resolve/<sha>/<rfilename>`**
  (percent-encoded), `<sha>` being the document's commit, not the branch: the files read are the files listed,
  also when the branch moves between the listing and a read. The hub redirects a file kept in LFS to its
  storage host (`us.aws.cdn.hf.co` for the example), so a job needs that host as well as `huggingface.co`.
- Where the document gives a file's `size`, a file read with another length raises, naming both.
- Any other url (a file, a folder, a model or space repository) is refused, and so is a document
  without a 40-digit `sha` or without `siblings`.

## Params

None of them needs `harness describe`: the snippet's own errors name what the listing holds, and the repository's
file tree (the "Files" tab, or the repo-info document itself) shows the same names.

- **`images`** (every array): an `fnmatch` pattern over the repository's file names, matched against the whole
  path (`*` also crosses `/`, `?` is one character, `[...]` a set). It chooses the images; z is the matching
  names in sorted order (by code point; for the example that is the order the hub lists them in). Anchor it
  at its folder: `train/images/*.jpg`. **How to choose it:** open the array without it. The error lists the
  listing as the patterns that would choose each group of files, with their counts, e.g. for the example
  `.gitattributes (1), *.txt (2), *.md (1), *.yaml (1), test/images/*.jpg (400), test/labels/*.txt (400),
  train/images/*.jpg (2782), train/labels/*.txt (2782), valid/images/*.jpg (794), valid/labels/*.txt (794)`
  (the first 24 folder-and-extension groups; a file without an extension under its own name). A pattern that
  matches nothing raises with the same list. It is not marked `required` in `snippet.yaml` only so that this
  error, not the loader's, is what a binding without it gets.
- **`tables`** (label arrays only; what makes an array a label array): the pattern of the box tables,
  `train/labels/*.txt`. A label array has the `images` pattern of its raw, so its planes follow the raw's
  order: plane k is the table of image k, found by stem. Open fails unless every image has exactly one table
  among the matches and every table an image (a stray `classes.txt` matched by a wide pattern raises), when
  two images share a stem (bind one folder per array then), and when a file matches both patterns.
- **`count`**: the number of images the array must have; open fails on another number. Take it from the
  listing (the count the error above shows for the pattern, or the record's file counts) and give raw and
  labels the same. It is what notices a repository that gained or lost files, which would otherwise shift z.
- **`boxes`** and **`classes`** (required for a label array, refused for a raw):
  - `classes`: the class names in class id order, the first is id 0. The tables hold ids only; the list says
    what they mean and how many there are (a YOLO export names them in `data.yaml`, `names:`). A row whose id
    is past the list raises.
  - `boxes: instance`: each box is filled with its 1-based row number in its table; ids restart in every
    plane. `boxes: semantic`: each box is filled with class id + 1 (its position in `classes`, from 1).
  - Background is 0. A box covers every pixel it touches: its edges `(centre ± size/2) * image size` are moved
    outwards to pixel boundaries (an edge within 1e-6 px of a boundary is on it, since the fractions are
    rounded decimals).
  - Boxes are painted largest first (by the area inside the image), so where two overlap the smaller one is on
    top (file order breaks ties).
  - A row that is not five fields (a YOLO polygon row has more), a class that is not a whole number, or a
    number that is not finite raises, naming file and line.
- **`overhang`** (label arrays only, default 0): how many pixels a box may reach beyond the image edge, measured
  on the pixel-boundary edges above. Such a box is clipped to the image. A box further out raises, naming the
  box, its pixels and how far it is over (that message is how the value is found); so does a box with no width
  or height, or with nothing left inside the image. **Set it to the largest overhang found in the files, not
  higher**: boxes far outside mean the fractions are of another grid, and a large `overhang` would hide that.
- **`drawn_on`** (label arrays only): images are returned **as stored**; an Exif `Orientation` (JPEG APP1, or a
  PNG `eXIf` chunk) is never applied to pixels. When an image has an orientation of 2..8, a box table does not
  say whether its fractions are of the stored grid or of the picture a viewer shows. `drawn_on: displayed`
  says the latter: each box is turned back onto the stored pixels by its own image's orientation, so it lies
  on the raw as this snippet returns it. `drawn_on: stored` uses the fractions on the stored grid as they are.
  Without the param a table with boxes whose image is turned raises, naming the image and its orientation; an
  image without the tag, or with 0 or 1, is the same either way. **Look before choosing**: draw the boxes both
  ways on one image.

## What it returns

- **Axes and shape.** Images `zcyx` `(files, 3, Y, X)` (`zyx` for grey files), tables `zyx` `(files, Y, X)`.
  z has no spatial meaning: a stack of independent images.
- **One array, one shape.** All images of one array must have the first image's stored shape and sample
  count; a set whose images come in several shapes is bound as one array per shape, each with its own pattern.
- **dtype.** `uint8` for images, `uint16` for boxes. **Voxel size:** `None` (JPEG and PNG densities are print
  sizes, and a table has none).
- **The labels are boxes, not masks**: where a box was drawn, not the outline of what is in it. Whether a
  binding may call that `instance` or `semantic` is a human's decision (see the example binding's `reasons`).
- **Access.** `plane`: one file is one plane (all of its `c`), read through `io.open` and decoded whole, which
  is what a JPEG or PNG allows; `read` then returns the region asked for. A server that ignores Range raises
  `NeedsFetch` and the file is staged whole. `open_array` reads the listing, the first image (header only,
  nothing decoded) and, for labels, the first table. Reading a label plane gets its table and its image (for
  shape and orientation); `io` keeps the image, so the raw plane of the same crop costs no more. The last
  decoded plane is kept, so its three `c` planes decode once.

## Known limits

- **Only the listing is in the binding's `urls`.** The harness derives what it knows about sources from
  `urls`: a crop's provenance carries the validators of the listing (whose `sha` fixes every file read), and
  `harness stage` prefetches only it; the images and tables are read through `io` when their planes are
  (counted, host-checked, their validators recorded by `io`), and an offline re-stage from the cache cannot
  reach them. `tiff-csv-index-shape-i247` has the same limit for the files its table names.
- **z depends on the listing.** When the repository gains or loses files under a pattern, the same z names
  another image; `count` then fails the open. A repo-info document also carries the repository's download
  counter, so its validators change while `sha` and `siblings` stay the same. A listing url with
  `/revision/<commit>` never changes its files.
- The listing is Hugging Face's repo-info JSON of a **dataset** repository only. A repository so large that the
  hub stops returning every file in `siblings` would lose planes without an error; `count`, taken from another
  listing, is the guard.
- **The hub limits requests**: 3,000 file requests per client in a fixed window of 300 s for an anonymous
  client (its `ratelimit-policy` header while testing), and a file costs two to four of them (a HEAD and a
  GET, each redirected once). The harness waits as the hub asks, so a job that reads thousands of planes
  proceeds a window at a time (some 750 to 1,500 files per five minutes). A crop job reads a handful.
- Shapes, formats, orientations and tables beyond the first are checked at `read`, not at open: an image of
  another shape raises there, naming the file.
- An image without a table raises at open; the YOLO habit of leaving out the table of an image without objects
  is not read as background (an empty table is).
- YOLO polygon (segmentation), oriented-box and pose rows are not read. More than 65,535 boxes in a table raise.
- JPEG: 8-bit, 1 or 3 components; no CMYK, no 12-bit. PNG: 8-bit grey or RGB; no palette, no 16-bit, no
  transparency. No TIFF. No zip, tar or parquet members: single files only.
- A clipped box is shown as its part inside the image; overlapping boxes hide each other (smaller on top).
- Tested on real data on 640x640 RGB JPEGs without Exif orientation and on tables whose boxes all lie inside
  the image. PNG files, grey files, Exif orientations, `drawn_on`, `overhang`, a listing without sizes, a
  `/revision/` url, file names that need percent-encoding and the refusals were exercised on synthetic files
  over a local range server, where the arrays also equal those of `jpeg-yolo-boxes-2` on the same files as
  plain urls (orientations 0, 3 and 6, both `drawn_on` values, both `boxes` modes).

## Example

`examples/hf-libreyolo-rf100-liver-disease-histology-boxes.yaml`: the Roboflow 100 liver disease set on
Hugging Face (`LibreYOLO/liver-disease`), 3,976 640x640 RGB JPEGs of stained liver tissue and their 3,976 YOLO
tables of four lesion classes, as single files under `<split>/images/` and `<split>/labels/`. Three raws, one
per split, each with a `boxes: instance` and a `boxes: semantic` label:

| raw | `images` | `tables` | planes | boxes | empty tables | ballooning / fibrosis / inflammation / steatosis |
|---|---|---|---|---|---|---|
| 0 | `train/images/*.jpg` | `train/labels/*.txt` | 2,782 | 6,850 | 8 | 1,549 / 1,268 / 1,895 / 2,138 |
| 1 | `valid/images/*.jpg` | `valid/labels/*.txt` | 794 | 1,937 | 4 | 417 / 359 / 558 / 603 |
| 2 | `test/images/*.jpg` | `test/labels/*.txt` | 400 | 990 | 0 | 221 / 177 / 281 / 311 |

The listing (commit `c7d83b6cb924fe5f99d58e63174718aa7933e8b5`, 7,957 files) holds exactly these files under
the six folders, and every image has one table of its stem. Checked on the real files while testing:

- **All 3,976 tables** were read and parsed apart from the snippet: 9,777 rows of five fields (0 to 18 per
  table), every class id in 0..3, no box with an edge outside its 640x640 image and none without area, so no
  `overhang` is bound. 12 tables are empty (0 bytes); their planes are all background.
- **1,023 planes** (all 400 of test, 581 of valid, 42 spread evenly through train) were read through the snippet
  as raw, instance label and semantic label and compared with a separate reading of the same files: the image
  decoded with `imagecodecs.imread`, the boxes painted by a second routine (a pixel belongs to a box when its
  unit interval meets the box's open interval on both axes). All planes are equal, a 256x256 region read
  equals the same region of the whole plane, every box has pixels of its own, and none of the images has an
  Exif block. The other 2,953 images were not read; one of another shape than 640x640 would raise at `read`.
- On the four files of the issue's draft, the arrays equal those of `jpeg-yolo-boxes-2` reading the same files
  as plain `resolve/main` urls (raw, instance and semantic).
- By eye, on four test planes with the semantic boxes drawn over the raw: class 4 (steatosis) boxes frame
  single white fat vacuoles, class 2 (fibrosis) boxes lie along the blue-stained bands, class 3
  (inflammation) boxes sit on clusters of dark nuclei. The class order is `data.yaml`'s `names`.
- `harness crop --n 4`, `verify` and `preview` ran on the binding; verify's one complaint, "crop.json has no
  licence", comes from the issue's record block, which carries none.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
