# png-zip-grey-rgb-binary-masks-canvas-i1117

Reads **binary masks saved as PNGs that differ in height and width, 8 bit grey files and 8 bit RGB files mixed in
one folder of a zip**, as labels: one mask per z plane (`zyx`, `uint8`), **1 where the stored grey is 128 or more
and 0 elsewhere**, each in the centre of a canvas the binding gives. The pictures the masks were drawn on are PNG
members of **another zip** (or of the same one), and plane k is the mask of picture k of the raw array that
`tiff-png-zip-canvas-mask-values-i721` reads from that zip.

It was written for a folder of masks that no reader took whole:

- `tiff-png-zip-canvas-mask-values-i721` and `png-zip-canvas-glob-krokicki-73` put images of differing size on a
  canvas, but an array of theirs holds files of one kind: the first file decides, and a grey mask after an RGB
  one (or the other way round) raises when it is read;
- `png-zip-canvas-mixed-masks-krokicki-324` reads grey and RGB masks mixed, but finds a mask by replacing a part
  of its picture's member name, in the pictures' own zip;
- `png-zip-grey-glob-krokicki-92` reads grey and RGB mixed, but every file must have the first one's size.

A mask of height h and width w lies at row `(H - h) // 2` and column `(W - w) // 2` of its `H x W` plane, which is
where `tiff-png-zip-canvas-mask-values-i721` puts a picture of that size on that canvas. The rest of the plane is
0. Nothing is cropped or resampled.

## What it reads

- **URLs.** Each URL names one zip that holds masks: a plain `<zip url>`, or `<outer zip url>::<inner zip
  member>` for a zip nested in another (an outer member glob is expanded with `io.expand`). A zip named twice
  raises. The mask pattern is a param and not a `::<glob>` part of the URL, so that the URL is the zip. A URL with
  two `::` raises with that explanation. A zip of up to 32 MiB is read once and held in memory (a zip of masks is
  small, and `io` answers each small read from a 1 MiB block); a larger one is read by range.
- **Masks** (`glob`). Members whose name matches, stored or deflated. Each is a PNG of 8 bit grey (colour type 0)
  or of 8 bit RGB (colour type 2), in any mix. Any other PNG (a palette, an alpha sample, 16 bits, 1/2/4 bits)
  makes open fail with the number of files of each layout and the first file of each; a member that is not a PNG
  makes it fail with the file's name and first bytes.
- **An RGB mask** holds its grey three times. It is read as that grey where R = G = B on every pixel. A pixel
  whose samples differ makes the read of that plane raise with the number of such pixels and the first one's row,
  column and samples: such a file is a picture or an overlay, and no rule turns its colours into a mask.
- **Values.** 0 and 1: 1 where the stored grey is at least 128. A mask drawn with soft edges holds a few greys
  between 0 and 255 along its outlines; a reader of the stored values hands those on as label ids, and the
  harness's binary encoding (nonzero is foreground) would count a grey of 1 as foreground. A file in which more
  than 1 pixel in 100 is neither 0 nor 255 raises at read with the values it stores: it is a picture, a mask of
  several classes or a probability map, and thresholding it gives a label that means nothing. A mask with no
  pixel at 128 or above is a plane of 0, not an error.
- **Pictures** (`images`, `images_urls`). Never decoded. Open reads their zip's directory, for the names. When a
  mask is read, the first 29 bytes of its picture (the PNG header) are read for its height and width.
