# tiff-rgb-wsi-7z-member-i1034

Reads the **full-resolution image of one whole-slide TIFF that is a member of a large solid 7z archive**, as
`cyx` (colour samples as `c`), without fetching the archive or the member. It was written for 641 H&E slides
(83 MB to 2.5 GB each, JPEG tiles of 128 x 128) packed into one 362.8 GB archive of 120 solid LZMA2 folders, of
which a job may fetch 5 GB.

The catalog's other 7z TIFF readers fetch the archive whole (`tiff-7z-member-krokicki-123`,
`tiff-7z-canvas-glob-krokicki-122`) or unpack a member whole and take grey stacks only
(`tiff-7z-split-stacks-glob-i846`). The 7z header parser and the search for chunk boundaries are i846's, copied;
reading parts of a member, telling a block by what the TIFF holds, and the slide reader are new.

## What it reads

- **URLs.** The plain URL of the archive, or of every volume of one (`.7z.001`, `.7z.002`, ..., put in the
  order of their numbers). `<url>::<member>` is refused.
- **The 7z container** is parsed over the standard library's `lzma` (no `py7zr`). The member's folder must be
  **LZMA2** (7-Zip's default, written in blocks: below) or stored (Copy). An LZMA folder or a filter chain
  raises and says so.
- **The member** is a TIFF or BigTIFF. Only its header and **first IFD** are read: one 2D image, grey (`yx`) or
  with its colour samples stored together (`cyx`), in tiles or strips of any compression `tifffile` decodes.
  JPEG tiles whose IFD says YCbCr come out as RGB. The other IFDs (pyramid levels) are never visited.
- **A read** unpacks the 7z blocks that the tiles under the region lie in, each up to the last tile needed, and
  decodes those tiles only. `access` is `chunk`. A tile of no bytes is 0.
- **Voxel size** is what the resolution tags state where they state a scan's: a unit (inch or centimetre) and a
  pixel of at most 10 um. A print resolution (72, 96, 300 per inch), no unit or no tags give `None`.

## Choosing params

Both can be chosen from this snippet's own errors, which `harness smoke` shows.

- `members`: bind without it (or with a glob that matches nothing) and the error lists what the archive holds,
  e.g. `104 .tif in WSI/0_lm/ (e.g. 'WSI/0_lm/AI4SKIN_HCUV_102_A.tif'); 46 .tif in WSI/1_lms/ ...`. It is the
  full name of one member, or a glob (`fnmatch`, case-sensitive, `*` also crosses `/`).
- `index`: only with a glob that matches several members. An array is one slide, since slides differ in height
  and width; the error of such a glob without `index` lists the matches in name order with their places and
  sizes (`0: 'WSI/6_scc/AI4SKIN_HCUV_14_A.tif' (301234567 bytes); 1: ...`). Bind one raw per slide.

## How bytes of a member are reached

A 7z folder is one compressed stream holding several members (here 2 to 12 slides, up to 4.3 GB), so the header
alone gives no way into it. 7-Zip's LZMA2 encoder cuts the stream into **blocks of four dictionary sizes** (64 MiB
of unpacked data here), and each block starts with an empty dictionary, so it unpacks on its own. Byte `T` of
the folder's unpacked stream therefore lies in block `T // 64 MiB`. Where a block starts in the packed bytes the
archive does not say. For the block a read needs:

