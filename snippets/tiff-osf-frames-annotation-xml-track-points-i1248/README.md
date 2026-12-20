# tiff-osf-frames-annotation-xml-track-points-i1248

One time-lapse sequence kept as a file per frame in a folder of an OSF project (osf.io), as one array `t,y,x`,
and the cell tracks of an `AnnotationDocument` XML marked on the same grid. The urls decide what is read: the
folder's url alone is the raw, the folder's url and an annotation document are a label.

Written for `osf-ysaq2-c2c12-phase-contrast-tracking` (issue #1248): C2C12 phase-contrast sequences, each a child
component `<seq> Data` of an experiment with about a thousand TIFFs `<seq>-<5 digits>.tif`, and per sequence a
`Human <seq> Data.xml` (manual, some cells and their descendants) and a `Computer <seq> Data.xml` (automatic, all
cells). It supersedes nothing: `tiff-osf-folder-canvas-krokicki-109` reads such a folder as z planes, which is right
for the stack of separate pictures it was written for and wrong for a record with time.

## What it reads

**The frames** (one url): the page of the storage of the OSF component that holds them,
`https://osf.io/<node>/files/<provider>` (`<provider>` is `osfstorage` for files kept on OSF itself), e.g.
`https://osf.io/crv4n/files/osfstorage` for the Data component `crv4n`.

- **Why the page and not the API's url.** A binding's urls must be on the record's hosts, and the worker refuses
  one that is not (`host 'api.osf.io' is not one of the record's hosts ['osf.io']`). A record that gives a
  project's page as its `download_url` (`https://osf.io/ysaq2/files/osfstorage`) has `osf.io` alone, and the
  page of a child component's storage is the same form with the component's node.
- The page lists nothing: it is the OSF web app, the same bytes for every node, which asks the OSF API for the
  files in the browser. The snippet reads the node and the provider from the url and asks the API for the listing
  at `https://api.osf.io/v2/nodes/<node>/files/<provider>/`, a JSON:API document, not an HTML index, so
  `harness list` and a glob url cannot stand for the files. The page itself is fetched once an open, so that the
  harness has the bound url's validators and the dataset cache holds it.
- The API's listing url is taken in place of the page too, for a record whose hosts include `api.osf.io`.
- Every page of the listing is read (`links.next`), with `page[size]=100`, the API's largest (a listing url
  that names its own `page[size]` keeps it): it sends 10 entries a page unasked, and api.osf.io refuses requests
  (429) after a couple of hundred.
- A frame file is named `<sequence><number>.tif` (or `.tiff`): the number is the last run of digits of the name.
  **The order in time is the order of those numbers, read as numbers.** The API returns the files in no useful
  order (page 1 of `crv4n` starts at `-00988`), and names sorted as text are not the order either once the digits
  differ in length. The numbers have to run on without a gap and without a repeat; the first may be any number.
  Where this comes from: the record (`<seq>-<frame 5 digits>.tif; the frame number is the time index`), and the
  files themselves, whose `DateTime` tags follow the numbers 5 minutes apart (`-00001` 2009:03:03 21:06:42,
  `-00002` 21:11:42, `-00003` 21:16:42, `-00501` 03:05 14:46:46, `-01013` 03:07 09:26:51).
- The files are single-page TIFFs with one sample per pixel, any dtype and compression tifffile reads. Height,
  width and dtype are the first frame's; a frame that differs raises when it is read.
- The array is `tyx`, `(frames, height, width)`, `access` `plane` (a file per frame), `voxel_size_nm` None: the
  frames' resolution tags are 1/1 without a unit.

