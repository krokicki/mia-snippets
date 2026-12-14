# png-zip-canvas-glob-i323

Reads a set of PNG images that **differ in height and width**, members of a zip, as one array: one image per z
plane. The other PNG readers that take a glob (`image-tiles-glob`, `png-yolo-zip-glob`) require every file of an
array to have the first file's shape, and `png-image` reads one file per binding entry; this one is for sets
where nearly every file has its own size, such as object crops cut to each object. It is `jpeg-zip-canvas-glob`
for PNG, and it says what sizes the files have, so that a canvas can be chosen without looking at each file.

**This snippet adds pixels the files do not hold.** An array has one shape, so every plane is a canvas of
`params.canvas` (height, width). An image's pixels sit unchanged in the centre of its plane; the rest of the
plane is 0. See *What the fill means*; `larger_than` and `oversize` exist to keep the fill small.

- **URLs.** Each URL names one zip that holds images: a plain `<zip url>`, or `<outer zip url>::<inner zip
  member>` for a zip nested in another. Several URLs are concatenated in binding order; a zip named twice
  raises, and so does a URL whose member part is a pattern.
- **`glob`** (required) picks the images inside each zip: an `fnmatch` pattern over member names (`*` also
  crosses `/`), matches sorted by name within a zip, as strings. A zip with no match raises, with the first
  member names of the zip. The pattern is a param and not a `::<glob>` part of the URL so that the URL is the
  zip: the harness's `fetch` fetches every binding URL, and one zip is one download in a few large requests,
  where a member glob would be one request per image. Names are as Python's `zipfile` decodes them: a name that
  is not flagged UTF-8 is read as cp437, so one byte is one character and `?` matches it, whatever it is.
  Anchor the pattern at the image folder: a bare `*.png` also matches macOS sidecars
  (`__MACOSX/.../._name.png`), which are not PNGs and raise.
- **`canvas: [height, width]`**. The shape of every plane. An image of `h x w` occupies rows
  `(height - h) // 2` to `+ h` and columns `(width - w) // 2` to `+ w`; every other pixel is 0. An image taller
  or wider than the canvas raises; nothing is ever cropped. The canvas is needed, and is not marked `required`
  in `snippet.yaml` only so that a binding without it reaches the snippet, which answers with the sizes (below).
- **`larger_than: [height, width]`** and **`oversize: skip`** divide the files of one glob by size, so that
  each array's canvas is close to its files. `oversize: skip` leaves out the files that do not fit the canvas
  instead of raising. `larger_than` leaves out the files that fit in the given box (height <= its height and
  width <= its width). A chain of arrays with the same urls and glob, each with `larger_than` the previous
  one's canvas and all but the last with `oversize: skip`, holds every file exactly once when each canvas
  contains the previous one; add up the `count`s to see it.
- **`count`**. The number of planes after `larger_than` and `oversize`. Open fails on another number and says
  the number it found.
- **Files.** PNG of 8 or 16 bits, grey or RGB, interlaced or not, any height and width up to the canvas. The
  first file (by name, after `larger_than` and `oversize`) decides the array's dtype and whether it has a c
  axis; a file of another kind raises when it is read. Palette PNGs, 1/2/4-bit PNGs, grey+alpha and RGBA raise,
  naming the file's bit depth and colour type, and so does a file whose `tRNS` chunk makes the decoder add an
  alpha sample: this snippet does not choose what to do with transparency or a palette.
- **Axes.** `zyx` for grey files; `zcyx` for RGB files, the samples as c in file order (R, G, B). `z` is there
  for one image too. The z axis is a stack of independent images in name order, not depth.
- **dtype.** `uint8` or `uint16`, the file's bit depth. **Voxel size:** `None`; a `pHYs` chunk is not read.
- **Access.** `plane`: an image is decoded whole whatever the region; the last plane built is kept. The zip is
  read by range where `io.open` can (a plain URL, a stored member of an outer zip): its directory at open, each
  image's bytes when `read` asks (in `io`'s 1 MiB blocks). A deflated inner zip or a server ignoring Range is
  staged whole with `io.fetch`. Members are read through Python's `zipfile`, which inflates deflated ones and
  checks every CRC.

## What open reads, and what the errors say

`open_array` never decodes pixels. It reads each zip's directory and then:

- with `canvas` alone: the PNG header (26 bytes) of the first file. A later file that does not fit the canvas
  raises when `read` reaches it;
- with `larger_than` or `oversize`: the PNG header of every file the glob matches, since the files are chosen
  by a size that only their headers hold. Every file is then checked against the canvas at open;
- without `canvas`, or when a file does not fit it: the PNG header of every file of the array, to say in the
  error what a canvas has to hold.

