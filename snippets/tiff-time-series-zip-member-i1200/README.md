# tiff-time-series-zip-member-i1200

Reads one time-lapse TIFF with `tifffile`, from a zip member (`<zip url>::<member>`) or a plain URL, and
presents **the whole series as one array with a `t` axis**: `tyx` when every page is a frame, `tzyx`, `tcyx` or
`tzcyx` when a frame has planes or channels, `tyxc` when a page has samples (RGB). Exactly one URL per array.
The URL is opened as it is written: no glob, so a member name with `[495-560]` in it is that name.

Why it exists: the readers of one TIFF before it either present one time point (`tiff-zip-member-timepoint`,
`tiff-zip-member-timepoint-dtype-i1147`: `an Array has no time axis; set params.t`) or present the frames as z
planes (`tiff-multipage-zip-glob-lazy-i1142`, `tiff-timelapse-stacks-http-glob-i938`). A record with time is
bound to neither (SPEC §2). And the files it was written for do not say `T` where tifffile looks: ImageJ
stacks whose header counts the frames as slices, and single files of a two-file OME-TIFF set, which tifffile
reads as two channels with the absent one zeroed.

## Which pages are which frames

Taken from what the file says, in this order. `open_array` reads headers and metadata only.

1. **`params.axes`**, when the binding sets it (below).
2. **An OME-TIFF** (OME-XML in the first page's ImageDescription, no ImageJ header). The snippet reads the
   XML itself (tifffile is opened with `is_ome=False` and never opens another file of a set): `SizeT`,
   `SizeZ`, `SizeC`, `DimensionOrder` and the `TiffData` blocks of the one Image. Each block that points at this
   file (no `UUID`, or the `UUID` of the document's root; with no root UUID, the member's own file name) places
   a run of pages, from its `IFD` on (0 by default), at consecutive planes in `DimensionOrder` from its
   `FirstT`/`FirstZ`/`FirstC` on; without `PlaneCount` a block with an `IFD` is one plane and one without is
   every page from there on, and a file without blocks holds every plane in order. Planes that blocks put in
   other files are not in the array: a file that holds one channel of `SizeC=2` is `tyx`, with no c axis. The
   file must hold every `t` (and every `z`) of the Image, each plane once.
3. **An ImageJ TIFF**: the header's `frames`, `slices` and `channels` as tifffile maps them (`TZCYX`), with
   one exception. ImageJ counts the pages of any stack it opens without metadata of its own as slices, and
   keeps the description of the file it opened in the `Info` tag. When the header states slices only (tifffile
   `ZYX`) and the `Info` tag holds OME-XML with `SizeZ=1`, `SizeT` equal to the number of pages and the pages'
   `SizeY` and `SizeX`, the pages are the frames of that series and the array is `tyx`.
4. **Any other TIFF**: tifffile's series axes (`T` → `t`, `Z` → `z`, `C`/`S` → `c`, `Y`, `X`; axes of
   length 1 other than y/x dropped). tifffile's unnamed page axes (`I`, `Q`) are not called anything.

A file that states no time axis longer than one frame by these rules is **refused**, never presented as a
stack, with everything it does state in the message:

`<url>: the file states no time axis longer than one frame: tifffile axes 'ZYX' (84, 255, 255), uint16; ImageJ
header images=84 slices=84; OME-XML in the ImageJ Info tag: SizeT=100 SizeZ=1 SizeC=2 SizeY=255 SizeX=255
DimensionOrder=XYTZC. tiff-time-series-zip-member-i1200 presents a time series. If the record says its pages
are frames, set params.axes, one letter of tczyx for each of the 3 axes (84, 255, 255) (e.g. 'tyx', with a
reason in the binding); a file without time is another snippet's`

