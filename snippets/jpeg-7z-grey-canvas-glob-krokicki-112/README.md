# jpeg-7z-grey-canvas-glob-krokicki-112

Reads a set of grey 8 bit JPEG images that **differ in height and width**, members of a **7z archive**, as one
array: one image per z plane (`zyx`, `uint8`). It was written for single-particle crops cut to the size of each
particle (9x9 to 964x1213 pixels in the example), published as one `.7z`.

It joins two snippets, neither of which reads such a set: `jpeg-png-7z-glob-krokicki-11` opens a 7z but needs
every member to have the first member's shape, and `jpeg-zip-grey-canvas-glob-krokicki-91` puts grey JPEGs of
differing size on a canvas but reads a zip. The 7z container is parsed as the first does, and the canvas, its
params and its errors are the second's.

**This snippet adds pixels the files do not hold.** An array has one shape, so every plane is a canvas of
`params.canvas` (height, width). An image's pixels sit unchanged in the centre of its plane; the rest of the
plane is `params.fill` (0 unless given). Nothing is cropped or resampled.

## What it reads

- **URLs.** Each URL is the plain URL of one 7z archive. Several are concatenated in binding order; an archive
  named twice raises. A `<url>::<member>` URL is refused: that form is a zip member's address, which the harness
  looks up in a zip directory. The image pattern is `params.members`.
- **The 7z container** is parsed here, over the standard library's `lzma` (no `py7zr`): the signature header, the
  header (plain or packed, as 7-Zip writes it), folders, the streams packed in each folder with their sizes and
  CRC32s, and the file names. Directories and empty files have no bytes and are not members. A folder is unpacked
  when it has one coder, **Copy, LZMA or LZMA2**; a chosen member in any other folder (a BCJ or Delta filter
  chain, PPMd, BZip2, Deflate, AES encryption) raises at open with the codec ids. Folders the glob does not touch
  may be anything. Every member unpacked is checked against the archive's CRC32.
- **Images** (`members`). Members whose full name matches, sorted by name as strings. Each must be an 8 bit JPEG
  with one component (grey). A member that is not a JPEG, a 12 bit JPEG or one with four components makes open
  fail, naming the member and what it is.
- **Three-component JPEGs** (`samples: grey`). A grey image is often saved as a colour JPEG, also among
  one-component files of the same set (244,948 of the example's 337,567). Open fails on such a file and says how
  many there are, unless `samples: grey` is given: the file is then read as the one plane its R, G and B samples
  are identical copies of. That is checked on every such file when it is read, and a pixel whose samples differ
  raises. The snippet reads no colour.
- **Array.** Axes `zyx`; `z` is there for one image too. It is a stack of independent images in name order, not
  depth. dtype `uint8`. `access` is `plane`. Voxel size `None`: a JPEG's JFIF density is a print size.

## What it costs

A 7z folder is one compressed stream that can only be unpacked from its first byte, and a *solid* archive is one
folder for every member, so nothing can be read by range, and a JPEG's size is in the file only.

- `open_array` stages the archive whole with `io.fetch` (once per job), then unpacks the folders that hold
  chosen images once, forward. On the way it reads the frame header of every image the glob chooses (the few
  bytes that state height, width and the number of components; nothing is decoded) and **keeps the images'
  stored bytes, the encoded JPEGs, in memory**, 1 GiB at most for a glob. The example's archive (359 MB, 650 MB
  unpacked, 337,567 JPEGs of 520 MB) takes 17 s and the process 0.9 GB.
- That pass is made **once per process for an archive and a glob**. Arrays that differ only in their size params
  (the size classes below) share it and the kept bytes: the example's five arrays open in 20 s together. Each
  other glob over the same archive is one more pass and holds its own images, so one array per class folder of a
  solid archive costs a pass per folder; bind such a set by size, not by folder.
- `read` decodes the files of the planes it is asked for, from the kept bytes, whatever order they are asked in;
  the last one decoded is kept, so the patches of one image cost one decoding. A region that lies on the fill
  reads nothing. Only where a glob's images pass 1 GiB are the oldest dropped, and a plane that was dropped
  unpacks its folder again from the start.

