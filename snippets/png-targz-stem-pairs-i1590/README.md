# png-targz-stem-pairs-i1590

Reads PNG tiles and their masks that are kept as **two members per tile of one gzip-compressed tar archive**
(`.tar.gz`), told apart by the ending of their names:

```
CD45RB_Leukocyte/CD45RB_Leukocyte_135_073728_050176_HE.png      the tile   (stem + _HE.png)
CD45RB_Leukocyte/CD45RB_Leukocyte_135_073728_050176_mask.png    its mask   (stem + _mask.png)
```

where the archive stores the members in an order that has nothing to do with their names (a tile's two members
lie far apart, either one first) and is far larger than a job may fetch (SegPath: 48 GB, 99,220 members). A
tar.gz has no index and cannot be read by range, so nothing but the start of such an archive is in reach.

The reader **scans the start of the archive once**, as far as the binding says, **pairs the members by stem**
(the name without its suffix) and **keeps only the stems that have both members in the scanned part**. Those
complete stems, sorted, are the z planes. A member whose partner lies further in is left out, whichever of the
two it is, so a raw and a label bound to the same archive with the same scan hold the same tiles in the same
order.

It differs from `image-targz-glob` (takes the first N members of each kind, which are different tiles, and
cannot drop an unpaired one) and from `png-targz-size-pairs-glob-krokicki-266` (pairs two archives by whole file
name, and scans on for names that never come).

## Binding

One url per array, the archive's plain url, and the same url and scan on the raw and on its label:

```yaml
raw:
  - snippet: png-targz-stem-pairs-i1590
    urls: ["https://zenodo.org/api/records/7412739/files/CD45RB_Leukocyte.tar.gz/content"]
    params: {suffix: "_HE.png", pair_suffix: "_mask.png", scan_members: 200, alpha: drop}
labels:
  - snippet: png-targz-stem-pairs-i1590
    urls: ["https://zenodo.org/api/records/7412739/files/CD45RB_Leukocyte.tar.gz/content"]
    params: {suffix: "_mask.png", pair_suffix: "_HE.png", scan_members: 200}
    pairs_with: 0
```

## Params, and how each is chosen

- **`suffix`** (needed): the ending of this array's member names. **`pair_suffix`** (needed): the ending of the
  other array's, i.e. that array's `suffix`. A member's stem is its full name, folders included, without the
  suffix, so the two members of a tile lie in one folder. A name that ends in both suffixes (`a_mask.png` with
  `.png` and `_mask.png`) belongs to the longer one, so `a.png` pairs with `a_mask.png`. Files that end in
  neither are passed over.
  *Chosen from* the record's file names (`technical.arrays[].path_pattern`, `layout.tree`), or from this
  snippet's own error: opened without them (with a scan bound), or with a suffix no file has, it lists the
  endings of the scanned names with their numbers, e.g. `'_HE.png' (53), '_mask.png' (43)`, and three names.
- **`scan_members`**, **`scan_bytes`** (one is needed; with both the scan ends at whichever comes first):
  - `scan_members: N` reads the archive's first N files (regular files in archive order; folders do not count)
    and stops at the N-th file's header.
  - `scan_bytes: B` inflates the archive's first B compressed bytes and takes the files that lie whole in what
    they inflate to. B is what the scan fetches, rounded up to `io`'s 1 MiB block; a B of the archive's size or
    more scans the archive whole.

  *Chosen from* the job's byte cap: the scan costs every compressed byte up to its end, on every job, and both
  arrays share those bytes through `io`'s block cache. Opened without either, the snippet states the archive's
  size. Every error after a scan says how many files it read in how many compressed bytes, how many end in each
  suffix and how many stems are complete, so a scan that finds too few is widened from its own report.
  Give the raw and its label the same values: each array scans for itself, and with different scans their
  planes are different tiles. The harness compares only the number of planes.
- **`alpha`** (optional, for members with an alpha sample): `drop` leaves the alpha sample out, so an RGB with
  alpha tile is 3 `c` planes. It raises at `read`, naming the tile, where a pixel's alpha is not the largest
  value (255 for 8 bit), with the number of such pixels, their values and the rows and columns they lie in.
  `ignore` leaves alpha out whatever it holds; give it only after reading that error. Without the param the
  samples are read as stored and alpha is the last `c` plane. On members without alpha it raises at open and
  says what they are.
  *Chosen from* what the tiles' alpha holds: the snippet's error above says so for each tile it reads. In the
  SegPath tiles measured alpha is 255 on every pixel, and a crop of that plane holds nothing.

## What the array is

- **Planes.** z index k is the k-th complete stem in sorted order (`str` order of the stem). The planes are
  separate tiles, not sections of a volume. The array always has a z axis, also with one stem. The opened
  array carries the stems as `stems`.
- **Axes.** A grey member is `zyx`; a member with samples is `zcyx`, `c` in the file's sample order (R, G, B,
  alpha; grey, alpha). With `alpha`, RGB with alpha is `zcyx` with 3 samples and grey with alpha is `zyx`.
