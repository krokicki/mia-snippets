# tiff-glob-embedded-roi-points-krokicki-332

Reads a set of single-page **TIFF** files, one file per z plane, and, as its label form, the points of the
**ImageJ point / multi-point ROI embedded in each of those TIFFs**: the selection that was active when ImageJ
saved the image, which ImageJ writes into the file's own metadata (TIFF tags 50838 / 50839, entry `roi `), not
into a `.roi` file. `tiff-imagej-points` reads `.roi` files beside one TIFF; this snippet reads the ROI inside
each TIFF of a set.

No ImageJ ROI library is on the harness allowlist, so `snippet.py` parses the ROI itself (`struct`): the 64-byte
big-endian header (`Iout`, version, type, bounding box, point count, options), the coordinate block after it, and
through the second header the per-point counter block.

## URLs (both forms)

Zip members (`<zip url>::<member>`), plain file URLs, or globs over a zip's members or an HTTP directory index
(`<zip url>::<glob>`, `<dir url>/::<glob>`; `fnmatch` syntax, so `[!9c]*` leaves names out), expanded with
`io.expand`. The files of one glob are sorted by name and the urls are concatenated in binding order, as
`image-tiles-glob-krokicki-9` does, so a label of this snippet also pairs plane for plane with a raw of that
snippet over the same urls. One file gives an array without a z axis. A file named twice raises.

z is a stack of separate images, not depth. Every file must have the first file's y and x size and its pixel
size (and, in the image form, its samples and dtype); a file that differs raises with both descriptions, and the
files of each kind are bound as arrays of their own.

## Image form: no params

- **What is read.** Each file's one page: `YX` gives `zyx`, `YXS` (RGB, RGBA) gives `zcyx` with the samples as
  `c` in file order. Multi-page files, stacks and files with several series are refused. Values and dtype are
  the file's, in native byte order.
- **Reading.** `open_array` opens the first file only. When the pixels are stored uncompressed in one run
  (ImageJ's own TIFFs), `read` fetches the rows it is asked for by range and `access` is `chunk`; a compressed
  page is decoded whole, and a deflated zip member (`NeedsFetch`) is staged whole, with `access: plane`.
- **Voxel size.** ImageJ's `unit` with `X/YResolution`, for y and x; `None` when the unit is not a length this
  snippet knows (ImageJ writes `inch` and 1 pixel per inch for an uncalibrated image) or the file is not
  ImageJ's.

## Label form: `ids`

`ids` is what makes the array a label; it has no default, and a value other than the two below raises with
them.

- **Points.** Only ROI type 10 (point; a multi-point ROI is the same type with several points); any other type
  raises with the file and the type. Coordinates are image pixels, x right and y down from the image's corner.
  A ROI with sub-pixel resolution (option bit 128, version >= 222) gives floats, otherwise the integer block is
  used (bounding-box corner + offset). A point marks the pixel it lies in, `(row, col) = (floor(y),
  floor(x))`; a point outside its image raises.
- **Result.** `zyx` `uint16` on each file's y and x (also for an RGB file), 0 where no point is. Headers and
  metadata only: no pixel of a TIFF is read. `access: plane`; a plane is painted when it is read.
- **`ids: point`.** Each point carries its 1-based number in its own file's ROI, in the ROI's order, so the
  numbers start again at 1 on every plane (instance ids per image). Of two points in one pixel the later is
  kept.
- **`ids: counter`.** Each point carries 1 + the index of the ImageJ multi-point **counter** it was clicked with
  (0 to 255, the low byte of the per-point counter block that version >= 228 ROIs have), for ROIs whose
  counters stand for classes. A ROI without a counter block has counter 0 everywhere. Choose it only when the
  dataset says what its counters mean.
- **`radius`.** 0 (default): one pixel per point. `r` (1 to 64): the disc of pixels whose centres are within `r`
  pixels of the point's pixel, clipped at the image edge; a pixel in reach of several points takes the nearest
  (a tie the earlier). A disc is a marker of where the point is, chosen in the binding; it is not the extent of
  the annotated structure, which a point ROI does not hold.
- **A file without a ROI.** By default `open_array` raises and names every such file, so the binding can leave
  them out of the label and of its raw (by glob, e.g. `[!9c]*`), or set **`no_roi: empty`**, which gives each of
  them a plane without points. Leaving out is right when the image was annotated but its marks were not saved;
  `empty` is right when no ROI means nothing to mark. The dataset's own tables or README say which.
- **`points`.** The opened label also carries `points`, per file a list of `{x, y, row, col, counter, position,
  id}` (`position` is the 1-based stack slice in the counter block, 0 for none).

No param needs `harness describe`: `ids` and `radius` are choices about the label, and the files `no_roi` is
about are listed by the error.

## Known limits

- The label form reads every file's header and ImageJ metadata at open, so that a file without a ROI, a ROI
  that is no point ROI and a file of another size are found before any crop is planned. Range reads come in
  1 MiB blocks, so open costs one or two blocks and two requests per file (ImageJ writes the metadata in front
  of the pixels); the blocks are shared with the image form's reads of the same members. Deflated members are
  staged whole instead, which costs every file in full.
- Only the selection (`ROI`) is read. An ImageJ **overlay** (`Overlays`, a list of ROIs) is not; the no-ROI
  error says how many of the files without a ROI have one. Area and line ROIs raise. ROI names, colours, point
  styles and a point's stack position are not used.
- The ROI holds no class or meaning: what a point marks is the dataset's statement, in the binding's
  `label_key`.
- The image form returns samples as `c` and has no option to merge identical samples; OME or plain-TIFF
  resolution tags are not read as a voxel size.
- Requests are the harness's; the snippet does not retry.

## Example

`examples/figshare-34440804-smg-bud-count-phase-contrast.yaml`: two sets of Figshare 34440804 (mouse
submandibular gland explants; buds counted by hand with ImageJ's multi-point tool, one point per bud), each a
zip of stored, uncompressed ImageJ TIFFs.

- `2021-03-25-BB94-washout.zip`: 48 files, uint16 2044x2048, big-endian, 650.0002 nm (unit `micron`, 1.538461
  pixels per micron). Every file has a ROI; the 48 ROIs hold 1,226 points, and each file's number of points is
  its `bud_number` in the set's `*-budCount.txt` (3 to 101 a file).
- `2024-11-12-BB-94-titration-day0.zip`: 35 files, RGB uint8 3024x3226, uncalibrated (unit `inch`). 33 have a
  ROI, 208 points in all, each file again matching its `bud_number`; `99df86e2...` and `c7dc2ecf...` have
  neither ROI nor overlay although the table counts 1 bud for each, so the binding leaves them out of the raw and
  the label (three globs, 28 + 3 + 2 files).

All 81 ROIs are type 10, version 228, with sub-pixel coordinates and counter 0 on every point; no two points of
a file are closer than 40 px, and every point has a pixel of its own. On overlays of each set's first image
the points lie inside the gland, on the titration image one in each rounded bud. Each raw's first plane read
through the snippet equals tifffile's decode of the whole member, and a 256-row region costs 2 to 3 MiB instead
of the 8.4 or 29.3 MB file. Smoke: raw `[48, 2044, 2048]` and `[33, 3, 3024, 3226]`, labels `[48, 2044, 2048]`
and `[33, 3024, 3226]`, 89,105,818 bytes. The example binding's `snippets_commit` is the commit before this
snippet's own (a binding can't name the commit that adds it); a binding written by the worker names a commit
that contains the snippet.
