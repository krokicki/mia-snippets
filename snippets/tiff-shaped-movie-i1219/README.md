# tiff-shaped-movie-i1219

Reads one plain multi-page TIFF at an HTTP(S) URL that tifffile wrote with a shaped description
(`{"shape": [266, 705, 753]}`) and uncompressed grey pages: a time-lapse movie, one page per frame. The
description names no axes, so the binding does (`axes: tyx`), and the array is the whole movie, **one array
with a t axis, every frame in it**, in the file's own dtype.

It was written for BioStudies S-BIAD3227 (bacterial biofilms in microfluidic chambers, phase contrast and
fluorescence, a frame every 6 min): per position one movie `<date>_pos<k>_phase_cropped.tif` and one label
movie `<date>_pos<k>_phase_segmentation-labels.tif` of StarDist instance ids, uint16, 282 MB each for 266
frames of 705x753, next to uncropped originals of 2.16 GB (258 frames of 2044x2048). The record has time, and
no catalog snippet presented such a file with it: `tiff-shaped-axes-i1043` reads one time point per array
(`t`), `tiff-timelapse-stacks-http-glob-i938` presents the frames as z planes, `tiff-pages-staged-frame-i853`
one frame of a staged file. Neither is superseded: they read files this one does not (compressed pages, several
files as one stack).

## What it does

**Open** costs one HEAD and the file's first 1 MiB block: the first IFD and its description. The lengths of
the axes are the stated shape's, y, x and the dtype are page 0's. No other IFD is read and nothing is staged.

**The frames are the pages, in the order they have in the file.** The pages count the axes before y and x in
the order of the stated shape, the last one fastest, which is how tifffile writes an array: frame i of
`[266, 705, 753]` read as `tyx` is page i, and page `(t * 3 + z) * 2 + c` holds `[t, z, c]` of a `tzcyx`
file. Nothing is sorted and nothing is taken from a file name. For S-BIAD3227, page i is frame i of the
acquisition (the `frame_number` of the MIDAP tables counts the same pages), and frame i of a label file is
frame i of its raw: both are written from arrays of one shape, which the harness compares.

**A read** asks for the rows it covers, full width, by range, at the offsets that the page's own IFD gives.
The file is never staged, whatever its size. tifffile writes an uncompressed array as one IFD, every page's
pixels, and the IFDs of the other pages behind them (166 bytes a page here: 44 kB for 265 pages), so those
IFDs are one request for the end of the file. The first read makes it, before any pixel is returned: every
page's IFD is read, each must describe a page like page 0 (size, dtype, stored raw in strips of whole rows),
and the number of pages must be the stated shape's. No offset is computed from page 0: a file whose pages do
not follow each other is read as well. The rows of several pages (a range of z) are asked for in one
`io.read_many` call.

What the reads of the example cost (blocks of 1 MiB, as `io` asks for them):

| | bytes | requests |
|---|---|---|
| open | 1,048,576 (a file of 357 kB: the file) | HEAD, GET |
| the first read: the file's end with the IFDs | 397,482 (the last, partial block) | GET |
| a 256x256 box of a 705x753 frame | 1,048,576, or 0 where the block is held | GET |
| a 256x256 box of a 2044x2048 frame (the uncropped originals) | 2,097,152 | GET |

`access` is `chunk`: a read costs the rows it covers. `voxel_size_nm` is `None`: a shaped description states
none, and the resolution tags (1/1, no unit, here) describe print size. Take it from the record.

**A file of one page** whose description states `[y, x]` is a movie of one frame under `axes: tyx`, shape
`[1, y, x]` (the PAReporter positions of S-BIAD3227, 407x438), so that every array of a record with time has
the same axes. Without `axes` it is `yx`.

## Params

`axes` needs no `harness describe`: `harness smoke` on a binding that names the snippet prints the error, and
the error states what the file offers.

