# tiff-tar-glob-threshold-krokicki-523

Reads the uncompressed TIFF members of a plain, uncompressed tar archive (`.tar`) as one array: the files a glob
over their names matches, one per z plane. It is `png-jpeg-tar-glob-krokicki-171` for TIFFs, with two things
added: a region is read as the bytes of its rows, not as a whole member, and a label that is drawn as a picture
(white objects on black, anti-aliased edges, saved as RGB) is returned as a binary mask by a stated cut.

- **URL.** Exactly one per array: the tar's plain URL. The members are named by a param, not by
  `<url>::<glob>`, because `io` reads `::` as a zip member.
- **`read`** (needed by every array): what the array is.
  - `samples`: the samples as the TIFFs store them, for a raw image. A colour member is `zcyx`, `c` in the
    file's sample order (R, G, B, then any extra sample such as alpha); a grey member is `zyx`. dtype is the
    file's, `uint8` or `uint16`.
  - `mask`: a binary mask, `zyx`, `uint8`, 0 and 1, for a label image. A pixel is 1 where the mean of its
    colour samples is at least `threshold`, and 0 elsewhere (compared in whole numbers: R + G + B >= 3 x
    threshold). Extra samples (alpha) are left out of the mean. The samples themselves are never returned, so
    a grey value is never taken for an id.

  Without `read` open fails and names the two. A label bound with `samples` would hand the harness colour
  samples as ids; the param is there so that this is a stated choice and not a default.
- **Reaching the members.** A tar has no index. Its files lie one after another, each behind a 512-byte header
  that states its name and size (pax and GNU long-name headers included). `open_array` opens the tar with
  `io.open` and walks the headers, going from one to the next by the size field, to the `count`-th match or
  the tar's end. A file of 4 MiB or more is hopped over: its body is not fetched, and its header costs one
  request of 1 MiB (the block `io` reads). Behind a smaller file the walk reads on, 8 MiB in one request. The
  tar is never fetched whole, unless the server has no Range or Content-Length (`NeedsFetch`), where `io.fetch`
  stages it.
- **`members`** (needed): a glob over the full names of the tar's files (`fnmatch` syntax, case-sensitive: `*`,
  `?`, `[...]`; `*` also crosses `/`), e.g. `CRCN_NE_chromosomes_dataset/original_images/*.tif`. A leading `./`
  of a name or of the glob is dropped. A name without glob characters is one file, and the walk stops at it.
  Only regular files match, and never a `._<name>` file (macOS AppleDouble).
