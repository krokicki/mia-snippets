# chemotrack-csv-track-points-tiff-movie-i1056

A **label only**: the cells of one frame of a ChemoTrack track table, marked on the grid of that frame of its
movie, as `yx` instance ids. Written for BioStudies S-BIAD3674 (`s-biad3674-chemotrack-dictyostelium-tracks`).

- **The table** is `ChemoTrack/<condition>/tracks_csv/<date>/PosN.csv`: comma-separated UTF-8 text (CRLF) whose
  first line is `Nr,TID,PID,x (µm),y (µm),t (min)`, one cell position per line after it. `TID`, `x (µm)`,
  `y (µm)` and `t (min)` are read by name (the µ may be the micro sign or the Greek letter); `Nr` (the row's
  number) and `PID` (the point's number within its track) are not read. The whole table is read at open (1 to 2 MB).
- **The movie** is `ChemoTrack/<condition>/images/<date>/PosN.tif` of the same condition, date and PosN: a
  multi-page TIFF of grey pages, **every page one frame**, whatever its header calls the pages. The deposit has at
  least three kinds (six movies were looked at): a `tifffile` file without axes (`{"shape": [120, 1600, 1100]}`,
  ZSTD), ImageJ stacks that say `frames=120` and ImageJ stacks that say `slices=120` (both uncompressed). The label
  has the rows and columns of one page; the number of frames is the number of pages, counted on disk.
- **urls**: exactly two, the table and the movie, in either order, told apart by their first bytes. No glob.
- **The label**: `yx`, the page's shape, `uint16` (`uint32` when the table's largest TID passes 65535, decided by
  the whole table so that every frame of a movie has one type). A cell marks **one pixel** with its `TID` (from 1);
  every other pixel is 0. `access` is `plane`: a read costs no bytes and paints only the region asked for.
  `voxel_size_nm` is `None`: no file states it.

## How a row gets its pixel (measured, not read from a header)

Nothing in the table, in `tracks_json` or in the TIFFs says how µm and minutes map to pixels and pages, and the
record's 0.45 µm per pixel does not fit (it puts 200 of the 271 rows of the sample's first frame outside the
movie). What follows was measured on the pixels of six movies of six dates. The measure: a cell of these
phase-contrast movies has a body darker than the background it moves over (the background being the median of pages
spread over the movie), so the mean darkness under the marks is highest when the marks lie on the bodies.

1. **page = t / 0.5 − 1** (`frame_minutes`): the first page is t = 0.5 min. On the sample the mean darkness under
   the marks of a t is 3.03 on that page, 2.39 on the page before and 1.82 on the page after.
2. **1.1 pixels per µm** (`px_per_um`): with the scale left free, the mean cell image about the marks stays put
   across the field at 1.1002 (x) and 1.1000 (y) on the sample. Every x and y of the table is a multiple of 1/2.2 µm, half a
   pixel. The deposited pixel is therefore about 909 nm, not the record's 450 nm.
3. **column = floor(x · 1.1) + origin_x, row = floor(y · 1.1) + origin_y.** The table's x = 0, y = 0 is **not** the
   movie's first pixel, and where it lies **differs from movie to movie**: the deposited movies are crops of
   different sizes of a 1600 x 1100 image, and every table starts at 0 in both columns.

