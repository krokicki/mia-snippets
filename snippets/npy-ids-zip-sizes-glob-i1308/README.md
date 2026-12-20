# npy-ids-zip-sizes-glob-i1308

Reads a set of **2-D NumPy `.npy` id masks that differ in height and width**, chosen by glob from the members of
a zip (or from an HTTP directory index, or listed one by one), as one `zyx` array of whole numbers: one file per
z plane in sorted name order.

Why it exists: label masks saved one `.npy` per image, beside pictures of many sizes, often as float64.
`npy-planes-zip-glob-krokicki-179` stacks 2-D `.npy` files but takes the first file's shape and dtype for all and
gives values as stored, so a float64 mask is refused as a label and a second size raises.
`tiff-rgb-zip-sizes-glob-i412` reads the pictures of such a set; this snippet reads their masks and **gives an
array its shape the same way, with the same params, and places a file exactly where that reader places the
picture**, so that a mask bound with the picture's params lies on its picture.

A file is what `np.save` writes: a text header (shape, dtype, C or Fortran order) followed by the values,
uncompressed. The header is parsed with `numpy.lib.format` and the values are taken from the file's bytes.
Nothing is unpickled.

## Whole numbers

A label array is of an integer type, and the files of one set need not share a dtype (the set this was written
for stores uint16, int32, uint32 and float64 masks in one folder). The array has **one integer dtype:
`params.dtype`, `int32` without it**, whatever the files store; open reads no file to choose it. Every file is
brought to it **without changing a value**:

- a float file must hold whole numbers. One that holds `2.5`, NaN or inf raises when it is read, naming the
  file, the value and how many such values there are; nothing is rounded;
- every value must fit the dtype. A file with an id above 2,147,483,647, or a negative value under an unsigned
  `dtype`, raises with the file's value range and the dtypes `params.dtype` takes;
- a bool file reads as 0 and 1; a big-endian file is byte-swapped.

The check is of the whole file each time, so whether a file reads does not depend on the box asked for.

## One shape

An array has one shape and the files have several, and a file's height and width are in its header only. So the
binding says how an array gets its shape, with **exactly one** of three params:

- **`size: [height, width]`**: every file of the array has this size, and each plane is exactly its file.
  **Nothing is added.** Open reads no file. `read` checks every file it reads and raises on one of another size:
  `<url>: the file is 600x600 (height x width), not params.size 500x500. ... name this file in params.skip
  ('cpm17_3.npy') and bind it in an array of its own (its url, size [600, 600])`. Such files go into **`skip`**
  and into arrays of their own, so that no file is left out.
- **`measure: true`**: open reads the header of every file and states what it finds. Where the files share one
  size the array has it. Where they differ open raises with every size, its number of files and their names
  (the most frequent size first, at most 12 sizes and 12 names per size), and the canvas that would hold them
  all with the share of it that would be fill:
  `the 140 files have 21 different sizes [height, width]: [512, 512] has 42 (cryonuseg_0.npy, ...); [1000, 1000]
  has 28 (consep_0.npy, ...); ... The canvas that holds them all is [1500, 1872], of which 82% would be fill`.
  This is how the sizes are learnt.
- **`canvas: [height, width]`**: the array holds every file, each unchanged in the centre of a plane of that
  size (rows `(height - h) // 2` to `+ h`, columns `(width - w) // 2` to `+ w`) with 0 around it. **This adds
  values the files do not hold**: the 0 around a mask reads as background, and the harness draws crops anywhere
  on the canvas. Open reads no file; a file higher or wider than the canvas raises when `read` reaches it,
  stating its size, and nothing is ever cropped. For sets with too many sizes to bind one array each.

None of the three, or two together, raises at open with this explanation, the number of files and the first
file's name.

What a header costs: it is the start of its file. A plain URL or a **stored** zip member is read by range, the
file's first block (1 MiB at most). A **deflated** member cannot be read in part and is fetched whole, which is
also what reading its plane costs later; a mask of few ids deflates to a small part of its size (the 140 files
above are 277 MB unpacked and 3.4 MB in the zip), so `measure` on a whole folder of deflated masks is usually
cheap in bytes. It is one request per file.

## The rest