- **`axes`**: one letter of `tczyx` for each number of the stated shape, each once, with `y` and `x` last (the
  page): `tyx` for a movie whose pages are frames; `tzyx`, `tcyx`, `zyx`, `tzcyx` for other stacks of grey
  pages. The file does not say which axis is time (tifffile calls it `Q`): that comes from the record (its
  `arrays[].axes`, `imaging.dimensionality`, the description of the acquisition), and the binding's `reasons`
  say so. Without `axes`, or with a value that does not fit, open raises with the stated shape, page 0 and
  every value that fits:

  ```
  ValueError: https://…/20250528_pos8_phase_cropped.tif: params.axes is needed: the shaped description states shape [266, 705, 753] and names no axes; page 0 is 705 x 753 uint16, stored raw. It takes one letter of 'tczyx' for each of the 3 numbers, each once, with y and x last, the axes of a page: 'tyx' or 'zyx' or 'cyx'. Which it is comes from the record: pages that are the frames of a movie are t
  ```

  A file of one page that states `[y, x]` takes `yx` (the default) or `yx` behind axes of length 1 (`tyx`).
  `axes` may be left out where the description names its axes itself (`{"shape": …, "axes": "TYX"}`, as
  tifffile writes when it is given them); a value in the binding is used in their place, and its reason says
  why the file's are wrong.

## urls

One plain file url: one file is one array. A label is given the url of its own file, so that `harness fetch`
and the provenance see the file that is read.

**Each position is its own raw, with its own label.** The positions of S-BIAD3227 are cut to their own growth
chamber (705x753, 407x438, …) and have their own number of frames, and an entry of a binding is one array,
so the snippet has no form that takes many positions at once: movies of different positions are not frames of
one series, and joined along t a crop of several frames would run from one position into the next. A binding
of many pairs is written from the listing by the record's rule, two entries a position with the same params:

```
<component>/<cond>/replicate_<n>/pos<k>/<name>_phase_cropped.tif
Annotations_segmentations/<component>_annotations/<cond>/replicate_<n>/pos<k>/<name>_phase_segmentation-labels.tif
```

Opening costs one block and two requests a file, in every job, so a binding of all 598 pairs spends 1.2 GB and
some 2,400 requests before its first pixel, on a host that drops about one request in seven.

## What it does not read

Each raises at open, or when the page is first needed, and says what the file or the page is:

- pages that are compressed, tiled, of several samples (RGB) or of bits that are no whole bytes: a row of such
  a page is not a byte range. `tiff-shaped-axes-i1043` reads compressed shaped stacks, one time point an array;
- a TIFF without a shaped description (ImageJ, OME, Micro-Manager): the error quotes the description and the
  software tag;
- a stated shape that does not end in page 0's rows and columns, more than three numbers before them, an
  Orientation other than top-left;
- a file whose pages are not as many as the stated shape's, or not all like page 0, or whose strips or IFDs
  lie outside the file (cut short).

## Known limits

- **IFDs that lie between the pages** (a file not written in one call, `contiguous=False`) are walked only as
  far as a read needs, a request an IFD: frame k then costs k requests the first time, and the pages are
  counted only when a read gets to the last. Tested on a local file only.
- **Rows are read full width.** A box of a very wide page costs its rows, not its columns.
- A host that gives no size or ignores Range is staged whole at open (`io.fetch`) and `access` is then
  `file`. Tested on a local server only.
- The frames are in page order because the file says nothing else. A movie whose pages were written out of
  the order they were taken cannot be told from one that was not.
- No zip members, no globs, no pyramid levels, no voxel size, and no check of content: `io` checks the length
  of every body, and these files carry no checksum. The snippet adds no retries to `io`'s own.

## Example

`examples/s-biad3227-sa-pa-biofilm-phase-contrast-stardist.yaml`: two of the record's 598 raw/label pairs, a
movie and a single frame.