**Frame order.** Frame i is what the file gives time index i: the page order of an ImageJ stack (ImageJ
writes a hyperstack's pages channel fastest, then slice, then frame), `FirstT` of an OME-TIFF's TiffData,
the page order of a file read with `axes`. Nothing is sorted by name; there is one file. A label movie bound
through this snippet pairs with its raw by that index, and the snippet, which opens one array, cannot check it.

## Params

Chosen from the record and from this snippet's own errors; no other tool is needed.

- `axes` (optional): one `tczyx` letter per axis of the file's pages in file order, as tifffile lays them
  out without OME-XML (the ImageJ header's axes, or one axis of all pages for any other file; axes of length 1
  other than y/x dropped), then the page's own axes: `tyx` for a file of n pages that are frames. An axis of
  pages must be `t`. Use it when open refuses the file as above and the record says the pages are frames (a
  time-lapse saved as a plain multi-page TIFF; an ImageJ stack of slices without OME-XML, or one that was
  shortened so that its page count is no longer the `SizeT` of its Info), or when the stated axes are wrong,
  and give the reason in the binding. A wrong number of letters, letters outside `tczyx`, axes without y and x, and axes without a
  `t` on a page axis raise with the file's axes, shape, ImageJ header and OME-XML sizes. With `axes` the
  OME-XML is not used for the layout, only for the voxel size.

## What the array is

- **Values** as stored, in the file's dtype and the native byte order (a big-endian file's values are
  unchanged). No conversion: a label movie stored as floats is refused by the harness, not converted here.
- **Voxel size.** ImageJ's own calibration where the header has one (`unit` + `X/YResolution`, `spacing` for
  z); otherwise the OME-XML's `PhysicalSizeX/Y/Z` (micrometres unless a unit attribute says otherwise), from
  the ImageDescription or from the ImageJ `Info` tag, when its `SizeY` and `SizeX` are the pages'. `None` when
  the file says neither (plain TIFF resolution tags describe print size). Time has no entry, and the frame
  interval is not read.
- **Access.** A stored zip member or a plain file on a server that honours Range is opened with `io.open`
  (`access: plane`): the header, the IFDs and the rows asked for. A deflated member (or a server without
  Range) raises `NeedsFetch` and is staged whole with `io.fetch` (`access: file`), because it cannot be read
  in part.
- **Reads.** A region names one frame (`t` is an index; a slice or a missing `t` raises). Of that frame's
  page(s), an uncompressed page whose strips lie one after the other gives only the bytes of the rows asked
  for; a page compressed in strips (LZW, deflate, PackBits, with or without predictor) only the strips that
  hold them; a tiled page, a JPEG page and a compressed page with separate sample planes are decoded whole by
  tifffile and cut. No page of another frame is read. An ImageJ stack over 4 GB (one IFD, the pages behind it)
  is read by the pages' place in that run.

## Known limits

- One file. A series spread over files (a file per frame, a multi-file OME-TIFF with a file per time point)
  is refused, naming the other files; it is not joined.
- A file of a multi-file OME-TIFF set gives the planes it holds; which channel index of the set that is, is
  not in the array.
- One Image per OME-TIFF, all pages of one shape; an OME-TIFF with channels both as pages and as samples per
  pixel is refused. Only `series[0]` of other files; pyramid levels are ignored.
- An ImageJ stack whose Info OME-XML does not have exactly its page count as `SizeT` (a shortened or
  resliced stack) is refused without `axes`: the snippet does not guess which frames were kept.
- The OME-XML in an `Info` tag describes the file ImageJ opened. The rule above trusts it only for the page
  axis and the pixel size, and only when the page count and page size are still the ones it states; a stack
  that was cropped to the same size or re-ordered in ImageJ afterwards would not be noticed.
- No `dtype` conversion, no `channel` selection, no single time point (`tiff-zip-member-timepoint-dtype-i1147`
  has those, for a record without time). It supersedes nothing: the readers above stay for files without time.
- A generic multi-page TIFF makes tifffile read every IFD at open, as does an OME-TIFF here; over HTTP that
  can cost one 1 MiB block per IFD when IFDs are spread through the file.
- Columns are cut after the rows are read: a narrow box costs its rows at full width.
- `voxel_size_nm` units other than nm/µm/mm are treated as unknown.

## Example

`examples/zenodo-3257654-drosophila-laser-ablation-kymographs.yaml`: Zenodo 3257654, laser ablation movies of
Drosophila embryo epithelia (E-cadherin:GFP), 15 movies as deflated members of one 61.6 MB zip. Each movie is
one raw array, `tyx` uint16, `access: file`:

