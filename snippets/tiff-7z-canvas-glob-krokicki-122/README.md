# tiff-7z-canvas-glob-krokicki-122

Reads the **TIFF stacks** that are members of a **7z archive**, chosen by a glob, as one array: the channels the
binding names as `c`, and every Z plane of every member, member after member, as `z`. The members may **differ in
height and width**. It was written for nucleus crops cut to the size of each nucleus (107x78 to 305x287 pixels in
the example), each an OME-TIFF of 4 channels x 5 planes whose last channel is the nucleus mask.

The catalog's other 7z reader, `jpeg-png-7z-glob-krokicki-11`, reads JPEG and palette PNG members only and
requires one shape. The container code (7z header, folders, LZMA) is that snippet's, copied; what is read from a
member, the layout and the sharing of one unpacking between arrays are new.

**This snippet adds pixels the files do not hold** when members differ in size. An array has one shape, so every
plane is then a canvas of `params.canvas` (height, width). A member's pixels sit unchanged in the centre of its
planes; the rest of the plane is `params.fill` (0 unless given). Nothing is cropped or resampled. Members of one
size need no canvas and get none.

## What it reads

- **URL.** `urls` is the one plain URL of the archive. A `<url>::<member>` URL is refused: that form is a zip
  member's address, and the harness would read the archive as a zip.
- **The 7z container** is parsed here over the standard library's `lzma` (no `py7zr`): signature header, header
  (plain or packed), folders, the streams in each folder with sizes and CRC32s, file names. A folder is unpacked
  when it has one coder, **Copy, LZMA or LZMA2**; a wanted member in any other folder (BCJ or Delta filter
  chains, PPMd, BZip2, Deflate, AES) raises at open with the codec ids. Every member read is checked against the
  archive's CRC32.
- **Members.** Each must be a TIFF, BigTIFF or OME-TIFF (read with `tifffile`, told by its bytes, not its name)
  holding one image whose pages are grey (Y, X) planes that run along C and Z, one page for each channel and
  plane, in either order (an OME-TIFF's `CZYX`, an ImageJ hyperstack's `ZCYX`); a file without C or Z has one
  channel or one plane. Any page compression `tifffile` and `imagecodecs` decode. A colour page, a time series, a
  file of several images, or pages along an axis the file does not name C or Z raise at open and say what the
  file holds. All members of an array have one number of channels, one number of planes and one dtype; a glob
  that matches several kinds raises and counts each kind.
- **Layout.** With Z planes per member and N members (sorted by name as strings), the array has N x Z planes:
  **z plane `m * Z + p` is plane `p` of member `m`**. `z` is there for one plane too. Several `channels` are the
  `c` axis in the order given (`czyx`); one channel gives `zyx`. A raw and a label that take the same `members`,
  `canvas`, `skip_larger` and `skip_fitting` have the same planes at the same places, since both choose them from
  the same headers.
- **Values** are the stored samples, in native byte order; label values are not thresholded or renumbered.
  dtype as stored. `access` is `plane`: a read decodes the one page of each channel and plane it meets, whole.
  **Voxel size `None`**: nothing in the files is read as one (the example's OME-XML has no physical size, and
  its resolution tags are 1/1 without a unit).

## Choosing params

Every choice can be made from this snippet's own errors, which `harness smoke` shows.

- `members`: bind without it (or with a glob that matches nothing) and the error lists what the archive holds:
  the number of members of each extension in each folder, with one name of each
  (`1463 .tiff in its root (e.g. 'r04c04f05_n006000196555_c0.tiff')`). `*` also crosses `/`. One member's full
  name gives that member alone, as stored when no canvas is given: its own `czyx` volume.
- `channels`: bind without it and the error states, for the first member, the number of channels and planes,
  the dtype, and per channel the range of its values, how many distinct values it has, and the median of its
  outermost rows and columns: `channel 0 values 96..390 (282 distinct, median of the outermost rows and columns
  123); ...; channel 3 values 0..1 (2 distinct, median of the outermost rows and columns 0)`. A channel of two
  values 0 and 1 is a mask; the record or the publisher says what the others are. Channels are numbered from 0
  in the file's order.
- `canvas`: bind without it; when the members differ in size the error states them, e.g. `the 1463 members are
  107 to 305 pixels high and 78 to 287 wide (height x width, 818 sizes; 1213 fit 256x256, 1463 fit 512x512)`.
  The largest height and width hold every member. Where that canvas is larger than the crop size (256) and most
  members are smaller, bind size classes instead, so that most members are cropped whole: one array with
  `canvas: [256, 256], skip_larger: true` and one with the largest size as canvas and `skip_fitting: [256, 256]`.
  A canvas smaller than a member raises with the same statement and the number of members that do not fit.
- `skip_larger`, `skip_fitting`: as above; give the label its raw's values.
- `fill`: 0 unless the images have a background level of another value, which the plane then continues: a
  fluorescence image with a detector offset has no pixel near 0, and a frame of 0 around it takes the low end of
  every crop's intensity range. Take the median of the outermost rows and columns from the `channels` error (the
  smallest of the raw's channels, or a value between them). Leave it 0 for a label.

## What the fill means

- The fill is not data. An image may hold the fill value too, so it cannot be told from data by its value; a
  member's extent on its planes follows from its height and width only (rows `(H - h) // 2` to `+ h`, columns
  `(W - w) // 2` to `+ w`).
