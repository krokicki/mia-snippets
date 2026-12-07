# tiff-tarbz2-glob-krokicki-22

Reads a set of single-page TIFF files that are members of bzip2-compressed tar archives (`.tar.bz2`) and
presents it as one array: one member per z plane, in the order of a key taken from each member's name, or no z
axis for a single member. It is what `image-targz-palette-glob` is for PNG/JPEG in tar.gz, for TIFF in
tar.bz2; the catalog's other tar readers inflate gzip only.

- **URLs.** Each URL is the plain URL of one tar.bz2 archive, with no `::` (`io` and the harness read `::` as
  a zip member; `harness list` does not list a tar). Several URLs are several archives of one array.
- **`members`** (optional): a glob over the tar member names (`fnmatch` syntax: `*`, `?`, `[...]`,
  case-sensitive; `*` also crosses `/`), applied to every URL. Default: every regular member whose name ends in
  `.tif` or `.tiff`, macOS `._` files left out. **How to choose it:** bind without it, or with any glob. When
  nothing matches, the error lists the archive's regular members by folder (count and first six names of
  each); when the chosen members have several shapes, the error lists each shape with its count and an example
  name. Neither needs another tool.
- **`key`** (optional): a regular expression (Python `re`, searched in the whole member name). A member's key is
  what the expression's one group matches, or the whole match without a group. Default: the whole member name.
  The members of one URL are ordered by key, runs of digits compared as numbers (`BMMC_2` before `BMMC_10`),
  ties by the key's text; the URLs are concatenated in binding order. A chosen member that the expression does
  not match raises, and so does a key that two members share. **How to choose it:** write, for a raw and its
  label, two expressions that capture the part the two names share: `([^/]+)\.tif$` for `data/BMMC_7.tif` and
  `([^/]+)\.tif_segmentation\.tifnor?malized\.tif$` for `masks/BMMC_7.tif_segmentation.tifnomalized.tif` both
  give `BMMC_7`. Archive order is not used: the archives of the example store their members in different
  orders.
- **`pair_urls`, `pair_members`, `pair_key`** (optional, on a label): the `urls`, `members` and `key` of the
  array it pairs with. `open_array` then takes that array's keys from those archives, as that array takes them
  itself (no TIFF is opened), and raises unless they equal this array's keys plane for plane, naming the keys
  found on one side only and the first plane that differs. Without them the pairing rests on the binding's
  `reasons`, since the harness compares shapes only. Cost: one more pass over the paired archives at open
  (2.7 s for the example's 34 MB), no network when the paired array staged them.
- **Files.** Every chosen member must be a TIFF of exactly one page, and all must have one shape and dtype;
  this is checked at open on every member's header, so a member that differs is found before any read.
  Compression is whatever tifffile and imagecodecs decode.
- **Axes.** A grey or palette page is `zyx`; a page with samples (RGB) is `zcyx`, `c` in the file's sample
  order. With one member the `z` axis is dropped (`yx`, `cyx`).
- **Values** are the stored samples, unchanged, in the file's dtype (native byte order). A min-is-white page
  (photometric 0) is not inverted. Label values are not renumbered (see the example: 85/170/255).
- **Palette TIFFs** (photometric 3). When the colour map is a linear grey ramp from black (entry *i* is the
  grey *i* times a constant, the same in red, green and blue), the stored index is the pixel's grey value and
  is returned, never RGB: this is how Gatan Digital Micrograph exports the example's images (entry *i* =
  255 *i*). Any other colour map raises, quoting the map's first entries, unless **`palette: index`** says the
  indices themselves are wanted (the ids of an indexed mask).
- **Reaching the members.** A tar.bz2 has no index of members and no byte range of one, and a glob needs every
  name, so each URL is staged whole with `io.fetch` (counted against the job's cap once, then in the dataset
  cache). bzip2 is a row of blocks that inflate independently, about 900 kB of the tar each, starting at any
  bit. `open_array` finds the block marks, inflates every block once in file order to list the tar and read
  each chosen member's TIFF header, and keeps each block's place in the inflated tar. `read` then reads the
  TIFF strips that hold the rows asked for and inflates only the blocks they lie in (one or two for a
  256-row crop of the example), each as a one-block bzip2 stream whose CRC `bz2` checks. No pixel data is
  decoded at open.
