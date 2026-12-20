# tiff-frame-files-trackmate-xml-time-series-i1405

One field of a time lapse kept as **a TIFF file per frame and channel**, as one array with a `t` axis, and the
**TrackMate XML** that tracks the field's cells, painted on the same frames as instance ids (`tyx`).

Written for issue 1405, `lfct-low-frame-rate-cell-tracking`: 53 fields of four cell lines in the zips
`MCF10A.zip`, `MDA-MB-231.zip`, `HEK293T.zip` and `%20U87.zip` of Zenodo record 20186357. A field is

```
<Line>/<10|20>/Raw_images/Phase_contrast/<FLD>/pc_NNNN.tif          one file per frame, phase contrast
<Line>/<10|20>/Raw_images/Fluorescent_channel/<FLD>/rfp_NNNN.tif    one file per frame, H2B-mRuby
<Line>/<10|20>/Annotation/FLD_<n>.xml                               TrackMate 8.1.6 or 7.14.0, one document per field
```

Each frame file is a single-page ImageJ TIFF, 904 x 1224, `uint8`, uncompressed in the TIFF, the zip member
deflated. Before this snippet `tiff-zip-channel-files-krokicki-104` read these files as z planes, which a record
with time may not be, and `trackmate-xml-spot-polygons-frame-i1017` read one frame of such a document and refused
its spots without an outline (5,498 of the 21,456 spots of the two documents read whole).

## What the urls are

| urls | array |
|---|---|
| the frame files of one field | the raw: `tcyx` with `channels`, `tyx` for the files of one series |
| the same urls and the field's one `.xml` | the label: `tyx` on the raw's frames |
| one page of the record that lists the field, with either list above in `files` | the same two arrays, for a record whose hosts do not include the files' |

Files are told apart by their names' endings (`.tif`/`.tiff`, `.xml`), so nothing is fetched to sort them. Zip
member globs (`<zip>::<glob>`) and plain urls are taken; a glob that matches nothing raises with what the zip
holds. Left out of what a glob matches: macOS's twins (`__MACOSX/...`, `._pc_0000.tif`, which match the glob of
the file they describe) and `.DS_Store`. Any other file (`movie.py`, the `Video/*.mp4`) raises with its name:
narrow the glob.

The frame files form **series**: the files of one folder whose names differ only in the number they end with.
A series' name is its folders and the file name before that number, e.g.
`' U87/10/Raw_images/Phase_contrast/FLD12/pc_'`. A series is one channel.

## Files on a host that is not the record's (`files`)

A binding's urls must be on the record's hosts, and the worker refuses one that is not: the first binding of
this dataset had the Zenodo members as its urls and its test crops failed with `host 'zenodo.org' is not one of
the record's hosts ['davislab.github.io']`. The record's `download_url` is a page of the dataset's site,
`https://davislab.github.io/LFCT-dataset/mcf10a.html`; the site has a page per cell line (`mcf10a.html`,
`hek293.html`, `mdamb.html`, `u87.html`) that lists the line's fields by magnification, each with links to
Clemson Box, and names the Zenodo deposit nowhere. The record names it in its notes, as the paper's data DOI.

For such a record the binding is

```yaml
urls: ['https://davislab.github.io/LFCT-dataset/u87.html']
params:
  files: ['https://zenodo.org/records/20186357/files/%20U87.zip:: U87/10/Raw_images/*/FLD12/*_[0-9][0-9][0-9][0-9].tif']
  channels: [Phase_contrast, Fluorescent_channel]
```

