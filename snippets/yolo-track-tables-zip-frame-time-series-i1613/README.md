# yolo-track-tables-zip-frame-time-series-i1613

Reads the box tables of a video whose frames are image files in a zip, one YOLO text file per frame, as ONE
label array with a t axis: `tyx`, uint16, on the grid of the frames. It reads labels only. The frames themselves
are read by a reader of frame files, `jpeg-png-frame-files-zip-time-series-i1523` with `order: number`, and
frame i of this array is frame i of that one.

Written for Zenodo 7293726 (VISEM-Tracking: 20 videos of human spermatozoa, a 640 x 480 JPEG per frame, boxes
with track ids).

## What a table is

A text file with one row per box, the cells set apart by spaces:

```
ckz3v9nzv00033867jsekqdcl 0 0.27578125 0.4125 0.0265625 0.0375      <track id> <class> <x_center> <y_center> <width> <height>
0 0.27578125 0.4125 0.0265625 0.0375                                <class> <x_center> <y_center> <width> <height>
```

The four numbers are fractions of the frame's width and height. The track id is a string that one object keeps
in every frame it is seen in; the tables of one array all have it or all lack it. A file without rows is a frame
without boxes.

A box covers every pixel it touches: its edges, in pixels, are moved outwards to pixel boundaries (an edge
within 0.005 pixel of a boundary is on it). A box that reaches past the frame is cut at its edge. Where boxes
overlap, the smaller box is on top, so a box inside a larger one (a sperm inside a `cluster` box) stays visible.

## Params and how each is chosen

The one url is the zip. Every param can be chosen from the record and from this snippet's own errors, which say
what the zip and the tables hold; no other tool has to know the format.

| param | what it is | chosen from |
|---|---|---|
| `frames` | member pattern for the frame images of ONE video, e.g. `VISEM_Tracking_Train_v4/Train/11/images/*.jpg` | the member part of the raw's glob url. Left out, the error lists the zip's folders as patterns with their file counts |
| `tables` | member pattern for that video's tables, e.g. `VISEM_Tracking_Train_v4/Train/11/labels_ftid/*.txt` | the record's layout; the same error lists the folders |
| `boxes` | `instance`: one number per track id string, the same in every frame. `semantic`: the class id + 1 | what the label is to say. Left out, the error says how many rows the tables hold, whether they have track ids, how many, and the class ids |
| `classes` | the class names in class id order, the first is id 0 | the record (the tables hold ids only). Needed with `semantic`; checked when given with `instance`. The error lists the ids used with their row counts |
| `frames_without_table` | how many frames have no table; they are all-0 planes. Default 0 | the error, which gives the count and those frames' numbers as runs (`823..972, 1084..1107`) |

## The order of the frames, and which table is whose

Neither a frame's file nor a table says when it was taken. The order is the number in the file name: the last
run of digits of the name before its extension, compared as a number (`11_frame_102.jpg` is 102 and comes after
`11_frame_99.jpg`). The names as text and the zip's member order are never used. This is the rule
`jpeg-png-frame-files-zip-time-series-i1523` applies with `order: number`, so both arrays have the frames in one
order, and the t axis here is taken from the frame files themselves (`frames`), not from the tables: a missing
table cannot shift the frames after it.

A table is painted on the frame of its number. Its name must be the frame's with at most a suffix after the
number (`11_frame_7_with_ftid` for `11_frame_7`), so tables of another video are refused although their numbers
fit. Also refused: a table whose number no frame has, two files of one number, files named in more than one way,
and a file without a digit in its name.

## Ids

`instance`: the track id strings get 1, 2, ... in the order they first appear (frames in t order, rows in file
order). An id is the same object in every frame of ONE array; ids of different videos are unrelated. The opened
array lists the strings in id order as `tracks` and the frames' numbers as `numbers`.

`semantic`: value k + 1 is `classes[k]`.

## What it reads

`open_array` reads the zip's directory, every matched table, and the first frame's file for the height and
width (from its JPEG or PNG header; no pixel is decoded). The tables of a video lie together in the zip, so they
are taken in a few long reads instead of one request per table (video 11: 1470 tables in about 2 MB). `read`
paints the boxes of the frame it is asked for and fetches nothing, so `access` is `chunk`. No voxel size: a box
table has none.

## Known limits

- All tables of a video are read at open, since an id needs every frame its track is seen in.
- The height and width are the first frame's; that all frames have them is checked by the raw's reader, not here.
- Rows it has no rule for raise at open, each listed: a box without area or wholly outside the frame, and a
  track id twice in one table. VISEM-Tracking has none in its 29,196 tables with track ids.
- Whether a frame without a table was annotated as empty or not annotated at all the files do not say; the
  binding's reason for `frames_without_table` says what the record says.
- The zip is read by range through its url; with a zip of 88,310 members the directory alone is 12 MB per job.
- Polygon rows (YOLO segmentation) and rows with a confidence are not read.

It supersedes nothing. `jpeg-yolo-boxes-zip-not-tables-i1300`, `jpeg-yolo-boxes-zip-shape-i481` and
`jpeg-png-yolo-boxes-zip-canvas-i489` present every image as a z plane in name order with row numbers as ids;
they stay the readers of a detection set without time, and this snippet is the one for a record with time.
