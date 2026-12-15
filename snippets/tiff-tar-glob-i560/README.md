# tiff-tar-glob-i560

Reads the TIFF members of a plain, uncompressed tar archive (`.tar`) as one array: the files a glob over their
names matches, one per z plane, in the order of their names with digit runs read as numbers. A colour member's
samples are a `c` axis (`zcyx`); with `foreground` they become one binary plane (`zyx`), for label images that
store a mask as a picture. The tar is read by range and never fetched whole: the walk over its headers starts
at a byte the binding names and stops at the last file wanted.

- **URL.** Exactly one per array: the tar's plain URL. The members are named by a param, not by
  `<url>::<glob>`, because `io` reads `::` as a zip member.
- **Reaching the members.** A tar has no index. Its files lie one after another, each behind a 512-byte header
  that states its name and size (pax and GNU long-name headers included). `open_array` walks the headers from
  the tar's first byte, or from the header at `start`, to the `count`-th match or the tar's end, going from one
  header to the next by the size field:
  - **a file of 4 MiB or more is hopped over**: its body is not fetched, its header costs one request of
    1 MiB. Where the last such files were of nearly one size, the blocks in which the next headers are
    expected are asked for ahead, on four threads (`io` allows a job four requests at a time): up to 12
    headers, as far as each one's place is known to within 3 MiB. The guess is the last distance between
    headers, widened by how much the last 8 distances differed. The walk still reads every header at the byte
    the header before it gives, so a wrong guess costs its blocks and nothing else. This is for hosts that
    answer some requests late (Zenodo took 0.5 to 12 s for 512 bytes while this was tested): the walk waits
    for one answer while the next ones arrive;
  - **behind a smaller file the walk reads on**, 8 MiB in one request, and the headers in those bytes cost
    nothing more. A folder of small files is thus read through, bodies included.

  The tar is fetched whole only where the server has no Range or Content-Length (`NeedsFetch`).
- **`members`** (needed): a glob over the full names of the tar's files (`fnmatch` syntax, case-sensitive: `*`,
  `?`, `[...]`; `*` also crosses `/`), e.g. `CRCN_NE_chromosomes_dataset/original_images/*.tif`. A leading `./`
  of a name is dropped before it is matched. A name without glob characters is one file, and the walk stops at
  it. Only regular files match, and never a `._<name>` file (the AppleDouble file macOS tar writes).
- **Choosing `members`, `start` and `count`: the listing.** Bind the tar's URL with no `members`. `open_array`
  then fails, and `harness smoke` shows its error, which says what the tar holds in two parts:
  1. the folders of the tar's first 256 files (or its first `count` files) from `start`, in the tar's order,
     each with its number of files, their extensions and the byte of its first file's header, e.g.
     `'CRCN_NE_chromosomes_dataset/original_images/' (74 files: 74 .tif; first header at byte 520290304)`,
     and the byte at which the walk stopped;
  2. where it stopped before the tar's end: the file whose header is the first behind each of 15 bytes spread
     evenly over the rest of the tar, e.g. `byte 612825088: 'CRCN_NE_chromosomes_dataset/original_images/18.tif'
     (9437492 bytes)`. A header is found there by reading on, up to 16 MiB, for a 512-byte record with the
     `ustar` magic and a fitting checksum.

  The second part shows which folders a large tar holds and roughly where. To get a folder's exact first
  header, list again with `start` at the last such byte that lies before the folder and a `count` large enough
  to pass it: that listing walks only from there, and gives `first header at byte N` and the file count of
  every folder it passes. Those are the array's `start` and `count`. Nothing else is needed to choose the
  params; a glob that matches nothing, or fewer files than `count`, fails with the same folder list.
- **`start`** (optional): the byte of the header the walk starts at. Files before it are not seen and cost
  nothing. It must be the first header record of a member (a multiple of 512 whose 512 bytes pass the tar
  header checksum); any other byte raises.
