# tiff-clips-zip-glob-onehot-box-csv-tzyx-i1651

A **set of short movie clips**, each a multi-page grey TIFF whose pages are its frames, as **one array `tzyx`**:
`t` is the frame within a clip and `z` is the clip. And, as its label form, the **one-row table** that goes with
each clip, painted on the same grid.

Written for issue 1651 (Zenodo 6371668, the HeLa training patches of the Oneat action-classification network):
5,220 clips of 5 frames of 64 x 64 float32, each a deflated member of one zip, each with a `.csv` of the same
name that holds its class and box.

```
Oneat_trainng_data_hela_cells.zip
  Patch_ch_hela_brightfield/20210904_TL2 - R05-C03-F0_ch_2Division0shift[0, 0].tif   5 pages of 64 x 64 float32
  Patch_ch_hela_brightfield/20210904_TL2 - R05-C03-F0_ch_2Division0shift[0, 0].csv   0.0,1.0,0.5,0.5,0.5,1.0,1.0,1.0
  ...  870 such pairs here (tag ch_2), 4,350 in Patch_ch_hela_flou/ (tags ch_0, 1, 3, 4, 5), and two .npz per folder
```

| urls | array | axes, shape, dtype |
|---|---|---|
| `...zip::Patch_ch_hela_brightfield/*.tif` | raw | `tzyx` (5, 870, 64, 64) float32 |
| the same, and `...zip::Patch_ch_hela_brightfield/*.csv` | label | `tzyx` (5, 870, 64, 64) uint8 |

## Why `tzyx`, and what z means

The clips are separate movies, cut around separate events. Laid end to end they would read as one series (or as
one stack) that jumps from one event to an unrelated one every 5 frames; one array per clip would be 5,220 raws
in a binding. So:

- **t is time within a clip.** Frame i is page i of the file, the order the pages have in it. For the Oneat
  patches that is the order the frames were taken: `MovieCreator` writes `image[t - size_tminus : t + size_tplus + 1]`
  around the event as one array. Every clip of an array has the same number of frames.
- **z is the clip, not depth.** Plane k along z is clip k of the files the urls stand for, **sorted by url**.
  The order carries no meaning (it is the order of names as text: `Division0`, `Division1`, `Division10`), and
  neighbouring planes are unrelated clips. A region with one t and one z is one frame of one clip; the t of one
  z are the frames of one clip. A crop with a size along z would hold unrelated clips: bind for crops of a
  plane, or with a size along t.

No two clips are joined in time and no frame is presented as a z plane.

## urls

Any number of urls, each `<zip url>::<member name or glob>`, a plain URL, or `<directory url>/::<glob>`. The
files are told apart by the end of their names (case ignored):

- **`.tif` / `.tiff` only: the raw.**
- **`.tif` / `.tiff` and `.csv`: the label.** Name the clips exactly as the raw's binding names them, and the
  tables beside them (`<folder>/*.tif` and `<folder>/*.csv`). The clips give the grid and the order, so plane k
  of the label is the row of clip k of the raw. Every clip must have the table of the same name up to the
  extension, and every table a clip; otherwise the error says how many of each are left over, with examples.
- Anything else among the matches (the `.npz` of the same folders, under `<folder>/*`) raises with the files:
  narrow the glob.

**Names and globs.** A member is taken **verbatim** when the zip has a member of exactly that name, whatever
characters it holds: `...shift[0, 0].tif` names that file, although `[0, 0]` is a character class to fnmatch.
Any other member is a glob over the zip's names as `io.expand` reads one (fnmatch, case-sensitive, `*` also
crosses `/`). In a glob, write `[[]0, 0]` to match `[0, 0]`, or let `*` cover it. A name or glob that matches
nothing raises with what the container holds: its names with every number as `#`, each with its count and an
example. That list is how the urls are chosen; `harness list <zip url>` gives the full names.

## params

None. Every choice is in the urls.

## What it reads

**A clip** is a TIFF (classic or BigTIFF, either byte order) that tifffile reads as one series of grey pages,
one per frame: pages that name no axis (a plain multi-page file, tifffile axes `QYX` or `IYX`, as the Oneat
patches with their `{"shape": [5, 64, 64]}` description) or a named time axis (`TYX`); a single page is a clip
of one frame. A file that says its pages are something else (ImageJ slices `ZYX`, channels, RGB samples, pages
of several sizes) raises with the axes and shape it states. That the pages of a file without axes are time is
the binding's claim, made by choosing this snippet, and its reasons say where the record states it.

**The array** has the first clip's frames, page size and dtype (native byte order). Opening reads the zip's
directory and the first clip, nothing else: the directory that `io` offers has names and no sizes, and 5,220
headers are 5,220 requests. Every other clip is checked against the first when a plane of it is first read, and
one that differs raises with its url and what it holds (bind those that differ as another array).

**A read** takes the frame and the clips it is asked for: for each clip under the box, page t, rows y, columns
x. A deflated member cannot be read in part and is fetched whole with `io.fetch` (82,904 bytes a clip here, one
request, kept in the cache), so `access` is `plane`: a read costs the file of its plane's clip. A stored member
or a plain URL is read by range, the rows asked for of an uncompressed page (`chunk`). `access` is what the
first clip needs. `voxel_size_nm` is None: the clips state no pixel size and no frame interval.

