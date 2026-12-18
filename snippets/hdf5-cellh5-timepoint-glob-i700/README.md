# hdf5-cellh5-timepoint-glob-i700

Reads **one timepoint of the movie in each CellH5 file** (`.ch5`, the HDF5 layout that CellCognition writes), from
plain URLs or a glob over an HTTP directory, **one file per z plane**: the wells of a plate, each a time-lapse
movie of one field of view, become one stack of fields of view at the same frame.

Why it exists: a CellH5 file keeps a position's images as one rank 5 dataset,

```
sample/<s>/plate/<plate>/experiment/<well>/position/<n>/image/channel      stored (channel, time, z, y, x)
```

and no snippet read it. `hdf5-image-points-krokicki-72` takes a 2-D dataset, `hdf5-zip-member-krokicki-134` takes
`czyx` letters and has none for time, and both need the dataset's path, which here holds the plate folder and the
well number and so differs in every file of a plate (380 files in the plate this was written for).

## What it reads

- **URLs.** Each is a plain file URL or a glob over an HTTP directory index, `<dir url>/::<glob>` (`fnmatch`
  syntax, resolved by `io.expand`; it lists one folder and does not descend). A glob's matches are sorted by name
  as strings, several URLs are concatenated in binding order, and a file named twice raises. Every file the URLs
  name is a plane: nothing is skipped, so a glob must match the movies and nothing else. A glob that matches
  nothing raises with what the folder holds (`it holds: *.ch5 (380)`).
- **The dataset.** The snippet finds it: it walks `sample/*/plate/*/experiment/*/position/*` and reads the
  `image/channel` dataset of the file's one position that has an image. Nothing else of the file is read (not
  the object tables, features, classifications or `time_lapse`). It must be a rank 5 array of numbers (bool,
  integer or float), not empty; its dimensions are CellH5's `(channel, time, z, y, x)`: the first of the last two
  is `y`, the second `x`, nothing is flipped or transposed.
- **Time.** An `Array` has no time axis, so the movie is presented at one frame, `params.t`, the same in every
  file. This is what `tiff-zip-member-timepoint`, `ome-zarr2-http-timepoint` and `n5-targz-timepoint-krokicki-176`
  do; the frames are not relabelled as z planes, which would give the movie a depth it does not have.
- **Axes.**

  | urls name | channel axis | z axis of the file | array |
  | --- | --- | --- | --- |
  | several files | 1 entry, or `channel` set | 1 entry | `zyx`, z = the files |
  | one file | 1 entry, or `channel` set | 1 entry | `yx` |
  | several files | several, no `channel` | 1 entry | `zcyx`, z = the files |
  | one file | several, no `channel` | 1 entry | `cyx` |
  | one file | as above | several | `zyx` or `zcyx`, z = the file's own z |

  A channel or z axis of one entry is dropped. The z axis of several files is the files in order: a stack of
  independent fields of view, not depth. Several files that each have a z axis of their own are refused (z is
  taken); bind such files one url each.
