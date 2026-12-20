# png-zip-frame-object-masks-tyx-i1655

Reads the labels of a time series that are kept as one binary grey PNG per object per frame
(`masks/<video>/<frame>_<k>.png`: object k of frame `<frame>`) and presents the masks of one series as ONE
array with a t axis: `tyx`, `uint16` instance ids, the masks of a frame merged into one plane. A label only: the
frames themselves are another array, read by another snippet.

It exists because the readers that merge such masks present the images along z and take the object number as
the id, so they refuse a number 0: `png-zip-keyed-instance-masks-i695` (`zyx`, k from 1) and
`png-instance-masks-zip` (`zyx`, k from 1, planes in member-name order). They stay the readers of such masks for
a record without time; this snippet supersedes nothing.

- **URLs.** Zip members, `<zip url>::<member or glob>` (`fnmatch` syntax, `*` also crosses `/`), or plain file
  urls, or `<dir url>/::<glob>`; several urls are taken together and a file named twice counts once. A glob
  leaves out macOS sidecars (`__MACOSX/...`, `._name`). **How to choose them:** a glob that fits the masks of
  ONE series and nothing else, e.g. `<zip>::csb-1_dataset/masks/24_0_0_1/*.png`; one array per video folder. A
  glob that matches nothing raises with how the zip's files are named (each run of digits written `N`, with
  the count and one name of each form), and urls that cover two folders raise, since two files are then one
  object of one frame.