- **Member names** are taken as Python's `zipfile` gives them: UTF-8 where the zip flags it, else cp437. Names
  that are not ASCII need nothing more, as long as the masks' zip and the pictures' zip write them alike (the
  example's two zips both hold the bytes unflagged, so a name reads as `MA2_77L3_12_σ10.png` in both).
- **Array.** Axes `zyx`; `z` is there for one mask too. It is a stack of independent images, not depth. `access`
  is `plane`. Voxel size `None`: the files of one array need not share a pixel size.

## Which mask is plane k

The harness compares only the shapes of a label array and its raw, and both are the canvas here. So the order of
the planes has to be the raw array's, and this snippet takes it from the pictures, not from the masks:

1. the pictures are the members `images` chooses in the zips of `images_urls` (default: the masks' zips), taken
   zip by zip in the order given and by member name within a zip;
2. a file's key is its base name without its extension (`images/a_9.png` and `masks/a_9.png` are both `a_9`);
3. the pictures are sorted by key, digit runs comparing as numbers (`a_9` before `a_10`) and before other text,
   a stable sort. This is the order of `tiff-png-zip-canvas-mask-values-i721` bound without `key`;
4. plane k is the mask whose key is that of picture k.

Open fails unless every mask has a picture and every picture a mask, naming those without a partner, and when two
files that one pattern chooses have the same key. **Bind the raw array with
`tiff-png-zip-canvas-mask-values-i721`, without `key`, with the urls given here as `images_urls` and the glob
given here as `images`.** A raw array read by a snippet that orders otherwise (`png-zip-canvas-glob-krokicki-73`
sorts by member name as strings, `a_10` before `a_9`) does not pair with this one plane for plane.

## What open reads and checks

The directory of the masks' zip and of the pictures' zip, and the first 29 bytes of every mask. Nothing is
decoded. It fails unless the names pair (above), every mask is 8 bit grey or 8 bit RGB, and every mask fits the
canvas. For the example that is 3,170,014 bytes: the masks' zip whole (2.9 MB) and the last block of the pictures'
zip (0.3 MB), which holds its directory.

## What read checks

`read` inflates and decodes the masks of the planes it is asked for and returns the region it is asked for; a
region that lies wholly beside the mask, in the fill, reads nothing. For each mask it decodes:

- **the mask has its picture's height and width.** A mask is centred by its own size and its picture by its own,
  so a pair of different sizes would not lie on the same pixels; the error names both files and both sizes. This
  is checked at read and not at open because a header read costs a 1 MiB block of the pictures' zip, 609 of them
  in the example, where the pictures are megabytes each; at read it is the block the raw array's read of the same
  plane takes anyway;
- R = G = B on every pixel of an RGB file;
- at most 1% of the pixels are neither 0 nor 255.

## Params and how each is chosen

No param needs `harness describe`: each is stated by this snippet's own errors or is a param of the raw array.

| param | how to choose it |
|---|---|
| `glob` | The folder of the masks in the zip the URL names, e.g. `masks/*.png`. Bound without it, open fails with each zip's file counts by folder and extension (`'masks/': 609 .png`). `harness list <zip url>` shows the same names. Anchor it at the folder. |
| `images` | The `glob` the raw array is bound with, e.g. `images/*.png`. Bound without it, open fails with the file counts by folder of the pictures' zip. Where some pictures have no mask, open names them: bind the raw array with a pattern that leaves them out, and give that pattern here. |
| `images_urls` | The urls the raw array is bound with, where the pictures are in another zip than the masks. Left out, the pictures are looked for in the masks' own zip, and open says so when `images` matches nothing there. |
| `canvas` | The canvas the raw array is bound with. Bound without it, open fails with the range of the masks' heights and widths and ends `canvas: [H, W]`, the smallest canvas that holds them all. |

## Tested on

`figshare-24968940-rat-pulmonary-vessels-he-masks` (`examples/`): masks.zip (2.9 MB, `masks/`, 609 PNGs) and
images.zip (3.0 GB, `images/`, 609 RGB PNGs of the same names), both read by range. Measured with this snippet
and by decoding every mask apart from it:

- **layouts.** 277 masks are 8 bit grey and 332 are 8 bit RGB, mixed through the folder: in plane order the first
  is grey (`masks/JK01_26.04_DA3_5.png`, plane 0), the second RGB (`masks/JK01_26.04_DA3_16.png`, plane 1,
  1920x1703), and `masks/JK01_26.04_DA4_38.png` (RGB, 1116x2560) is plane 12. No pixel of the 332 RGB files has
  samples that differ.
- **sizes.** 377 to 1920 pixels high and 635 to 2560 wide; 185 masks are 1920x2560 and 90 are 960x1280. The
  canvas is [1920, 2560].
- **values.** Every file holds 0 and 255. 19 files also hold greys between them, 18 to 872 pixels a file (at most
  0.12% of a file, `masks/MA6_10L4_6_σ10.png`), 4,159 pixels in all, along the outlines of some regions; the
  threshold reads 2,475 of them as 1 and 1,684 as 0. `tiff-png-zip-canvas-mask-values-i721` bound with
  `values: [0, 255]` raises on a file that holds a value not listed, so it would refuse these (not run).
  Foreground is 0.19% to 36.9% of a file (median 1.5%); no mask is empty.
- **names.** 320 of the 609 member names are not ASCII (`σ`, `ß`, `Ç` as cp437 reads them); they read alike from
  both zips, and all 609 masks have a picture of their name.
- **every plane.** All 609 planes read through the harness's loader equal the mask decoded apart from this
  snippet, thresholded and centred; the read of each also checked the mask's size against its picture's header,
  and all 609 agree. The raw array (`tiff-png-zip-canvas-mask-values-i721`) lists the pictures in the order this
  snippet has them.
- `harness smoke`, `harness describe --binding --planes 24` (24 of 24 label planes, one id each) and
  `harness crop --n 4` pass; in the one test crop that holds a label, the mask's outline follows the wall of the
  vessel in its picture.

## Limits

- The pictures have to be PNGs: their header is where the size check reads height and width. The masks are PNGs
  of 8 bit grey or 8 bit RGB only; a PNG that names a transparent colour (`tRNS`) raises at read.
- The threshold (128) and the share of in-between greys allowed (1%) are fixed. A mask stored as 0 and 1 reads
  as a plane of 0: its values are below the threshold. Read it with a reader of stored values.
- The order of the planes is that of `tiff-png-zip-canvas-mask-values-i721` without `key`. A raw array bound
  with `key`, or with a snippet that orders by member name, needs another label reader.
- A picture's size is checked when its mask is read, not at open, so a pair of different sizes shows as an error
  on that plane, not on the binding.
- Where one zip flags UTF-8 names and the other does not, a name that is not ASCII reads differently from the
  two, and open reports the masks and pictures concerned as having no partner.
- Each plane is decoded whole (a PNG has no random access), and the last decoded mask is kept.
