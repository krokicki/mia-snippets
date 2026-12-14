# tiff-planes-canvas-glob-krokicki-326

Reads a set of TIFF files that **differ in height and width** and may hold **more than one plane each** as one
array: one file per z plane, the planes of a file along c. It is `tiff-tiles-canvas-glob` (single pages, `pair`,
`count`) for files of several planes, and `tiff-zip-channel-pages-canvas-krokicki-137` (pages as channels) for
files that an ImageJ header calls a z stack or that hold their planes as RGB samples, with labels: the 2-D masks
that sit under the same names in a sibling folder pair with the multi-plane images, or with the one plane of
them that they were drawn on (`plane`).

**This snippet adds pixels the files do not hold.** An array has one shape, so every plane is a canvas of
`params.canvas` (height, width). A file's pixels sit unchanged in the centre of its plane; the rest of the plane
is 0, in a raw array and in a label array alike. See *What the fill means*.

- **URLs.** Each URL is a zip member glob `<zip url>::<pattern>`, a glob over an HTTP directory index
  `<dir url>/::<pattern>`, a zip member or a plain file (`fnmatch` syntax; `*` also crosses `/`, so
  `x.zip::A/*.tif` takes the files of every folder under `A/`). A glob is expanded with `io.expand` and sorted by
  name as strings (`c_1.tif, c_10.tif, c_2.tif`); several URLs are concatenated in binding order, and a file named
  twice raises.