| files | what they are | how the axes are found | shape |
| --- | --- | --- | --- |
| E2PSB1, E5PSB2, E8PSB1 | little-endian OME-TIFF (Imspector, schema 2008-02), `XYTZC`, `SizeC=2`, TiffData `FirstC=0` here and `FirstC=1` in a `[560+] _C5` file that is not in the zip; 16 strips a page | OME-XML | (100, 255, 255) |
| PSB1E1, PSB4 | the same | OME-XML | (60, 255, 255) |
| 190216E4PSB1, 190216E5PSB2, 190216E6PSB1, 190216E8PSB1 | big-endian ImageJ 1.51n stack, `images=100 slices=100`, Info OME-XML `SizeT=100 SizeZ=1` | Info tag | (100, 255, 255) |
| e1_PSB8, e4_PSB11, e4_PSB12 | the same with 60 pages | Info tag | (60, 255, 255) |
| e3_PSB9, e3_PSB10 | the same, `SizeX=SizeY=256`, `PhysicalSizeX/Y=0.168047` | Info tag | (60, 256, 256) |
| 190216E5PSB1 | ImageJ stack of 84 pages whose Info OME-XML says `SizeT=100` | `axes: tyx` in the binding | (84, 255, 255) |

Voxel size is y, x 168.627 nm (168.047 nm for the two 256 x 256 movies), from `PhysicalSizeX/Y`; the TIFF
resolution tags are empty and the ImageJ headers carry no unit.

Tested on that data:

- `harness smoke`: ok, 15 raw shapes as in the table, no warnings, no errors, 59,336,399 bytes fetched from an
  empty cache (the 15 members, staged whole).
- `harness crop --n 4`: 4 crops made, none rejected; the crops are whole 255 x 255 frames at t 91, 83, 51 and
  17 of E2PSB1 and show the cell membranes. `harness verify` reports one error per crop, `crop.json has no
  licence`: the Record block of the issue carries no licence.
- Every frame of every movie, read through the snippet one `t` at a time, equals tifffile's own reading of
  the staged file (for the five OME-TIFFs, channel 0 of tifffile's `CTYX`, whose channel 1 is the zeros it
  puts for the absent file); a box with a stepped column slice of the last frame equals the same cut.
- Frame order: the correlation between frames of a movie falls with their distance in every movie (mean over
  the 15: 0.67 at 1 frame apart, 0.64 at 5, 0.52 at 20), so the page axis is a continuous series. In six
  movies frames 2 apart correlate slightly more than neighbours (0.63 against 0.58 in E8PSB1); the frames
  carry line noise.
- Without `axes`, 190216E5PSB1 raises the message quoted above.

Checked against files written by tifffile over a local range server, through the harness's loader (36
cases): big-endian ImageJ `TYX` against the source data (whole frames, boxes, stepped, reversed and empty
slices, a row; `t` as a slice, missing or out of range raises) and the bytes fetched for a box (the rows, not
the page); an ImageJ `TZCYX` hyperstack; ImageJ `ZYX` stacks with an Info OME-XML that agrees (read as `tyx`,
voxel size from it) and with ones that do not (`SizeT` or `SizeY` different, `SizeZ` = the page count, none,
unparsable: refused, and read with `axes: tyx`); OME-TIFFs written by tifffile as `TYX`, `TZCYX`, `TCYX`,
`TZYX`, `ZTYX` and `CTYX` against tifffile's own OME reading; hand-written OME-XML in all six
`DimensionOrder`s, with one TiffData per page in a shuffled frame order, and as one channel file of a two-file
set (`FirstC` 0 and 1); the refusals (a file per time point, blocks that do not fit the pages, two pages at
one plane, an OME z stack, a single page, plain pages without `axes`, `axes` of the wrong length, without `t`
or with `t` on a page's own axis); pages in many strips, LZW and deflate strips with a predictor, tiles; RGB
frames (`tyxc`); a shaped `TYX` file; stored (`plane`) and deflated (`file`) zip members with `[495-560]` in
the name; an ImageJ stack behind one IFD.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
