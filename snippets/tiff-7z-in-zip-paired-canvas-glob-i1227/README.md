# tiff-7z-in-zip-paired-canvas-glob-i1227

Reads the **grey single-page TIFFs** that are members of a **7z archive which is itself a member of a zip**, chosen
by a glob, as one array: one TIFF per z plane (`zyx`). A raw and its label are **paired by member name**, and the
members may **differ in height and width**. It was written for a Zenodo snapshot of a GitHub release: one zip that
holds four 7z archives, each with an `image/` and a `mask/` folder of TIFFs of the same names.

The catalog's other 7z readers take the plain url of a 7z file and refuse `<zip url>::<member>`;
`tiff-nested-zip-member-krokicki-241` reads a zip in a zip. The container code (7z header, folders, LZMA) and the
canvas are `tiff-7z-canvas-glob-krokicki-122`'s, copied; the address, the pairing by name, the one-page layout and
the keeping of several archives are new.

**This snippet adds pixels the files do not hold** when the members of an array differ in size. An array has one
shape, so every plane is then a canvas of `params.canvas` (height, width). A member's pixels sit unchanged in the
centre of its plane; the rest of the plane is `params.fill` (0 unless given). Nothing is cropped or resampled.
Members of one size need no canvas and get none.

## What it reads

- **URL.** `urls` is one url, `<zip url>::<the 7z member's full name>`. The harness takes the archive out of the
  zip (`io.fetch`: a stored member by range requests, a deflated one inflated and CRC-checked). The plain url of
  a 7z file is taken the same way. A url that names a TIFF (`...::a.7z::x.tif`), a glob in the url, or several
  urls are refused: an array reads one archive, and its TIFFs are named by `members`. A 7z member the zip does
  not hold raises with the zip's file names.
- **The 7z container** is parsed here over the standard library's `lzma` (no `py7zr`): signature header, header
  (plain or packed), folders, the streams in each folder with sizes and CRC32s, file names. A folder is unpacked
  when it has one coder, **Copy, LZMA or LZMA2**; a wanted member in any other folder (BCJ or Delta filter
  chains, PPMd, BZip2, Deflate, AES) raises at open with the codec ids. Every member read is checked against the
  archive's CRC32.
- **Members.** Each must be a TIFF or BigTIFF (read with `tifffile`, told by its bytes, not its name) of **one
  grey page** (Y, X): either byte order, with or without ImageJ metadata, any page compression `tifffile` and
  `imagecodecs` decode. A stack, a colour page or a file of several images raises at open and says what the file
  holds. All members of an array have one dtype; a glob that matches several raises and counts each.
- **Pairing.** With `pairs`, a member is paired with the member of the other glob in which the wildcards (`*`,
  `?`, `[...]`) stand for the same text: under `*/image/*.tif` and `*/mask/*.tif`, `950 Pa/image/img (1).tif`
  stands for (`950 Pa`, `img (1)`) and so does `950 Pa/mask/img (1).tif`. Open fails and names the members when
  one of either glob has no counterpart (a file missing on one side, or one whose path is written another way,
  which then matches neither glob as its counterpart does), when a member matches both globs, when the globs
  have different numbers of wildcards, or when the two images of a pair differ in height or width. So a raw and
  a label that exchange `members` and `pairs` and share `canvas`, `skip_larger` and `skip_fitting` have the same
  planes at the same places, by name and not by position.
- **Layout.** `zyx`, `z` there for one plane too. The planes are the pairs (without `pairs`: the matches) **in
  the order of the text the wildcards stand for, compared as text**: `img (1)`, `img (10)`, `img (100)`,
  `img (11)`. z is a stack of independent images, not a depth and not time.
