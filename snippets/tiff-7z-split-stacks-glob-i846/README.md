# tiff-7z-split-stacks-glob-i846

Reads the **TIFF stacks** that are members of a **7z archive published in several volumes** (`.7z.001`,
`.7z.002`, ...; one file works too), chosen by a glob, as one `zyx` array: every plane of every member, member
after member in name order, as `z`. It was written for 3502 volumes of 128x128x128 and their 3502 masks, packed
into one 21.5 GB solid archive in six volumes, of which a job may fetch 5 GB.

The catalog's other 7z TIFF readers (`tiff-7z-canvas-glob-krokicki-122`, `tiff-7z-member-krokicki-123`) fetch
the archive whole and read one file only. The 7z header parser is theirs, copied; reading volumes as one stream
by range, reaching a member without its folder, and the layout are new.

## What it reads

- **URLs.** `urls` are the plain URLs of all volumes of one archive. They are put in the order of the number
  their names end with (`.001`, `.002`, ...). A missing volume raises: the 7z header lies at the end of the last
  one, and the error says where it lies and how many bytes the URLs hold. `<url>::<member>` is refused.
- **The 7z container** is parsed over the standard library's `lzma` (no `py7zr`): signature header, header
  (plain or packed), folders, the size and CRC32 of every member, names. A member's folder must have one coder:
  **Copy, LZMA or LZMA2**; another raises with the codec ids when the member is read.
- **Members.** Each is a TIFF (`tifffile`; told by its bytes) holding one image: grey (Y, X) pages along one
  axis that the file calls Z or does not name (a plain multi-page TIFF, a `tifffile` shaped stack), or a single
  page. Colour samples, channels, time or several images raise and say what the file holds.
- **Layout.** With Z planes per member and N members matched (sorted by name as strings), the array is
  `zyx` (N x Z, Y, X) and **z plane `m * Z + p` is plane `p` of member `m`**. z is not a depth across members.
