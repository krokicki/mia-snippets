# png-id-list-canvas-i1218

PNG pictures of differing height and width that a host holds one file each and that only text lists name, one
picture per z plane on a canvas the binding gives: each picture unchanged in the centre of its plane, 0 around
it. The urls are the lists; the file of each name is `base` + name + `suffix`.

Written for `github-by256-emps-particle-segmentation` (issue #1218): 465 electron micrographs of particles and
their instance maps, one PNG each under `https://raw.githubusercontent.com/by256/emps/dd8f86d/images/` and
`.../segmaps/`, in 218 different sizes. raw.githubusercontent.com has no directory index (`harness list` of
the folder is a 404), so no glob url stands for the files; the repository names them in `train.csv` and
`test.csv` (one bare id per line, no first line of column names, no ending: `f78844f8ce`) and in
`metadata.csv` (a comma-separated table, `filename,doi,locator,regions`, whose `regions` cells are quoted and
hold commas). The list readers that existed take the names as the urls' endings (`png-file-list-glob-i763`: no
suffix, grey PNGs of one size) or read tab-separated tables (`png-biostudies-list-pairs-i720`: no canvas).

## What it reads

- **urls**: one or more lists, taken in binding order. A list is a text file (UTF-8) of one of two forms:
  - without `column`: one name per line, every line a name (there is no first line of column names); empty
    lines are skipped and a name is taken without the blanks around it;
  - with `column`: a comma-separated table whose first line names its columns. Cells may be quoted and hold
    commas, doubled quotes and line breaks (the csv module reads it, cells of any length). The name is the
    cell of that column in each row. A row with another number of cells than the first line, or an empty cell
    in the column, raises with the row's number.

  A name written again, in the same list or a later one, is the plane it already is (a table of annotations
  that has one row per region names its picture many times). A tab-separated table is not read.
- **the files**: the file of a name is `base` + name + `suffix`, the name percent-encoded where a url needs it
  (a `/` in a name stays: `sub/a.png` is a file in a folder below the base). Each is a PNG of one picture:
  grey or RGB, 8 or 16 bits a sample (colour types 0 and 2), interlaced or not. A palette or alpha PNG, a bit
  depth of 1, 2 or 4, a PNG with a transparency chunk and a file that is no PNG raise when their plane is read
  (the first file at open) and say what the file is. All files of an array are of the first file's kind (bit
  depth and colour type); another kind raises at its plane.
- **the array**: file k, in the order of the lists, is plane k.
  - grey files: `zyx`, `(files, canvas height, canvas width)`, `uint8` or `uint16`, values as stored (a
    16-bit map of instance ids stays what it is);
  - RGB files: `zcyx`, `(files, 3, height, width)`, c = R, G, B as stored;
  - RGB files with `samples: grey`: `zyx`, the value the three samples share. A file in which they differ in
    any pixel raises when its plane is read, and says in how many.

  Each picture is unchanged in the centre of its plane: its top left corner is at row `(height - h) // 2` and
  column `(width - w) // 2`, and the rest of the plane is 0. Nothing is cropped, resampled or blended.
- `access` is `plane`: a PNG's rows are one deflate stream, so any region of a picture costs the whole file.
  `voxel_size_nm` is None: a PNG states no pixel size (the files this was written for have no `pHYs` chunk,
  which would be a print density anyway).

**Pairing.** The plane order comes from the lists alone, and the place of a picture on its plane from its own
height and width. Arrays that are bound to the same lists, with the same `column`, and take the same `canvas`
therefore hold the same names plane for plane, and a picture and a mask of the same height and width lie on
the same pixels. A mask of another size than its picture would be centred by its own size and so lie beside it:
the snippet does not compare the two arrays (see the limits).

**Requests.** Every file is a request of its own that `io` hands on whole (it reads in blocks of 1 MiB, more
than one of these pictures), so a header cannot be read apart from its file:

- `open_array` with `canvas` fetches the lists and the first file (for its header: the array's dtype and
  axes). No other file is touched.
- `read` fetches the file of each plane it is asked for, checks its header against the canvas and the first
  file's kind, decodes it and returns the region asked for. The last plane is kept, so the channels and the
  patches of one picture cost one request and one decoding.

## Params, and how each is chosen

None needs `harness describe`: bind without them and the error of `harness smoke` says what is there.

- `base` (needed): the url of the folder that holds the files, ending in `/`. A list says names, not where
  the files are, so this comes from the record (the folder of its sample url, of its `path_pattern`). Bound
  without it, the error says how many files the lists name and the first names: `the 2 list(s) name 465
  files, the first 'f78844f8ce', 'f6f3758bf4', '4ec7671d11', ... (465 in all)`.
