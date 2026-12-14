# png-rar5-canvas-glob-krokicki-452

Reads PNG images that are members of a **RAR 5 archive** at a plain URL as one array: the members a glob chooses,
one per z plane. A raw and a label array whose files share stems (`original images/017.png`, `masks/017.png`)
pair plane for plane, and the images may **differ in height and width**.

It was written for DMID-ESD (figshare 22179311): one `DMID-ESD.rar` with 366 darkfield RGB images of 305
different sizes, RAR-compressed but for one, and one RGB mask per image that holds a class id three times. The
other RAR 5 readers here take TIFF or JPEG members (`tiff-rar5-glob-krokicki-133`,
`jpeg-rar5-csv-box-rows-krokicki-213`), and none of them takes members of differing sizes.

**This snippet adds pixels the files do not hold** when the members differ in size. An array has one shape, so
every plane is then a canvas of `params.canvas` (height, width). A file's pixels sit unchanged in the centre of
its plane; the rest of the plane is `params.fill` (0 unless given). Nothing is cropped or resampled. Size classes
(`skip_larger`, `skip_fitting`) keep the fill small: an array per group of sizes.

## What it reads

- **URL.** One url, the archive's plain url. The members are chosen by `params.members`; a `<url>::<member>` url
  raises (the harness reads that form as a zip member).