- **`count`** (optional): how many files the glob is to match. The walk stops at the `count`-th match in the
  tar's order; fewer matches raise. Without it every header to the tar's end is read. A match further in than
  the `count`-th is not seen, so `count` is the full number of a folder (tar stores a folder's files together),
  as the listing states it.
- **Plane order and pairing.** The matched files are ordered by full name with every run of digits compared as
  a number, whatever order the tar stores them in: `1.tif, 2.tif, ..., 10.tif`, not `1.tif, 10.tif, 11.tif`.
  Two arrays whose files carry the same numbers (`original_images/<n>.tif`, `rotulated_images/<n>.tif`) thus
  pair plane by plane when both hold the same set. The snippet cannot compare the sets of two arrays, only
  their number (the harness checks the shapes), so the binding's `reasons` say why the names pair. Two files
  of one name raise.
- **Files.** TIFF of one page, grey (photometric MINISBLACK, one sample) or RGB (three samples, or more where
  the file has extra ones), integer or float samples, strips or tiles, any compression `tifffile` decodes with
  `imagecodecs`. `open_array` reads every matched member's TIFF directory (on four threads; it usually lies in
  the block the walk fetched for the tar header) and takes height, width, samples and dtype from it. Files that
  are not all of one size and type fail at open, with each size, its number of files and one file name, so the
  glob can be narrowed to one size. A file with several pages, a palette, or another photometric raises with
  what it holds. No pixel is read at open.
- **Axes.** Grey files are `zyx`. Files with samples are `zcyx`, `c` in the file's sample order (R, G, B),
  whether the file stores them interleaved or as separate planes. With one file the `z` axis is dropped (`yx`,
  `cyx`). Values and dtype are the file's, in native byte order.
- **`foreground`** (optional, for a label): the array becomes a binary mask, `zyx` (or `yx`) `uint8`, 1 where
  **the mean of the pixel's samples is at least `foreground`** and 0 elsewhere; for a grey file, where its one
  sample is. It is for annotations saved as a picture: white regions on black whose edges an image editor
  smoothed, so that the three samples of a pixel are neither a class id nor always equal. The value is in the
  files' own units, above their least value and up to their largest (1 to 255 for `uint8`); another value
  raises, naming the range. 128 keeps the pixels that are at least half white; 1 keeps every pixel that is not
  black, edges included. Which one draws the object's outline is a decision about the data: look at how the
  in-between values lie (see the example below) and give the reason in the binding. The comparison is made on
  the sum of the samples, so no rounding takes part.
- **Access.** `plane`: a z plane is one member. `read` returns the region it is asked for, and fetches of an
  uncompressed strip only the bytes of the rows in it (a 256-row box of a 2048-pixel-wide RGB image is 1.6 MB
  of its 9.4 MB, whether the file has one strip or many); of a compressed file, the strips or tiles the region
  meets, which are decoded.
- **Voxel size:** `None`. The TIFF resolution tags of such files are print sizes (300 per inch in the example).

## Known limits