- **Choosing `members`, `count` and `start`: the listing.** Bind the tar's URL with `read` and no `members`.
  Open then fails, and its error lists the folders of the tar's first 256 files (or its first `count` files)
  from `start`, in the tar's order: each folder with its number of files, their extensions and the byte of its
  first file's header, e.g. `'CRCN_NE_chromosomes_dataset/original_images/' (74 files: 74 .tif; first header at
  byte 527881216)`. When the walk stopped before the tar's end the error says at which byte; `start: <that
  byte>` lists on from there. A glob that matches nothing, or fewer files than `count`, fails with the same
  list over the whole walk. `harness smoke` shows the error; nothing else is needed to choose the params.
- **`count`** (optional): how many files the glob is to match. The walk stops at the `count`-th match; fewer
  matches raise. Without it every header to the tar's end is read. A match further in is not seen, so `count`
  is the full number of a folder, as the listing states it.
- **`start`** (optional): the byte of the header the walk starts at: a folder's `first header at byte N`.
  Files before it are not seen and cost nothing. It must be the first header record of a member (a multiple of
  512 whose 512 bytes pass the tar header checksum); any other byte raises.
- **Plane order: `key`.** Without `key` the planes are sorted by full name. `key` is a regular expression
  searched in each matched name; the planes are then sorted by its groups (the whole match when it has none).
  Both sorts are natural: a run of digits counts as its number, so `2.tif` lies before `10.tif`, whatever
  order the tar stores them in. A name `key` does not match, or two files with one key, raise.
- **Pairing: `pair_members`, `pair_key`, `pair_start`** (on a label). They are the `members`, `key` and `start`
  of the raw the label pairs with, in the same tar. Open walks the tar once more, from `pair_start` to as many
  matches of `pair_members` as the label has members, and raises unless those files give, by `pair_key`,
  exactly the label's keys; the error names the files on either side that have no partner. Both arrays sort
  their keys the same way, so plane k of the label is then the file with the key of plane k of the raw. In a
  job that opened the raw before (smoke, crop and stage open every array) the second walk reads blocks `io`
  already holds and fetches nothing.
- **Files.** Classic TIFF, either byte order. At open the first image file directory of every matched member is
  read: it lies at the head of the file in the block the walk fetched for the member's tar header (a file that
  keeps its directory at its end costs one more block). It must describe an image in strips, uncompressed, 8 or
  16 bits a sample, unsigned, grey (photometric 0 or 1, values as stored) or RGB (2), samples stored pixel by
  pixel, orientation top-left. Anything else raises with the member's name and what its tags say: a compressed
  or tiled TIFF, a palette, separate sample planes, float samples or a BigTIFF needs another snippet. Members
  that are not all of one size and type fail at open, with each size, its number of files and one name, so the
  glob can be narrowed. In `mask` mode the members need one height, width and bit depth, and may differ in
  their number of samples (RGB beside RGB with alpha).
- **Page 0 only.** A member's first directory is the image. Further pages are not read and not counted; what an
  editor adds beside the pixels (XMP, IPTC, Photoshop's image resources and layer block, EXIF) lies in tags
  this snippet skips. The strips are found by their offsets, so a file longer than its pixels reads the same.
- **`threshold`** (needed with `read: mask`): an integer from 1 to the largest stored value (255). Left out, or
  out of that range (`threshold: 0`), open fails and counts the grey values (the mean of the colour samples,
  rounded down) of the first, the middle and the last plane, as shares of their pixels in the bins 0, 1..63,
  64..127, 128..191, 192..254 and 255, e.g. `'CRCN_NE_chromosomes_dataset/rotulated_images/1.tif': 0: 98.003%,
  1..63: 0.154%, 64..127: 0.039%, 128..191: 0.047%, 192..254: 0.167%, 255: 1.589%`. That reads three whole
  planes. A mask drawn with soft edges has nearly all its pixels in the first and the last bin, and the cut
  decides only the edge pixels between; 128 counts an edge pixel to the object when it is at least half white.
  No file states the cut, so it is the binder's choice and the binding's `reasons` say so.
- **Access.** `chunk`: a region is read as the rows it covers, from the strips that hold them, by range inside
  the tar; strips that follow one another in the file are one read. A 256-row box of a 2048 x 1536 RGB image
  is 1.6 MB of a 9.4 MB member (2 or 3 of `io`'s 1 MiB blocks). The last rows read are kept, so the three `c`
  planes of one box are read once.
- **Voxel size:** `None`. TIFF resolution tags are per inch of a print (300 per inch in the example's files, an
  editor's default), not the size of a sample.

## Known limits

- Requests and time: every job walks the headers again (the block cache is per job), one request per file of
  4 MiB or more from `start` to the last file wanted, one after another, since a header's place is known only
  from the one before. On a host that limits requests (Zenodo) that is most of a job's time; see the example.
- A wrong glob on a large tar walks to the tar's end, or to the job's cap, before it fails. To see what a
  large tar holds, leave `members` out: that walk is bounded (256 files, or `count`).
- `start`, `pair_start` and `count` are taken from a listing of the tar as it is. If the file at the URL is
  replaced, a `start` that is no longer a header raises; one that happens to be a header of the new tar does
  not.
- The pairing check sees names, not pixels: it proves that both folders hold the same keys, not that file 7 of
  one shows what file 7 of the other shows. It walks only as many matches of `pair_members` as the label has
  members; a raw folder with more files gives a raw array with more planes, which the harness refuses by shape.
- `mask` is one rule, light is object: mean of the colour samples >= `threshold`. A label whose objects are
  dark on a light ground, or whose colours are classes or instance ids, is not read by it.
- The harness tests only the drawn box of a `chunk` label for an annotation (it does not search the plane), so
  on a sparse mask it redraws until a box holds one; each draw is a box read.
- `samples` exposes samples as stored: an RGBA member has 4 `c` planes. A crop holds one `c` plane.
- Uncompressed strips only, 8 or 16 bit unsigned; one tar per array; files of differing size cannot be one
  array. Only a plain tar: a `.tar.gz`, `.tar.bz2` or `.tar.xz` fails at open, as its first 512 bytes are no
  tar header. Sparse members and links are not read.
- The listing counts regular files by the folder part of their names; it shows 40 folders at most.

## Example

`examples/zenodo-3229434-crcn-ne-metaphase-chromosomes.yaml`: the CRCN-NE chromosomes dataset, 74 brightfield
images of metaphase spreads and their labelled images, in one plain tar of 1,944,609,280 bytes on Zenodo.
`original_images/<n>.tif` (RGB `uint8`, 2048 x 1536, 10 strips of 170 rows, 9,437,492 bytes) is the raw,
`zcyx` (74, 3, 1536, 2048); `rotulated_images/<n>.tif` (the same grid saved by Adobe Photoshop CS6: RGB, one
strip, with XMP, IPTC and image-resource tags) is the label, `zyx` (74, 1536, 2048) 0/1 with `threshold: 128`.

What was checked on the data:

- Smoke of the binding passed: raw `[74, 3, 1536, 2048]`, label `[74, 1536, 2048]`, no warnings, 158,334,976
  bytes fetched (two walks of 74 headers, a block each, and the patches), in 25 min 50 s on one run and 8 min
  26 s on another. The time is Zenodo's: on the slow run it answered 5 to 13 range requests a minute and the
  rest with 429, each of which `io` waits out.
- All 148 directories, read at open: the 74 originals are each 9,437,492 bytes, RGB `uint8` 1536 x 2048,
  uncompressed, 10 strips of 170 rows, one page. The 74 label files are 9,455,964 to 18,971,428 bytes, each
  RGB `uint8` 1536 x 2048 (3 samples, no alpha), uncompressed, one strip, one page; what they hold beyond
  9,437,184 bytes of pixels is editor metadata in tags, which is skipped. The headers of the two folders lie
  at bytes 527,881,216 to 1,216,870,400 and 1,226,309,120 to 1,934,939,648.
- z order is the file number: planes 0, 1, 2, 3 are `1.tif`, `2.tif`, `3.tif`, `4.tif` and plane 73 is
  `74.tif` in both arrays (the tar stores them as 1, 10, 11, ...). The pairing check passed: both folders give
  the keys 1 to 74.
- Values: a 256 x 256 box of plane 0 of the raw (each `c`) equals the same box of `original_images/1.tif` read
  whole, and the label's box equals R + G + B >= 384 of `rotulated_images/1.tif` read whole.
- The pairs show the same objects: over the middle 768 rows of planes 0, 36 and 73 the raw's green sample
  under its own mask has a mean of 78.6, 101.1 and 92.9 against 159.3, 137.6 and 155.9 outside it (chromosomes
  are dark on a light ground); under the mask of another of the three planes it is within 20 of the outside
  mean in every one of the six combinations (133.3 to 155.8).
- The cut: the snippet's count (the binding without `threshold`, two members) gave `1.tif` 0: 98.003%, 1..63:
  0.154%, 64..127: 0.039%, 128..191: 0.047%, 192..254: 0.167%, 255: 1.589% and `10.tif` 0: 98.545%, 1..63:
  0.030%, 64..127: 0.011%, 128..191: 0.009%, 192..254: 0.009%, 255: 1.396%. On `1.tif` the mask is 1.80% of
  the pixels at 128, 1.84% at 64 and 1.76% at 192: the cut moves the edge by a fraction of a pixel.
- `harness crop --n 4` made 4 crops (planes 23, 64, 59 and 50) with no error or warning, for 193,986,560 bytes
  in 14 min 44 s; 6 draws were set aside because their box of the label held no chromosome. The label PNGs
  hold 0 and 1 only. In the three crops whose box holds chromosomes the raw is dark under the mask (means of
  the stretched PNG 14,504, 16,959 and 14,334 against 35,990, 53,852 and 56,023 outside); the fourth, placed
  at random, holds none. `harness verify` reported one error per crop, `crop.json has no licence`: the record
  block the test was run with has no licence field.
- The cutout folders of the same tar are LZW-compressed crops of differing size; they are not bound, and this
  snippet would refuse them.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