- **The archive.** RAR 5, with compressed (methods 1 to 5, compression version 0) and stored members. No
  dependency on the allowlist reads RAR, so the headers and the decompression (LZ77 with Huffman codes; the
  delta, x86 and ARM filters) are in the snippet. A solid, encrypted or multi-volume archive, a RAR 4 archive
  and a RAR 7 (version 1) member raise and say so. The archive is fetched whole (`io.fetch`), once per job:
  RAR keeps a member's name in a header in front of its data, and its quick-open index need not hold every
  member (the example's holds 7559 of 12161), so listing by range would read every block of the archive anyway.
- **Members** (`members`). PNGs: grey, RGB, grey with alpha and RGB with alpha, 8 or 16 bits, not interlaced. All
  members of one array store their pixels one way. A palette PNG, a PNG of 1, 2 or 4 bits, an interlaced PNG, a
  mix of layouts and a member that is not a PNG raise at open, and the error counts the members of each layout.
  macOS AppleDouble files (`__MACOSX/`, `._*`) are never chosen.
- **Order.** Plane k is the k-th member by **stem**: the file name without folders and last extension, digit
  runs compared as numbers (`9.png` before `10.png`). Two chosen members with one stem raise. Two arrays whose
  members have the same stems therefore have the same planes.
- **Array.** `zyx` for grey files, `zcyx` for files with samples (c = the samples in file order: R, G, B, then
  alpha), `zyx` with `channel` or `equal_samples`. `z` is there for one member too: it is a stack of independent
  images, not depth. dtype `uint8` or `uint16`, the stored values. `access` is `plane`. Voxel size `None`: a PNG
  holds none (its pHYs chunk is a print density more often than a pixel size).

## Choosing params

Every choice can be made from this snippet's own errors, which `harness smoke` shows. No other tool has to read
the archive (`harness list` cannot: it is not a zip).

- `members`: bind without it (or with a glob that matches nothing) and the error lists the archive's folders by
  the kind of their files, e.g. `holds 12161 files: 'DMID-ESD/*.docx' (1 file), 'DMID-ESD/label files/*.xml' (366
  files), 'DMID-ESD/masks/*.png' (366 files), 'DMID-ESD/original images/*.png' (366 files), ...`. Take one of
  those patterns. It is `fnmatch` syntax, case-sensitive, and `*` also crosses `/`, so anchor it at the folder.
- `stems_in`: where a raw and a label pair by file name, give each the other's `members`. Each array then keeps
  only the stems both globs have, so an image without a mask (or the reverse) is in neither and the planes stay
  the same. Where the partner is a PNG, open also checks that it has the member's height and width and raises
  naming both otherwise: two images of different sizes would not lie on each other in the centre of a plane.
- `canvas`: bind without it. When the chosen members have one size, none is needed. Otherwise the error lists
  the sizes, e.g. (the example) `the 366 images have 305 sizes, 214 to 1324 pixels high and 309 to 1805 wide
  (height x width, the most frequent first: 12 of 288x384, 9 of 500x500, ...; lowest, quarter, middle,
  three-quarter and highest height [214, 396, 528, 774, 1324] and width [309, 500, 692, 928, 1805]; 0 fit [214,
  309], 75 fit [396, 500], 163 fit [528, 692], 242 fit [774, 928], 366 fit [1324, 1805])`.
  - One array of everything: `canvas: [highest height, highest width]`.
  - Size classes, so that no plane is mostly fill: the smallest group with `canvas: <a size>, skip_larger: true`,
    each next one with a larger canvas, `skip_larger: true` and `skip_fitting: <the canvas of the group below>`;
    the last needs no `skip_larger`. Every image is then in exactly one array. The counts in the error (`... fit
    [528, 692]`) say how many images a canvas holds, and smoke's `shapes` say how many each array got.
  - A label takes its raw's `canvas`, `skip_larger` and `skip_fitting`.
- `fill`: 0 unless the images have a uniform background of another value. Leave it 0 for a label.
- `count`: the number of planes, from a first open (smoke's `shapes`), so that a changed archive fails at open
  instead of shifting z.
- `channel`, `equal_samples`: for a label whose files have samples, since a label has one value per pixel. Open
  the label without either: smoke's `shapes` then show a c axis (3 for RGB), and the error of a `channel` the
  files do not have names their layout (`the members are 8-bit RGB, with samples [0, 1, 2] in file order`).
  - `equal_samples: true` when the files are RGB only because they were saved that way: an id mask or a grey
    image with R = G = B. The array is that value. It is checked, not assumed: a read that meets a pixel whose
    samples differ raises with the member, the pixel and its samples.
  - `channel: k` when one sample is the image and the others are something else.
  - Colours that stand for classes are not this snippet's: it returns stored values and maps nothing.

## What the fill means

The fill is not data. An image may hold the fill value too, so it cannot be told from data by its value; an
image's extent on its plane follows from its height and width only (rows `(H - h) // 2` to `+ h`, columns
`(W - w) // 2` to `+ w`). A region that lies on the fill reads nothing from the archive.

## How a region is read

A PNG is one zlib stream of scanlines, each filtered against the one above, so rows 0 to y cost the stream down
to row y, and no more is done: the member is unpacked RAR block by RAR block as far as the IDAT data of the last
row asked for, that data is inflated, and the scanlines, cut at the last column asked for, are wrapped as they
are into a small PNG that `imagecodecs` (libpng) unfilters, starting at the nearest row above the region whose
filter does not read the row above it. A scanline's filter reads the pixel to its left and the row above only, so
this gives the pixels the whole file gives. The member read last is kept with what is inflated of it, so the
samples and neighbouring regions of one image cost one pass.

Open reads the IHDR chunk of every chosen member (and of every `stems_in` partner): the first RAR block of each,
about 4 s for the example's 732 members.

## Known limits

- The whole archive is fetched once per job (345 MB for the example), whatever is read of it.
- The RAR decompression is Python: about 0.3 s for a 1 MB member read to its end.
- A member read to its end is checked against the CRC-32 the archive keeps of it, and every IDAT chunk read to
  its end against its own CRC. A region that ends above the image's last row is checked by neither.
- Ancillary chunks are not applied: no gamma, no tRNS transparency, no palette. The array holds stored samples.
- One archive per array. A member is one image; APNG frames after the first are not read.

## Tested on

`examples/figshare-22179311-dmid-esd-darkfield-erythrocyte-spirochaete.yaml`: the 366 originals and their 366
masks in four size classes. Compared with an independent path (the RAR unpacker of
`jpeg-rar5-csv-ellipse-rows-krokicki-410` and a whole-file libpng decode): every mask whole, and eight originals
(the stored one, 061.png, read after a compressed one, 001.png) whole and by random 256x256 regions.