## The label

Each table is one headerless comma-separated row (blank lines and `\r\r\n` endings are ignored):

```
<one-hot of K classes>, x, y, t, height, width, confidence        K = fields - 6
0.0,1.0,                0.5,0.5,0.5,1.0,   1.0,  1.0              a ...Division... clip of Zenodo 6371668
```

as Oneat's `MovieMaker` writes it: a 1 at the class's index, then the event's place in the patch (`x`, `y` as
fractions of its width and height), its place in the clip (`t = size_tminus / (size_tminus + size_tplus)`), the
box's `height` and `width` as fractions of the patch, and a confidence.

- **Value: the 1-based position of the one-hot's 1.** 0 is "no label" to the harness, so the class with index 0
  is 1 and is not lost in the background. For Zenodo 6371668: **1 = Normal, 2 = Division** (the record's ids 0
  and 1). The table does not name its classes; here the names come from the file names, and the binding's
  reasons say so.
- **Frame: the event frame alone**, `t x (T - 1)` for a clip of T frames (0.5 x 4 = frame 2 of 0..4), which is
  index `size_tminus` of the frames `t - size_tminus .. t + size_tplus`. The other frames of the clip are 0: the
  row annotates one instant, and says nothing about the frames before and after it. A `t` that is not a whole
  frame raises.
- **Pixels: the box, filled.** Centre (`x` x columns, `y` x rows) and size (`width` x columns, `height` x
  rows) in pixels, pixel i covering i to i + 1; a pixel is in the box when its centre is. The box is cut to the
  patch, and one that holds no pixel centre marks the pixel that holds its centre.
- `confidence` is read as a number and not used.

In Zenodo 6371668 every row sampled (47: 28 of ...Division... files, 19 of ...Normal... files, both folders) is
`x = y = t = 0.5, height = width = 1, confidence = 1`, with the one-hot `0,1` for Division and `1,0` for Normal.
So each clip's label is its whole 64 x 64 patch filled with its class on frame 2, and 0 on frames 0, 1, 3, 4:
a class per clip, placed on the event frame. A crop of another frame has an empty label.

The label is uint8, `access` `plane` (a read costs the table of its plane's clip, 34 bytes, one request). The
first table is read at open, so a file that is not such a row fails the open with what it holds; each other
table is read when a plane of its clip is first read and then kept. A row that is not numbers, has fewer than 7
fields, whose first K fields are not a single 1 among 0s, or whose K differs from the first table's raises with
the row.

## Known limits

- One number of frames, page size and dtype per array. Clips are not padded or cut: a folder that mixes sizes is
  bound as several arrays, by glob.
- A clip other than the first is not looked at until it is read, so a clip that differs is found by the read
  that meets it, not at open.
- No channels. The six `ch_<n>` tags of Zenodo 6371668 hold the same 870 events (the same `F<field>`,
  `Division<i>` / `Normal<i>` under each tag), and the deposit keeps them as separate training samples; so does
  this reader. It does not stack them as `c`. In the event sampled, the clips of tags 0, 1, 3 and 5 correlate
  at 0.83 to 0.99 with each other (tag 4 at 0.5 to 0.68, the brightfield tag 2 with none): they are views of
  the same place and time, so a split made along z does not keep an event's tags on one side.
- The row layout is fixed: K one-hot fields and six more. A table with other trailing fields (an angle, as
  other Oneat modes write) would be read with the wrong K; the one-hot check catches it only where the fields
  do not happen to be 0s and a 1.
- A box is drawn on the event frame only, as a filled rectangle of one class; boxes are not instances.
- Nothing is rescaled: the float32 values are the file's (0 to 1 in these patches, normalised by their author).

## Tested on

`zenodo-6371668-oneat-hela-division-patches` (`examples/`): two raws by folder (brightfield 870 clips,
fluorescence 4,350) and their labels.

- `harness smoke`: ok, raws and labels (5, 870, 64, 64) and (5, 4350, 64, 64), 1,932,548 bytes from an empty
  cache (the zip's directory, the first clip and the first table of each folder).
- `harness crop --n 4`: 4 crops of 64 x 64 (a clip's whole frame), no error; the two placed on an annotation are
  frame 2 of a Division clip with the label 2 everywhere, the two placed at random are frames 1 and 4 with an
  empty label. `rejected_unlabeled` reached its limit of 40: four frames in five of every clip have no label, so
  most planes drawn for an annotated crop are empty, and each costs its clip's table.
- Every frame of 6 clips (both folders) is equal to tifffile's own read of the member, whole and as a box; their
  labels are 2 on frame 2 and 0 on the others, and a ...Normal... clip's is 1 on frame 2 and 0 on the others.
- A fake `io` over synthetic clips: deflated and stored members, verbatim names with `[0, 0]`, boxes smaller than
  the patch, big-endian and compressed pages, ImageJ `TYX` and `ZYX`, RGB, clips of differing length, and each
  malformed row.
