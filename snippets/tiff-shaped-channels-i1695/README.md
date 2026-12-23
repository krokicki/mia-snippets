# tiff-shaped-channels-i1695

Reads one uncompressed TIFF at an HTTP(S) URL that tifffile wrote with a shaped description
(`{"shape": [1, 5, 98724, 99352]}`) and whose axis before y and x is its channels. The array is `cyx` in the
file's own dtype, with size-1 axes dropped. A read takes the rows it is asked for by byte range: never a page,
a strip or the file whole.

It was written for S-BIAD3095 (VIS-seq, `ftp.ebi.ac.uk`): 36 stitched well images of 78 to 98 GB, in two
layouts that no snippet read together.

| | lmna_r1, lmna_r2 (12 files) | pten_ipsc_r1/r2, pten_neurons_r1/r2 (24 files) |
|---|---|---|
| stated shape | `[1, 4, 98738, 98830]` | `[1, 5, 98724, 99352]` |
| pages | one, `SYX`: 4 samples stored as planes | five, `YX`: a page per channel |
| strips | one per sample, 19.5 GB | one per page, 19.6 GB |
| `tiff-zip-member-box-i733` | reads one sample's rows by offset | decodes a page whole: `MemoryError` (18.3 GiB) |
| `tiff-shaped-axes-i1043` | `zcyx`, stages the file whole | |
| `tiff-shaped-pages-i676` | refuses samples | refuses a stated shape with channels |
| this snippet | `cyx (4, 98738, 98830)`, rows by range | `cyx (5, 98724, 99352)`, rows by range |

## What it does

**Open** reads IFDs only: the first, and one per further channel page. It takes

- the shape from the shaped description, and y, x, dtype and the number of samples from page 0;
- how the channels are stored from the tags, one of three layouts:
  - **a page per channel**: pages `YX` of one sample, as many as the stated channels;
  - **samples stored as planes**: one page `SYX` (planar configuration "separate"), its samples the channels;
  - **interleaved samples**: one page `YXS` (planar configuration "contiguous"), stated `[y, x, samples]`;
- every page's strip table (rows per strip and the strips' offsets), after checking that the strips hold whole
  rows as they are: no compression, no predictor, no tiles, whole-byte samples, each strip of its full length
  and inside the file.

The file must be exactly what its description states: each channel page has page 0's shape and dtype, a file
with fewer pages than stated channels is refused with both numbers, and so is one with a page behind the image
(a second image, a thumbnail).

**Axes.** Size-1 axes of the stated shape are dropped; what is left is `[channels, y, x]` (`cyx`) or `[y, x]`
(`yx`). The samples of an interleaved page are presented as `cyx` too. tifffile does not name the pages' axis
of such a file (`Q`): that it is the channels is the binding's statement, made by choosing this snippet, and its
`reasons` say where that comes from. A description that states `axes` and names that axis anything but `C`, `S`,
`Q` or `I` (`ZYX`, `TYX`) is refused.

**A read** costs its rows:

- of each channel asked for, the rows from the first to the last, whole, in one read where they follow each other
  in the file (within a strip, or across strips that touch), then cut to the columns asked for;
- rows are taken at most 32 MiB at a time and each batch is cut to its columns before the next is read, so a
  read holds its box and one batch, whatever the row width;
- channels stored apart (pages, planar samples) are read one by one, and only those asked for. Interleaved
  samples come together with their rows and are then picked;
- `io` fetches 1 MiB blocks, so a narrower read than whole rows would save nothing: a row of these files is
  0.19 MiB, and every block of a run of rows holds a part of each box.

`access` is `chunk`.

**dtype** is the file's own in native byte order, the values as stored (little- and big-endian files).

**Voxel size:** `None`. A shaped description states none, and the resolution tags (1/1, no unit, in these
files) describe print size. Take it from the record.

## Params