## Choosing params

Every choice can be made from this snippet's own errors (`harness smoke` shows them).

- `members`: the images of one array, anchored at their folder (`images_DS/*/*.jpg`; `fnmatch` syntax,
  case-sensitive, `*` also crosses `/`). Without it, or when it matches nothing, the error lists the archive's
  folders, each with its number of files and its first file; where an archive has more than 30 folders, the
  deepest are counted into their parents.
- `canvas`: bind without it once. The error states the sizes, for the example: `the 337567 images are 9 to 964
  pixels high and 9 to 1213 wide (height x width; 37559 fit 64x64, 236760 fit 128x128, 323890 fit 256x256, 337098
  fit 512x512, 337559 fit 1024x1024, 337567 fit 2048x2048); the tallest is .../ecotaxa_Noctilucales_E29F....jpg
  (964x304), the widest .../ecotaxa_Artefact_F6E1....jpg (441x1213); the smallest canvas that holds them all is
  canvas: [964, 1213]`. A canvas smaller than the largest image gives the same statement and names one image
  that does not fit.
  - Where that canvas holds every image without most of every plane being fill, give it.
  - Where a few images are far larger than the rest, it makes every other plane almost entirely fill, and most
    crops drawn on it are empty and fail the harness's content filter. Bind size classes instead: one array with
    `canvas: [64, 64], skip_larger: true`, the next with `canvas: [128, 128], skip_fitting: [64, 64],
    skip_larger: true`, and so on, each class leaving out what the class before it holds. A class need not be
    square. For the last class leave out `canvas` once more: with `skip_fitting` the error states the sizes of
    the images that are left, and the smallest canvas that holds them. An array whose canvas is no larger than
    the crop size is cropped whole, one image per crop.
- `skip_larger`, `skip_fitting`: as above. Say in the binding which array holds the images one leaves out.
- `fill`: 0 unless the images have one uniform background value, which the plane then continues (255 for
  vignettes on white).