| raw | file | stated shape | array | label |
|---|---|---|---|---|
| 0 | `ToleranceAssay/2_wt/replicate_3/pos8/20250528_pos8_phase_cropped.tif` (282,464,426 B) | `[266, 705, 753]` | tyx `[266, 705, 753]` uint16 | `…/20250528_pos8_phase_segmentation-labels.tif`, the same shape |
| 1 | `PAReporter/S2_wt-pSEVA/replicate_1/pos2/20230629_pSEVA_pos2_phase_cropped.tif` (356,788 B) | `[407, 438]` | tyx `[1, 407, 438]` uint16 | `…/20230629_pSEVA_pos2_phase_segmentation-labels.tif`, the same shape |

Tested against `ftp.ebi.ac.uk` when this was written (2026-12-18):

- `harness smoke` on the example binding: ok, raws `[266, 705, 753]` and `[1, 407, 438]`, labels the same, no
  warnings, 3,605,692 bytes in 1 min 6 s: the first block and the IFDs at the end of the two movies
  (2 x 1,446,058), and the two single frames whole (2 x 356,788).
- Reads through the harness's `IO` and loader, each compared with tifffile's own decode of the same page
  (`TiffFile(io.open(url)).pages[t].asarray()`), a 256x256 box and the whole frame:

  | file | frames | equal to tifffile | values |
  |---|---|---|---|
  | pos8 `_phase_cropped.tif`, `[266, 705, 753]` | 0, 1, 133, 265 | yes | 573 to 11,932 |
  | pos8 `_phase_segmentation-labels.tif` | 0, 1, 133, 265 | yes | ids 0 to 3,210 in frame 0, 0 to 2,918 in frame 265; 58 to 66 % background |
  | pos2 `_phase_cropped.tif`, `[1, 407, 438]` | 0 | yes | 5,255 to 32,722, the record's value_range |
  | pos2 `_phase_segmentation-labels.tif` | 0 | yes | 0 to 571, 572 values, 50.6 % background, as the record says |
  | `SAGrowth/S7_wt_SA-growth-estimation/replicate_1/pos18/20240306_control_3_pos18_phase.tif`, an uncropped original, `[258, 2044, 2048]`, 2.16 GB | 0, 200, 257 | yes | 629 to 22,313 |

  Opening each movie cost 1,048,576 bytes; a box of a far frame of the 2.16 GB file 2,097,152 bytes and 5 to
  9 s. Nothing was staged.
- The order of the frames against the deposit's own table: `Annotations_tracking/ToleranceAssay_annotations/
  2_wt/replicate_3/pos8/single_cell_props.csv` numbers its frames 0 to 265 (`frame_number`), 266 as the file has
  pages, and its last row, of frame 265, is label 2918: the highest id of page 265 of the label file as read
  here (page 0's is 3210).
- `harness crop --n 4` on the example binding, as the mia-data worker runs it: 4 crops made, none rejected, no
  errors or warnings, 18,285,756 bytes in 1 min 39 s, `source_access` `chunk`. The crops are of frames 108, 167,
  34 and 139 of raw 0, two placed on an annotation and two at random; the PNGs show the cells and
  `harness preview` draws each label's outlines around them. `harness verify` finds every crop's files
  complete and reports one error a crop, `crop.json has no licence`: the Record block of the issue carries no
  licence, so the test record has none.
- On local files written by tifffile, over the harness's range server, 18 tests: a movie of 40 frames (open
  costs one block and one GET; a far frame two more requests; boxes, single rows and columns, stepped and
  reversed selections, empty ones, a range of t, all equal to the array written; a second open and repeated
  reads cost nothing), one page as `yx`, `tyx` and `tzyx`, `tzcyx` with pages counted in file order, int16,
  uint32, float32 and float64, big-endian, BigTIFF, 7 and 64 rows a strip, a user's description before
  tifffile's, a description that names its axes, IFDs between the pages, a host without Range, a harness
  without `read_many`, and `smoke` and `crop` of a raw/label pair through the harness (crops from four
  different frames). A missing or misfitting `axes`, a description that states more or fewer pages than the
  file has, a file cut short, deflate, tiles, RGB, an ImageJ file and a file that is no TIFF each raise as
  described above.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