- `channel` (optional): the 0-based index, in file order, of one channel to present; the array is then `yx`.
  Without it every channel is kept as `c`. The file order is the page order, or the sample order of the one
  page. The file names no channels, so which stain a channel is comes from the deposit's documents, not from
  the file and not from `harness describe`. An index the file does not have raises, with the choices:

  ```
  ValueError: https://…/stitched.tif: channel 5 is not a channel of this file. It has 5, numbered 0, 1, 2, 3, 4
  in file order (5 pages 'YX', a page per channel); the file names none of them. Leave `channel` out to keep
  them all as the c axis
  ```

A file the snippet does not read raises at open and says what the file holds instead:

- no shaped description (an ImageJ or OME description, or none): the error quotes the description, page 0's
  shape, dtype and compression and the software tag;
- a stated shape that is none of the three layouts (two axes larger than 1 before y and x, pages with samples
  that are not the whole image): the error gives the stated shape and what page 0 is;
- compressed or tiled pages, a predictor, samples that are not whole bytes, an Orientation tag other than
  top-left;
- strips that are not whole rows or that end behind the end of the file (a file cut short).

Each names the snippets that read such a file (`tiff-shaped-pages-i676` for a stack of z planes,
`tiff-zip-member-box-i733` for ImageJ, OME and compressed files). None of this needs `harness describe`:
`harness smoke` on a binding that names the snippet prints the error.

## Access and cost

- `open_array`: one HEAD and the blocks that hold the IFDs. 1 MiB for a file of one page; 1.1 to 2.1 MB for a
  PTEN file, whose four further IFDs lie together behind the planes, at the end of the file.
- a 256 × 256 patch of one channel of a 98830-column uint16 image: 256 rows of 197,660 bytes, 50.6 MB, 49 or
  50 blocks. All channels of the same box cost that once per channel.
- nothing is staged. A host that gives no size or ignores Range raises `NeedsFetch`; the file is then staged
  whole with `io.fetch` at open and read from the local copy (`access` `file`). Tested on local files only,
  and no way to read files of this size.

## Known limits

- **Rows come whole.** A box costs its rows at full width, 51 MB for a patch of these images. That is `io`'s
  block size against a row of 0.19 MiB, not a choice of the snippet.
- **Uncompressed strips only.** A compressed or tiled file of this kind needs another reader.
- **One image per file.** Several series, pyramid levels and time points are refused; z stacks belong to
  `tiff-shaped-pages-i676`.
- **The channels are not named**, by the file or by the snippet.
- **Nothing says where a smaller label image lies on a raw.** In lmna_r2 the labels are smaller than their
  stitched images (well1: `[101190, 98950]` against `[101206, 99012]`) and the deposit does not state the
  offset. The snippet reads those six raws as it reads the others, but it has no box params, on purpose: a
  binding must not pair them until the deposit's documents give the origin.
- No retry of its own: `io` asks a dropped request six times.
- Zip members were not tried (`io.open` takes a stored one).

## Example

`examples/s-biad3095-vis-seq-lmna-pten-cell-masks.yaml`: one well of each layout, the ordinary one first:
`lmna_r1/well1/stitched.tif` (78,066,212,800 bytes) and `pten_ipsc_r1/well1/stitched.tif` (98,084,269,888
bytes), each with its `cells.tif` and `nuclei.tif` read by `tiff-shaped-pages-i676` as in the issue's draft.

Tested against `ftp.ebi.ac.uk` when this was written (2026-12-20):

- `harness smoke` on the example binding: ok, raw `cyx [4, 98738, 98830]` and `[5, 98724, 99352]`, labels
  `yx [98738, 98830]` twice and `[98724, 99352]` twice, no warnings, 258,420,544 bytes (the six opens and one
  patch of raw 0 with its two labels).
