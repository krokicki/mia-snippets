# npz-movie-zip-member-i1594

Reads one array of a NumPy `.npz` that holds a whole movie, as **one array with a t axis (`tyx`), every frame
in it**, in the file's own dtype. The `.npz` is **a member of a zip** (`<zip url>::<member>`, stored or
deflated) or a file at a plain URL.

It was written for Zenodo 6795124 (Cell-ACDC's test data: budding yeast time-lapse movies with segmentation
and tracking). In `test_data_budding_yeast.zip` (557,080,062 B) each labelled position has
`<stem>_segm.npz`: `np.savez_compressed`, one array `arr_0`, uint16, `[241, 211, 240]` for
`flu_control_labeled/Position_1` (y and x differ per position), instance ids that are Cell-ACDC's `Cell_ID`s,
tracked over time, 0 the background. The zip deflated every member, so the `.npz` is a deflate stream (the
array) inside a deflate stream (the member): 82 to 228 KB packed for 17 to 26 MB of ids.

The record has time, and no catalog snippet presented these files with it:
`tiff-shaped-deflate-npz-movie-i1417` reads such an `.npz` as a movie, but only at a plain URL;
`npz-image-zip-member-krokicki-120` and `npz-patch-volume-i878` read an `.npz` zip member one index at a time
(one frame of the series); `spotmax-gt-points-segm-npz-tiff-stack-i817` reads Cell-ACDC's `segm.npz` on a ZYX
stack. **`supersedes` is null**: each of those reads files this one does not (a shaped TIFF; stacks of
independent images and patches, which are not frames; point annotations). A record with time whose `.npz` lies
in a zip takes this one.

## The order of the frames

**Frame i is index i along the array's first axis**, the order the file has. Nothing is sorted and nothing is
taken from a name: the series is one array of one file. With more axes before y and x (`tzyx`, `tcyx`) the
planes count them in the order of the array's shape, the last one fastest, which is how NumPy writes a
C-ordered array.

That frame i of the label is frame i of its raw was checked on these files, and is not taken from the equal
lengths:

- Cell-ACDC's own table `<stem>_acdc_output.csv` names every cell by `frame_i` and `Cell_ID`, with its
  centroid. For `flu_control_labeled/Position_1` all 4,274 rows, for `labeled/Position_2` all 1,376 and for
  `labeled/Position_8` all 2,968 find that id at index `frame_i` of `arr_0`, its centroid within 1.5 pixels of
  the table's. (One index off, 182 of the first 2,000 rows of Position_1 fail.)
- The raw `<stem>_phase_contr.tif` equals `<stem>_phase_contr_aligned.npz`, the aligned movie that Cell-ACDC
  segments, value for value in all 241 frames (Position_1 and `labeled/Position_5`). So page i of the `.tif`
  is index i of what was segmented, on the same grid: the `.tif` is not the movie before alignment
  (`<stem>_align_shift.npy` moves 240 of the 241 frames).

## What it does

**The outer zip.** An `.npz` is itself a zip, with one `<key>.npy` member per array and its directory at its
end.

- *A member the zip stored, and a plain URL*, are read by range: the `.npz`'s directory (its last bytes), the
  local header and `.npy` header of the array, then what a read needs. `io` reads in blocks of 1 MiB.
- *A member the zip deflated* has no byte that can be reached without inflating what lies before it, and the
  directory is the last of them. The member is therefore taken whole with `io.fetch`, **the member alone: its
  packed bytes by a range request of the zip, never the zip** (228,278 B of 557 MB for Position_1; `io` checks
  its CRC and keeps it in the dataset cache). This happens at open, because the shape is behind the directory.
  Inflating such a member in place would read the same bytes: what is saved by not staging it is its inflated
  size on disk, which is the size of the `.npz`. A file on a server without Range is taken whole the same way.

**The array.** `open_array` reads the `.npy` header (format 1.0 or 2.0) and no values.

- *Deflated* (`np.savez_compressed`): the array is one deflate stream, so a plane is reached through the
  planes before it. A read inflates from the nearest kept state up to its plane and keeps the state of the
  inflation (zlib's own, about 40 KB) at planes it passes: at most 128 of them, evenly spaced, so an opened
  array holds 5 MB of them at most. Every later read of a plane behind a kept state inflates from the nearest
  one: its plane only in a movie of up to 128 frames, its plane and at most one before it in these movies of
  241 (`ceil(frames / 128)` planes in general). The plane last read is held, so the boxes of one plane inflate
  it once. The pass that reaches the array's last
  plane compares the CRC of everything inflated with the `.npz`'s directory and raises on a damaged file.
- *Stored* (`np.savez`): the rows a read asks for are read at their place, and no others.

Values are returned as stored; a big-endian array is byte-swapped to the native order. Nothing is unpickled.

`access`:

| the `.npz` is | the array is | `access` | a read costs |
|---|---|---|---|
| a deflated member, or on a server without Range | either | `file` | nothing after open: the file was taken whole |
| a stored member, or at a plain URL | deflated | `plane` | the packed bytes up to its plane the first time, none again (`io` keeps the blocks) |
| a stored member, or at a plain URL | stored | `chunk` | the rows of the box |

A file that `io` already holds whole (a job that stages from the cache) is `file` as well.

`voxel_size_nm` is `None`: an `.npz` carries no metadata. For these files `<stem>_metadata.csv` gives
`PhysicalSizeX`/`Y` 0.227 (µm) and `TimeIncrement` 180.43 (s) for the yeast positions.

## Params

Neither needs `harness describe`: each error below lists what the file offers.

- **`axes`**: the axes of the array's shape, one letter of `tczyx` per number, each once, y and x last. An
  `.npz` names no axes, so an array of more than two dimensions needs it; which it is comes from the record
  (`technical.arrays[].axes`, `imaging.dimensionality`): `tyx` for a movie whose planes are frames. Left out or
  not fitting, open raises with the array's dtype and shape and the values that fit:

  ```
  ...s1_segm.npz: params.axes is needed: array 'arr_0' is uint16 [241, 211, 240], and an .npz names no axes.
  It takes one letter of 'tczyx' for each of the 3 numbers, each once, with y and x last: 'tyx' or 'zyx' or
  'cyx'. Which it is comes from the record: an array whose planes are the frames of a movie is t
  ```

  An array of `[y, x]` alone needs none (`yx`) and also takes `tyx`, a movie of one frame.
- **`key`**: the array to read, as `numpy.load` names it (`arr_0`; `arr_0.npy` is taken too). Not needed when
  the `.npz` holds one array, as Cell-ACDC's do. Left out on a file of several, or naming an array the file
  does not have, open raises and lists the arrays:

  ```
  ...two.npz: params.key is needed, the name of the array to read, since the .npz holds several; arrays of
  the .npz (dtype, stored shape): segm (uint16 [40, 211, 240]), img (float32 [40, 1, 211, 240])
  ```

A member name the zip does not have raises with the zip's `.npz` members. `urls` is one file (a glob that
matches one file is taken); several files raise.