- `samples: grey`: when the error asks for it, and only then (it raises when no image of the array has three
  components, as in the example's last class).
- `count`: the number of planes, from a first open (smoke's `shapes`), so a changed archive fails at open instead
  of shifting z.

## What the fill means

- The fill is not data. An image may hold the fill value too, so it cannot be told from data by its value; an
  image's extent on its plane follows from its height and width only (rows `(H - h) // 2` to `+ h`, columns
  `(W - w) // 2` to `+ w`).
- The harness draws crops anywhere on the canvas. A crop shows an image, or a part of it, with the fill around
  it, and its intensity stretch includes the fill. A crop that lies entirely on fill is constant and the
  harness's content filter drops it, as it drops one whose image covers less than 5% of it.
- `harness crop` draws an array in proportion to its crop positions, and a plane no larger than the crop has
  one. With size classes, nearly all of its crops therefore come from the arrays with the largest canvases,
  however few images they hold (see the example).
- The planes are independent images. z is the order of the member names, and position on the canvas says nothing
  about where a particle lay in the picture it was cut from.

## Known limits

- The whole archive is fetched before anything is read, so a job's byte cap must cover it, and open unpacks all
  of it that holds chosen images: seconds per 100 MB, and the images' encoded bytes in memory. An archive whose
  chosen images pass 1 GiB still reads, but planes dropped from memory cost a new pass over their folder each.
- What open keeps is held for the life of the process (per staged file and glob), also after an open that
  failed on its size params, so that the next array does not unpack again.
- Grey only, 8 bit only, no labels. A class given by a folder name has no representation in the binding format;
  one array per folder (by `members`) would keep classes apart, at one pass and one binding entry per folder and
  size class.
- The size classes are rectangles given by the binding, each leaving out one smaller rectangle; images no class
  holds are in no array.
- One archive per file: no multi-volume archives (`.7z.001`), no archive whose header keeps its folders or names
  in an external stream, no encrypted header. liblzma takes LZMA streams with `lc + lp <= 4` only (7-Zip's own
  settings are within that).
- JPEG is lossy: values carry compression noise.
- A solid LZMA2 archive with a packed header and baseline JPEGs of one and of three components are the
  example's. Archives of several folders, Copy and LZMA folders, several archives in one array, `fill`, the
  1 GiB limit, damaged archives and the error paths for other files were exercised on synthetic archives only
  (written by a test script, since the environment has no 7z tool); progressive JPEGs were not exercised (their
  frame header has the same layout, and `imagecodecs.jpeg_decode` reads them).

## Example

`examples/zenodo-10554845-lifewatch-flowcam-phytoplankton.yaml`: Zenodo 10554845, the LifeWatch FlowCam
phytoplankton training set of the Belgian part of the North Sea,
`phytoplankton_images_and_datasplit.7z` (359,416,351 bytes): single-particle crops cut from FlowCam run collages,
background not removed, sorted into class folders.

Measured on all files (the record probed none: its tools read zip members only):

- **The archive** is solid: one LZMA2 folder (16 MiB dictionary) of 650,148,537 bytes, its header packed with
  LZMA. It holds 337,575 members with bytes: 337,567 JPEGs as `images_DS/<class>/ecotaxa_<class>_<uuid>.jpg` in
  95 class folders (107 to 8,800 each), three `.tsv` tables directly in `images_DS/` and five `.txt` files in
  `dataset_files_DS/`. The members do not lie in name order in the folder. All CRC32s pass.
- **The JPEGs** are baseline, 8 bit, 9x9 to 964x304 and 441x1213 pixels (median 85x68). 92,619 have one
  component and 244,948 three, mixed in every class folder but three; in all 244,948 the R, G and B samples are
  equal in every pixel (all decoded). The record did not know the dtype or the channels.
- The background is a light grey that differs from crop to crop (the median border value is 136 to 220 between
  the 1st and 99th percentile of 20,000 crops), so no one fill value continues it; the fill is left at 0.

Bound as five raws, every image in exactly one:

| raw | canvas | images | three-component | of the array that is fill |
|---|---|---|---|---|
| 0 | 64x64 (`skip_larger`) | 37,559 | 32,206 | 25% |
| 1 | 128x128 (`skip_fitting` 64x64, `skip_larger`) | 199,201 | 148,124 | 67% |
| 2 | 256x256 (`skip_fitting` 128x128, `skip_larger`) | 87,130 | 58,119 | 76% |
| 3 | 512x512 (`skip_fitting` 256x256, `skip_larger`) | 13,208 | 6,499 | 85% |
| 4 | 964x1213 (`skip_fitting` 512x512) | 469 | 0 | 81% |

On one canvas of 964x1213 the planes would be 99.2% fill.

All 337,567 planes were read through the snippet (opened by the harness from `zenodo.org`, the archive's 359 MB)
and compared with a separate decoding: the archive unpacked by `jpeg-png-7z-glob-krokicki-11`'s reader, each JPEG
decoded and its class chosen there from the decoded size. Every plane holds its file's pixels at the stated place
and 0 elsewhere, and every member is in exactly one array. Plane 0 of raw 0 is the first member by name,
`Actinoptychus/ecotaxa_Actinoptychus_002528AD-....jpg` (63x64, rows 0 to 62 of its plane); plane 108782 of raw 1,
read after it, is `Guinardia_striata+Dactyliosolen_phuketensis/ecotaxa_..._70A35283-....jpg` (127x85, rows 0 to
126 and columns 21 to 105), the member the issue's reader failed on. `harness smoke` passes (the record's dtype
`unknown` is its only warning), and `harness crop --n 4` made 4 of 4 crops with each of three seeds (0 to 3 draws
rejected for content, 0 to 3 for overlap). All twelve crops came from raws 3 and 4: they have 99.97% of the
binding's crop positions and 13,677 of its 337,567 images (4%), since the planes of raws 0 to 2 have one position
each. A human should decide whether that weighting is wanted, or whether raws 0 to 2 alone (96% of the images,
one whole particle per crop of 64, 128 or 256 pixels) are the better binding. The example binding's
`snippets_commit` is the commit before this snippet's own (a binding can't name the commit that adds it); a
binding written by the worker names a commit that contains the snippet.
