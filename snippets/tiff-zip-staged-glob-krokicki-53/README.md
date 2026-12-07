# tiff-zip-staged-glob-krokicki-53

Reads a set of single-page TIFF files that are members of zips on a server that ignores `Range`, and presents
it as one array: one member per z plane, in the order of a key taken from each member's name, or no z axis for
a single member. Grey pages are returned as stored (`zyx`: instance-id masks, grey images); pages with samples
(RGB) get a `c` axis (`zcyx`), all samples or the ones a param chooses.

It exists because of the transport. Every other zip snippet reaches a member through `io.open`, `io.fetch`,
`io.list` or `io.expand` of `<zip>::<member>`, which read the zip's directory and the member by byte range.
RODARE (rodare.hzdr.de) answers a ranged request with status 200 and the whole file, so all four raise
`NeedsFetch: ... server ignored Range (status 200); io.fetch can get a whole file, but not a zip member`, and
`harness list` fails the same way. `io.fetch(<zip url>)` of the zip itself works. This snippet stages each zip
whole that way, once per job, and does the rest on the local file: it lists the members, expands the globs and
inflates the members it is asked for. `tiff-zip-staged-instance-masks` stages a zip the same way but reads one
grey member, or merges one-object masks; it refuses an RGB member and does not stack.

- **URLs.** Each URL is `<zip url>::<member or glob>`: a member's full name, or a glob over the member names
  (`fnmatch` syntax: `*`, `?`, `[...]`, case-sensitive; `*` also crosses `/`), e.g.
  `https://.../HeLaCytoNuc_test.zip::images/*.tif`. The harness does not expand these globs (it cannot list
  the zip); the snippet does, against the staged zip. Several URLs may name several globs of one zip, or
  several zips. A glob leaves out macOS sidecars (`__MACOSX/...`, `._name`). **How to choose them:** bind any
  glob. When a URL matches nothing, the error lists the zip's file members by folder (count and first six
  names of each), so the folders and the naming are read from it; `harness list` is not needed, and does not
  work on such a server.
- **Order.** The members of one zip are ordered by key, runs of digits compared as numbers (`9.tif` before
  `10.tif`), ties by the key's text; the zips are concatenated in the order the URLs first name them. The
  zip's own order is not used.
- **`key`** (optional): a regular expression (Python `re`, searched in the whole member name). A member's key is
  what the expression's one group matches, or the whole match without a group. Default: the member's file name
  without its folders, which is the same for `images/2547.tif` and `nuclei_masks/2547.tif`. A chosen member
  that the expression gives no key raises, and so does a key that two members of one zip share. **How to
  choose it:** leave it out when a raw and its label have the same file name in different folders. When the
  names differ, write for each array an expression that captures the part they share: `([^/]+)\.tif$` for
  `images/a7.tif` and `([^/]+)_mask\.tif$` for `masks/a7_mask.tif` both give `a7`.
- **`pair_urls`, `pair_key`** (optional, on a label): the `urls` and `key` of the array it pairs with.
  `open_array` then takes that array's keys from those zips, as that array takes them itself (no TIFF is
  opened), and raises unless they equal this array's keys plane for plane, naming the keys found on one side
  only and the first plane that differs. Without them the pairing rests on the binding's `reasons`, since the
  harness compares shapes only: two folders with equally many files of other names would pair silently. Cost:
  no bytes when the paired array's zips are the same or already staged.
- **`channels`** (optional, RGB members): the 0-based samples that become the `c` axis, in the order given,
  e.g. `[0, 2]`. **`channel`** (optional, exclusive with it): the one sample to present, without a `c` axis.
  Without either, `c` holds every sample in file order (0, 1, 2 = red, green, blue for RGB). **How to choose
  them:** from what the record says the samples are. An index the files do not have raises, the error giving
  their layout (`uint8 cyx (3, 520, 696) (RGB)`) and sample indices; either param on grey members raises and
  says so.
- **Files.** Every chosen member must be a TIFF of exactly one page (grey, or with samples stored contiguous
  or as separate planes), and all members of an array must have one shape, dtype and photometric
  interpretation. This is checked at open on every member's TIFF header, so a member that differs is found
  before any read; the error lists each layout with its count and an example member, which is how the globs of
  one array per layout are chosen. Compression is whatever tifffile and imagecodecs decode.
- **Axes.** Grey pages: `zyx`; pages with samples: `zcyx`; with `channel`: `zyx`. With one member the `z` axis
  is dropped (`yx`, `cyx`). z is the order of the files, not a depth.
- **Values** are the stored samples, unchanged, in the file's dtype (native byte order). A min-is-white page
  is not inverted, and label values are not renumbered.