- **`files`** is the list the urls otherwise are: the frame files and, for a label, the `.xml`. Everything this
  README says of the urls holds for it (globs, series, `channels`, the label's checks).
- **The one url is the page of the record that lists the field**, and it is read (26 to 41 KB for the four
  pages, 2 MB at most): its text, without tags, scripts and styles, must hold a word that is the name of the
  folder the frame files are in, letters and digits compared, so the page's `FLD_12` is the folder `FLD12`.
  Otherwise `open_array` raises with the names of that form the page does hold (`'FLD_3', 'FLD_4', ...`). A url
  that is a `.tif`, an `.xml` or a zip member, or several urls, raise with the two forms.
- The files are read through `io` as before, so the job's host list and byte cap hold for them: a job that is
  not granted `zenodo.org` fails with `host_not_allowed` naming it (tested).
- **Which form to bind.** Where the files' host is one of the record's, the files are the urls and `files` is
  left out. Where it is not, the record or the issue names the deposit, and the job is granted its host: the
  page and `files`, with the reason. `csv-points-targz-member-mrc-grid-i630` binds an archive on Zenodo the same
  way (`archive`).
- **What the page check does not show.** It finds a page that does not list a field of that name (the site's
  index, or `mcf10a.html` for `FLD12`). It does not prove the files are the page's field: `FLD_4` is a field of
  three of the four cell lines, and the page's own links go to Box, whose files this snippet does not read. That
  the Zenodo deposit is the site's dataset rests on the record's notes and on the two listing the same fields
  (`U87`: 10x 12, 13, 17, 19 and 20x 1 to 4 on the page and in the zip).

## The raw

- **Frames.** Frame t is the file with the t-th number of its series, the numbers read **as numbers** from the
  end of the names (`pc_0007.tif` is 7). The zip's directory is in no useful order and is not used. The numbers
  must run on without a gap and be the same in every channel; otherwise `open_array` raises with each series'
  file count and numbers (`385 files, numbered 0..383, 385`). The first number may be 0 or 1: the fields under
  `10/` are `pc_0000.tif ..`, those under `MCF10A/20/` and `MDA-MB-231/20/` are
  `A1_01_1_1_Phase Contrast_001.tif ..` and `A1_01_2_1_RFP_001.tif ..` (the two `RFP` files opened are plain
  little-endian `uint16` TIFFs of the plate reader, 904 x 1224). A raw takes either; a label only the first (below).
- **Channels.** `channels` names the series of the c axis in order, each by a text found in the name of exactly
  one series: `[Phase_contrast, Fluorescent_channel]` works for every field of the deposit, whatever its files
  are called. With several series and no `channels`, `open_array` raises and lists the series; an entry found in
  no series or in two raises with the same list. That error is how the param is chosen.
- **Shape, dtype, voxel size.** `(frames, channels, rows, columns)` from the listing and the first file's
  header, which is the only file read at open. Every other file is held to it when it is read (one grey page,
  the same rows, columns and dtype; RGB, palette and multi-page files raise). `voxel_size_nm` is what an ImageJ
  TIFF states with a unit of length, else `None`: these files state none.
- **Access and cost.** `plane`: a read names one frame and reads that frame's file of each channel asked for. A
  deflated member cannot be read in part and is fetched whole (0.4 to 0.7 MB here, 1.1 MB unpacked); a stored
  member or plain url with an uncompressed page is read by range, only the rows asked for. The channels of the
  frame last read are kept, so reading a frame channel by channel fetches nothing twice.

## The label

The document is `<TrackMate>` holding

| element | read as |
|---|---|
| `<Settings><ImageData width height nslices nframes pixelwidth pixelheight>` | the grid the spots are on; checked against the frame files |
| `<Model spatialunits>` | the unit of `pixelwidth` and `pixelheight`, for the voxel size |
| `<Model><AllSpots><SpotsInFrame frame="t">` | the spots of frame t, counted from 0 |
| `<Spot ID POSITION_X POSITION_Y RADIUS VISIBILITY [ROI_N_POINTS]>[x0 y0 x1 y1 ...]</Spot>` | one spot: its number, its centre, and its outline where it has one |
| `<Model><AllTracks><Track TRACK_ID><Edge SPOT_SOURCE_ID SPOT_TARGET_ID>` | which spot follows which |

It is parsed as a stream at open (1.3 s for the 48.7 MB of `U87/10/Annotation/FLD_12.xml`); spot features other
than those named, `<Log>`, `<FilteredTracks>`, `<GUIState>` and `<DisplaySettings>` are not used. A DOCTYPE,
another root, a document without `<Model>`, `<ImageData>` or `<SpotsInFrame>`, two spots with one ID, and an
edge to a spot that is not in `<AllSpots>` raise with what was found.

- **Which frame.** Label frame t holds the spots of `<SpotsInFrame frame="t">`, and is frame t of the raw: the
  label is bound with its raw's urls and `channels`, so it has the raw's frames in the raw's order, and the
  document must count them: `<ImageData nframes height width>` must equal the number of frame files and the
  first file's rows and columns, otherwise `open_array` raises with both. TrackMate counts frames from 0 on the
  stack it was run on (`FLD_12.tif`, a stack of masks of the field, `nframes="385"`), and the frame files are 385
  numbered 0..384, so frame t is file number t. Measured on `U87/10` FLD12: the H2B-mRuby mean under the label
  of frame 1 is 31.3 on `rfp_0001.tif` and 28.1 on `rfp_0000.tif`; under the label of frame 0 it is 29.0 on
  `rfp_0000.tif` (19.6 outside it), 28.5 on `rfp_0001.tif`, and 20.4 and 20.5 on `rfp_0000.tif` flipped along y
  and along x. A `<SpotsInFrame>` past `nframes` raises; a frame without spots is an empty frame.
- **Only on files numbered from 0.** Where the frame files are numbered from 1, `open_array` raises for the
  label: whether frame t of the document is then the file numbered t or the t-th file is not established.
  `MCF10A/20/Annotation/FLD_102.xml` (TrackMate 7.14.0) states `nframes="385"` for 385 files numbered 1..385,
  which fits the t-th file, but its frame 0 has no spot while frames 1.. have, which fits the file number; the
  H2B-mRuby under its labels of frames 1 to 3 does not differ from the background on `..._RFP_001.tif` and
  `..._RFP_002.tif`, so the two files fetched decide nothing. One frame off would be a wrong label on every
  frame, so these labels wait for evidence (see Limits).
- **Which field.** The same field number occurs under several folders (`10/` and `20/`), with the same grid and
  sometimes the same number of frames, so the grid check cannot tell them apart. The document must lie at
  `<folders>/<any folder>/<name>.xml` and each series in a folder called `<name>` (letters and digits compared:
  `FLD_12.xml` goes with `FLD12/` and with `FLD_12/`) somewhere under the same `<folders>`. Anything else raises.
- **What a spot paints.** Positions are in the document's units; a vertex or centre in pixels is the position
  over `pixelwidth` (`pixelheight`), where a whole number is the **centre** of a pixel: column x, row y.
  - A spot **with an outline** (`ROI_N_POINTS` vertices as the element's text, relative to `POSITION_X/Y`: the
    cell outlines of the mask detector) paints the pixels whose centre is inside the polygon by the even-odd
    rule, a centre on an edge going to the polygon on its right. This is the rule of
    `trackmate-xml-spot-polygons-frame-i1017`, where it was measured against TrackMate's own pixel counts.
  - A spot **without an outline** (no `ROI_N_POINTS`, no text: set by hand, `QUALITY="-1.0"`) is a centre and a
    `RADIUS`. `no_outline: disc` (default) paints the pixels whose centre is no further from the spot's than
    `RADIUS`, the circle TrackMate draws for it; `no_outline: point` the one pixel the centre falls in. The disc
    is not the cell's outline: in `FLD_12.xml` the radii are 5 to 8.8 pixels (79 to 243 pixels of area) where
    the outlined cells of frame 0 average 2,794. A spot with `ROI_N_POINTS` and text that are not that many
    pairs of numbers, three at least, raises.
  - Spots with `VISIBILITY="0"` (removed by the document's spot filters) are not painted; this deposit has none.
  - Marks are cut at the grid's edges. Where two marks of a frame cover one pixel the lower number stays.
- **Values** (`ids`). 0 is background.
  - `cell` (default): one number per cell, the same in every frame the cell is followed through and a new one
    for each daughter of a division. It is the `ID` + 1 of the first spot of the run of spots linked one to one;
    an edge runs from its earlier spot to its later one whichever way it is written, and a run ends where a spot
    has two successors or two predecessors. A spot on no edge holds its own `ID` + 1. No two cells of a frame
    share a number.
  - `track`: the `TRACK_ID` + 1 of the spot's track. The daughters of a division stay in their mother's track
    (42 divisions in `U87/10` FLD_12, 5 in `U87/20` FLD_4), so one number can be several cells of a frame. A
    visible spot of no track raises.
  - `spot`: the spot's `ID` + 1, another number in every frame.
- **Shape, dtype, voxel size.** `(nframes, height, width)`; `uint16` while the highest number the document can
  give fits, `uint32` above, the same for every frame. `voxel_size_nm` is `pixelheight`/`pixelwidth` in the
  Model's `spatialunits` when that is nm, µm or mm, else `None`; these documents say `pixel`.
- **Access and cost.** `plane`, and a read costs no bytes: `open_array` fetches the document (deflated, 11.0 MB
  for the 48.7 MB of `U87/10` FLD_12, 2.3 MB for `U87/20` FLD_4) and the first frame file, which the raw has
  read. A read fills only the box it is asked for; a whole plane takes about 25 ms.

## Params

| param | on | chosen from |
|---|---|---|
| `files` | raw and label | set only where the files' host is not one of the record's: the urls the record or the issue gives for the files; the label's are its raw's and the `.xml` |
| `channels` | raw and label | the error raised without it, which lists the series; the label takes its raw's |
| `ids` | label | `cell` unless tracks (lineages) or single spots are wanted |
| `no_outline` | label | `disc` unless only centres are wanted |

No param needs `harness describe`: a missing or unfitting one raises with the choices.

## Tested on

`examples/lfct-low-frame-rate-cell-tracking.yaml`: `U87/20` FLD4 (289 frames) and `U87/10` FLD12 (385 frames,
whose frame 0 has 8 spots without an outline), raw and label each. Each array is bound by the U87 page of the site with its files
in `files` (above). `harness smoke`:
raw `[289, 2, 904, 1224]` and `[385, 2, 904, 1224]`, labels `[289, 904, 1224]` and `[385, 904, 1224]`, no errors.
`harness crop --n 4` made two crops of each field (frames 1 and 362), and in `harness preview` the outlines lie on
the cells of the phase-contrast frames, at frame 362 as at frame 1. That was with the files as the urls; bound by
the page, `harness smoke` gives the same shapes and `harness crop --n 4` four crops without an error, and the raw
of FLD12 with the files as its urls opens as before.

Refusals of the page form, each run through `harness smoke` on the real page and zip: `mcf10a.html` and
`index.html` for the files of `U87/10` FLD12 (the first lists the MCF10A fields, the second nothing like it), two
urls, a zip member as the url, `files` that is not a list, the page without `files`, and a job granted
`davislab.github.io` alone (`host_not_allowed`: `zenodo.org`). A page that does not exist is the host's 404.

## Limits

- No label for the fields whose frame files are numbered from 1: the 9 of `MCF10A/20/`, the 6 of
  `MDA-MB-231/20/` and, by the listing, `HEK293T/10` FLD_5 and FLD_6 and two more fields of `HEK293T/10`
  (1..384 in both channels). Their raws are read. What would settle it is a frame pair in which the cells have
  moved, compared under the labels of both candidate frames, as was done for `U87/10` FLD12 above; a snippet
  that supersedes this one can then take those documents.
- Zenodo answered about one request a minute while this was written, so of `MCF10A.zip` only one document and two
  frame files were opened, and of `MDA-MB-231.zip` and `HEK293T.zip` only the listings. A file that is not the
  first file's size and dtype raises when it is read.
- One field per array: frame counts differ between fields (230, 289, 384, 385, 433 in the four zips' listings),
  and a document is of one field.
- Four of the 53 fields are refused as `tcyx` because their channels do not have the same frames, by the zips'
  listings: `HEK293T/10` FLD_3 and FLD_4 (pc 1..384, rfp 0..384), FLD_5 (pc 1..307, rfp 1..384) and FLD_6 (pc
  1..381, rfp 1..384). One series of such a field can be bound by itself (`tyx`, urls of that folder); which
  frames its document counts is then what the label's check reports.
- A time lapse with missing frame numbers is refused, not presented with a gap.
- A document made on a z-stack (`nslices` > 1) is refused. Track filters (`<FilteredTracks>`) are not applied:
  every visible spot is painted.
- Lineage (which cell divided into which) is not in the array; `ids: track` gives a lineage one number.
