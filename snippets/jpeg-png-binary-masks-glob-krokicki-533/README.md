# jpeg-png-binary-masks-glob-krokicki-533

Reads **binary masks saved as 8-bit JPEG or PNG pictures**, grey or grey kept in three colour samples, one file
per plane, and returns them as `uint8` **0 and 1**: `yx` for one file, `zyx` for several. JPEG and PNG files may
be mixed in one array.

Why it exists: the masks of `kaggle-lijiajin521314-shseghr-sperm-head` are 676 JPEGs of three components and one
RGB PNG, all members of one zip. A binary mask saved as JPEG no longer holds two values, and a reader that returns
the decoder's greys (`image-tiles-glob-krokicki-9` with `samples: grey`) hands on 22 to 27 distinct nonzero
values per plane as if each were an id. The snippets that threshold a JPEG mask read one-component JPEGs only
(`jpeg-binary-mask-glob-krokicki-394`, `jpeg-zip-binary-masks-glob-krokicki-416`) or pair RGB PNG pictures with
grey JPEG masks by one pattern (`png-rgba-jpeg-mask-pairs-zip-krokicki-210`).

## What it takes

- **URLs.** Each URL is a plain file, a zip member `<zip url>::<member>`, a zip member glob
  `<zip url>::<pattern>` or a glob over an HTTP directory index `<dir url>/::<pattern>` (`fnmatch` syntax: `*`,
  `?`, `[...]`, `[!...]`; `*` also crosses `/`). A glob is expanded with `io.expand` and sorted by name; several
  URLs are concatenated in binding order, and a file named twice raises. This is the rule of
  `image-tiles-glob-krokicki-9`, so a mask array and a picture array bound with the same patterns in the same
  order have the same planes. To leave a file out of a folder, bind the folder as several globs that skip it
  (`sperm_[!4]??.jpg`, `sperm_4[!56]?.jpg`, `sperm_45[!8].jpg`, `sperm_46[!0].jpg` leave out 458 and 460). A URL
  that names a zip itself raises with the zip's folders that hold `.jpg`, `.jpeg` or `.png` members, how many
  each holds and one name of each.
- **Files.** A file is told by its first bytes, not by its name: a JPEG of 8 bits with 1 or 3 components
  (baseline or progressive, as `imagecodecs.jpeg_decode` returns it), or a PNG of 8 bits, grey or RGB. A PNG
  with an alpha sample is read when every pixel is opaque. All files of one array have the size of the first.

## What it returns

- **Values.** 1 where the stored value is **128 or more**, 0 elsewhere. 128 is half the range: it separates the
  two groups of values wherever the compression moved a pixel by less than half the range. The stored greys are
  not returned, and nothing else is done to the mask: no cleaning, no filling, no relabelling. Which grey is the
  object is not something the file says. Bright is 1 here; a mask drawn dark on white comes out inverted.
- **Three samples.** A file with three samples is read when all three give the same mask, that is when no pixel
  has samples on both sides of 128. The samples need not be equal: JPEG keeps colour apart from brightness and
  loses some of each, so a grey mask that passed through a colour JPEG can come back with a faint colour. Three
  of the masks this was written for do (below). A file whose samples disagree on the mask raises.
- **Axes.** One file: `yx`. Several: `zyx`, z in the order of the URLs. z is a stack of separate pictures, not
  depth.
- **dtype** `uint8`. **Voxel size** `None`: JFIF density, EXIF resolution and a PNG's pHYs are print sizes.
- **Access.** `plane`: a JPEG or PNG is decoded whole whatever the region. A plain URL or a stored zip member is
  read through `io.open`; a deflated member or a server without Range raises `NeedsFetch` and is staged whole
  with `io.fetch`. The last plane decoded is kept, so several regions of one plane cost one decode.
- **Open** reads the first 64 KiB of the first file (the whole file when a JPEG's frame header lies further in,
  or when the file is a deflated zip member) and decodes nothing. The array's y and x are that file's. The other
  files are read when `read` asks for their plane.

## Params and how each is chosen

No param needs `harness describe`; the files are chosen by the URLs and the threshold is fixed.

- **`images`** (optional): the urls of the pictures the masks were drawn on, **exactly as the raw array's
  binding lists them**, in the same order. Open expands them as it expands the mask urls and checks, from the
  names alone and without reading a picture, that mask k and picture k have the same file name up to the
  extension, plane by plane: `SHSegHR/test/mark/sperm_010.png` and `SHSegHR/test/img/sperm_010.jpg` are a pair,
  folders and extension are not compared. Otherwise open raises and names the masks without a picture and the
  pictures without a mask; when all have a partner, the names that occur a different number of times on the two
  sides (`a.jpg` and `a.png` both among the masks); or the first plane at which the two orders part. Without
  `images` nothing is checked: the harness compares shapes only, and one missing mask would shift every later
  plane by one. Give it whenever the labels pair with a raw array read by a snippet that orders its files as
  this one does. A set whose masks are named otherwise than their pictures (`a_mask.png` for `a.jpg`) cannot use
  it.

## What raises instead of being guessed

A file's kind and size come from its header: the first file's at open, any other's when its plane is read. What
the pixels show (a picture, colours, transparency) and a cut file are found when the plane is read, the first
file's too.

- **A picture bound as masks.** A file in which more than 5% of the pixels have a value from 64 to 191 in any
  sample raises with the count and the file's value range. No pixel of the 677 masks read lies there; the first
  picture of the same dataset has 99.99% of its pixels there. Thresholding such a file would give a label that
  means nothing.