- **Files.** One series, read with tifffile, in one of these layouts (tifffile's axes):

  | axes | what it is | planes of the file |
  |---|---|---|
  | `YX` | one grey page | 1 |
  | `ZYX`, `TYX` | a stack of grey pages the file calls depth or time (ImageJ `slices=2`) | the pages, with `stack: c` only |
  | `CYX`, `QYX`, `IYX` | a stack of grey pages that are channels, or unnamed | the pages |
  | `SYX`, `YXS` | one page with samples per pixel, planar or interleaved (RGB photometric) | the samples; 1 with `samples: grey` |

  Anything else raises and says what tifffile reads: a file with two axes beside y and x (a hyperstack, pages of
  RGB), several series, a file that is not a TIFF, a 0-byte file.
- **Axes.** `zcyx` when the first file holds several planes, `zyx` when it holds one (a mask, a grey image, or
  `samples: grey`) or when `plane` takes one. z is the file, in the order above; c is the plane within the file, in file order. All files
  of an array hold the first file's number of planes and its dtype; another one raises at `read`, naming both
  files. The dtype is the files' own, in native byte order (ImageJ writes big-endian).
- **`canvas: [height, width]`** (needed). A file of `h x w` occupies rows `(height - h) // 2` to `+ h` and columns
  `(width - w) // 2` to `+ w` of each of its planes; every other pixel is 0. A file taller or wider than the
  canvas raises at `read`, naming the file and its size: nothing is ever cropped. A raw and its labels take the
  same canvas, so a mask of its image's size lands on its image.
- **`pair: [this, other]`**. Two parts of the url, e.g. `["/cells/", "/cells_masks/"]` on the array bound to
  `...::D/cells/*.tif` and `["/cells_masks/", "/cells/"]` on the one bound to `...::D/cells_masks/*.tif`. `this`
  must occur exactly once in every url. The url with `other` in its place is the partner, which is expanded as
  well, and a file is kept only when the partner's files hold its own url with `other` in place of `this`. Both
  arrays then hold the same file names in the same order, so z index k of the label is the mask of z index k of
  the raw, also when one folder holds a file more (a `Summary.csv` never matches `*.tif`; an image without a mask
  is dropped). Without `pair` two arrays pair by position only.
- **`exclude: [patterns]`**. `fnmatch` patterns over the whole file url. A file whose url matches one is left out;
  with `pair`, so is a file whose partner url matches one, so a raw and its labels take the same list and stay in
  step. A pattern that matches no file of the array or its partner raises.
- **`count`**. The number of planes after `exclude` and `pair`. Open fails on another number, so a listing that
  changed is noticed instead of shifting z.
- **`stack: c`**. Needed for `ZYX` and `TYX` files. The file says its pages are depth or time, and this snippet
  can only return them along c, because z is the file. That is right when the pages are channels that were saved
  as slices, and it is the only shape under which one 2-D mask per file pairs with all the pages of its image
  (the harness compares a label with its raw on every axis but c). Without the param such a file raises with the
  number of pages and the ImageJ metadata (`slices`, `spacing`), and the binding's reasons say why c is right.
  Files of other layouts in the same array (`CYX`, `YX`) are read as they are. When the mask belongs to one of
  the pages, the raw is that page: `plane`, without `stack`.
- **`samples: grey`**. For files whose samples are identical copies (a grey image saved as RGB): sample 0 is
  the file's one plane and the array is `zyx`. Every file read is checked; samples that differ raise, so a
  colour or multi-channel file is never reduced to its first sample. A file without samples passes through. Without the param the samples are channels,
  which for identical copies means three equal channels.
- **`plane: k`**. Plane k (0-based) of every file is the array, which is then `zyx`: page k of a stack (also of
  one the file calls Z or T) or sample k. It is for files whose planes show different things when the array is
  one of them. The harness pairs a label with every channel of its raw and crops any of them, so a 2-D mask
  that was drawn on one plane must not be paired with a `zcyx` raw: its outlines would be laid over the other
  planes as well. Bind the mask's plane as the labelled raw and the other planes as raw arrays of their own,
  without labels. See *How `plane` is chosen*. All files must hold the first file's number of planes. `plane`
  goes without `stack` and `samples`.
- **Voxel size:** `None`. In the set this was written for, the files of one folder, and an image and its mask on
  the same pixel grid, state different pixel sizes or none (see *Example*), so the snippet reports none rather
  than the first file's.
- **Access.** `plane`: one file is one z plane, and any region of it costs the whole file, read through
  `io.open`, or `io.fetch` for a deflated zip member or a server without Range. The last file decoded is kept, so
  the channels and the patches of one file cost one read. The height and width of the files read so far are
  kept too, and a region that lies on the fill of such a file reads nothing.

## Why it opens lazily, and how `canvas` is chosen

The height and width of a file are in its TIFF header alone, and a deflated zip member cannot be read in part:
`io` reads a zip in 1 MiB blocks and the members of such a set are about that long, so looking at every header
costs the whole set. `open_array` therefore lists the files (and the partner's, with `pair`) and reads the first
file, for the number of planes and the dtype; every other file is fetched when `read` asks for its plane, and
checked then (canvas, planes, dtype, `samples: grey`).

To choose `canvas`, bind the array once **without it**. Open then reads every file of the array and fails with
what they offer, e.g.

```
params.canvas is required: [height, width] of every plane; the 61 files are 420 to 1016 pixels high and 311 to
1010 wide (height x width; 9 fit 512x512, 61 fit 1024x1024); the tallest is ...::COS7/Heat/38/38_1h_Indiv/
treated_3_cell_2.tif (1016x850), the widest ... (910x1010); the smallest canvas that holds them all is canvas:
[1016, 1010]. Planes per file: 3 (61 files); dtype: uint16 (61 files); tifffile axes: SYX (61 files)
```

and, where files are Z or T stacks, that they need `stack: c`. That read costs the bytes of the whole array, once
(a writable dataset cache keeps the members for the later reads). `harness describe` is not needed for any
param: `pair` and `exclude` come from `harness list`, `count` from smoke's `shapes`, `stack` and `samples` from
the errors above, `plane` from the error below.

## How `plane` is chosen

A file does not say what its planes show, nor which of them a mask in another folder was drawn on. Bind the raw
once with `pair` and a plane that no file has (`plane: 99`). Open reads the first file and its partner and fails
with what the file offers:

```
params.plane 99 is not a plane of the files: ...::COS7/Heat/38/38_1h_Indiv/treated_13_cell_1.tif holds 3 planes
(SYX (3, 601, 559)), so plane is 0 to 2: plane 0: 2731 to 56546, mean 11696, 9667 where the partner is nonzero
and 12064 where it is 0 (correlation -0.09); plane 1: 129 to 1299, mean 528, 726 where the partner is nonzero and
492 where it is 0 (correlation 0.51); plane 2: 2239 to 40924, mean 10742, 10082 where the partner is nonzero and
10862 where it is 0 (correlation -0.05) (partner: ...::COS7/Heat/38/38_1h_Indiv_masks/treated_13_cell_1.tif)
```

A mask of bright structures was drawn on the plane that is brighter under it than beside it: plane 1 here. Where
every plane is (one stain seen at two depths, a mask of whole cells), the mask may belong to all of them and the
array stays `zcyx`; where none is, the files may not pair at all. The comparison is of one file, by the mean and
the correlation of the plane with mask > 0, and it is evidence, not proof: look at the pictures (the crops'
overlays) and say in the binding's reasons what was found. Without `pair`, or when the partner is not one plane
of the file's size, the error gives the planes' ranges and means alone.

## What the fill means

- The 0 around a file is not data. In a raw array it is black that the image does not contain; in a label array
  it reads as background, although nothing is known about that area. A raw file may hold real 0 pixels too, so
  the fill cannot be told from data by its value; the file's extent follows from its height and width only.
- The harness draws crops anywhere on the canvas. A crop shows a file, or a part of it, with black around it,
  and its intensity stretch includes the fill. A crop that holds no file pixel is constant and the harness's
  content filter drops it.
- Keep the canvas tight: the largest height and the largest width among the array's files. One large file makes
  every other plane mostly fill; where a few files are much larger than the rest, leave them out of the array
  with `exclude` and bind them as a second array of plain urls with its own canvas.
- The planes are independent pictures. z is the order of the file names, not depth, and position on the canvas
  says nothing about where a crop lay in the field of view it was cut from.

## Known limits

- The fill, above. A set whose files share one shape and hold one page belongs to `tiff-zip-glob-rgb` or
  `image-tiles-glob`, which add nothing.
- Lazy checks: a file that does not fit the canvas, or holds another number of planes or dtype than the first,
  raises when its plane is read, not at open. Measuring once without `canvas` reads them all and reports mixed
  plane counts, dtypes and axes together.
- No size classes (`skip_larger` and the like): sizes are not known at open.
- c is the order of the planes in the file and says nothing about what they are. A `ZYX` file read with
  `stack: c` may really be two depths; the snippet cannot tell, and the binding's reasons must.
- The snippet does not know which plane a mask belongs to, and reads what the binding says. A label bound to a
  `zcyx` raw is taken by the harness to hold for every channel. `plane` is one number for the whole array: a set
  whose files order their planes differently is not read correctly by it, and the error that helps to choose it
  looks at the first file only.
- `pair` matches whole urls: `cells/7.tif` pairs with `cells_masks/7.tif`, not with `cells_masks/7_mask.tif`. It
  compares listings; it cannot tell whether same-named files show the same thing.
- Each file is read whole into memory: for sets of small files (single cells, fields of view), not for large
  stacks or pyramids. No pyramid levels, no hyperstacks, no pages of RGB.
- Directory-index globs (`<dir url>/::<pattern>`) and stored zip members go through the same code as deflated
  members; they were exercised on synthetic data only.

## Example

`examples/zenodo-24136403-mitodecode-mito-classification.yaml`: Zenodo 24136403 (MitoDecode), four zips of
deflated members, every file uncompressed TIFF.

| array | files | layout | read as |
|---|---|---|---|
| COS7 `Cold/RT/RT_1hour`, `RT_1hour_2` | 22, 20 | ImageJ, one page, 512x512 uint16 | `zyx`, with masks |
| COS7 `Control/...individual cell` | 107 | ImageJ stacks of 2 pages, 324x375 to 1500x1095 | `zyx` twice: `plane: 1` with masks, `plane: 0` without |
| COS7 `FCCP/5uM/ML_individual cell` | 104 | ImageJ stacks of 2 pages, up to 1731x1908 | `zyx` twice: `plane: 1` with masks, `plane: 0` without |
| COS7 `Heat/38/38_1h_Indiv` | 61 | tifffile planar RGB, 3 differing samples | `zyx` three times: `plane: 1` with masks, `plane: 0` and `plane: 2` without |
| COS7 `H2O2/100_Indiv` | 121 | tifffile planar RGB, 3 identical samples | `zyx` with `samples: grey` |
| COS7 `Heat/42/42_1h_Indiv` | 193 | tifffile planar RGB, 3 differing samples | `zcyx` (c = 3) |
| Confocal | 258 + 1 | one page, 282x304 to 601x601, and one of 1000x1000 | `zyx`, two arrays (`exclude`) |
| SIM `*.cxd-fairSIM.tif` | 346 | ImageJ, one float32 page, 1024x1024 and two smaller | `zyx` |
| SHSY5Y | 2279 | tifffile planar RGB, 3 differing samples, up to 1004x1288 | `zcyx` (c = 3) |

The five label arrays are the single-page uint16 instance masks of the first five COS7 folders (`pair`, `count`).
In Control, FCCP and Heat 38 they are paired with plane 1 of their images, the plane that shows the mitochondria
they outline. The other planes show other structures (bright puncta in plane 0 of Control and FCCP; nuclei in
plane 0 and fibres in plane 2 of Heat 38; none is documented) and are raw arrays of their own.

What was checked on the real files:

- `harness smoke` of the binding (below), and `harness smoke` of the three files the issue names with their masks:
  `Cold/RT/RT_1hour/RT_1hour1.tif` (`zyx`), `Heat/38/38_1h_Indiv/treated_13_cell_1.tif` (`zcyx`, c = 3) and
  `Control/Control_ML_individual cell/treated_10_1.tif` (`zcyx`, c = 2 with `stack: c`).
- Eleven files of all layouts (those three and their masks, an H2O2 file with `samples: grey`, an SHSY5Y crop,
  two Confocal files and a SIM file) read through the snippet and the harness `io`, and compared with the same
  members fetched apart and decoded with tifffile: every plane holds its file's pixels at the stated place and 0
  elsewhere, in the file's dtype.
- The canvases, counts and pairs come from the TIFF header of every bound file, read apart from the snippet:
  each of the 314 masks has its image's height and width, and all 121 H2O2 files hold three identical samples.
  Of SIM, only the two files shorter than a 1024x1024 float32 page were measured.
- The Control and FCCP stacks: 196 of the 211 files call their two pages `slices=2`, 15 Control files (ImageJ
  1.54p) call them `channels=2`. The pages are two stains, not two depths: they show different structures.
- Which plane the masks belong to, on all 272 images of Control, FCCP and Heat 38 and their masks, fetched
  through the harness `io` and decoded with tifffile apart from the snippet. Correlation of mask > 0 with the log
  of each plane: plane 1 gives 0.44 to 0.60 (Control), 0.21 to 0.53 (FCCP), 0.43 to 0.59 (Heat 38); the other
  planes give -0.27 to 0.33. Plane 1 is the best in 271 files, and in the other one (FCCP `treated_5_2.tif`, 0.26
  against 0.27) the overlay shows the outlines on the mitochondria of plane 1 as well. No shift or flip of the
  mask fits plane 1 better than the mask as stored (18 images of these three sets), nor the single plane of
  the Cold/RT images (12 images, with the transpose too; the masks follow them at 0.36 to 0.56). An earlier binding read all planes of these
  files as channels of one labelled array, and its crops of planes 0 and 2 showed masks that follow nothing in
  the picture; that is why `plane` exists.
- `plane` through the harness: the 42 planes that the binding's raws 2 to 4 and 11 to 14 return for 18 files
  (six each of Control, FCCP and Heat 38) equal tifffile's decoding of the files, each with its mask at the same
  place on the canvas; `harness crop` of the labelled arrays with `harness preview`, whose overlays show the
  outlines on the mitochondria; and the error of `plane: 99` on the Heat 38 and Control arrays (above).
- Pixel sizes: the headers state 107.5 nm (Cold/RT, image and mask), 119.4 nm in a Control image against 65 nm in
  its mask, 65 nm or none in FCCP, none in the tifffile-written files, 100 nm in most Confocal files
  and 53.75 nm in SIM. The snippet reports none.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding cannot name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
