# tiff-static-mask-movie-frames-tyx-i1615

A label only. It reads **the one mask of a movie**, a single-page TIFF, and presents it **on every frame of that
movie** as one array with a t axis: `tyx`, as long along t as the movie has frames, the same plane at every t. It
is for a deposit that gives each time-lapse one outline (a tissue, a cell, a region of interest) and no mask per
frame: the harness refuses a `yx` label against a `tyx` raw, and a label is of an integer type, which a mask
stored as floats is not.

Written for issue 1615 (Zenodo 8220201, time-lapse movies of beating cardiac microbundles): per example one
movie and one tissue mask, both members of the same zip.

```
Type3.zip::Type3/Example_06/Example_06.tif          448 pages of 512 x 227 uint16    the raw (tiff-movie-pages-i1245)
Type3.zip::Type3/Example_06/masks/tissue_mask.tif   1 page of 512 x 227 float32      this label: tyx (448, 512, 227) uint8
Type3.zip::Type3/Example_06/masks/tissue_mask.txt   the same mask as text            not read
```

**The mask is static.** It is one plane, repeated unchanged on every frame of a tissue that beats. Where the
tissue's edge moves during a contraction the label does not follow it, and the file does not say which frame the
mask was drawn on (see "What the deposit says" below). The label says "this is the tissue's domain in this
movie", not "this is the tissue's outline in this frame".

## `urls` and `params.movie`

- **`urls`**: one url, the mask: a plain URL or a zip member (`<zip url>::<member>`). A glob is taken when it
  matches exactly one file; several urls, or a glob that matches several, raise with the files.
- **`movie`** (needed by every array): the url of the movie the mask belongs to, written exactly as the binding
  writes it for the raw this label pairs with. **How to choose it:** it is the raw's url. Where that is not
  known, bind without it: the error then lists the other TIFF members of the mask's zip, those in the folders
  nearest the mask first, each to be given as `<zip url>::<member>`. The same list comes with a `movie` that the
  zip does not hold, that is not a TIFF, or whose pages are not on the mask's grid. For a mask at a plain URL
  there is nothing to list and the error says so. `harness describe` is not needed.

One mask is one label array; a record of 24 movies is 24 raws and 24 labels, each label with its own `movie`.

## What it reads

**The mask.** A TIFF (classic or BigTIFF, either byte order) of exactly one page with one sample per pixel, any
compression tifffile decodes. A file of several pages (a stack, a movie of masks) and an RGB page raise with
what the file has. No pixel is read at open; the first read decodes the page once, checks it and keeps it (at
most 2^28 pixels).

- **Floats** (float32 or float64) are presented as **uint8**. Every sample must be a whole number from 0 to
  255, and the value is kept: 0.0 is 0 and 1.0 is 1. Nothing is rounded, clipped, scaled or thresholded. A file
  with any other value (0.5, 255.5, -1, NaN, infinity) raises on its first read with how many samples do not
  fit and which values they hold; such a file needs a reader that says what its values mean.
- **Integers and bits** are returned as stored, in the native byte order (a mask of 0 and 255 stays 0 and 255).

**The movie**, for its length only. The label's length along t is the number of pages of the movie file: the
IFDs of its chain, counted. No pixel of the movie is read. That is how `tiff-movie-pages-i1245` counts the
frames of the same file, and it comes from the file itself, since the length differs from movie to movie and
no other file states it. What the movie's metadata says about its pages (ImageJ, OME, a tifffile shape) is not
interpreted: whether the pages are frames is the raw's reader's to decide, and the harness refuses the pair
when the label's length is not the raw's.

- A movie that cannot be read by range (a deflated zip member, as all 24 here) is staged whole with
  `io.fetch` and its IFDs are walked on disk. The raw's reader stages the same member, so the two share one
  download: opening the label after its raw costs the mask member alone (a few kB here).
- A movie that can be read by range (a plain URL, a stored member) is not fetched whole when its IFDs are
  evenly spaced, as recording software writes uncompressed pages of one size: the first three IFDs give the
  spacing, and the IFD that the spacing puts last must be there, have the second's tags and page size and end
  the chain. Otherwise the chain is walked by range, which for pages larger than the harness's 1 MiB block
  costs about the file.