- **Access.** `plane`. **Voxel size:** `None`, always. The example's files state 72 dpi and uncalibrated
  Digital Micrograph scale tags; OME or ImageJ calibration, if a file had it, is not read.

## Known limits

- Bytes: every archive is fetched whole, even for one member (the example's largest is 108 MB).
- Time: open costs one inflation of each archive, about 12 MB of compressed bytes per second (2.7 s for the
  example's 34 MB raw archive, 9 s for the 108 MB one) at every `open_array`, as nothing is written beside
  `io`'s staging. After it, a 256x256 crop took 50 ms and all 43 planes of the example, whole, 2.2 s.
- Memory: the last four inflated blocks, every chosen member's TIFF tags, and one decoded row range.
- A read decodes whole strips: a file written as one strip (ImageJ) is decoded whole for any row. A tiled
  page, and a page whose samples are stored as separate planes, is decoded whole.
- Refused at open, naming the member: a member that is not a TIFF, a TIFF of several pages (stacks,
  pyramids), members of several shapes or dtypes, a volumetric page. One array per shape: the `Fused_*` images
  below each need their own raw and label.
- A block mark is 48 bits and can occur by chance inside a block's data (about once in 10^5 archives of
  100 MB); a block that does not inflate up to a mark is tried up to the next three, and its CRC decides.
- Only bzip2: a `.tar`, `.tar.gz` or `.tar.xz` is refused by its first bytes. Sparse tar members are skipped.
- One open file handle per archive is held for the array's lifetime.

## Example

`examples/lmb-freiburg-tem-immune-cell-segmentation.yaml`: TEM images of immune cells with three-class masks
(LMB Freiburg), six cell types, each a `*data.tar.bz2` and a `*masks.tar.bz2`. The binding reads the BMMC
pair, the record's sample: 43 images `data/BMMC_<n>.tif` (palette TIFF with the grey ramp, uncompressed,
strips of 8 rows; `zyx` 43 x 1024 x 1024 `uint8`, values 0..255) and their 43 masks
`masks/BMMC_<n>.tif_segmentation.tifnomalized.tif` (PackBits; the values 85, 170 and 255 only). Every plane of
both arrays, and 40 random 256x256 crops of each, were compared with `tifffile.imread` of the same member
inflated by `bz2`: equal. Smoke fetched 34,622,091 bytes (both archives) in 9 s; `harness crop --n 4` wrote
four crops whose mask outlines lie on the cells' membranes.

No mask value is 0, and the record does not say which of 85, 170 and 255 is background, cytoplasm or nucleus.
The harness takes nonzero as annotated, so every pixel of every crop counts as labelled. The snippet returns
the values as stored; which value is background, and whether the ids should be renumbered, is for the
binding's reviewer.

The other five cell types were opened and compared the same way (all 12 archives, 511 MB), with the same two
`key` expressions (`nor?malized` covers PrHu's spelling). In each, the keys of images and masks are equal:

| raw archive, `members` | label archive, `members` | planes |
|---|---|---|
| `Jurkat_data`, `data/*.tif` | `Jurkat_masks`, `masks/*.tif` | 135 |
| `PrMo_data`, `data/*.tif` | `PrMo_masks`, `masks/*.tif` | 124 |
| `PrHudata`, `PrHu_data/*.tif` | `PrHumasks`, `masks/*.tif` (`...tifnormalized.tif`) | 122 |
| `J558Ldata`, `J558Ldata/J558L_*.tif` | `J558Lmasks`, `J558Lmasks/J558L_*.tif` | 109 |
| `HuBlastdata`, `HuBlastdata/*.tif` | `HuBlastmasks`, `HuBlastmasks/*.tif` | 108 |

All of these are 1024 x 1024 `uint8` palette TIFFs with the grey ramp. `J558Ldata` holds six more images,
`J558Ldata/Fused_*.tif`: stitched in ImageJ, greyscale, each of its own shape (799 x 1109 to 1446 x 1180), with
masks of the same shapes in `J558Lmasks/Fused_*`. They are not part of the stack of 109; each binds as its
own `yx` raw and label by its full member name.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