**The tracks** (two urls, in either order: the document, and the url of its sequence's folder as the raw has it,
with the raw's params):
an XML whose root is `<AnnotationDocument Version="2.1">`:

```
fs > f name="Cells" > as > a id="1" type="101" > ss fi="0" > s i="0" x="683.665" y="325.039" s="4" [f="I"]
                                                 as > a id="2" ...        (the cells `a` 1 divides into)
```

- A cell is an `a`; its `id` is its label id, unique within its feature (refused otherwise). The label is the
  frames' `tyx` grid, uint16 (uint32 when an id passes 65535), 0 where no cell is marked.
- `s` is the cell in one frame. **`i` is the frame, counted from 0 as `t` is: label frame `t` holds the points
  with `i = t`**, so with files numbered from 1, `i` is the number in the file name minus 1. This rests on the
  counts: `Human exp1_F0011 Data.xml` has points at `i` 0..1012 and its folder the files `-00001`..`-01013`. A
  document with a point at an `i` the sequence has no frame for is refused.
- `x`, `y` are pixels of the frame from its left and top edge; the cell marks pixel `(floor(y), floor(x))`. A
  point exactly on the far edge (`x` = width) is in the last pixel; one outside the frame is refused. Measured on
  frames 0, 250, 500, 750 and 1012 of `exp1_F0011` with the Human points: the standard deviation of the raw in
  15 x 15 pixels around the points averages 297, against 76 at random pixels, 87 with x and y swapped, 89 with y
  from the bottom, 81 with x from the right and 65 on the frame 300 later.
- An `s` with `x="NaN" y="NaN"` has no position and is left out. Computer documents have them (1,407 of 176,884
  entries in `Computer exp1_F0011 Data.xml`, all with state 18 or 11).
- Two cells of a frame in one pixel: the lower id is kept (2 pixels in the Human document of `exp1_F0011`, 4 in
  the Computer one).
- **Not in the array**: the lineage (which `a` is nested in which), the state codes `s` (2, 4, 7, 10, 11, 12, 18
  and others; no file of the project says what they mean, the XSD only that `s` is a byte) and `type` (101
  everywhere).

`open_array` reads the page, the listing and the first frame's header (the file whole, 2.9 MB), and for a label the
document, which is read as a stream. `read` fetches the file of the frame it is asked for; the last frame is kept.

## Params, and how each is chosen

None needs `harness describe`: bind without a param and the error says what the folder or the document offers.

- `count` (needed by every array): the number of frames. Bound without it, open raises with what the folder
  holds, e.g. `1013 frame files exp1_F0011-<number>.tif numbered 1..1013 (glob 'exp1_F0011-*', count: 1013)`.
  Another number of files fails the open, so a folder that changes is noticed instead of shifting `t`. The
  sequences differ (1013, 1044, 1063 frames), so each raw has its own; a label takes its raw's.
- `glob` (optional): fnmatch pattern over the file names of the folder. Without it every numbered TIFF of the
  folder is a frame. Needed when a folder holds several sequences: the error names each with its glob. A label
  takes its raw's.
- `feature` (label, optional): the `name` of the `f` to mark. Not needed when one feature has points. A document
  with several raises and lists them: `Human Full Annotation_exp1_F0009 Data.xml` has `'Annotate Cell Center'
  (63 cells, 13301 points at frames 0..1012, 10245 of them interpolated)` and `'Annotate DarkSpot Center' (718
  cells, 103668 points ...)`, with ids that restart in each.
- `interpolated` (label, default true): false leaves out the points with `f="I"`, which the annotation tool
  filled in between the frames an annotator set (11,185 of the 17,981 points of the Human document of
  `exp1_F0011`).
- `radius` (label, default 0): pixels. 0 marks one pixel per cell; R marks the disc of pixels within R of it,
  nearest cell first, the lower id of two equally near. The document gives a position and no size.

For a label, pair the sequence with the document of the **same experiment**: every experiment has an
`exp1_F0001`, and nothing in a document names its sequence. The check on `i` catches a pairing only when the
document is longer than the sequence.

## Known limits

- **Computer coordinates may be one pixel off.** In three Computer documents (424,842 points) no `x` or `y` is
  below 1 and the largest are 1391.5 and 1039.5, which fits centroids counted from 1 at the first pixel's centre
  as well as from 0 at its edge; the Human documents reach 0.0. Both are read as from 0 at the edge, so a
  Computer point may be marked one pixel right of and below where a 1-based reading puts it.
- **A partial label.** The Human documents follow a few cells and their descendants (4 at the start of
  `exp1_F0011`, 38 at its end, among some 450 cells); 0 means no tracked point here, not no cell. The Computer
  document of `exp1_F0011` ends at `i` 1002: frames 1003..1012 of its label are empty.
- **Rate limits.** A frame costs files.osf.io two requests (the HEAD and the GET of `io.fetch`, redirected to the
  object storage), and api.osf.io one per listing page; both hosts answer 429 after a couple of hundred requests
  in a few minutes, which the harness waits out. Opening a sequence of 1013 frames (11 pages) took 30 to 60 s.
- **Where the files are read.** A frame is read from the `links.upload` url of its listing entry (its storage
  url, `https://files.osf.io/v1/resources/<node>/providers/<provider>/<id>`), which is where `links.download`
  (`https://osf.io/download/<id>/`) redirects to. The job needs `osf.io` (the page, and a document given as
  `https://osf.io/download/<id>/`), `api.osf.io` (the listing), `files.osf.io` and the storage host the latter
  redirects to.
- **Whole files.** A frame is fetched whole: at 2.9 MB a range read saves little (the harness reads 1 MiB
  blocks) and costs the host more requests.
- **A changing listing.** The listing's JSON carries each file's download count and has no ETag; a count that
  gains a digit between the HEAD and the GET of a page fails that open with a length error, and a rerun reads it.
- One folder, no subfolders, at most 200 listing pages. No colour and no multi-page frames.

## Tested on

`examples/osf-ysaq2-c2c12-phase-contrast-tracking.yaml`: sequence `exp1_F0011` of experiment 090303-C2C12P15,
raw and two labels `tyx (1013, 1040, 1392)`, raw uint16, labels uint16.

- Frame 987 equals `exp1_F0011-00988.tif` downloaded by itself, whole and on a 256 x 256 box.
- Every frame of both labels equals an independent reading of the document (ElementTree, `int(y)`, `int(x)`,
  lower id on top): Human 17,979 marked pixels of 17,981 points, Computer 175,473 of 175,477.
- Bound by the page (`https://osf.io/crv4n/files/osfstorage`) and by the API's listing url, the raw's frames 0
  and 987 and frames 0, 500, 1002 and 1012 of both labels are equal.
- `harness smoke` ok; `harness crop --n 4` made 4 crops with both labels, no error.