- **URLs.** `<zip url>::<glob>` over a zip's members or `<dir url>/::<glob>` over an HTTP directory index
  (`fnmatch`: `*` also crosses `/`, `[345]` is one of those characters), expanded with `io.expand` and sorted by
  name as strings; or plain and member URLs. Several URLs are concatenated in binding order; a file named twice
  raises. End the glob in `.npy`: a file that is not one raises when it is read (with `measure`, at open).
- **`skip`**: file names (the part after the last `/`) left out of the array, with any of the three params. Each
  must be the name of exactly one of the array's files; a name that is none raises with an example of the
  names, and one that several files have (two folders in one array) raises too.
- **Axes.** Always `zyx`, also for one file. A file's first axis is `y`, its second `x`, in C and in Fortran
  order alike (the order is how the values are stored, not which axis is which). z is a stack of independent
  masks in name order, not depth. **Voxel size:** `None`: an `.npy` file is its values and nothing else.
- **Access.** `plane`: one file is one plane, read and checked whole whatever the region (`io.open`, and
  `io.fetch` on `NeedsFetch`: a deflated member, a server without Range). The last plane is kept, so the boxes
  of one plane cost one read.

## Choosing params

Nothing here needs `harness describe`: the snippet's errors say what the files offer.

1. Bind the glob with no params and run `harness smoke`: the error says how many files the urls stand for and
   names the first.
2. Bind it with `measure: true`: the shape smoke reports is the files' one size, or the error lists every size
   with its files.
3. **Bind the masks as their pictures are bound.** The label array must have its raw's planes: the same files
   by stem, the same `size` or `canvas`, and the files left out of the raw (`skip: [a.tif]`) left out here
   (`skip: [a.npy]`). With `tiff-rgb-zip-sizes-glob-i412` as the raw reader the params are the same ones.
   - **A few sizes, or sizes that follow the names:** one array per size, each a glob with `size` (and `skip`
     for the files of another size, bound in arrays of their own). Nothing is added.
   - **Too many sizes for that:** `canvas`, the one the `measure` error names, with the share of fill in
     `reasons`.
4. `dtype` only when `read` raises for a value `int32` cannot hold.

## What is refused, with the reason in the message

- a file that does not start with the `.npy` magic bytes (an `.npz`, a zip of arrays, is named as such);
- an object array (its values are pickled), a structured, complex, string or other dtype that is not bool,
  integer or float;
- any shape that is not 2-D and non-empty: a `(y, x, samples)` or `(channel, y, x)` file is not split into planes
  here (`npy-channel-planes-zip-glob-i705` reads one channel of 3-D files of one shape);
- a format version other than 1.0, 2.0 or 3.0, a header that does not parse or claims more than 10,000 bytes;
- a file that ends before its header's shape is complete;
- a float value that is not a whole number or not finite, and a value the array's dtype cannot hold (above).

With `measure` the header refusals come at open; otherwise, and for the values always, when `read` reaches the
file.

## Known limits

- **A mask of another size than its picture is not noticed under `canvas`.** Both readers centre their file, so
  a 500x500 mask beside a 512x512 picture reads without an error, 6 pixels off. `size` on both arrays does
  notice (one of them raises). Before a set is bound with `canvas`, compare the sizes `measure` gives for the
  masks with those the raw reader's `measure` gives for the pictures.
- **Plane k of the masks is plane k of the pictures only where both globs give the same stems in the same
  order.** Names are sorted as strings with their extension, so `a.npy`, `a.p.npy` and `a.tif`, `a.p.tif` sort
  differently (`a.npy < a.p.npy` but `a.p.tif < a.tif`); stems without a `.` in them, as here, sort alike. A
  folder that holds further `.npy` files beside the masks (`*_class.npy` maps) needs a glob that leaves them
  out.
- With `size` and `canvas` nothing is checked at open. A file of another size (or larger than the canvas), one
  that is not a 2-D `.npy` mask, or one with a value that is not a whole number raises when `read` reaches it,
  not before; a production job can meet it late. `measure` checks every header at open, never the values.
- `canvas` adds fill, as above, and the fill cannot be told from a file's own 0 by its value. `size` and
  `measure` add nothing.
- The array's dtype is not the files': a uint8 mask is returned as int32 unless `dtype` says otherwise. Values
  are never changed.