- **The PTEN file read after the ordinary one**, in one job: `lmna_r1/well1`, then `pten_ipsc_r1/well1`. Of
  each, a box of 64 rows × 256 columns of every channel at the middle of the image, the last 4 rows of the
  last channel (the far end of the file), and the same box through `channel: 0`. 237,178,624 bytes in all.
  - lmna_r1/well1 opened for 1,048,576 bytes; its strips start at bytes 480, 19,516,553,560, 39,033,106,640
    and 58,549,659,720. The 4 channels of the box cost 54.5 MB.
  - pten_ipsc_r1/well1 opened for 1,519,424 bytes; its pages' strips start at bytes 384, 19,616,854,080,
    39,233,707,776, 58,850,561,472 and 78,467,415,168. The 5 channels of the box cost 68.2 MB (the file is
    98 GB, and `tiff-zip-member-box-i733` asked for 18.3 GiB of memory here).
  - The box is the picture its labels outline. Mean of each channel inside and outside `nuclei.tif`'s labels
    of the same box (`tiff-shaped-pages-i676`), and inside the same mask moved 24 columns:

    | | channel | inside | outside | mask moved 24 px |
    |---|---|---|---|---|
    | lmna_r1/well1 (9 nuclei, 42% labelled) | 0 | 4774.8 | 897.5 | 2822.7 |
    | | 1 | 916.4 | 254.0 | 580.4 |
    | pten_ipsc_r1/well1 (1 nucleus, 0.8% labelled) | 0 | 8448.7 | 1395.6 | 1363.4 |
    | | 4 | 5406.2 | 1315.5 | 1051.0 |

    So rows and columns are read from where the labels say the nuclei are, in the page-per-channel file as in
    the planar one, and a 24-pixel error would show. The last rows of both files are 0 (the corner of the
    stitched image outside the well).
- `harness crop --n 4 --seed 1` on the example binding, as the mia-data worker runs it: 4 crops made, 2 draws
  rejected as unlabelled, 1,545,023,296 bytes; three crops of raw 0 (channels 3, 1, 3) and one of raw 1
  (channel 3, box y 38642, x 89395), with 8 to 14 cells and 5 to 10 nuclei each. `harness verify` finds each
  crop's PNGs, box and labels in order; its one error is `crop.json has no licence`, which the record block of
  the issue does not carry. In `harness preview`'s overlays of the LMNA and the PTEN crop the cell outlines
  run between the cells of the raw channel and the nucleus outlines lie inside them.
- **Every stitched.tif of the deposit opens**, 36 files in one job, 49,478,504 bytes: the 12 of lmna_r1 and
  lmna_r2 as `one page of 4 samples stored as planes` (1,048,576 bytes each), the 24 PTEN files as `5 pages
  'YX', a page per channel` (1.07 to 2.08 MB each, the IFDs behind the planes). No file is of the third
  layout. The shapes differ from well to well (y 98708 to 103328, x 98668 to 99354); those of lmna_r2 are
  the ones the issue gives against their smaller labels.
- On local files written by tifffile, through the loader over the harness's range server: a page per channel
  (classic, BigTIFF, big-endian, 7 rows a strip, stated `[1, 4, y, x]`, `[4, y, x]` and `[1, 4, 1, y, x]`,
  float32), samples stored as planes (one strip a sample, 5 rows a strip, big-endian), interleaved samples
  (one strip, 3 rows a strip) and a single plane (uint32, stated `[y, x]` and `[1, 1, y, x]`). Boxes, single
  rows and columns, single and several channels, stepped and reversed selections and empty ones are all equal
  to the array written, with batches of 1000 bytes too, and through `channel`. A read of 64 rows of one channel
  of a 40 MB file fetched 2 blocks. A host without Range is staged and read from the copy. Each of these
  raises the error described above: `channel: 4` of 4, deflate, tiles, a predictor, an ImageJ file, no
  description, a stated `[2, 3, y, x]`, stated axes `ZYX` and `TYX` (`CYX` is read), 4 pages under a stated 5,
  a second image behind the first, a file cut short, an error page in place of the file, two urls.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