- **Values** are the stored samples, in native byte order; label values are not thresholded or renumbered.
  dtype as stored. `access` is `plane`: a read decodes the one page of each plane it meets.
  **Voxel size `None`**: nothing in the files is read as one (in the example the images carry no resolution,
  and the masks' ImageJ header says 1 pixel per micron, which is ImageJ's default and not the paper's 250 nm).

## Choosing params

Every choice can be made from this snippet's own errors, which `harness smoke` shows; `harness list <zip url>`
shows the 7z members of the zip for the url.

- `members`: bind without it (or with a glob that matches nothing) and the error lists what the 7z archive
  holds: the number of members of each extension in each folder, with one name of each
  (`54 .tif in '950 Pa/image/' (e.g. '950 Pa/image/img (1).tif'); 54 .tif in '950 Pa/mask/' (...)`). `*` also
  crosses `/`. One member's full name gives that member alone.
- `pairs`: on a raw that has a label, the label's `members`; on the label, the raw's. The two globs are the same
  but for the fixed text that tells the two kinds apart (`image` and `mask` here). The error for members without
  a counterpart names them (the first 8 of each side) and lists the archive again, so the globs can be narrowed
  to the members that have one. Leave it out for an array that has no counterpart.
- `canvas`: bind without it; when the members differ in size the error states them, every size with its number
  of members: `the 198 members are 370 to 848 pixels high and 329 to 848 wide (height x width, 4 sizes: 63 of
  370x329, 30 of 435x454, 79 of 618x545, 26 of 848x848; 93 fit 512x512, 198 fit 1024x1024)`. The largest height
  and width hold every member. Where the sizes are far apart, bind size classes instead, so that a plane is not
  mostly fill: one array per class, each with the class's largest height and width as `canvas`, `skip_larger:
  true` on all but the largest, and `skip_fitting` naming the canvas of the class below on all but the smallest.
  A class of one size adds no pixel. A canvas smaller than a member raises with the same statement.
- `skip_larger`, `skip_fitting`: as above; give the label its raw's values.
- `fill`: 0 unless the images have a background level of another value, which the plane then continues (a
  detector offset: no pixel near 0). Leave it 0 for a label.

## What the fill means

- The fill is not data. An image may hold the fill value too, so it cannot be told from data by its value; a
  member's extent on its plane follows from its height and width only (rows `(H - h) // 2` to `+ h`, columns
  `(W - w) // 2` to `+ w`).
- Position on the canvas says nothing about where the member lay in the sample.

## Cost

- **The whole archive, then one unpacking per job.** A 7z folder is one compressed stream that can only be
  unpacked from its first byte, and a solid archive is one folder, so nothing can be read by range. `open_array`
  stages the archive with `io.fetch` (once per job) and unpacks its folders up to the last member the two globs
  match, reading every chosen member's TIFF header and, with `pairs`, its counterpart's: sizes and dtype are
  known at open, and no voxel data is decoded.
- **The arrays of a job share it.** The members arrays have asked for are kept as stored (the TIFF files) in
  one store per archive, so a second array of the same archive, and every read, comes from memory. The stores of
  all the archives a job has open hold 1 GiB together; beyond that the members of the other archives go first,
  and a member that was dropped starts its folder again.
- The example: 40 MB fetched (the four archives), 356 MB unpacked and held, about 3 s to unpack them and read
  the 1638 headers for its 20 arrays, 1 s to read every plane of all of them.

## Known limits

