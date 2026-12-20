# png-grey-mixed-depth-masks-i1201

Reads **binary masks kept as grey PNGs whose bit depth differs from file to file**, one file per z plane, and
presents them as one `zyx` array of 0 and 1 (`uint8`).

Some writers store every image at the smallest bit depth that holds its values (ImageMagick's `convert` does).
A folder of masks written that way is not of one kind:

- a section that is pure black and white becomes a **1-bit** file, with the stored samples 0 and 1;
- a section in which a few pixels lie in between (an edge, a stray pixel left by a resampling) becomes an
  **8-bit** file, with the samples 0, 255 and those few.

The stored samples of such a series do not mean the same from file to file: the mask is 1 in one file and 255 in
the next. What means the same is a sample's share of its own file's full scale, which is what a grey sample is
in PNG. So every file is read against its own full scale:

> a pixel is **1** where its sample is at least `threshold` × full scale (half unless given), and **0** elsewhere.

| bit depth | full scale | 1 from (threshold 0.5) |
| --- | --- | --- |
| 1 | 1 | 1 |
| 2 | 3 | 2 |
| 4 | 15 | 8 |
| 8 | 255 | 128 |
| 16 | 65535 | 32768 |

A 1-bit file's samples are 0 and full scale, so it comes as **its stored samples, 0 and 1**, whatever the
threshold, and a series of 1-bit files alone is the stored values stacked along z.

The other readers of PNG stacks at plain URLs take 8- and 16-bit files only (`png-series-glob-i677`,
`image-tiles-glob-i403`, `png-antialiased-masks-i430`: each refuses a 1-, 2- or 4-bit file, at open for the
first file and at read for a later one, which a smoke of one patch does not reach). `png-image` reads a 1-bit
file as 0/1, one `yx` array per file. `png-zip-staged-glob-krokicki-20` and
`png-zip-canvas-mixed-masks-krokicki-324` stack 1-bit files from zips only.

## URLs and order

Each URL is a plain file, a zip member `<zip url>::<member>`, a zip member glob `<zip url>::<pattern>` or a glob
over an HTTP directory index `<dir url>/::<pattern>` (`fnmatch` syntax). A glob is expanded with `io.expand`
and its files come sorted by name; the URLs are concatenated in binding order, and **z is the position in that
list**. A file named twice raises. A URL needs no extension: a file is known by its first bytes.

A host without a directory index (`raw.githubusercontent.com`) takes one URL per file, written out in z order.
A label bound over several files pairs plane for plane with a raw bound over as many files in the same order;
the snippet cannot check that across arrays, so the binding's `reasons` say why the files pair.

## Files

- **Grey PNGs, colour type 0, of bit depth 1, 2, 4, 8 or 16**, interlaced or not. The bit depth is each file's
  own and may differ from file to file.
- **Anything else raises and says what the file is** (its colour type, bit depth and size): a palette PNG, whose
  samples are indices into its colours, and a colour or grey-with-alpha PNG, which has several samples per
  pixel. The first file is checked at `open_array`, the others when they are read.
- **Every file must have the first file's height and width**; one that does not raises at `read` with both
  sizes and both URLs.
- **The samples are the stored ones.** The decoder is given the file's IHDR, IDAT and IEND chunks only, so no
  ancillary chunk changes a value: a `tRNS` chunk (one grey declared transparent) adds no alpha sample, and
  `gAMA`, `sRGB`, `sBIT` and `bKGD` are not applied. libpng expands a 1-, 2- or 4-bit sample to 0..255 (stored
  × 255, × 85, × 17); that is undone exactly before the threshold, and a file where it cannot be raises.
- A file that ends inside a chunk or before its IEND raises with its URL, the size that came and the chunk it
  was cut in; a file that the decoder refuses raises with its URL and the decoder's message.

## `threshold` (optional, the only param)

A number above 0 and at most 1, default 0.5; anything else raises and says so. It is the share of a file's full
scale from which a pixel is 1.

**How to choose it: leave it out.** Nothing about the files has to be looked up. With 0.5 a pixel belongs to
the mask when it is nearer white than black, which is what a mask that is black and white except for a few
in-between pixels means, and it is the value `png-antialiased-masks-i430` uses for 8- and 16-bit masks, so the
two read an 8-bit file alike. It changes nothing in a 1-bit file. Set another value only when the dataset says
which greys belong to the mask, and say where it comes from in `reasons`.

This snippet reads masks. Grey files whose values are ids or intensities are not shares of full scale: read
them with a reader that returns stored values.

## Array

- **Axes** `zyx`, or `yx` for one file, as `image-tiles-glob-i403`, `png-series-glob-i677` and
  `tiff-series-http` present the raw files such masks pair with. Never a `c` axis.
- **dtype** `uint8`, values 0 and 1. The record's dtype for such files (`bool`, `uint8`) describes the stored
  samples.
- **Voxel size** `None`: a pHYs chunk describes print size (72 dpi in the example's files).
- **Access** `plane`. A PNG is one deflate stream from its first row, so any region of a plane costs its whole
  file. `open_array` reads the first file's 33-byte header and no pixels; `read` fetches and decodes the files
  under the region it is asked for and returns that region, keeping the last file's mask so several boxes on
  one plane decode it once. A stored zip member or a Range-capable URL is read through `io.open`; a deflated
  member, or a server that ignores Range, raises `NeedsFetch` and is staged whole with `io.fetch`.

## Tested on

`github-gerhard2013-vnc-sstem-membranes-mito-synapses` (`examples/`): three folders of 20 masks of 1024×1024
each on `raw.githubusercontent.com`, paired with a 20-section ssTEM stack. The files carry ImageMagick's
`date:create` and `date:modify` text chunks.

| folder | 1-bit files | 8-bit files | in-between pixels in the 8-bit files |
| --- | --- | --- | --- |
| `membranes` | all 20 | none | |
| `synapses` | 19 | section 02 | 2 (227 and 254; both in the mask) |
| `mitochondria` | sections 01, 07, 18 | 17 | 1 to 51 per section, 279 in all, 85 of them in the mask |

The record describes each folder from its section 00 (1-bit membranes and synapses, 8-bit mitochondria); the
other depths were found by reading every file's header.

- All 60 planes read through this snippet equal an independent decode of the same files (zlib and PNG
  unfiltering written out, no libpng) put through the same rule; the 42 planes of 1-bit files equal their
  stored samples.
- Against the dataset's merged label images (`stack1/labels`, 8-bit, values 0 to 255 by class), over all 20
  sections (20,971,520 pixels): the synapse mask is 1 exactly where the merged label is 223, on every pixel; the
  mitochondria mask differs from merged label 191 on 2,599 pixels (0.012%); the membrane mask differs from the
  merged values up to 159 (the four membrane orientations, junctions and glia/extracellular) on 77,799 pixels
  (0.37%), which are exactly the pixels where the membrane and the synapse mask are both 1 and the merged
  image shows the synapse. So 1 is the class in every folder and nothing is inverted.
- `harness smoke`: six arrays of shape (20, 1024, 1024), no warnings, no errors, 2.2 MB fetched.

The harness's unit tests are not changed by a snippet PR; the reader was also run through the loader over the
harness's range server on files written for the purpose: every bit depth with row filters None, Sub and Up,
interlaced and not, with `tRNS`, `gAMA`, `sBIT` and `bKGD` chunks, as plain URLs, stored and deflated zip
members, zip globs and a server that ignores Range; and the errors for a palette, colour or grey-with-alpha
file, a file that is no PNG, one of another size, one cut short, one without IDAT, one the decoder refuses, a
file named twice and a threshold out of range. A glob over an HTTP directory index is `io.expand`'s and was not
run here.

## Known limits

- **It returns a mask, never stored grey values.** A 2- or 4-bit file of ids or a grey image is thresholded
  like any other file; do not bind such files here.
- **Which sample is the class is not a param**: 1 is the brighter half. A mask stored black on white would come
  inverted; none of the example's is.
- **One height and width per array.** Files of several sizes are separate arrays.
- **Order is the URLs' order**, and a glob's files come sorted by name as text: `mask_10.png` before
  `mask_2.png`. For names without zero padding write the URLs out in order.
- No retries of its own: transient failures are `io`'s to retry.
- The whole file is decoded for any region (a PNG has no random access), and a plane is held as a few bytes
  per pixel while it is read.