- Bytes, requests and time: every job walks the headers again (`io`'s block cache is per job), from `start`
  to the last file wanted: 1 MiB and one request per file of 4 MiB or more, and every byte of a span of
  smaller files, in requests of 8 MiB. Put `start` at the folder, since everything between `start` and the
  folder is walked too. Reading ahead costs more bytes where sizes differ: the blocks around each guessed
  header, at most 3 MiB a guess, and none where the place is less certain than that.
- Without `start` and `count`, a glob over a large tar walks to the tar's end, or to the job's cap, before it
  answers. To see what a large tar holds, leave `members` out: that walk is bounded (256 files, or `count`),
  and the 15 looks further in read at most 16 MiB each.
- The looks further in find headers by the `ustar` magic, so they find nothing in a tar of the old V7 format,
  and they may name a file of a tar stored inside the tar. A byte they give is the header that holds the
  file's size; where a pax or long-name record lies before it, the walk from that byte reads the first file's
  name cut to 100 characters. `start` at a folder's `first header at byte N`, which a walk found, has neither
  problem.
- `start` and `count` are taken from a listing of the tar as it is. If the file at the URL is replaced, a
  `start` that is no longer a header raises; one that happens to be a header of the new tar does not.
- `foreground` is one rule, a threshold on the mean of the samples. It makes no class ids from colours: an
  image that paints each class in its own colour needs a snippet that maps colours to ids.
- The TIFF `Orientation` tag is not applied: rows and columns are as stored, which is what `tifffile` returns.
  MINISWHITE and palette files raise instead of being read as stored numbers.
- A multi-page TIFF (a stack, a pyramid) raises: one member is one plane here.
- A compressed file stored as one strip is decoded whole for any region of it.
- Files of differing size cannot be one array: bind one array per size.
- Only a plain tar: a `.tar.gz`, `.tar.bz2` or `.tar.xz` fails at open, as its first 512 bytes are no tar
  header. Sparse members and links are not read. One tar per array.
- The folder list shows 40 folders at most and says how many there are.

## Example

`examples/zenodo-3229434-crcn-ne-metaphase-chromosomes.yaml`: the CRCN-NE chromosomes dataset, 74 brightfield
photographs of metaphase spreads (`original_images/<n>.tif`, RGB `uint8` 1536 x 2048, uncompressed) and 74
label pictures of the same size (`rotulated_images/<n>.tif`, saved by Photoshop: white chromosomes on black),
at the end of one plain tar of 1.94 GB on Zenodo, behind folders of small cut-outs. The binding reads the
photographs as `zcyx` (74, 3, 1536, 2048) and the labels as a binary `zyx` (74, 1536, 2048) with
`foreground: 128`. What was checked on the data:

- The listing (the binding without `members`) walked the first 256 files, all small cut-outs under
  `adaptative_segmentation_cutouts/chromosome/Met<n>/`, stopped at byte 792064 of 1944609280, and named 15
  files further in: `colorful_cutouts/examples_cutouts/` files (4 to 6 MB) at bytes 126280192 to 490615808,
  `original_images/18.tif` at 612825088 and five more of that folder up to 1216870400, and
  `rotulated_images/20.tif` at 1340494336 and four more up to 1828956160. It fetched 90 MB.
- The listing with `start: 490615808, count: 100000` walked from there to the tar's end (79 folders, 270 MB
  fetched, 7 min 42 s on a day when Zenodo answered about 20 requests a minute). The folder list showed the
  first 40 folders then; it now shows the first 20 and the last 20, since what is looked for deep in a tar is
  often its last folders.
- The header of `original_images/1.tif` (9,437,492 bytes) is at byte 527881216 and that of
  `rotulated_images/1.tif` (9,459,640 bytes) at byte 1226309120, each behind its folder's own header: read from
  the tar directly. 74 files of 9,438,208 tar bytes span `original_images` exactly. The tar stores the files in
  the order of their names as text (`18.tif` is the tenth file), which is why the planes are ordered by number.
- `rotulated_images/20.tif`: one page, RGB `uint8` 1536 x 2048, uncompressed, in one strip of 1536 rows, pixel
  data from byte 22776. 98.53% of its pixels are 0 in all samples and 1.15% are 255; 99.68% have three equal
  samples, the others differ by up to 34 (dark, stain-coloured pixels at edges). The mean of the samples is at
  least 1 in 1.47% of the pixels, at least 128 in 1.28% and 255 in 1.15%: the edges are 0.3% of the image, and
  128 draws the outline through their middle.
- On a synthetic tar (TIFFs in strips, tiles, LZW, zlib with predictor, separate planes, big-endian 16 bit,
  files out of name order, AppleDouble files beside them) every region read equals the same region of the
  arrays the files were written from, and each error above was raised.
- `harness smoke` of the example binding needs 148 tar headers, a request each, before it reads a patch. On
  the day of the test Zenodo answered 10 to 25 requests a minute, whatever was in flight, and no run made
  here finished: one was stopped after 5 minutes at 33 headers, and a second had passed 24 headers after 3.5
  minutes when this was written, against a limit of 10 minutes a run. No smoke result is claimed. The walk of
  both folders did complete in the listing above, which reads the same headers.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