- **Shape and type.** The archive gives every member's size in bytes. At open one member of each distinct size
  is read (the one nearest its folder's first byte, which costs least), and the members must agree in shape; the
  array's type is numpy's promotion of theirs (`int32` for `uint8` and `int32` masks). **Every member is
  compared when it is read**: another shape raises, and so does a value the array's type does not hold
  unchanged. More than 8 distinct sizes raise at open (compressed TIFFs: not what this reader is for).
- **Values** are the stored samples, in native byte order, converted to the array's type only where that
  changes nothing. With `threshold` (masks only) a plane is 1 where the stored value is above it and 0 elsewhere.
- `access` is `plane`: a read costs reaching its member, and further reads of that member are free.
  **Voxel size `None`**: nothing in the files is read as one (the example's resolution tags are 1/1, no unit).

## Choosing params

Every choice can be made from this snippet's own errors, which `harness smoke` shows.

- `members`: bind without it (or with a glob that matches nothing) and the error lists what the archive holds:
  `180 .tiff in INPUT/ (e.g. 'INPUT/MCONE_0.tiff'); 180 .tiff in OUTPUT/ (e.g. 'OUTPUT/0.tiff')`. `*` also
  crosses `/`. A raw and its label take globs whose matches sort alike (the example: `INPUT/MCONE_<stem>.tiff`
  and `OUTPUT/<stem>.tiff`); the snippet does not compare the names of two arrays.
- `dtype`: only where the array is to be another type than the promotion, e.g. `uint8` for masks of 0 and 1
  stored partly as `int32`. A member with a value that type does not hold makes its read fail.
- `threshold`: for masks of which some members are floats between 0 and 1. Without it the read of such a member
  fails and states it: `member 'OUTPUT/4.tiff' is float32 with values from 1.07e-05 to 0.99998 (32768 of its
  32768 are not ones int32 holds, 32768 are neither 0 nor 1), and the array is int32`. Only members that are
  read are seen, so a member of another type than those read at open shows at its own read, not at open. The
  cut is the binding's choice and needs a reason; members holding only 0 and 1 are unchanged by a cut between.

## How a member is reached

A 7z folder is one compressed stream and a solid archive packs hundreds of members into each, so a member cannot
be had by range from the header alone. An LZMA2 stream is a row of chunks, at most 64 KiB packed each, with a
short header (sizes, and whether the chunk starts with an empty dictionary). A decoder can start at any chunk
with an empty dictionary; 7-Zip's multithreaded encoder writes one every four dictionary sizes (every 64 MiB of
unpacked data in the example). The archive does not record where they lie in the packed bytes. So, for a member:

1. a packed position is **guessed** from the known starts on either side (at first the folder's two ends), aimed
   one such distance before the member;
2. the **chunk boundaries** there are found: the first byte from which 24 chunk headers follow one another;
3. from the first chunk with an empty dictionary after it, the stream is unpacked, and its **place in the folder
   is told by CRC32**: the first TIFF that starts in it must have the size and CRC32 of one of the folder's
   members, and the members after it are compared until one place is left (members with equal bytes exist);
4. the guess is repeated between closer starts until one lies within 1.5 such distances before the member (every
   third guess halves what is left); then the stream is unpacked from there to the member's end.

Steps 1 to 3 only decide where to start. **Every member handed on has the size and CRC32 the archive records
for it**, or the read raises, so a wrong guess costs bytes and never data. Starts found are kept for the job, as
are the last 512 MiB of members (those passed on the way to one too) and four decoders where they stopped, so
members read in archive order cost one pass. The arrays of a job share all of it. A Copy folder is read in
place. An LZMA folder, a folder with a member that has no CRC32 or one over 256 MiB, and an LZMA2 stream written
as one block are unpacked from the folder's first byte: correct, at the cost of everything before the member.

## Cost (the example, Zenodo at about 1.3 MB/s)

- Open: the 7z header (62 KB packed in the last volume) and one member per size: 4.9 MB for the raw, 12.6 MB for
  the label. Packed bytes are asked for in aligned 4 MiB requests, so small folders cost a few of those.
- A raw member somewhere in a 3 GB folder: 138 MB and 2 guesses in 109 s for the one measured (folder 2, 2455
  MiB into its unpacked stream), instead of the 2 GB before it. Its label: 16.8 MB, 8 s.
- All 3502 label members in archive order: 257 MB fetched in 4 minutes, opens included (a few requests'
  worth of folder 7 was in the cache from the read above), 3 guesses, for the members at folder 6's end.
- `harness smoke` of the example: see below. A job's crops each fall in another member, so its bytes are about
  150 MB per crop; the cap ends a job that draws more than it covers.

## Known limits

- Reaching a member cheaply needs an LZMA2 folder with starts in it and a CRC32 for every member of the folder.
  7-Zip writes both by default; an archive without them still reads, expensively (above).
- A read of one plane unpacks its whole member (8.4 MB in the example) and what lies between the start found and
  the member: up to 96 MiB unpacked here. Members are decoded whole by `tifffile`.
- Shape and type are stated from one member per size; a member that differs raises when read, not at open.
- No archive whose header keeps folders or names in an external stream, no encrypted archive, no filter chains
  (BCJ, Delta), PPMd, BZip2 or Deflate folders. liblzma takes LZMA streams with `lc + lp <= 4` only.
- A server that does not answer range requests cannot be read (`io.open` raises `NeedsFetch`, which is passed on).
- Step 3 looks for a TIFF's first bytes; a folder whose members after a start are not TIFFs is not placed there.
- Checked on synthetic archives (written by hand, since no 7z writer is on the allowlist): 7 volumes cut at
  3,000,001 bytes and given out of order, a packed header, LZMA2 folders of 1 MiB blocks holding 180 float32
  stacks (some with equal bytes) and masks of three types, an LZMA and a Copy folder. All 180 members of the raw
  and of three label arrays (`threshold` with and without `dtype`, and neither) read in random order equal the
  arrays written, as do stepped, negative and member-crossing regions; the refusals above were raised.

## Example

`examples/zenodo-13591396-odt-limited-angle-segment-support.yaml`: Zenodo 13591396, `MCONE_DATASET.7z.001` to
`.006` (5 x 4,290,772,992 + 31,073,659 bytes). Measured through this snippet and the harness `io`:

- the header (packed, 539,754 bytes) lists 7004 members in 10 LZMA2 folders (16 MiB dictionary) of about 4.29 GB
  unpacked each: `INPUT/MCONE_<stem>.tiff` in folders 0 to 6 (1.67 to 3.52 GB packed), `OUTPUT/<stem>.tiff` at
  the end of folder 6 (the first 240) and in folders 7 to 9 (35, 56 and 8.7 MB packed). Chunk headers walked in
  folder 9 and the start of folder 0: a chunk with an empty dictionary every 67,108,864 unpacked bytes;
- sorted by name, member k of `INPUT/MCONE_*.tiff` and member k of `OUTPUT/*.tiff` have the same stem, for all
  3502; both arrays are `zyx` (448256, 128, 128);
- every INPUT member is 8,411,486 bytes; those read are `float32` (128, 128, 128), written by `tifffile` with
  a shape description and no axes. Their values differ in kind: the record's sample `MCONE_100.tiff` holds
  refractive indices (1.3245 to 1.3686), and the plane read of `MCONE_189_aug_11_128.tiff` holds -0.038 to
  0.132 (the record gives the first range only);
- **the masks are not all 0 and 1.** All 3502 OUTPUT members were read (each with the archive's CRC32): 2644 are
  `uint8` holding 0 and 1 (stems `<n>_aug_<k>_128[noise]`), 305 are `int32` holding 0 and 1 (stems `<n>`), and
  **553 are `float32`** (stems `1_<m>`) holding 0, 1 and values between them on 0.7% to 7.9% of their voxels
  (median 2.0%; tens of thousands of distinct values each). The record counts those 553 among "858 int32";
- the binding gives the label `threshold: 0.5`, so it is `uint8` 0/1: the integer members unchanged, the float
  members 1 above 0.5. No mask is empty at it; 1.0% to 20.0% of a mask's voxels are 1 (median 10.6%). The
  publisher states no cut for the masks, so the midpoint is the binding's choice, for its reviewer to judge;
- on the plane read of `189_aug_11_128` the raw's mean is 0.072 inside the mask and 0.006 outside.

`harness smoke` on the binding in an empty workspace: `ok`, no warnings, 206,185,851 bytes fetched in 2 min 47 s.
`harness crop --n 4` made 4 of 4 crops (6 draws rejected for overlap, 3 for a plane without mask, none for
content). Three hold mask, and in each the raw is brighter inside it than outside (PNG levels 52228/15981,
48104/35904, 38538/16069); the fourth is a plane its volume's mask does not reach, which the harness keeps as a
crop without annotation. The example
binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit that adds
it); a binding written by the worker names a commit that contains the snippet.