- **dtype and values.** The first file's dtype in native byte order; values as stored, nothing scaled or cast.
- **Frames flagged as not written.** The image dataset carries an attribute `valid` with one flag per frame
  (93 flags, all 1, in the example's files). The snippet takes a 0 there to mean that the frame was never
  written and holds no image, and refuses it: at open for the first file, at `read` of its plane for a later
  one, with the frames that are flagged as written (`0-45, 47-92`). A dataset without the attribute, or with
  one that is not a flag per frame, is read as it is.
- **Open.** `open_array` expands the URLs and opens the first file: the array's size, dtype and number of frames
  are its movie's. No other file is touched and no pixel is read (1 MiB of the first file in the example).
- **Read.** `read` opens the files of the planes it is asked for and reads the region asked for from each: h5py
  decodes the chunks that region covers at frame `t` and no others. Each file is checked against the first: it
  must have the same channels, z, height, width and dtype (its number of frames may differ, as long as it has
  frame `t`), and one that does not raises at `read` of its plane, naming the file, what it holds and what the
  array is. So does a file without an image, and one that is not HDF5. The last file opened is kept open, so the
  patches of one plane open it once.
- **Access.** `chunk` for a file read by range (`io.open` and h5py's file-object driver). A server without Range
  makes `io.open` raise `NeedsFetch`; the file is then staged whole with `io.fetch` and the array is `plane`
  (several files: one file is one plane) or `file` (one file).
- **Voxel size.** `None`, always. CellH5 has a `voxel_size` field per channel in `definition/image/channel`, but
  the format states no unit for it, and in the example's files it is `(0, 0, 0)`; the snippet does not read it.

## Params

- `t` (int): 0-based index of the frame to present.
  - First file's movie longer than one frame: **required**. Without it open raises with the choices rather than
    pick a frame silently:

    ```
    ValueError: .../hdf5/00005_01.ch5: image '/sample/0/plate/LT0070_41--…--c5/experiment/00005/position/1/image/channel',
    uint8 [1, 93, 1, 1024, 1344] stored (channel, time, z, y, x), is a movie of 93 frames and an array has no time
    axis: set params.t, the 0-based frame to present (0..92); bind the urls once per frame to crop several
    ```

    Out of range raises with the same range.
  - One frame: may be left out (0 is the only frame).

  How it is chosen: from that range, by what the binding is to cover (the start, the middle and the end of a
  recording, for example), with the reason in the binding.
- `channel` (optional int): 0-based index on the channel axis of the one channel to present. Out of range raises
  with the range and the file's channel names in the order of the axis (`channels by index: 0: 'primary'`, from
  `definition/image/channel`).
- `key` (optional str): the HDF5 path of the image dataset. Only for a file that holds the images of several
  positions. Left out, such a file raises and lists the
  image datasets of its first 8 positions with dtype and shape, and says how many members the branching level has
  (`sample/0/plate/<plate>/experiment has 384 members`); the key is one of those paths, or the same path with
  another well and position. It is read from every file the URLs name, so it goes with one URL.

No param needs `harness describe`: each is chosen from the error the snippet raises without it.

## Known limits

- **One frame per bound array.** To crop several frames of the movies, bind the same URLs several times, each
  with its own `t`, as the example does. A label made for the movie would be bound with the `t` of its raw.
- **A file without pixels is refused, not skipped.** A CellH5 file whose positions have an empty `image` group
  (object tables only), or whose positions are links into per-position files, raises with what its first
  positions hold. The record's sample file `20150616-mitocheck-cellh5/0070_41.ch5` is one: `none of the file's 8
  position(s) (only the first 8 positions were looked at; sample/0/plate/0070_41/experiment has 384 members)
  holds an image/channel dataset`. Finding that out costs about 100 MB of that 1.3 GB file, whose groups lie far
  apart; only the first 8 positions are looked at so that it does not cost the whole walk (409 MB).
- **Only the first file is looked at when the array is opened.** `smoke` reads plane 0, so a later file that
  differs shows when its plane is read. The example's 380 files were all read (below).
- **Planes pair by position in the sorted listing.** Two arrays bound with the same URLs pair file for file.
- **The frame index is the only time there is.** The files' `time_lapse` tables are not read, and the frame
  interval is not presented. (In the example the table is no acquisition time: `timestamp_abs` is a date in
  January 2012 for plates imaged in 2005, and `timestamp_rel` runs from 0 to 6 over the 93 frames.)
- The object tables that CellCognition writes beside the images (`feature/<region>/crack_contour`, `center`,
  `bounding_box`, `object_classification`, `object/<region>`) are not read: this snippet makes no labels.
- Each file costs its own requests: its first block for the HDF5 metadata, and the blocks that hold the chunk
  index and the chunks of the region (2 to 4 MiB for a 256 x 256 patch of a 37 MB file in the example).
- Float values that are not finite are returned as stored.

## Example

`examples/idr0013-mitocheck-hela-h2b-timelapse-rnai.yaml`: the MitoCheck screen (IDR idr0013), time-lapse movies
of HeLa cells expressing histone H2B-GFP on siRNA spot arrays, one movie per well. The per-well CellH5 files of
the CellCognition analysis lie under
`20150916-mitocheck-analysis/mitocheck/<plate folder>/hdf5/<well>_01.ch5` on `ftp.ebi.ac.uk`; the plate
`LT0070_41--ex2005_07_29--sp2005_06_14--tt17--c5` has 380 of them (wells 00001 to 00384 without 00311, 00322,
00359 and 00370), about 37 MB
each, every `image/channel` dataset `uint8 (1, 93, 1, 1024, 1344)` (gzip, chunks `(1, 1, 1, 256, 336)` in the two
files looked at for it). The binding
reads the folder by the glob `hdf5/::*.ch5` three times, at `t` 0, 46 and 92: three `zyx` arrays
`[380, 1024, 1344]`, access `chunk`, voxel size none.

What was checked, through the snippet:

- `harness smoke` on the binding: ok, three raws `[380, 1024, 1344]`, no warning, 2,176,106 bytes fetched (the
  folder's index, 78,954 bytes, and two blocks of the first file). `harness describe --binding`: ok, `uint8`, access `chunk`;
  on plane 190 the values run 13 to 105 at `t` 0, 14 to 166 at `t` 46 and 14 to 228 at `t` 92, median 16 to 18.
- `harness crop --n 4`: four crops made, none rejected, 11.5 MB fetched; one shows nuclei, three show
  background (the fields are sparse, see below).
- Well 00001, all 93 frames: each frame read through the snippet by range, whole and as a 256 x 256 patch, is
  identical to a plain h5py read of the file staged whole (36,927,792 bytes).
- All 380 files: a 256 x 256 patch of every plane at `t` 92 (1.23 GB, about 3.2 MB a file). No file is refused:
  each holds `uint8 (1, 93, 1, 1024, 1344)` with all 93 frames flagged as written. The fields are sparse (H2B-GFP
  nuclei on a background of about 16): 84 of the 380 central patches hold no value above 25.
- The refusals on the real files: no `t`, `t` 93, `channel` 1, a wrong `key`, the glob `*.h5`, and the record's
  sample file without pixels (the messages quoted above).

The snippet's own behaviour was tested with CellH5 files written for the purpose and served by the harness's
range server: one file and a directory glob, several URLs, every `t` against the source, regions with steps,
reversed slices, negative and out-of-range indexes, empty ranges, several channels with and without `channel`, a
z axis of the file, chunked and contiguous datasets, big-endian values, a server without Range, that open
requests the first file only, and the refusals above (no `t`, `t` and `channel` out of range or not integers, a
frame flagged as not written in the first and in a later file, a later file of another size, dtype or with fewer
frames, a file with several positions with and without `key`, a wrong `key`, a file with more than 8 positions,
positions without an image, an HDF5 file that is not CellH5, a file that is not HDF5, an image of another rank, a
glob without a match). Those tests are not part of the snippet directory. The example binding's
`snippets_commit` is the commit before this snippet's own (a binding can't name the commit that adds it); a
binding written by the worker names a commit that contains the snippet.