- **Values** are the decoder's (`imagecodecs`), unchanged: a mask returns its stored values (SegPath: 0
  background, 1 leukocyte). **dtype** `uint8` or `uint16`, the file's bit depth.
- **Voxel size:** `None`. The SegPath PNGs hold IHDR, IDAT and IEND chunks only; the pixel size is the
  record's.
- **Access.** `plane`: one member is one z plane, and any region of it costs the whole member. The last decoded
  member is kept, so the `c` planes of one tile are decoded once.

## What open checks

The scan reads each file's tar header and, for the files that end in one of the two suffixes, the first 33
bytes (PNG signature and IHDR): no pixels. Over the complete stems it then requires, and says in the error what
it found instead:

- every member of both suffixes starts as a PNG file;
- this array's members have one size, bit depth and colour type (the kinds are listed with their numbers and an
  example name);
- they are 8 or 16 bit and not palette: the decoder would replace palette indices by colours and rescale 1, 2
  and 4 bit values to 0..255, so stored ids would be lost;
- a stem's two members have the same height and width, so label and raw are on one grid.

`read` checks the member it inflates against the header the scan saw.

## Cost

- **Bytes.** The scan fetches the archive's compressed bytes from the first to the scan's end through
  `io.open`: 1 MiB first, then 2, 4, ... up to 32 MiB at a time (four range requests side by side). The archive
  is never fetched whole, unless the server has no Range or Content-Length (`NeedsFetch`), where `io.fetch`
  stages it. Reading a plane re-enters the gzip stream at the 1 MiB step its member starts in, from the block
  cache: no network after the scan, except for a last member that reaches past a `scan_members` scan's end.
- **Memory.** During the scan, a copy of the inflater's state (about 40 kB) for each 1 MiB step in which one of
  this array's members starts; afterwards only those of the complete stems. A scan of 5 GB of 2 MB tiles holds
  about 100 MB for a moment.
- **Time.** Inflating is quick (PNG data is stored nearly as is: 100 MiB in 0.3 s); the transfer is the cost.

### SegPath CD45RB (`zenodo-7412739`), measured

All 531 files of the first 504 MB are 984x984: 261 `_HE.png` (RGB with alpha, 8 bit, 1.3 to 2.2 MB each) and
270 `_mask.png` (grey, 8 bit, 1 to 34 kB), about 1 MB of archive per file.

| scanned | compressed bytes | complete stems |
|---|---|---|
| 100 files | 109 MB | 0 |
| 150 files | 137 MB | 1 (`135_073728_050176`) |
| 200 files | 194 MB | 2 (and `172_125952_010240`, mask before tile) |
| 531 files | 504 MB | 2 |

The order looks random, and then a scan of N of the archive's 99,220 files completes about N² / 198,440 stems:
some 5 in 1 GB, 20 in 2 GB, 80 in 4 GB (an estimate, not measured beyond 504 MB). Under a 5 GB cap this archive
yields on the order of a hundred of its 49,610 tiles; the rest is out of reach of any reader of a tar.gz.
Zenodo answered most range requests here with 429 and a wait, which `io` waits out: 200 MiB took between 160 and
300 s.

## Known limits

- Only the start of the archive is in reach, and the tiles it yields are those whose two members happen to lie
  there: not a chosen sample, and few for a random order (above).
- The stem is the name without the suffix, folders included: tiles in one folder and masks in another, or in
  another archive, are not paired by this snippet.
- Each array scans the archive itself. A raw and a label share the bytes through `io`'s cache, and each
  inflates them again.
- The snippet cannot see the other array's params. It checks that every plane's partner member exists in its
  own scan and has its size; the same scan on both arrays is the binding's to keep.
- Of two members with one name the later one counts, as when the archive is unpacked.
- A palette PNG, or one of 1, 2 or 4 bits, raises at open. Members of differing size or kind are not one
  array and raise at open; there is no param to choose one size.
- A crop holds one `c` plane (the harness samples a plane per crop), so a colour tile yields single-sample
  crops.
- Each member is read whole into memory: tiles, not large images.
- Only `.tar.gz`; a plain `.tar`, `.tar.bz2` or `.tar.xz` is not read. One archive per array.

## Example

`examples/zenodo-7412739-segpath-cd45rb-he.yaml`: SegPath anti-CD45RB (leukocytes), H&E tiles of human tumour
tissue microarrays with masks from immunofluorescence, in `CD45RB_Leukocyte.tar.gz` (48,038,556,007 bytes). The
binding scans the first 200 files and reads the two tiles complete there, `135_073728_050176` and
`172_125952_010240`, as raw `zcyx` (2, 3, 984, 984) `uint8` (alpha dropped) and label `zyx` (2, 984, 984)
`uint8` with values 0 and 1. Both planes of both arrays are identical to the members decoded apart from the
archive; under a tile's own mask the H&E is darker than outside it (mean 148 against 199, and 127 against 174),
and under the other tile's mask it is not (199, 163). The example binding's `snippets_commit` is the commit
before this snippet's own (a binding can't name the commit that adds it); a binding written by the worker names
a commit that contains the snippet.