- One archive per array, in one file: no multi-volume archives (`.7z.001`), no archive whose header keeps its
  folders or names in an external stream, no encrypted header. liblzma takes LZMA streams with `lc + lp <= 4`
  only (7-Zip's own settings are within that).
- The whole archive is fetched before anything is read, so the job's byte cap must cover it; memory holds up to
  1 GiB of members as stored.
- One grey page per member. Stacks, colour pages, time series and files of several images are refused; a number
  in a name is not read, so the planes are in text order, not numeric order.
- Members are matched by their names as the 7z header writes them. A path written with `\` is another name than
  the same path with `/`: such a member is not chosen by a glob with `/`, and with `pairs` its counterpart is
  then reported as alone (checked on a synthetic archive; the example has no such name).
- A set in a glob lists characters and ranges from a lower to a higher one (`[0-9]`, `[!a-c]`); a reversed range
  (`[z-a]`), which fnmatch reads as a set that matches nothing, is refused.
- An unpaired member is an error, not left out: there is no param to drop it, only narrower globs.
- One fill value per array. The size classes are rectangles the binding gives; members no array holds are in
  none.
- A crop holds one plane (the harness samples a plane per crop), and the harness draws a volume in proportion to
  its crop positions, so planes no larger than the crop are drawn least.
- Beside the example, checked on synthetic archives: Copy, LZMA and LZMA2 folders, several folders, a packed
  header, directory entries, members in shuffled archive order, big-endian, ImageJ and LZW pages, size classes
  with a fill, one member alone, a plain 7z url, members dropped from the store and unpacked again, and the
  refusals (no or unmatched glob, unequal wildcards, a member in both globs, a member without counterpart, a
  backslash path, a pair of two sizes, a stack, an RGB page, two dtypes, not a TIFF, a failed CRC, not a 7z, a
  missing zip member, urls of the wrong form). The glob's translation was compared with `fnmatch` on 3015 globs
  against 3012 names.

## Example

`examples/zenodo-21267607-bmgd-mammary-organoid-dapi-nuclei.yaml`: Zenodo 21267607,
`Breast-Mammary-Gland-Dataset-BMGD-v1.0.zip` (40,456,267 bytes), whose folder
`zt089-Breast-Mammary-Gland-Dataset-BMGD-bcb15ec/` holds `250 Pa.7z`, `950 Pa.7z`, `1200 Pa.7z`, `1800 Pa.7z`
(stored in the zip, not deflated) and a README. DAPI-stained nuclei of mammary epithelial colonies grown at four
stiffnesses, with manual binary masks.

Measured on all 1638 members (the record describes one pair of `950 Pa.7z`):

- each archive is one solid LZMA folder (8 MiB dictionary), its header packed: `<N> Pa/image/<name>.tif` and
  `<N> Pa/mask/<name>.tif`, 453, 54, 114 and 198 of each, and three directory entries. Every image has a mask of
  the same name and the same height and width. **No name holds a backslash**: the stray backslash path the
  record notes for `1800 Pa.7z` is not in the header as parsed here (198 names under `1800 Pa/image/`, 198 under
  `1800 Pa/mask/`, the directories `1800 Pa`, `1800 Pa/image`, `1800 Pa/mask`);
- images: one uncompressed `uint16` page, little-endian plain TIFFs but for 10 big-endian ImageJ ones; values 0
  to 4095 except in three images of `250 Pa.7z` (up to 6864), so the data is not 12-bit throughout; the median
  of an image's outermost rows and columns is 0 to 4. No resolution tags;
- masks: one uncompressed `uint8` page, big-endian ImageJ TIFFs (18 little-endian plain ones in `1200 Pa.7z`),
  exactly the values 0 and 255 in every one, so no mask is empty;
- sizes (height x width, number of images): `250 Pa` 258x270 39, 266x270 50, 266x283 24, 267x279 25, 282x329 30,
  293x241 20, 294x297 18, 295x303 26, 300x293 38, 328x338 31, 338x356 41, 341x328 36, 341x388 42, 345x382 33;
  `950 Pa` 189x200 28, 220x231 26; `1200 Pa` 336x303 35, 342x361 40, 355x329 33, 428x416 6; `1800 Pa` 370x329
  63, 435x454 30, 618x545 79, 848x848 26.

Bound as ten raws (`members: "*/image/*.tif"`, `pairs: "*/mask/*.tif"`) and ten labels (the two exchanged,
binary), in size classes that hold every image once:

| archive | canvas | skip | planes | fill, mean / most in a plane |
|---|---|---|---|---|
| `250 Pa.7z` | 300x303 | `skip_larger` | 240 | 14.6% / 23.4% |
| `250 Pa.7z` | 345x388 | `skip_fitting: [300, 303]` | 213 | 12.0% / 30.7% |
| `950 Pa.7z` | 189x200 | `skip_larger` | 28 | none |
| `950 Pa.7z` | 220x231 | `skip_fitting: [189, 200]` | 26 | none |
| `1200 Pa.7z` | 355x361 | `skip_larger` | 108 | 10.7% / 20.6% |
| `1200 Pa.7z` | 428x416 | `skip_fitting: [355, 361]` | 6 | none |
| `1800 Pa.7z` | 370x329 | `skip_larger` | 63 | none |
| `1800 Pa.7z` | 435x454 | `skip_larger`, `skip_fitting: [370, 329]` | 30 | none |
| `1800 Pa.7z` | 618x545 | `skip_larger`, `skip_fitting: [435, 454]` | 79 | none |
| `1800 Pa.7z` | 848x848 | `skip_fitting: [618, 545]` | 26 | none |

`fill` stays 0: it continues the images' background and is the masks'.

All 819 planes of the raws and all 819 of the labels were read through the snippet (the real loader and the
harness `io`) and compared with a separate decoding: the archives taken out of a copy of the zip with `zipfile`,
each member decoded whole with `tifffile.imread` and placed on the canvas there, a label plane taken from the
mask whose name is its raw plane's. Every plane is equal, as is a random 100x100 box of each read as the harness
reads a patch, and each of the 819 images is in exactly one array. The members' bytes pass the archives' CRC32s.
Smoke of the example in an empty workspace fetched 41,067,404 bytes. `harness crop --n 4` made 4 of 4 crops (1 draw
rejected for overlap, none for content), all from the 618x545 array of `1800 Pa.7z`, the mask outlining the
nuclei in each overlay. The example binding's `snippets_commit` is
the commit before this snippet's own (a binding can't name the commit that adds it); a binding written by the
worker names a commit that contains the snippet.