**The grid.** The rows and columns of the movie's first page must be the mask's; otherwise the open raises with
both sizes. A mask is never resized, cropped or transposed.

**Axes, shape, order of frames.** `tyx`, (pages of the movie, rows, columns). The mask has no frame index of
its own and none is made up: frame i of the label is the mask, for every i, so the label needs no order, and
its frames lie on the raw's whichever order the raw's reader takes them in (page i is frame i for
`tiff-movie-pages-i1245`). A movie of one page gives a t of length 1.

**Voxel size.** `None`. The masks here carry no resolution tags, and the size of a pixel is the movie's to
state (the deposit gives it per example in `Microbundle_metadata.csv`, in no TIFF).

**Access.** `file`: any read costs the mask's file, taken and checked whole once and kept; every later read, on
any frame, is a cut of the kept plane.

## What the deposit says (Zenodo 8220201, README.md)

> we include the tissue masks, whether generated automatically via our computational pipeline or manually via
> tracing in ImageJ, that were used to run the "MicroBundleCompute" software for analyzing these data. These
> masks are included within the "masks" subfolders, where each mask text file is a two-dimensional array in
> which the tissue domain is denoted by "1" and the background domain is denoted by "0". We include the
> "mask.tif" files for visualization purposes only.

So: one mask per movie, 1 = tissue, made by a pipeline or by hand (it does not say which for which example),
used as the domain in which MicroBundleCompute tracks the tissue. It does not say which frame the mask was made
on, and it calls the text file the mask and the TIFF a picture of it. This snippet reads the TIFF. In all 24
examples the TIFF and the text array have the same shape and hold the same value at every pixel.

Two of the 24 masks do not hold 1 for the tissue: `Type3/Example_02` and `Type3/Example_04` hold 0.0 and 255.0
(in the text file too). The values are kept, so those two labels are 0 and 255 and the other 22 are 0 and 1. A
binding gives the label `segmentation_type: binary`, under which the harness takes any nonzero sample as the
class, so all 24 read as tissue and background.

## Known limits

- One static plane for the whole movie, as said above. It is not a segmentation of each frame.
- A float mask is presented only when its values are whole numbers from 0 to 255; label images with more ids
  stored as floats, and probability maps, are refused, not converted.
- The length along t is the movie's page count. A movie whose pages are not one per frame (channels or z planes
  in turn, an ImageJ stack kept behind one IFD) gets a label of that many pages, which the harness refuses
  against a raw of another length; this snippet does not unravel such files.
- The evenly spaced count trusts the spacing between the four IFDs it reads; a file whose spacing changes in
  the middle and returns would be miscounted, and the harness's comparison with the raw would refuse it.
- The mask and the movie are taken to belong together because the binding says so and their grids agree;
  nothing in either file names the other.
- No voxel size, no channels, no z.

## Example

`examples/zenodo-8220201-cardiac-microbundle-timelapse.yaml`: five of the record's 24 movie and mask pairs,
from all three zips, the raws through `tiff-movie-pages-i1245`. Every movie member is deflated in its zip, so a
movie is fetched whole (57 to 180 MB each here; the 24 together are 3.9 GB).

What the files are. Each of the 24 masks was read with its text file, and all 24 pairs were bound (the example's
five and the other 19, written the same way) and opened by `harness smoke`: ok, every label `tyx` with its raw's
shape, 3.9 GB fetched in about 55 minutes. The movies have 150 to 450 frames, and six grids (512 x 512, 728 x
728, 332 x 511, 512 x 322, 248 x 512, 512 x 227).

- **Masks.** Every `tissue_mask.tif` is one page of float32, uncompressed, 134 bytes of header before the samples
  (in `Type3/Example_06`: no description and no resolution tags), deflated in the zip to 1 to 5 kB (465 kB to 2.1
  MB as files). Values 0.0 and 1.0 in 22, 0.0 and 255.0 in two (above). The tissue covers 9.6 % to 32.3 % of the
  frame.