Headers are read in long runs (up to 32 MiB) over files that follow each other in the zip, not file by file.
Stored members lie back to back, so the headers of a folder cost the bytes the folder occupies in the zip, and
the headers of every file cost the zip (537 MB for the example, about 20 s from its host; 0 bytes when the zip
is already in the dataset cache). A deflated member is inflated only as far as its header.

The errors are how the params are chosen; no other tool has to read the files:

```
params.canvas is missing ([height, width] of every plane): canvas [698, 1359] is the smallest that holds the
151235 files that params.glob 'phytoplankton_Ut?_2021_labeled/*/*.png' matches (heights 18 to 698: half up to
42, 90% up to 58, 99% up to 114; widths 35 to 1359: half up to 80, 90% up to 136, 99% up to 440)

params.canvas 170x184 is too small: canvas [170, 216] is the smallest that holds the 3 files that params.glob
'*/Amylax_triacantha/*.png' matches (heights 130 to 170: ...; widths 176 to 216: ...);
<zip url>::<member> is 130x216 (height x width) and nothing is cropped
```

The answer comes first because `harness describe` cuts an error at 300 characters. With `larger_than`, the
files counted are the ones it leaves. `params.count is 4, but 3 files are the ones that ...` gives the count.

## What the fill means

- The 0 around an image is not data. An image may hold real 0 pixels too, so the fill cannot be told from data
  by its value; an image's extent can be recomputed from its height and width only.
- The harness draws crops anywhere on the canvas (on a canvas under 256 pixels high or wide, a square of the
  canvas's smaller side). A crop shows an image, or a part of it, with black around it where the image is
  smaller than the canvas, and its intensity stretch includes the fill. A crop in which one value holds more
  than 95% of the pixels is dropped by the harness's content filter, so an image far smaller than its canvas
  yields no crop.
- Keep each canvas tight. One large image makes every other plane of its array mostly fill. Where the member
  names tell sizes apart, use the glob; where they do not, divide the set with `larger_than` and `oversize`.
- The planes are independent images. z is the order of the member names, and position on the canvas says
  nothing about where an image lay in the field it was cut from.

## Choosing params

- `glob`: anchored at the folder that holds the images. A missing match lists the zip's first members.
- `canvas`: leave it out once; the error gives the smallest canvas that holds every file, and the spread of the
  heights and widths. If the smallest canvas is close to most files (compare it with the 90% values), use it.
- `larger_than`, `oversize`, `count`: when most files are far smaller than the largest. Pick a few boxes from
  the spread (around the half, 90% and 99% values, each containing the one before), bind one array per box as
  described above and a last one, without `oversize`, for the rest; open it without `canvas` to learn the
  canvas of the rest. Set `count` to what the error of a wrong count reports, and check that the counts add up
  to the number of files the glob matches.

## Known limits

- The fill, above. A set whose images share one shape belongs to `image-tiles-glob`, which adds nothing.
- Files are chosen by name and by size only. A class given by the folder name (the example) has no
  representation in the binding format; one array per folder (by glob) keeps classes apart, at the price of
  more arrays.
- With `larger_than` or `oversize`, plane k is the k-th of the files that pass, so which member a plane is
  follows from the sizes of the files before it; rerun the snippet to name it.
- With `canvas` alone, only the first file is checked at open; kind and size of the others are checked when
  they are read.
- Each image is decoded whole, and each plane is a full canvas in memory; reading a z range stacks that many
  canvases.
- Every open reads the zip's directory through `zipfile` (38 MB and 0.7 s for the example's 151,286 members),
  once per array, and with `larger_than` or `oversize` the headers again (from `io`'s blocks after the first
  array of a job).
- Read by range, an image costs the 1 MiB blocks it lies in.
- RGB and 16-bit files, several urls, nested zips and a server without Range were exercised on synthetic data
  only; the example is 8-bit grey images in one plain zip URL.

## Example

`examples/b2share-w7y96-6jd66-syke-ifcb-uto-2021.yaml`: B2SHARE record w7y96-6jd66 (SYKE, Imaging FlowCytobot,
Utö 2021), `phytoplankton_Utö_2021_labeled.zip` (536.9 MB): 151,235 grey `uint8` PNGs, one per imaged particle,
in 49 class folders, 18x35 to 698x1359 pixels (half of them up to 42 high and 80 wide); 151,228 members are
stored and 7 deflated. Bound as seven raws that divide the one glob by size: canvases 48x96 (72,435 images),
64x128 (53,396), 96x192 (14,414), 128x256 (5,081), 256x512 (4,804), 256x1359 (1,038) and 698x1136 (67). All
151,235 members were read through the snippet from the host and compared with a separate decoding (pypng) of
the downloaded zip: every plane holds its file's pixels at the stated place and 0 elsewhere, and every member
is in exactly one array. As one array the set would be 99.4% fill (canvas 698x1359); divided, 38% to 84% of an
array is fill. The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't
name the commit that adds it); a binding written by the worker names a commit that contains the snippet.