| movie (`<condition>/images/<date>/PosN.tif`) | kind | rows x columns | origin_x, origin_y | clear |
|---|---|---|---|---|
| `Cmin-0-Cmax-1mM/…/12_06_2026/Pos11` (the record's sample) | tifffile, ZSTD | 1600 x 1100 | 12, 1 | 39.1 |
| `Cmin-500-Cmax-1500nM/…/12_06_2026/Pos9` | ImageJ frames | 1486 x 1072 | 0, 2 | 29.3 |
| `Cmin-500-Cmax-1500nM/…/29_11_2025_e2/Pos9` | ImageJ frames | 1488 x 1076 | −5, −2 | 30.7 |
| `Cmin-0-Cmax-50uM/…/28_08_2025/Pos17` | ImageJ frames | 1480 x 1082 | 0, 69 | 26.0 |
| `Cmin-0-Cmax-0/…/06_12_2025_e2_ds/Pos4` | ImageJ slices | 1590 x 1074 | 4, 0 | 47.6 |
| `Cmin-500-Cmax-750nM/…/08_04_2025/Pos12` | ImageJ slices | 1477 x 1083 | 2, −9 | 33.7 |

A cell body is about 12 pixels across, so marks placed without the origin lie beside the cells (on the sample, 12
columns to their left), and on the 28_08_2025 movie 69 rows above them.

## Params

- `origin_x`, `origin_y` (int): the column and the row of the movie at which the table's x = 0 and y = 0 lie; may
  be negative. **Required, and different for every movie.** How to choose them: bind the table and the movie with
  `t` and without the origin and run `harness smoke`. The snippet then measures the origin on the movie's pixels
  and the error offers it:

  ```
  … On the pixels: measured on pages 0, 24, 48, 71, 95, 119 (1696 marks; background: the median of pages 0, 15, 30,
  45, 60, 74, 89, 104, 119): the mean darkness under the marks is 2.87 with the origin at x 12.0, y 0.8, 39.1 times
  as far above the median of all shifts within 100 pixels (0.126) as the best place more than 25 pixels from it.
  Set origin_x: 12 and origin_y: 1, with that measurement as the reason in the binding
  ```

  The marks of 6 pages are laid on their pages at every shift of up to 100 pixels each way; the origin is the centre
  of the highest place, offered only when it stands at least 2 times as far above the median as any place more than
  25 pixels from it ("clear" in the table above: 26 to 48 on the six movies), and not at the edge of what was
  searched. Otherwise the error says that no origin stands clear (a table bound to another position's movie
  measures 1.0), and that movie is not bound. A set origin is used as it is; it is not measured again.
- `t` (int): the frame to mark, the 0-based page of the movie, the same `t` as the raw's. Required when the movie
  has more than one page; without it the error gives the page range and the pages the table has rows at.
- `px_per_um` (float, default 1.1) and `frame_minutes` (float, default 0.5): the measured values above. Set one
  only for a movie measured to differ. A row whose t is not a whole number of frames, or a table whose last frame is
  beyond the movie's last page, is refused.
- `drop_outside` (bool, default false): a row at the frame that falls outside the movie is refused, with its
  column and row. In the cropped movies some cells were tracked beyond the deposited crop (2 to 19 of the rows of
  page 0 in four of the five cropped movies above); with a measured origin, `true` leaves them unmarked.

## What it refuses, with what the files have in the message

Other than two urls, or not one table and one TIFF; a first line that does not name the four columns; a row with
the wrong number of fields, a TID that is not a whole number from 1, an x, y or t that is not a number; a movie whose
pages are not grey y x pages of one shape; a missing or out-of-range `t`; a frame without rows; a missing origin;
rows outside the movie (unless `drop_outside`); a TID on two rows of the frame; two cells in one pixel of the frame
(8 such pairs in the sample's 34,799 rows: bind another frame).

## Known limits

- The origin is a measurement on pixels, good to about a pixel, of cells that are dark on a brighter background.
- One frame per bound array, one pixel per cell: no disc, no outline. Bind several frames as several entries.
- Of the movie, only the IFDs are read once the origin is set. A file the raw's snippet staged
  (`tiff-pages-staged-frame-i853`) is read from the cache at no cost; otherwise the IFDs come by range, which for
  the ZSTD kind (an IFD before each page) touches most of the file. Measuring the origin reads up to 15 pages.
- `tiff-pages-staged-frame-i853` refuses the movies that say `slices` (it takes them for z planes); they need a raw
  snippet that reads pages as frames whatever the header says. This label reads them.
- `tracks_json/<date>/PosN.json` holds the same positions grouped per track and is not read.

## Example

`examples/s-biad3674-chemotrack-dictyostelium-tracks.yaml`: pages 0, 60 and 119 of the record's sample movie
(origin 12, 1) and page 0 of `Cmin-500-Cmax-1500nM/…/12_06_2026/Pos9` (an ImageJ movie cropped to 1486 x 1072,
origin 0, 2), each with its label. `harness smoke`, in an empty workspace (30 s):

```
{"ok": true, "shapes": {"raw": [[1600, 1100], [1600, 1100], [1600, 1100], [1486, 1072]], "labels": [[1600, 1100],
 [1600, 1100], [1600, 1100], [1486, 1072]]}, "warnings": ["label 0: dtype uint16 is not the record's ['unknown']",
 … (the same for labels 1 to 3)], "errors": [], "bytes_fetched": 234673484}
```

The bytes are the two movies (41 MB and 191 MB) and the two tables; the labels add nothing to what the raws
staged. Also checked, through the loader and the real `IO`:

- the four labels mark 271, 296, 247 and 230 cells, one pixel and one distinct TID each; on overlays of the label
  on its page (a 200 x 200 window of sample page 60, and one of page 60 of the 28_08_2025 movie with origin 0, 69)
  every mark lies on a cell body;
- the label's nonzero pixels at page 60 are exactly the table's rows at t = 30.5 min, at their computed pixels with
  their TIDs; 300 random sub-reads (stepped, reversed, empty) equal the same pixels of the whole; the urls in
  either order give the same array;
- the errors quoted above and under "refuses": no `t`, `t: 120`, no origin (all six movies), `origin_x: 40` (a row
  at column 1102), `px_per_um: 2.2222`, `frame_minutes: 1.0` and `0.25`, two tables, the JSON file as the table,
  and a table with another position's movie;
- `harness crop --n 4` wrote 4 crops, none rejected for content, overlap or missing labels; `harness verify`'s only
  error is `crop.json has no licence`, because the issue's Record block carries no `license`.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