- Each file is read whole and each plane is in memory; reading a z range stacks that many planes. A C-ordered
  file on a server that takes ranges could be read by rows; it is not, because the whole-number check is of
  the file.
- Over HTTP every deflated member is its own request. A host that limits requests makes a job over many files
  slow or ends it; what was fetched stays in the cache for the next run.

## Tested on

`kaggle-nucfuserank-nuclei-instance-segmentation` (`examples/`): H&E patches of ten source datasets with one
instance mask `.npy` per picture, in one Kaggle zip (8.86 GB, 63,012 members, all deflated). The binding holds
the unified test set `NuFuse-test/NuFuse-test/` whole, 140 pairs: ten sources of 14 files each, bound one array
per source and size (`size`), and the 14 MoNuSAC files, which have 14 sizes, on one `canvas`.

What was looked at while the snippet was written:

- **Every file of the test set, through the snippet.** `measure` on `NuFuse-test/NuFuse-test/*.npy` gave the 21
  sizes quoted above. The masks are stored as float64 (CoNSeP, DSB), int32 (CPM17, PCNS, TNBC), uint16
  (CryoNuSeg, MoNuSAC, MoNuSeg, NuInsSeg) and uint32 (PUMA); the 42 files of CoNSeP, CPM17 and TNBC are
  Fortran-ordered. All 140 hold whole numbers from 0 up (the largest id is 1359, in `consep_11.npy`).
- **140 planes against `np.load`.** Every plane of the binding's eleven label arrays, read whole and as a box,
  equals `np.load(..., allow_pickle=False)` of the same member, placed as the binding says (itself under
  `size`, centred under `canvas`), in int32.
- **The masks against their pictures.** The size of every `.tif`, from its header through
  `tiff-rgb-zip-sizes-glob-i412`, equals its `.npy`'s: 140 of 140. On each pair the mean brightness inside the
  mask was compared with that outside it, for the mask as read and for the mask flipped up-down, flipped
  left-right and (square files) transposed: the mask as read separates the picture best in 140 of 140 (median
  difference 54 grey levels as read, 4 for the others), which a Fortran-ordered file read in the wrong order
  would not.
- **The issue's test**, an ordinary file followed by the Fortran-ordered one
  (`data science bowl_5.npy` [256, 320], then `consep_0.npy` [1000, 1000]): `measure` raises with both sizes
  and the canvas [1000, 1000] (46% fill), `size: [256, 320]` reads the first and raises at the second with its
  size, `canvas: [1000, 1000]` reads both, each equal to `np.load` of its file.
- **Cost.** `harness smoke` of the binding (22 arrays) fetched 10.8 MB from an empty cache: the zip's directory
  and one pair. `harness crop --n 8` fetched 6.8 MB more and its overlays show the outlines on the nuclei.
- **The training folder's masks, as far as the host served them.** `merged_split/merged_split/NuFuse-train/`
  holds 2,723 pairs and is not in the binding. 2,086 of its masks were read through the snippet: all hold whole
  numbers (int32, uint16 and float64 files, 36 Fortran-ordered, largest id 1862, 32 masks without a nucleus),
  in 287 sizes from 33x86 to 2500x735 and 1422x2162. One canvas over them would be 97% fill; the binding's
  `reasons` say how the sizes follow the file names.
- **The host.** While many members were fetched one after another, www.kaggle.com answered some requests 429
  and some 404 (a second 404 in a row ends the job); a rerun went on from the cache. After about 2,400 member
  requests in 45 minutes it answered nothing else for the 11 minutes that were waited, which is where the
  reading of the training folder stopped.

The snippet's reading of the format was also tested on `.npy` files written for the purpose, through the loader
and `io` over the harness's range server: deflated and stored members, plain urls, a server without Range, C and
Fortran order, both byte orders, bool, integer and float dtypes, each of `size`, `measure`, `canvas`, `skip` and
`dtype`, the placement on a canvas against `tiff-rgb-zip-sizes-glob-i412`'s for a picture of the same size, and
each refusal above. Those tests are not part of the snippet directory. The example binding's `snippets_commit`
is the commit before this snippet's own (a binding can't name the commit that adds it); a binding written by the
worker names a commit that contains the snippet.