## Limits

- **One file per array.** A movie kept in several `.npz` files (one per frame, or per block of frames) is
  another snippet's: this one would have to say from what it takes their order.
- **The label must cover its raw's frames.** The reader presents the frames the file has. In this deposit
  `MIA_KC_htb1_mCitrine_labeled/Position_5`'s `_segm.npz` holds 210 frames of a movie of 241 (segmented as far
  as frame 209, `last_tracked_i.txt` 207), and the harness refuses a label whose extent along t differs from
  its raw's; the example binding leaves that position out. `Position_8` has all 241 frames, of which 222 to
  240 were not tracked or proofread (`last_tracked_i.txt` 221; the ids of frame 222 are not those of frame
  221), and is left out as well. The reader cannot tell either from the `.npz`: a binding checks
  `<stem>_last_tracked_i.txt` against the number of frames.
- **A deflated member is staged whole**, which costs the `.npz`'s own size. That fits label files; a deflated
  member of gigabytes (a raw movie as `.npz` in a deflating zip) would be better served by a reader that
  streams the member from its first local header.
- **The first read of a late frame of a deflated array inflates what lies before it**: 24 MB for the last
  frame of Position_1, well under a second. An array of many gigabytes pays that once per opened array.
- C order only; bool, integer and float arrays of 2 to 5 dimensions that end in y and x. A Fortran-ordered,
  object or structured array, an array with channels last, a bare `.npy`, an encrypted member or one compressed
  by another method than deflate raise with what the file is. A label must be of an integer or boolean type
  (the harness refuses another): this reader converts nothing.

## Tested

`harness smoke` on `examples/zenodo-6795124-cell-acdc-yeast-stem-cells.yaml` (five positions; raws through
`tiff-movie-zip-member-i1275`, labels through this snippet, `axes: tyx`), host `zenodo.org`:

```json
{"ok": true, "shapes": {"raw": [[241, 211, 240], [241, 191, 210], [241, 143, 255], [241, 213, 170], [241, 220, 244]],
 "labels": [[241, 211, 240], [241, 191, 210], [241, 143, 255], [241, 213, 170], [241, 220, 244]]},
 "warnings": [], "errors": [], "bytes_fetched": 16776340}
```

The same smoke on the draft's seven positions gave the one error that put Position_5 aside: `label 5 tyx [210,
196, 256] does not match raw 5 tyx [241, 196, 256] outside c`.

- `harness describe --binding`: every label opens as `tyx` uint16, `access: file`. On the five frames it
  measures of each (t = 24, 72, 120, 168, 216) the colonies grow from 2 to 4 ids on 2.6 to 4.1 % of the pixels
  to 14 to 44 ids on 17 to 35 %, and every id is one 4-connected component, as instance ids are, on 24 of the
  25 planes; on the last, Position_1 at t = 216, 41 of 44 ids are (`max_components` 3).
- `harness crop --n 4`: 4 crops made, none rejected, 26 MB fetched, each with a raw PNG and a
  `proofread-cell-instance` PNG; in `harness preview`'s overlays the label outlines lie on the cells'
  phase-contrast edges. (`harness verify` then reports only `crop.json has no licence`: the issue's Record block
  carries none.)
- The four `_segm.npz` fetched for the checks above (`flu_control_labeled/Position_1`, `labeled/Position_2`,
  `_5`, `_8`), put into a zip served by the harness's range server, once deflated and once stored: every frame
  of each, read through this snippet, equals `numpy.load(..., allow_pickle=False)["arr_0"]`, read backwards in
  steps of 7 and then forwards. The first read of the last frame takes 0.03 s.
- The variants this deposit does not have, on synthetic files over the same server: the four combinations of
  a stored or deflated member with a stored or deflated array, a plain URL, a server without Range, an `.npz`
  of several arrays (`key`), `tcyx`, a `[y, x]` array with and without `tyx`, a big-endian array, more frames
  than kept states (1,300), a damaged CRC (raises at the last frame), a job that reads the member from the
  cache with no network, and the errors for a missing or unfitting `axes` and `key`, a missing member, a bare
  `.npy`, a Fortran-ordered, an object and a 1-D array. A deflated member between two 6 MiB neighbours costs
  less than one block and twice its packed size to open, and nothing to read.
