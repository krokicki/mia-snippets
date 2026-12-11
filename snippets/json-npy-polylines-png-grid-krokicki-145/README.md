# json-npy-polylines-png-grid-krokicki-145

A label only. Reads centre lines that a dataset stores as point coordinates, not as masks, and draws them as one
pixel wide polylines with one id per line on the grid of the PNG frames they were marked on: one frame per z
plane, `zyx`, `uint16`, 0 background.

Why it exists: the Deeptangle dataset (`zenodo-8093305-deeptangle-celegans-splines`) labels swimming C. elegans
worms by the spline along each worm's centre line, in two forms, and no catalog snippet read either:
`roi-json-outlines-tiff-grid` wants a TIFF and ROI outlines, `image-npy-zip-member` reads 2-D image arrays only,
and `jpeg-neuronj-traces-zip-glob` reads one text file per tracing.

## URLs

The urls of one array are the **frames** and the **coordinate files**, in any order, told apart by their
extension (`.png`, `.json`, `.npy`; a file of any other name raises) and checked by their first bytes when read.
Each is a zip member `<zip url>::<member>`, a zip member glob `<zip url>::<pattern>`, a glob over an HTTP
directory index `<dir url>/::<pattern>` or a plain url (`fnmatch` syntax; `*` also crosses `/`). Globs are
expanded with `io.expand`; a file named twice raises.