- **A mask drawn in colours**: a file where some pixel has samples on both sides of 128 (red on black, a class
  per colour). The error gives the number of such pixels and one of them with its three values.
- **A file of another kind**, said as what it is: a JPEG of 12 bits or of 2 or 4 components (CMYK), a palette
  PNG, a 16-bit PNG, a PNG of 1, 2 or 4 bits, a file that is neither (its first bytes are given). A binary mask
  kept as palette indices or as 1-bit values is another reader's: the decoder turns the first into colours and
  rescales the second.
- **A PNG with transparent pixels** (an alpha below 255, from an alpha sample or a tRNS chunk): whether a
  transparent pixel is mask or background is not something the file says.
- **A file of another size** than the first. The error names the file and both sizes. Files of several sizes
  are several arrays.
- **A file cut short.** A decoder fills the missing rows of a cut JPEG with grey without an error, 128 among
  the values, which would be read as foreground; a JPEG with no end-of-image marker after its frame header
  raises. A cut PNG fails in the decoder, and that error is passed on with the file's name.

## Known limits

- The threshold is fixed at 128 and is not a param. A file whose two groups of values do not lie on either side
  of 128 is not read correctly, and a border pixel of a strongly compressed mask can fall on either side: of a
  synthetic 300x420 mask of ten discs saved as a three-component JPEG, 0.02% of the pixels came back on the
  other side than before compression at quality 20, and none at 50, 75 and 95.
- A later file that differs (size, kind, a picture among the masks) is found at `read` of its plane only.
  `harness smoke` reads plane 0; `harness describe --binding ... --planes N` reads N planes.
- The picture check looks at the whole file, so a picture that is nearly all very dark or very bright (below 64
  or from 192 on) passes it.
- `images` compares file names only. It cannot see what the raw's snippet does with its urls, nor that the
  picture is the right one for the mask.
- Each file is read and decoded whole in memory, so this is for pictures of a camera's size, not for slides.
- One file is one plane. A set whose files differ in size cannot be one array.
- Over HTTP each deflated zip member is its own request, made when its plane is read. A Kaggle archive URL
  answers each with a redirect to a signed storage URL.
- Tested on real data: deflated members of a Kaggle zip (below). On synthetic files over the harness's range
  server, through the loader: stored and deflated zip members, a directory glob, a server without Range, grey
  and three-component JPEGs, grey, RGB, grey-with-alpha and RGBA PNGs, metadata longer than 64 KiB before the
  frame header, `images`, and every error above but a JPEG of 2 components. Not tested: a progressive JPEG
  (the environment's encoder writes none).

## Example

`examples/kaggle-lijiajin521314-shseghr-sperm-head.yaml`: SHSegHR, one 90 MB zip at Kaggle with 677 brightfield
pictures of sperm (1200x1920, grey 8-bit JPEGs, 548 of them with three equal components) in
`SHSegHR/<split>/img/` and 677 masks of the sperm heads in `SHSegHR/<split>/mark/`, all deflated members. The
raws are `image-tiles-glob-krokicki-9` with `samples: grey`, `zyx` (204, 1200, 1920) for test and
(472, 1200, 1920) for train; the labels are this snippet with `images` set, the same shapes, 0/1. 1 is the sperm
head: 0.03% to 0.45% of a plane, 0.08% on average, and no plane is empty.

What the files hold and what was tested:

- All 677 mask files were decoded apart from the snippet. 676 are baseline JPEGs of three components, one
  (`test/mark/sperm_010.png`) is an RGB PNG that holds 0 and 255 only; all are 1200x1920. A JPEG mask holds
  20 to 48 distinct values, those below 128 from 0 to 35 and those from 128 on from 235 to 255; none lies from
  64 to 191. In 3 of the JPEGs the three decoded samples are not equal: `train/mark/sperm_116.jpg`,
  `sperm_136.jpg` and `sperm_205.jpg`, by up to 5, 2 and 12 grey values at 1152, 1024 and 1509 pixels, a faint
  colour on the background where every value is 35 or less. A reader that requires equal samples raises on
  those three planes; in all 677 files the three samples give the same mask at every pixel.
- Every plane of both label arrays (204 and 472) was read whole through the snippet and is equal to that
  separate decoding taken at 128. `test/mark/sperm_010.png` is plane 3 of the test array, between
  `sperm_005.jpg` and `sperm_036.jpg`, as `test/img/sperm_010.jpg` is plane 3 of the raw.
- Train is bound as four globs that leave out 458 and 460: `train/img/sperm_460.jpg` has no mask and
  `train/mark/sperm_458.jpg` no picture, and the mask of 458 does not lie on the sperm head of picture 460. With
  the whole folders (`sperm_*`) and `images`, open raises and names those two files.
- `harness smoke` on the example: ok, raws and labels `[204, 1200, 1920]` and `[472, 1200, 1920]`, no warnings,
  315,793 bytes on a first run.
- `harness describe --binding --planes 6`: 1 id (`id_min` 1, `id_max` 1) with 1 component on each of the 8
  measured planes whose central 1024x1024 pixels hold a head (4 planes hold none there), where the stored greys
  gave 22 to 27 ids.
- `harness crop --n 4`: 4 crops, 2 boxes rejected for overlap; two of the crops hold a head and two are
  background, and `harness preview` draws the mask outline on the sperm head, in a train crop and in a test
  crop. `harness verify` reports one error per crop, `crop.json has no licence`: the record block of the issue,
  which the test used, carries no licence.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
