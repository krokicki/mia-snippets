# jpeg-glob-folder-class-canvas-krokicki-601

The class of each JPEG of a set of loose files, as a label. The class is the name of the folder a file lies in,
and the label is made for a raw that `jpeg-tiles-canvas-glob-krokicki-58` reads: it takes that raw's urls and
`canvas`, has one plane per file in the same order, and holds the folder's class id where that reader puts the
image and 0 where it puts fill.

Written for `s-biad1458-pig-rbc-deformability-classes` (issue #601): 2,009 single-cell JPEG crops of differing
size in three HTTP directory indexes on `ftp.ebi.ac.uk`, `data/0-0.3/`, `data/0.3-0.6/` and `data/0.6-1/`,
with the folder name as the only annotation (no zip, no label file). `jpeg-tiles-canvas-glob-krokicki-58` reads
the raw and makes no label. The class-label readers each read another source or place the image elsewhere:
`jpeg-png-s3-list-class-canvas-i791` an S3 listing, with the image at the top left of the canvas;
`jpeg-zip-glob-folder-class-i972` and `jpeg-png-zip-folder-class-glob-i945` zips of images of one size;
`jpeg-hf-repo-class-canvas-i952` a Hugging Face repository listing.

**This snippet reads no pixel.** It is a label only, and what it presents is an image-level class painted as a
rectangle: see *Known limits*.

## What it reads

- **urls**: those of the raw, in the raw's order. Each is a glob over an HTTP directory index
  `<dir url>/::<pattern>`, a zip member glob `<zip url>::<pattern>`, a plain file or a zip member (`fnmatch`
  syntax). A glob is expanded with `io.expand` and sorted by name (as strings: `0(1).jpg, 0(10).jpg, 0(11).jpg,
  ..., 8_12.jpg`); several urls are concatenated in binding order, and a file named twice raises. This is what
  `jpeg-tiles-canvas-glob-krokicki-58` does with the same urls, so file k is plane k in both.
- **the class of a file**: the name of the folder it lies in.
  - a plain url (and a file of a directory glob): the last folder of the url's path, with percent-escapes
    decoded: `0-0.3` for `.../data/0-0.3/0(1).jpg`, `class a` for `.../class%20a/1.jpg`. A query (`?...`) is
    not part of the path.
  - a zip member: the last folder of the member's path, as the zip writes it: `0-0.3` for
    `<zip>::set/0-0.3/a.jpg`.
  - a file in no folder (`https://host/a.jpg`, `<zip>::a.jpg`) has the folder name `''`.

  An array whose urls span several folders gives each file the id of its own folder.
- **the label**: `zyx`, `(files, canvas height, canvas width)`, `uint8`. Plane k holds the id that `classes`
  gives the folder of file k over rows `(H - h) // 2` to `+ h` and columns `(W - w) // 2` to `+ w`, where `h x w`
  is the image's height and width and `H x W` the canvas, and 0 on the rest of the plane. That rectangle is
  where `jpeg-tiles-canvas-glob-krokicki-58` puts the image.
- **the size of an image** is read from the JPEG's frame header (SOF0 to SOF15), found by walking the segments
  before it. Nothing is decoded. A grey JPEG and a colour JPEG are the same to this snippet.
- `access` is `plane` (any region of a plane costs that file's header); `voxel_size_nm` is `None` (a JPEG's
  JFIF density is a print size).

**What is read when.** With `canvas` and `classes` given, `open_array` reads the listing (the directory index
or the zip's directory) and the header of the first file, nothing else. `read` reads the header of the file of
each plane it is asked for, once: the sizes are kept. A header is read through `io.open` from the file's start,
and the harness reads in 1 MiB blocks, so a file under 1 MiB is taken whole in one block, which the raw's reader
uses again in the same job without another request. A z range of several planes asks for its files' first
bytes together (`io.read_many`, where the harness has it and the files are plain urls). A deflated zip member
and a server without Range are staged whole with `io.fetch`.

## Params, and how each is chosen

Neither needs `harness describe`: bind without a param and the error of `harness smoke` says what the files
offer.

- `classes` (needed): a mapping of folder names to class ids from 1 to 255, e.g.
  `{"0-0.3": 1, "0.3-0.6": 2, "0.6-1": 3}`. The names are those of the folders the files lie in; which id a
  name gets is the binding's choice, from what the record says the folders mean. The same mapping can be given
  on the label of every folder of a dataset, and names it holds beside the array's folders are ignored. Bound
  without it, open fails after the listing alone:

  ```
  ValueError: params.classes is missing: a mapping of folder names to class ids from 1 to 255. The class of a
  file is the name of the folder it lies in, and the array's files lie in the folder '0-0.3' (574 files)
  ```

  A folder of the files that the mapping does not name fails the same way, with the names the mapping holds,
  the names it lacks and the folders with their file counts. A name that YAML reads as a number (`1`, `0.5`)
  must be quoted: the keys are strings.
- `canvas` (needed): `[height, width]` of every plane. It is the `canvas` of the raw the label pairs with; copy
  it from the raw (the harness refuses a label whose shape differs from its raw's). Bound without it, open
  reads the frame header of every file of the array, four files at a time, and fails with what
  `jpeg-tiles-canvas-glob-krokicki-58` states for the same files:

  ```
  ValueError: params.canvas is missing: [height, width] of every plane, the canvas of the raw this label pairs
  with. Measured from the JPEG frame header of each of the array's 574 files: heights 26 to 61 (the tallest is
  .../data/0-0.3/4.9_16.jpg, 61x48), widths 21 to 48 (the widest is .../data/0-0.3/1.9_1.jpg, 52x48), height x
  width. The smallest canvas that holds them all is canvas: [61, 48]
  ```

  That costs a HEAD and a GET per file: 375 s for the 574 files of `data/0-0.3/` on `ftp.ebi.ac.uk`, a slow
  host (the raw's reader, one file at a time, took about 20 minutes for the same folder). With `canvas` given
  nothing is measured: an image larger than the canvas raises when its plane is read (the first file at open),
  naming the file, its plane and its size.

Both are declared optional in `snippet.yaml` for one reason: the loader refuses a binding without a required
param before the snippet runs, and the snippet could then not say what the files offer. No array opens without
them.

## Known limits

- **The label is a class of the whole image, painted as a rectangle.** It outlines no cell: the corners of a
  crop around a round cell carry the id too. In the example every pixel of an image has its folder's id, and
  one array holds one id.
- **The 0 beyond an image is fill, not background.** A plane is as large as the largest image of its array;
  in the example an image covers 26% to 100% of its plane on the planes that were checked. The label is
  nonzero exactly where the raw holds the file's pixels.
- **The folder's name is the class**, and nothing else is: a deposit that keeps the class in a table or in a
  part of the file name needs another snippet. Only the last folder counts (`train/ring/` and `test/ring/` are
  both `ring`).
- **It pairs with `jpeg-tiles-canvas-glob-krokicki-58` by construction, not by a check.** The same urls give the
  same files in the same order, and the same canvas the same place; a label bound with other urls than its raw
  has the raw's shape only if the counts agree, and then marks other files' extents.
- **Sizes are checked plane by plane.** With `canvas` given only the first file's header is read at open; a
  file that is larger than the canvas or is not a JPEG raises when its plane is read. A canvas larger than
  needed is not noticed.
- **The frame header is trusted.** A JPEG whose height is defined after its scan (a DNL segment, height 0 in
  the header) is refused. The label does not look at the image data, so a file that is cut short after its
  header gets a label where the raw's reader fails.
- **One listing, read at open.** The planes are the listing's files at the time of the open; a file added to a
  folder later shifts z in the raw and in the label alike.
- Zip members (stored and deflated), several folders in one array, grey JPEGs, percent-escaped folder names, a
  frame header behind 180 kB of APP segments and a server without Range were exercised on synthetic data only,
  each against `jpeg-tiles-canvas-glob-krokicki-58` on the same files. The example is baseline colour JPEGs in
  HTTP directory indexes. Progressive JPEGs were not exercised.

## Example

`examples/s-biad1458-pig-rbc-deformability-classes.yaml`: BioImage Archive S-BIAD1458, brightfield crops of
single pig red blood cells in a dielectrophoretic microfluidic chip, sorted into three folders by strain under
stretching: `0-0.3` (hard, 574 files), `0.3-0.6` (deformable, 929) and `0.6-1` (soft, 506). Bound as three raws
through `jpeg-tiles-canvas-glob-krokicki-58` (`zcyx`, canvases `[61, 48]`, `[70, 46]`, `[69, 48]`) and three
labels through this snippet (`zyx`, ids 1, 2, 3), each on its raw's url and canvas.

- `harness smoke` passes: raws `[574, 3, 61, 48]`, `[929, 3, 70, 46]`, `[506, 3, 69, 48]`, labels
  `[574, 61, 48]`, `[929, 70, 46]`, `[506, 69, 48]`, 295,726 bytes, 21 s.
- `harness crop --n 4` made 4 of 4 crops with their labels (none rejected for content or as unlabelled);
  `harness verify` found the PNGs and boxes in order (its one complaint, `crop.json has no licence`, is the
  test record's, which has no licence field).
- 32 planes (11, 10 and 11 of the three folders: the first, the last, eight drawn at random and the files the
  issue names, `0(1).jpg`, `4.9_16.jpg`, `3(18)_8.jpg`) were read through this snippet and through
  `jpeg-tiles-canvas-glob-krokicki-58` and compared with the same file fetched apart and decoded with
  `imagecodecs`: every label plane is the folder's id over the decoded image's height x width at
  `((H - h) // 2, (W - w) // 2)` and 0 beyond, and the raw plane holds the decoded pixels exactly there and 0
  where the label is 0. `4.9_16.jpg` (61x48) fills its plane; `3(18)_8.jpg` (69x32) spans its canvas's height.
- Bound without `canvas`, the three folders measured `canvas: [61, 48]`, `[70, 46]` and `[69, 48]` (heights 26
  to 61, 29 to 70, 33 to 69; widths 21 to 48, 22 to 46, 24 to 48), the canvases the raw's reader stated in the
  issue, in 375, 496 and 226 s (574, 929 and 506 files; 2.6 MB in all).

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
