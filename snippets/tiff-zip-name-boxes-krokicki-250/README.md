# tiff-zip-name-boxes-krokicki-250

Reads box annotations that exist only in file names. Each file is a TIFF copy of an image with one box drawn on
it, and its name carries the box: `<stem>[y1, y2, x1, x2].tif`, where `<stem>.tif` is the image. The array is a
label stack on the files' grid, one file per z plane (`zyx`; `yx` for a single file), `uint8`, with the box
filled with 1 on a background of 0.

No pixel is read. `open_array` lists the zip (its directory), parses every name and reads one TIFF header for
the grid; `read` paints from the numbers and fetches nothing.

- **The name.** The file name without its extension must be `<stem>[a, b, c, d]`: four whole numbers in square
  brackets, separated by commas, spaces allowed. A matched file without them raises and is named; narrow the
  glob. Two files with one stem raise: a plane holds one box.
- **The order of the numbers is `[y1, y2, x1, x2]`**: first and last row, first and last column, 0-based, both
  ends included. So the box covers rows `y1..y2` and columns `x1..x2`, `(y2 - y1 + 1) x (x2 - x1 + 1)` pixels.
  The dataset does not document this, and its record guessed `[y1, x1, y2, x2]`. It was fixed against the pixels
  of all 148 files of the example (each fetched whole and decoded while writing this snippet): every file holds
  a frame of one colour, RGB (237, 28, 36), 5 pixels thick, whose outer edge is exactly rows `a..b` and columns
  `c..d`; every pixel of those four bands has that colour and no other pixel of the file does, inside the frame
  or outside it. The snippet reads this order only and has no param for another.
- **What is painted.** The whole rectangle, frame and interior, as 1. It is a box, not an outline of the object:
  in the fields of the example that were looked at the egg lies inside it with a margin.
- **URLs.** Zip members: a glob `<zip url>::<pattern>` (`fnmatch` syntax, `*` also crosses `/`), expanded with
  `io.expand`, or members one by one; several URLs are concatenated in binding order. The names hold `[`, `]`,
  `,` and spaces, and `[` opens a character class in a glob. A URL whose member part is exactly the name of a
  member is taken as that member, so one file is addressed by its literal name
  (`...zip::04_bounding_box_expert/Ov(Pt)_0133[989, 1172, 1276, 1467].tif`); in a pattern, write `[[]` for a
  literal `[`.
- **`images`** (optional, a list of URLs): the images the boxes were drawn on, copied from the `urls` of the raw
  that the label pairs with. Nothing about the files has to be looked up to set it. With it:
  - the stems of the images (name without folders and extension) and of the box files (name before the `[`)
    must be the same set, each once. A difference raises and lists the stems on either side;
  - the planes take the images' order: each URL's files sorted by stem (the URL without its extension, then the
    extension), URLs in binding order. That is the order `tiff-jpeg-voc-zip-glob` gives its files, so plane `k`
    of the label is the box of plane `k` of a raw bound with that snippet and the same URLs. A raw read by
    another snippet must present its files in that order; for names where no stem is the start of another it
    is plain name order.

  Without it the planes are the box files sorted by stem (folders included, the box left out), and nothing
  checks them against a raw: the harness compares shapes only.
- **Grid.** Rows and columns of the first page of the first plane's file, from its TIFF header. A stored member
  is opened by range; a deflated one cannot be, so its header costs the whole member once (8.7 MB in the
  example). The other files are never opened: their grids are taken to be the same, which the raw's reader
  checks for the images. Every box must lie on the grid (`y1 <= y2 < rows`, `x1 <= x2 < columns`), checked for
  all names at open; one that does not raises with its name, which is also how a file with another order of
  numbers would most likely show.
- **Access.** `plane`: a whole plane costs no bytes, so the harness may read one to find the box.
- **dtype.** `uint8`, values 0 and 1. **Voxel size:** `None`; a name states none.

## Known limits

- One box per file and per stem. A dataset with several boxes for one image (several files, or several
  brackets) is not read.
- The box-drawn copies are not read as images, and their pixels are not compared with the names at `read`; the
  agreement was checked once for the example, while the snippet was written (above).
- The grid of every plane is the first file's. A box file of another size than its image is not noticed unless
  its box leaves the grid.
- Zip members only. A plain URL or an HTTP directory glob passes through `io.expand` untested, and index names
  there stay percent-encoded, which the name pattern does not decode.
- The label says where an expert drew a rectangle. It is not a mask of the object, and a second object in the
  same field, if there is one, is unmarked.

## Example

`examples/figshare-24712389-opisthorchis-viverrini-egg-detection.yaml`: brightfield fields of stool
concentrate with *Opisthorchis viverrini* eggs (figshare 24712389). The raw is the 148 RGB TIFFs of
`03_obj_det_testing_dataset.zip` (1920 x 2448 x 3 `uint8`, all members deflated) read by
`tiff-jpeg-voc-zip-glob` as `zcyx` (148, 3, 1920, 2448). The label is this snippet on the 148 members of
`04_bounding_box_expert.zip`, `zyx` (148, 1920, 2448), with `images` naming the raw's glob. The 148 stems of
the two zips are the same (`Ov(Pt)_NNNN`, `Ov(Pt)_NNN`, `Ov_NNN`). The boxes are 148 to 287 rows high and 142
to 289 columns wide and cover 0.93% of the pixels on average.

Checked on the real files, beyond the frame check above: on planes 0, 5, 18, 76, 115 and 147 the label read
through this snippet is a filled rectangle with the bounding box of the red frame in the box-drawn file of the
same stem, and the raw plane read through `tiff-jpeg-voc-zip-glob` equals that file at every pixel off the
frame, so the planes pair and the box-drawn files are the fields with nothing changed but the frame.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