- **Frames** (`.png`): give exactly the urls of the raw this label pairs with. The planes are the frames in the
  order the urls give them (a glob's files sorted by name, several urls in binding order), which is the order
  `png-zip-grey-glob-krokicki-92` stacks the same urls in, so label plane k is drawn for raw plane k. A frame
  gives the plane its height and width, from its PNG header; its pixels are never decoded.
- **Coordinate files**, in one of two forms (both at once raise):

  | form | file | which lines a frame gets | id |
  |---|---|---|---|
  | table | `.json`: one object keyed by the *name of a frame's folder*; `table[folder]["splines"]` is a list of `{"x": [...], "y": [...]}` | the splines of the entry named like the folder the frame lies in (`.../frames/<folder>/05.png`) | the spline's position in its list, from 1 |
  | arrays | `.npy` in the frame's own folder: numbers shaped (frames, lines, points, 2 = x and y) | frame `<n>.png` gets `array[n]`, n being the number its file name is (`05.png` is 5) | the line's position on the second axis, from 1 |

  A table has one list of splines per folder, so a table binding names **one frame per folder**: the frame the
  splines were marked on. The table does not say which that is; the dataset does (Deeptangle's `plot_data.py`:
  "labels are always for middle frame (05.png)"), so the frame glob is `*/05.png` and the binding's `reasons`
  say where that comes from. Two frames of one folder raise. Other keys of an entry are not read (Deeptangle's
  `offset` and `origins`: where the section was cut from its video frame; see the example below). Table keys
  without a frame among the urls are not used. Several tables are merged; a key in two of them raises.

  An array holds every frame of its folder, so an array binding names all of them (`*/[0-9][0-9].png`) and the
  `.npy` of every folder (`*/labels.npy`). A frame with no `.npy` url in its folder, or with two, raises, as
  does a frame whose file name is not a number. `.npy` files are loaded with `allow_pickle=False`.

## What is drawn

- **Coordinates** are pixels of the frame: x is the column, y the row, and a pixel's centre lies on its whole
  coordinates (how `matplotlib` plots over `imshow`, which is how both `plot_data.py` show the labels). A point
  lies in pixel (`floor(y + 0.5)`, `floor(x + 0.5)`).
- **A line** is the polyline through its points in file order. Between two consecutive points P and Q, with n
  the larger of the differences of their pixels in x and in y, the pixels of the n + 1 points evenly spaced
  from P to Q on the straight piece are set: P's pixel, Q's pixel and one for each whole step along the piece's
  longer axis. So every stored point's pixel is set, each pixel set holds a part of the polyline, and a line is
  8-connected and one pixel wide. A line of one point is one pixel; a line of no points draws nothing and
  keeps its number. The stored points are a few pixels apart (table) or about one pixel apart (arrays); the
  straight pieces between them are this snippet's, the splines' curves are not evaluated.
- **Outside the frame.** Lines may leave the frame (the example's coordinates run from -21 to 287 on 256 pixel
  frames). What lies outside is cut off; nothing is moved onto the edge. A line wholly outside leaves its id
  unused in that plane.
- **Crossings.** A pixel holds one id. Where lines share a pixel the highest id is kept, whatever the order of
  the file. Overlapping worms are what this dataset is about: in a crowded frame a line is cut wherever a
  higher numbered line crosses it, and can be hidden altogether.
- **Ids.** Table: 1.. in each plane, restarting per plane. Arrays: the position on the lines axis, so the same
  line keeps its id through the frames of one folder (Deeptangle: one worm through the 11 frames of a clip)
  and ids restart per folder. At most 65535 lines a frame.
- **Shape.** Every frame must have the first frame's height and width; one that differs raises at `read` of
  its plane and names itself and `skip`.
- **Axes.** Always `zyx`, also for one frame. **Voxel size:** `None`; no file read here states one.
- **Access.** `plane`. `open_array` expands the urls, reads the first frame's PNG header and, in the table
  form, the tables (all bound entries are checked then, so a malformed spline shows at open). `read` reads
  the PNG header of each frame asked for (a deflated member is staged whole with `io.fetch`, the same member the
  raw's reader stages, so a crop job pays for it once) and, in the array form, the frame's `.npy`, whole. The
  last plane drawn and the last `.npy` loaded are kept: the patches of a plane cost one drawing and the frames
  of a folder one file.

## Params and how they are chosen

No param is needed; bind without. Nothing here needs `harness describe`: `harness list <zip url>` shows the
folders, and every error below names what the files offer.

- **`skip: [pattern, ...]`**: frames left out of what the urls name, by `fnmatch` pattern over the zip member's
  whole name (or a plain file's url), e.g. `['*/005_017/*.png']`. It is the `skip` of
  `png-zip-grey-glob-krokicki-92`, so that a raw bound with a skip and its label stay plane for plane: give both
  the same patterns. A pattern that matches no frame raises with the first and last frame names.

Errors that tell the binding what to change:

- a frame whose folder name is not a key of the table: the error lists how many keys the tables have and the
  first of them;
- two frames of one folder with a table: name the one labelled frame per folder;
- a frame with no `.npy` beside it: the error lists the `.npy` urls;
- at `read`: a frame number that the `.npy` does not have (the error gives its frames, lines and points), an
  array that is not (frames, lines, points, 2) of numbers (its shape and dtype), a coordinate that is NaN,
  infinite or beyond ±1e9, a frame of another size.

## Known limits

- **Centre lines, not masks.** A plane says where a worm's centre line runs, one pixel wide, not how wide the
  worm is. Only what the dataset marked is labelled. In Deeptangle's labelled real sections that is the worms
  around the middle of each 256x256 section (the splines' points lie between 61 and 167 pixels in x and 62 and
  170 in y for 90% of them): the worms nearer the border are not marked and read as background, and 7 of the
  178 sections have an empty list (an all-background plane). In the synthetic clips looked at every worm has
  its line.
- One id per pixel, so crossing lines cut each other (see above); no second layer.
- Only the first frame is looked at when the array is opened, and no `.npy`. A later frame of another size, or
  an array that does not fit, shows at `read` of its plane; `smoke` reads plane 0 only.
- The array form finds a frame's number in its file name and its `.npy` in its folder; it has no param for
  another naming. The table form pairs by folder name only.
- No width, dilation or anti-aliasing, and no spline interpolation between the stored points.
- Tested on deflated zip members over HTTP. Plain urls take the same path through `io`.

## Example

`examples/zenodo-8093305-deeptangle-celegans-splines.yaml`: Deeptangle (Zenodo 8093305), grey 256x256 PNG
frames of swimming C. elegans, in two zips.

- `labeled_data.zip`: 178 sections of 11 frames, `frames/<video>.avi_<frame>_<section>/00.png .. 10.png`, and
  one `labels.json` with a key per section (1,474 splines of 1 to 18 points). Raw 0 is `frames/*/05.png` (178
  planes) and its label the table with the same frames.
- `syntehthic_dataset.zip`: 900 clips of 11 frames, `data/<worms>_<id>/00.png .. 10.png`, each with a
  `labels.npy` of float32 (11, worms, 42, 2), 5 to 250 worms. Raw 1 is every frame (9,900 planes) and its label
  the arrays with the same frames.

Checked while the snippet was written, through the snippet on the real files:

- three labelled sections and all 11 frames of `005_000` (5 worms) and then of `250_079` (250 worms; planes 9669
  to 9679) were read and equal the files' coordinates drawn by a plain Python loop; laid over the raw planes,
  the lines run along the worms, in frame 05 and in frame 10 alike (so `<n>.png` is `array[n]`);
- four `labels.json` entries have an `offset` other than [0, 0] (their `origins` are at an edge of the
  video frame). `plot_data.py` does not use it, and on two of them the splines lie on the worms as stored and
  off them by the offset when it is added or subtracted, so the snippet does not read it;
- the folder names of the 178 `05.png` frames are exactly the 178 keys of `labels.json`.

The binding's `snippets_commit` is the commit before this snippet's own (a binding cannot name the commit that
adds it); a binding written by the worker names a commit that contains the snippet.