- `suffix`: the ending given to every name, `.png` for a list of bare ids; left out for names written with
  their ending (`f78844f8ce.png`). Which it is shows in the names the errors quote. A wrong base or suffix is
  the 404 of the first file at open, which states the three parts: `.../images/f78844f8ce: 404 from the host.
  The list names 'f78844f8ce' (plane 0) and the host has no file at params.base + name + params.suffix =
  'https://.../images/' + 'f78844f8ce' + ''. ... names written without an ending take one, e.g. suffix: '.png'`.
- `column`: for a table, the name of its column of file names. Bound without it on a list whose first line
  holds commas, or with a name the table lacks, the error lists the columns, each with its number of distinct
  cells and its first cell: `'filename' (465 distinct cells in 465 rows, the first 'f78844f8ce.png'); 'doi'
  (322 distinct cells in 465 rows, the first '10.1016.j.chemosphere.2019.06.008'); ...`. A list of one name
  per line whose first line is a column name all the same (`id`) shows as the 404 of that "file" at open; the
  error says to give it as `column`.
- `count`: the number of z planes, i.e. the distinct names of the lists. `shapes` in smoke's output gives it.
  Open fails on another number and says how many the lists name, so a changed list (a url at a branch, `HEAD`)
  is noticed instead of shifting z.
- `canvas` (needed): `[height, width]` of every plane. Bound without it, open reads the PNG header of every
  file of an array of up to 1000 files (of a larger one, 1000 evenly spaced files, the first and the last
  among them, and it says that a file it did not read may be larger) and fails with what they state, ending
  `canvas: [H, W]`: `the headers of the 465 file(s) state 8-bit RGB x465, 512 to 621 pixels high and 512 to
  1088 wide, in 218 different sizes (height x width); the tallest is .../images/027f25010a.png (621x512), the
  widest .../images/bc1fe886af.png (512x1088); the smallest canvas that holds them all is canvas: [621, 1088]`.
  The measure fetches each file it reads (two requests a file, eight files asked for at once of which `io`
  has four in flight), and the files stay in the job's cache. Arrays that pair take the same canvas: measure
  the one with the pictures, and the masks' when they may differ. With `canvas` given nothing is measured: a
  file larger than the canvas raises when its plane is read, naming the file, its plane, its size and the
  smallest canvas that holds it and the present one.

  A canvas is as large as the largest picture of its array, so part of a plane of a smaller picture is 0, and
  a box drawn there holds less picture or none (the harness's content filter drops a box of one value).
- `samples: grey`: for RGB files that hold a grey picture, when the record says the three samples are copies.
  The snippet checks it on every plane it reads; where a file's samples differ the error says to drop the
  param, and the array is then `zcyx`.

## The dataset it was written for

What testing showed of `github-by256-emps-particle-segmentation` at commit `dd8f86d`:

- **Lists.** `train.csv` (366 ids) and `test.csv` (99) share no id and name 465 files; the `filename` column
  of `metadata.csv` names the same 465 with `.png`, in another order (the ids of the two lists interleaved,
  each list's in its own order). The three lists are byte for byte the same at `HEAD` and at `dd8f86d`.
- **Files.** All 465 images are 8-bit RGB PNGs (chunks IHDR, IDAT, IEND only) in which R = G = B in every
  pixel, 116 MB in all; all 465 segmaps are 16-bit grey PNGs, 2.8 MB in all, 11,535 particles, ids up to 497.
  Every segmap has the height and width of its image.
- **Sizes.** 512 to 621 pixels high (458 of 465 are 540 or less) and 512 to 1088 wide (median 614; 453 are 800
  or less), in 218 sizes. On the canvas `[621, 1088]` a picture covers 47% of its plane on average, and 31% of
  the places a 256x256 box can take lie wholly on a picture.

## Known limits

- The pictures of one array share a canvas, so planes of small pictures are part 0 (above). Splitting the
  files into arrays of like size would take the header of every file at every open, which this snippet does
  not do: it has no param that chooses files by size.
- It does not compare a mask with its picture. Pairs are placed alike only when both files have the same
  height and width; for the dataset above that was measured for all 465 pairs.
- The canvas of an array of more than 1000 files is not measured whole. A file larger than the canvas, of
  another kind than the first, or with differing samples under `samples: grey` fails its own plane's read,
  not the open.
- Grey and RGB PNGs of 8 or 16 bits only: no palette, alpha, 1/2/4-bit pictures, JPEG or TIFF; no zip members.
- Comma-separated tables and plain lists only; no tab-separated table, no JSON list, no choice of rows (every
  row of a table is a plane, or the same plane again).
- A list at a branch url changes when the branch does; `count` notices a changed number, not one name
  replaced by another. Bind the list at a commit where the planes must stay the same ones.
- z is a stack of separate pictures in list order, not a volume.