1. its place is **guessed** between the nearest known blocks on either side (at first the folder's first byte
   and its end). The packing varies a lot (a slide's blank parts pack to a third of what its tissue does), so
   for a block three or more away from a known one the chunk headers of 2 MiB at up to 12 places between are
   read: they say how far the packed bytes there unpack, and the guess is where that sums to the block's offset;
2. the **chunk boundaries** at the guess are found (the first byte from which 24 chunk headers follow one
   another) and the chunk headers are walked to the first block start;
3. **which block that is** is told by what the TIFF says must lie in it: three JPEG tiles in a row that start
   with `FF D8` and end with `FF D9` exactly where the IFD of a slide already opened puts them (this tells any
   block of that slide's tiles), a member's TIFF header where the archive says the member starts, or an IFD
   where the TIFF header says the first IFD is. A block shortly below a known one is counted up to it;
4. a block that is told replaces a bound and the guess is made again between closer blocks. One that is not
   told says nothing about the direction, and the next guess goes a block further out (-1, +1, -2, ...). After
   12 guesses the block is counted from the nearest known one below it by walking the chunk headers between
   (at most 6 blocks), or the read raises.

A wrong guess costs bytes and never data: a JPEG tile handed to the decoder starts with `FF D8` at the offset
the IFD names, in a block told as above, or the read raises. The archive's CRC32 of a member is **not** checked
(that would take the whole member). Blocks found stay known for the job and are shared by its arrays; the three
blocks unpacked last and the 64 tiles decoded last are kept.

## Cost (measured through the harness `io`; figshare serves 0.3 to 5 MB/s)

A block is 42 to 62 MB packed. A guess costs the bytes from it to the next block start (half a block on
average) and the block up to the bytes wanted. Each array's first read of a block pays for it; `io` keeps the
bytes on disk for the job.

| slide | where | open | then a 512 x 512 region |
|---|---|---|---|
| `WSI/0_lm/AI4SKIN_HCUV_102_A.tif`, 128.8 MB | first in folder 0 | about 75 MB, 2 guesses | 0 bytes (its tiles lie in the two blocks the open fetched) |
| `WSI/2_df/AI4SKIN_HUSC_366_A.tif`, 341 MB | first in folder 47 | 110 MB, 4 guesses | 17 MB and 52 MB |
| `WSI/2_df/AI4SKIN_HUSC_430_A.tif`, 122.5 MB | block 60 of folder 56 | 244 MB, 2 guesses, 188 s | 0 bytes |
| `WSI/0_lm/AI4SKIN_HUSC_1_A.tif`, 2.47 GB | first in folder 5, IFD in block 26 | 249 MB, 3 guesses, 254 s | 25 MB and 130 MB |

So a slide costs 100 to 250 MB to open and up to about 130 MB for a region in a block not seen yet; a small
slide is paid for once. A job of crops over many large slides reaches the byte cap after a few dozen regions.

## Known limits

- Blocks are found only where 7-Zip wrote them: an LZMA2 folder cut every four dictionary sizes. Every walk
  from one block start to the next is compared with that length and raises when it differs. An archive written
  without blocks (one thread, or `-ms` settings that change them) is not read.
- Telling a block needs JPEG tiles (first and last bytes) or a member start or the first IFD in it. Tiles of
  another compression are read, but their blocks are only counted from known ones, at up to 6 blocks a read.
- The first IFD is searched with nothing to say which way a wrong guess lies; where the estimate is more than
  about 5 blocks off, the open raises after 12 guesses (it can be asked again: blocks found stay known).
- Only the first IFD; no pyramid levels, no label or macro image. Planar-separate samples and tile depth raise.
- No encrypted archive, no archive whose header keeps folders or names in an external stream, no filter chains
  (BCJ, Delta), PPMd, BZip2, Deflate or LZMA (not LZMA2) folders. A server without range requests cannot be read.
- Checked on the real archive only (no 7z writer is on the allowlist): the four slides above, of both hospitals,
  first in a folder and deep inside one.

## Example

`examples/figshare-27118035-ai4skin-cutaneous-spindle-cell-wsi.yaml`: figshare 27118035, `WSI.7z`
(362,831,482,444 bytes). Measured through this snippet:

- the header (9,978 bytes packed) lists 641 members in 120 LZMA2 folders (16 MiB dictionary, so 64 MiB blocks;
  walked in folders 0 and 5: a block start every 67,108,864 unpacked bytes), 2 to 12 slides per folder;
- every slide read is a classic TIFF written tiles first: JPEG tiles of 128 x 128 (YCbCr) from byte 8, the
  first IFD after them at about 72% of the file, then the pyramid levels. HCUV and HUSC slides have the same
  layout: `AI4SKIN_HCUV_102_A` is cyx (3, 79760, 24448) with 119,184 tiles, `AI4SKIN_HUSC_366_A`
  (3, 74752, 103424), `AI4SKIN_HUSC_430_A` (3, 39424, 36352), `AI4SKIN_HUSC_1_A` (3, 96256, 194048) with
  1,140,032 tiles; all `uint8`;
- **voxel size: every slide read states 40000 pixels per centimetre, 250 nm, the HCUV one too.** The record's
  notes give 0.227 um for HCUV from the paper; the files do not say that, and the snippet reports the file;
- regions read at the tiles with the most bytes show H&E tissue with tiles joined seamlessly (looked at as PNG);
  a region of blank glass is (235, 235, 235);
- **`AI4SKIN_HCUV_102_A` read whole through the same path** (all its bytes, block after block) has the size
  and the CRC32 the archive records for it, and holds one image with 11 pyramid levels; a 512 x 512 region of
  it read by this snippet equals `tifffile`'s own decode of level 0 of those bytes. Stepped and reversed
  slices and `c` as an index agree with the plain read.

`harness smoke` on the binding in an empty workspace: `ok`, raw shapes `[3, 79760, 24448]` and
`[3, 74752, 103424]`, no errors, 185,667,148 bytes fetched in 19 s. Its two warnings are that `uint8` is not the
record's dtype, which the record gives as `unknown`. `harness crop --n 4` made 4 of 4 crops (6 draws rejected
for content), 3 from the HCUV slide and 1 from the HUSC one, with no more bytes than the opens fetched. Two show
nuclei and stroma; the other two are nearly blank glass (stored values 205 to 223 and 223 to 233) whose JPEG
noise the PNG stretch makes visible.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