- **Access.** `plane`: a member is one plane. A read inflates that member from the local zip (zipfile checks
  its CRC-32) and decodes its page; the member decoded last is kept, so the channels of one image and the
  crops of one plane cost one decode. A deflated member cannot be read in part, so the region asked for is cut
  from the decoded page.
- **Voxel size:** `None`, always. The example's files state resolution 1/1 with no unit. OME or ImageJ
  calibration, if a file had it, is not read.

## Known limits

- Bytes: every zip an array names is fetched whole, even for one member (the example's is 76 MB; the largest
  split zip of its record is 435 MB). `io.fetch` takes a file from a server without Range as one request.
- Time: open reads every chosen member's TIFF header, which inflates a deflated member up to its tag
  directory: 1.4 s for the example's 268 RGB members of 1 MB each, 0.2 s for its 268 masks, at every
  `open_array` (7 s for the 1873 RGB members of the train zip). After it, reading all 268 RGB planes whole
  took under 3 s.
- Memory: one decoded member, the zips' directories, and one open file handle per zip for the array's
  lifetime.
- Refused at open, naming the member: a member that is not a TIFF, a TIFF of several pages or series (stacks,
  ImageJ hyperstacks, pyramids), a palette (indexed-colour) TIFF, members of several layouts. One array per
  layout.
- Zips only, and not nested ones. A zip that needs a password, or a compression `zipfile` does not have,
  raises at open.
- A corrupted member is found when it is read (CRC-32), not at open.

## Example

`examples/rodare-3001-helacytonuc-nuclei-cytoplasm.yaml`: HeLaCytoNuc (RODARE record 3001), widefield images
of fixed HeLa cells with manual instance masks of nuclei and cytoplasm. The binding reads the record's sample
zip, `HeLaCytoNuc_test.zip` (76,153,291 bytes, 804 deflated members): `images/<n>.tif`, `nuclei_masks/<n>.tif`
and `cytoplasm_masks/<n>.tif` for the same 268 numbers n = 2408 ... 2675.

- Raw: uncompressed RGB `uint8` TIFFs of 520 x 696, one strip each. Sample 1 (green) is 0 in every pixel of
  all 268 images, so the binding sets `channels: [0, 2]`: `zcyx` (268, 2, 520, 696), `c` 0 = red (phalloidin),
  `c` 1 = blue (DAPI). Without `channels` the array is (268, 3, 520, 696).
- Labels: grey `uint8` TIFFs, `zyx` (268, 520, 696), 0 = background. In every mask the ids are 1 ... N without
  gaps, numbered per image. Three images (2495, 2497, 2608) have N = 255 in both folders, the most a `uint8`
  holds; whether they hold more objects than that, the files do not say (in the train and validation zips N
  is at most 107). The snippet returns the ids as stored.
- The record's sample, image 2547, is z 139: red 7 ... 242, blue 2 ... 252, 76 nuclei, 85 cytoplasm objects,
  as the record states.

Every plane of the three arrays, read whole and as a random 256 x 256 crop (per channel for the raw), was
compared with `tifffile.imread` of the same member taken from the zip by `zipfile`: equal. Smoke fetched
76,153,291 bytes in 9 s; `harness crop --n 4` wrote four crops whose nucleus outlines lie on the DAPI nuclei
and whose cytoplasm outlines enclose them.

The record's other zips were staged and compared plane for plane the same way, with the same params
(578,435,206 bytes more; a smoke of all four zips took 39 s, the downloads included). The file names are equal
across the folders of each, so every `pair_urls` check passes:

| zip | bytes | arrays | members each | n |
|---|---|---|---|---|
| `HeLaCytoNuc_train.zip` | 434,887,789 | `images/`, `nuclei_masks/`, `cytoplasm_masks/` | 1873 | 0 ... 1872 |
| `HeLaCytoNuc_validation.zip` | 139,881,304 | the same three | 535 | 1873 ... 2407 |
| `HeLaCytoNuc_test.zip` | 76,153,291 | the same three | 268 | 2408 ... 2675 |
| `HeLaCytoNuc_test_cellprofiler_masks.zip` | 3,666,113 | `nuclei_masks/`, `cytoplasm_masks/` | 268 | 2408 ... 2675 |

All 2676 images are RGB `uint8` 520 x 696 with an all-zero green sample, and all masks grey `uint8` of the same
grid. The CellProfiler masks are labels of the test images in another zip: they bind with the test zip's
`images/*.tif` as `pair_urls`. The example leaves the train and validation zips and the CellProfiler masks
out; each split binds as one more raw with its two labels. `HeLaCytoNuc_raw_images.zip` (8.6 GB) was not
opened.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