- z is not a depth across members. Within one member consecutive planes are neighbours in Z; the next member's
  planes follow, and position on the canvas says nothing about where the member lay in the image it was cut
  from. A voxel size along z holds within a member only.

## Cost

- **The whole archive, then one unpacking per job.** A 7z folder is one compressed stream that can only be
  unpacked from its first byte, and a solid archive is one folder, so nothing can be read by range.
  `open_array` stages the archive with `io.fetch` (once per job) and unpacks the folders up to the last member
  the glob matches, reading every matched member's TIFF header: sizes, channels, planes and dtype are known at
  open, and no voxel data is decoded.
- **The arrays of a job share it.** The members arrays have asked for are kept as stored (the TIFF files, up to
  1 GiB, the oldest dropped first) in one store per archive, so a second array of the same archive, and every
  read, comes from memory. A member that was dropped, or was passed before any array wanted it, starts its
  folder again. Opening another archive lets go of the store of the one before.
- The example: 770 MB fetched, about 15 s to unpack and read the 1463 headers, 780 MB held; smoke of the four
  arrays takes 18 s once the archive is staged.

## Known limits

- One archive per array, in one file: no multi-volume archives (`.7z.001`), no archive whose header keeps its
  folders or names in an external stream, no encrypted header. liblzma takes LZMA streams with `lc + lp <= 4`
  only (7-Zip's own settings are within that).
- The whole archive is fetched before anything is read, so the job's byte cap must cover it; memory holds up to
  1 GiB of members as stored.
- Grey pages along C and Z only. Time series, colour pages, several images in a file and plain multi-page TIFFs
  whose axis has no name are refused; the class a file name carries (`_c0`, `_c1`, `_c2` in the example) is not
  read.
- One fill value for all channels of an array.
- The size classes are rectangles the binding gives; members no array holds are in none.
- A crop holds one plane of one channel (the harness samples a plane per crop). The harness draws a volume in
  proportion to its crop positions, and a plane no larger than the crop has one, so most test crops come from
  the array of the larger canvas.
- Checked on synthetic archives only: Copy folders, several folders, ImageJ `ZCYX` hyperstacks, big-endian and
  LZW pages, files without C and Z, members of one size without a canvas, a member wanted after its folder was
  passed, members dropped from the store, and the refusals. LZMA (not LZMA2) folders and packed headers go
  through the copied container code, which `jpeg-png-7z-glob-krokicki-11` exercised.

## Example

`examples/zenodo-14614787-hela-fucci-nuclei.yaml`: Zenodo 14614787, `nuclei_subset.7z` (769,550,779 bytes), a
solid archive: one LZMA2 folder (16 MiB dictionary) of 780,043,780 bytes holding 1463 members
`<well field>_n<id>_c<0|1|2>.tiff` in the archive's root, its header packed. Crops of single HeLa Kyoto nuclei
(SiR-DNA and PIP-FUCCI) from live-cell imaging.

Measured on all 1463 members (the record describes the first two):

- every member is a little-endian BigTIFF with OME-XML written by aicsimageio 4.14.0: one image `CZYX`,
  (4, 5, Y, X) `uint16`, 20 deflate pages; the channels are named `C:0` to `C:3`, no physical pixel size;
- Y is 107 to 305 and X 78 to 287, 818 different sizes; 1213 members fit 256x256;
- channels 0, 1, 2 hold intensities 71..1715, 70..187 and 71..362, so no pixel is near 0; the median of a
  member's outermost rows and columns (every seventh member, 209 of them) is 106 to 126, 101 to 116 and 103 to
  122 (1st to 99th percentile), in the middle 117, 111 and 113;
- channel 3 holds exactly the values 0 and 1 in every member, the same mask on all 5 planes of a member, and no
  plane of it is empty.

Bound as two raws (`channels: [0, 1, 2]`, `fill: 113`) and two labels (`channels: [3]`, binary): the 1213 members
that fit 256x256 on a 256x256 canvas, `czyx` (3, 6065, 256, 256), each plane cropped whole, and the 250 larger
ones on a 305x287 canvas, (3, 1250, 305, 287). No member is left out. 34% of the first array and 33% of the
second is fill (78% and 61% at most in a member). Plane 0 of the first array is
`r04c04f05_n006000196555_c0.tiff` (171x136), planes 5 to 9 are `r04c04f05_n006001196519_c0.tiff` (171x148).

All 6065 + 1250 planes of both raws and both labels were read through the snippet (the real loader and the
harness `io`) and compared with a separate decoding of each member (`tifffile`'s whole-series read of the
member's bytes, placed on the canvas there): every raw plane is the member's channel at the stated place and 113
elsewhere, every label plane the member's channel 3 there and 0 elsewhere; a random 100x100 box of one channel
and plane of each member, read as the harness reads a patch, is equal too. The members' bytes pass the archive's
CRC32s. Smoke of the example in an empty workspace fetched 769,550,779 bytes (the archive, once for the four
arrays). `harness crop --n 4` made 4 of 4 crops (9 draws rejected for overlap, none for content), all from the
second array, the mask outlining the nucleus in each overlay. The example binding's `snippets_commit` is the
commit before this snippet's own (a binding can't name the commit that adds it); a binding written by the worker
names a commit that contains the snippet.