- **`pair_urls`** (needed): the urls of the raw this label pairs with, written as the binding writes them for
  that raw. The frames of this array are the raw's: `open_array` reads a frame number from each of those file
  names (no file of the raw is opened), and frame i is the file with the i-th lowest number, **compared as a
  number** (0, 1, 2, ..., 10; never the text order 0, 1, 10, 100, and never the zip's member order). That is
  the order `jpeg-png-frame-files-zip-time-series-i1523` gives a raw with `order: number`, so label frame i is
  raw frame i. It raises when two raw files have one frame number and when a mask's frame is not a frame of
  the raw (masks and raw of different folders), listing those frames. Left out, the error says which frames
  and object numbers the masks have.
- **`empty_frames`** (optional): the frame numbers (as in the names, not t indices) of the raw frames that have
  no mask file. Such a frame is read as a plane of zeros, and only when it is listed: `open_array` raises
  unless the list is exactly the raw frames without a mask file, and its error writes them all out as runs
  (`263`; `3-17, 40`), so the value is copied from the error. **How to choose it:** a frame without a mask
  file is either a frame that shows no object or a frame nobody annotated, and the names cannot tell which.
  List a frame only when the record says, or the frame shows, that it holds no object. A frame that shows
  objects and has no mask is left out of the raw's urls instead (and so out of `pair_urls`), as the example
  does: a plane of zeros there would label the objects as background.
- **Ids, `id_offset`** (optional, default 1): in a frame, a pixel is `k + id_offset` where mask k is not 0, and
  0 where no mask is. The default is for object numbers that start at 0, where the id cannot be k. `0` keeps
  the numbers as ids where they start at 1. `open_array` raises when an id would be below 1 or above 65535,
  with the object numbers the names hold and the offsets that fit. Ids are unique within a frame; the snippet
  does not claim that k is the same object in the next frame (in the example's files it is not). dtype
  `uint16` always, whatever the masks store.
- **`overlap`** (optional): the id of a pixel that is not 0 in several masks of one frame. One plane of ids
  keeps one id per pixel:
  - `highest` (the default): the highest object number. The other objects lose those pixels.
  - `lowest`: the lowest object number.
  - `background`: 0. Such pixels belong to no object.

  Any other value raises with these three. **How to choose it:** leave it out unless the record says which
  object is on top or that crossings are unlabelled. The snippet does not report how much overlaps; the
  example says what was measured.
- **`key`, `pair_key`** (optional): regular expressions (Python `re`, searched in a zip member's name with its
  folders or in a plain file's url) for names of another form. `key` has the named groups `(?P<t>...)` around
  a mask's frame number and `(?P<k>...)` around its object number; `pair_key` has `(?P<t>...)` around a raw
  file's frame number; all decimal. Defaults: `(?:^|/)(?P<t>[0-9]+)_(?P<k>[0-9]+)\.[^./]+$`
  (`<frame>_<k>.<ext>`) and `(?:^|/)(?P<t>[0-9]+)\.[^./]+$` (`<frame>.<ext>`). **How to choose them:** leave
  them out; when a file's name does not fit, the error lists how the files are named, each run of digits
  written `N` (`'.../masks/N_N_N_N/N_N.png' (2846 files, e.g. ...)`), and the expression is written from that.
  The number `pair_key` reads must be the one the raw's reader orders its frames by.
- **Files.** Each mask is a grey PNG (colour type 0, any bit depth) of the size of every other mask of the
  array; the object is where the stored value is not 0. A palette, colour or alpha PNG raises, since it has no
  single value to compare with 0, and so does a file that is not a PNG or one of another size; the error names
  the file.
- **Axes** `tyx`, also for a series of one frame. A read is of one frame: `t` is an index.
- **Access** `plane`: a frame is all its masks, whatever the box asked for. `open_array` reads the directories
  the urls and `pair_urls` name and one mask (for its header); no pixel is decoded. `read` takes each mask of
  its frame whole with `io.fetch` (a deflated member cannot be read in part; the harness checks its CRC and
  keeps it in the dataset cache), decodes and merges them, and keeps the frame read last, so several crops of
  one frame cost its masks once. A frame listed in `empty_frames` costs nothing.
- **Voxel size:** `None`; the masks carry none.

## Known limits

- One request per mask, one after the other: a frame of 26 masks is 26 small requests. A host that limits
  requests per minute is the harness's to wait for (Zenodo: a frame read after open waited a minute).
- One id per pixel: what `overlap` gives away is lost, and an object wholly under others has no pixel under
  `highest` or `lowest` (and under `background` whenever it is wholly shared). The snippet does not count it.
- An object annotated twice is two ids on one object. The snippet merges the files it is given and cannot tell
  a second annotation from a second object (two folders of the example's zip are like that, and are not bound).
- Frame numbers and object numbers are decimal numbers in the names. A series ordered by a date and time in
  the name is not read.
- `empty_frames` is a list written out; a series annotated on every tenth frame is better bound with urls that
  name the annotated frames.
- Only the first mask's header is read at open. A mask of another size or kind further on is found when its
  frame is read.
- Tested on zip members; plain urls and directory globs go through the same `io.expand` and `io.fetch` but were
  not run against a host.

## Example

`examples/zenodo-7456803-wormswin-celegans-csb1.yaml`: the CSB-1 set of WormSwin (Zenodo 7456803),
`csb-1_dataset.zip` (2.9 GB): 10 video folders `images/<video>/<frame>.png` (RGB, 736x912, 4,631 frames) and
`masks/<video>/<frame>_<k>.png` (60,571 masks, about 0.45 kB each as stored). The raw is read by
`jpeg-png-frame-files-zip-time-series-i1523` with `order: number` as `tcyx`; each label is `tyx` uint16 of the
same length. The binding binds 8 of the 10 folders, and one of them without one frame; both are findings about
the files, not limits of the snippet, and its `reasons` give the evidence:

- **`24_1_0_2`, frame 263** is the one frame of the zip without a mask file. Looked at, it shows the same worms
  as frames 262 and 264: it was not annotated. As a plane of zeros (`empty_frames: [263]`, which reads) it
  would label visible worms as background, so the binding leaves `263.png` out of the raw's urls and of
  `pair_urls` (five globs), and the arrays have 452 frames.
- **`24_1_1_1` and `24_1_1_2`** hold two annotations of every worm, a tight mask and a wider one of the same
  place: 59.9% and 55.0% of their labelled pixels are under two masks (0.0% to 5.4% in the other 8 folders),
  and 521 and 179 masks lie wholly inside another. Merged, each worm would carry two ids. They read without
  error and are left unbound for a human to decide.

What the files hold (all 60,571 masks read independently of the harness and of `imagecodecs`: the mask stretch
of the zip taken by one range request, the local headers walked, each PNG inflated and unfiltered by hand):
8-bit grey PNGs of 736x912 with the values 0 and 255 only, chunks IHDR, IDAT, IEND, no mask of zeros; frame
numbers a run from 0 in every folder and object numbers a run from 0 in every frame, neither with leading
zeros; 3 to 34 masks per frame.

Checked:

- **Against the independent merge, every frame.** Through a stand-in `io` that serves the zip's names and the
  masks' bytes from that stretch, all 4,631 frames of the 10 folders equal the independent merge under
  `highest`, `lowest` and `background`, and the ids of every plane are among its files' k + 1.
- **Against the independent merge, through the harness and Zenodo.** Four to seven frames of each of the 10
  folders (first, middle, last, one at random; 262 to 264 of `24_1_0_2`) equal it, and so do `24_1_0_2` bound
  without frame 263 (452 frames, t 263 = frame 264, the raw's frame numbers equal to the label's) and with
  `empty_frames: [263]` (453 frames, t 263 a plane of zeros).
- **Overlap**, on the 8 bound folders: 464,344 of 22,883,838 labelled pixels (2.0%) are under more than one
  mask, at most three on a pixel; 17 of 40,133 masks lie wholly under a higher-numbered one and have no pixel
  under `highest` (none under `lowest`).
- **k from frame to frame.** The mask that overlaps mask k of a frame most in the next frame has the same k in
  30% to 86% of the cases, by folder: k is not a track, and the ids are per frame.
- **Pairing.** Worms are dark on a grey plate. With the raw read by
  `jpeg-png-frame-files-zip-time-series-i1523`, the raw's mean under the frame's own masks, outside them, and
  under the masks of the frame 100 later is 82.6, 158.0 and 153.4 (`24_0_0_1`, t 320), 95.7, 154.7 and 121.4
  (`24_1_1_2`, t 200) and 86.1, 148.9 and 140.0 (`24_1_0_2` without frame 263, t 263 = frame 264). The ids of
  `24_0_0_1` t 320 drawn over the raw are 7 outlines on the 7 worms seen there.
- **Regions.** A box, a y range with a step with a single x column, a negative t and an empty y range equal
  the same index of the frame read whole; what `read` returns is a copy; t past the end raises `IndexError`,
  and a t range, a missing t and an axis the array lacks raise.
- **Params.** `id_offset: 10` gives the ids k + 10; `key` and `pair_key` written out give the default's planes;
  three member urls of one frame (k 3, 0, 1, in that order) with that frame's image as `pair_urls`, given as a
  string, give `tyx` (1, 736, 912) with the ids 1, 2 and 4.
- **Errors**, each raised at open on the real zip and naming what the files offer: no `pair_urls` (the masks'
  frames `0-449` and object numbers `0-8`), a raw frame without masks (`263`, and the value to set),
  `empty_frames` that have masks, `id_offset: 0` (ids would be 0 to 8; the offsets that fit), an `id_offset`
  that is not a number, an `overlap` that is none of the three, a `key` without a k group, one that does not
  compile, one that fits no file (the form of the names), masks of another folder than the raw (frames
  `450-497`), masks of two folders, a raw of two folders, the images given as masks, a glob that matches
  nothing (the forms of the zip's names), a `pair_key` that fits no file, an RGB PNG given as a mask.
- **Cost**, from an empty cache: open 7.5 MB and 7.5 s (the zip's directory, which also lists the raw's
  files, and one mask); a frame of 7 masks 10.7 kB in 7 requests; read again, and by a newly opened array, no
  bytes. Zenodo allows 133 requests in a window of about a minute, and the harness waits for the next window
  when few are left: that frame took 57 s, nearly all of it one such wait, and the check through Zenodo above
  (about 50 frames, some 600 masks) took 36 minutes.

`harness smoke` on the binding, from an empty cache: ok, raw `[450|498|444|534|458|452|465|441, 3, 736, 912]`,
labels `[450|498|444|534|458|452|465|441, 736, 912]`, 12,505,228 bytes in 2 min 14 s, and for each label the
warning `dtype uint16 is not the record's ['uint8', 'unknown']`: the record describes the single 0/255 mask
files, the snippet returns ids. `harness crop --n 4` made 4 crops (13,740,884 bytes, 1 draw rejected for
overlap, no error), each with its label; in the preview of the first the outline lies on the worm.
`harness verify` of them finds one thing, `crop.json has no licence`: the Record block of the issue, which is
the record these runs were given, has no `license` key. The example binding's `snippets_commit` is the commit
before this snippet's own (a binding cannot name the commit that adds it); a binding written by the worker
names a commit that contains the snippet.