- **Movies.** Each `Example_NN.tif` is deflated in its zip (57 to 433 MB). `Type3/Example_06`, looked at page by
  page, was written with tifffile, uncompressed, every page with its own description `{"shape": [512, 227]}`. The
  five of the example: 150 and 200 pages of 512 x 512 uint16, 387 of 728 x 728 uint8, 450 of 248 x 512 uint16,
  448 of 512 x 227 uint16.

`harness smoke` on the example binding, from an empty cache (8 min 56 s, nearly all of it the five movies):

```
{"ok": true, "shapes": {"raw": [[150, 512, 512], [200, 512, 512], [387, 728, 728], [450, 248, 512], [448, 512, 227]],
 "labels": [[150, 512, 512], [200, 512, 512], [387, 728, 728], [450, 248, 512], [448, 512, 227]]},
 "warnings": ["raw 2: dtype uint8 is not the record's ['uint16']",
  "label 0: dtype uint8 is not the record's ['float32', 'unknown']", ... (the same for labels 1 to 4)],
 "errors": [], "bytes_fetched": 535078166}
```

The warnings are expected: the record describes the mask as the file stores it (float32) and a label is
presented as integers; the record's uint16 for the raws is from the one movie it sampled, and
`Type2/Example_04` is uint8. Of the 535,078,166 bytes, 533,725,632 are the five deflated movie members,
which the raws' reader stages and the labels count from the same copy; the five mask members are 13,644 bytes,
and the rest (1.3 MB) is the three zips' directories.

Checked on the real files through this snippet:

- `harness crop --n 4` on the example binding: 4 crops (frames 22, 221, 149 and 17 of `Type2/Example_04`), none
  rejected for content, overlap or labels (34 s with the files in the cache). `harness verify`'s one finding per
  crop is `crop.json has no licence`: the issue's Record block carries no `license` field.
- each of the five labels returns the same plane at frames 0, 1, the middle and the last, and that plane is the
  TIFF's samples as uint8;
- the mask lies on the tissue: drawn on frame 0 of each of the five movies, its border follows the tissue's
  edge and encloses the pillars or cages the tissue hangs from. Frame 0, mean raw sample inside the mask
  against outside: 1712 / 2745, 24615 / 47232, 185 / 198, 8216 / 12343, 13007 / 17380 (the tissue is the dark
  body in brightfield). The standard deviation over time of a pixel (every tenth frame or so), inside against
  outside: 28 / 21, 812 / 179, 31 / 16, 276 / 122, 313 / 52: what moves in these movies is inside the mask;
- without `movie`, and with one the zip does not hold, the open raises with the zip's eleven other TIFF
  members, `Type3/Example_06/Example_06.tif` first for the mask of `Type3/Example_06`.

Checked against files written with `tifffile`, over the harness's local range server, through the loader and
the real `IO` (40 tests): a float32 mask of 0.0 and 1.0 with its movie as deflated and as stored members of one
zip, the plane equal on every frame, as boxes, stepped and reversed slices, a single row and an empty slice, a
read returning a copy; reads without `t`, with a slice for `t`, with a `t` outside the movie or with `z`
refused; movies of 1, 2, 3, 4, 5 and 40 pages, classic, BigTIFF and big-endian, as deflated members, stored
members and plain URLs, the count equal to tifffile's and at most 8 requests for a plain URL; a movie of 300
pages of 256 x 256 at a plain URL counted with under 5 MiB fetched of its 39 MB; movies whose IFDs are unevenly
spaced, also where the spacing changes only behind the third page, walked and counted right; an ImageJ movie, a
deflate-compressed one and one written as a single series; masks of float32 0.0 / 255.0, float64 0 / 7, uint8
0 / 255, big-endian uint16, negative int32 and bits returned with their values; float masks holding 0.5, NaN,
infinity, 256, -1 or 0.999 opened and then refused on the first read, also for a box away from those samples,
with the count and the values; a missing `movie` (absent, empty, blank), a member the zip does not hold, the
mask itself and a file that is not a TIFF refused with the zip's TIFF members, nearest first and without
macOS copies; a movie on another grid or transposed refused with both sizes; a mask of two pages, an RGB mask
and a mask that is not a TIFF refused; globs that match one file taken, two urls and a glob matching two
refused; an undeclared param refused by the loader; a label opened after its raw
(`tiff-movie-pages-i1245`) fetching the mask member only.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
