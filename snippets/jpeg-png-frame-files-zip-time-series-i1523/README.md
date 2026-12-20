# jpeg-png-frame-files-zip-time-series-i1523

Reads **a time-lapse kept as one JPEG or PNG file per frame** as **one array with a t axis**: `tcyx` for colour
frames (c = R, G, B), `tyx` for grey ones. A grey PNG of 8 or 16 bit keeps its stored values, so it also reads
the per-frame instance masks of such a series. The files are the members of a zip that a glob names, member urls
or plain urls. The order of the frames is read from their file names: a date and time, or a number.

Written for `zenodo-21881225-deepweed-duckweed-fronds` (Zenodo 21881225, three zips):

| files | array | order |
|---|---|---|
| `independent_test_set.zip::images/*.jpeg` (10 colour JPEGs, 1600 x 1200) | `tcyx [10, 3, 1200, 1600] uint8` | `timestamp` |
| `independent_test_set.zip::masks/*.png` (10 grey 16 bit PNGs, frond ids) | `tyx [10, 1200, 1600] uint16` | `timestamp` |
| `petri_dish.zip::petri_dish/*.jpeg` (1,664 colour JPEGs, 3.15 GB zip) | `tcyx [1664, 3, 1200, 1600] uint8` | `timestamp` |
| `microfluidics.zip::microfluidics/new_img_*.png` (115 RGB PNGs, 251 x 1024) | `tcyx [115, 3, 1024, 251] uint8` | `number` |

`jpeg-zip-glob`, `jpeg-png-zip-rgb-glob` and `png-zip-grey-glob-krokicki-92` present the same members with every
file a z plane, in the text order of the names, which a record with time may not be read as (SPEC §2). They stay
the readers of such files for a record without time, so this snippet supersedes nothing.

## Urls

A zip member glob, `<zip url>::petri_dish/*.jpeg` (it takes globs: `io.expand` resolves them, `*` also crosses
`/`), member urls or plain urls; several urls are taken together as one series. A glob over an HTTP directory
index expands to plain urls the same way (tried on the harness's local server only). The zip is read by range:
its directory, then one member per frame read.

Anchor the glob at the folder and the name: `microfluidics/new_img_*.png` leaves out the 17 plot PNGs under
`microfluidics/output/`, which `*.png` would match.

A glob that matches nothing is answered with what the zip holds, its names grouped by the pattern they share
(every number written `#`): `'petri_dish/#_#_#_#_#_#.jpeg' x1664 (e.g. 'petri_dish/2024_02_20_14_05_01.jpeg'),
'petri_dish/log.txt', 'petri_dish/petri_dish_timelapse.mp#'`.

## The order of the frames: the file names

Nothing in a JPEG or a PNG of this record says when it was taken (the JPEGs are JFIF with a comment and no
EXIF; the PNGs have `IHDR`, `IDAT` and `IEND` only), the zips are not in time order, and names sorted as text are
not either (`new_img_102` sorts before `new_img_12`). So the order is read from each file's name, and `order`
says how:

- **`timestamp`**: the date and time in the file name, a year of four digits, then month, day, hour, minute and
  second of two digits each, with one separator between them (`_ . -` in the date, `_ . - T` or a space before
  the hour, `_ . : -` in the time): `2024_02_25_17_45_01.jpeg`. It is read as a date and a time of day, and frame
  `i` is the file with the `i`-th earliest. A name with no such date and time, with two of them, or with one
  that is not a date (`2024_13_25_...`) is refused by name.
- **`number`**: the last run of digits of the file name before its extension (`new_img_102.png` is 102), compared
  as a number. Frame `i` is the file with the `i`-th lowest.

Folders and the extension are not searched. In both orders:

- **The names are alike apart from the date and time or the number.** `a_<time>.jpeg` and `b_<time>.jpeg`
  together are two series, and are refused with both patterns and their counts; a glob for one reads it.
- **No two files have one date and time or one number** (`f_1.png` and `f_01.png`): refused with the pairs.
- **The frames are the files there are.** The times need not be evenly spaced and the numbers need not be a
  run: the microfluidic frames are numbered 0, 3, 6, ... 336 and also 104 and 115, and the petri-dish
  series has one step of 10 min among steps of 5. What the array presents is the order; the time between two
  frames is in `keys`, not in the array.

The opened array carries `names` (the files in t order), `keys` (their dates and times as `YYYY-MM-DD
HH:MM:SS`, or their numbers, in t order) and `order`.

## Params

None of them needs `harness describe`: each is chosen from the record, `harness list` of the zip, or the error
this snippet raises.

- **`order`** (`timestamp` or `number`; every array needs it). Left out or misspelt, open raises with what each
  order would make of the names the urls stand for:
  `'timestamp': 10 of the 10 names have one, 10 different, 2024-02-24 21:50:01 to 2024-02-26 08:45:01;
  'number': 10 of the 10 names have one, 1 different, 1 to 1`. The order to choose is the one in which every
  name has one and all are different, and which the record's documents say is the capture time or frame number.
  A label takes the order of its raw.
- **`pair_urls`** (optional; set it on every label): the urls of the array this one pairs with, a list or one
  url. Open reads that array's dates and times (or numbers) from its names with the same `order`, opening none
  of its files, and raises unless they are this array's, listing those on one side only: `1 only in the urls
  (2024-02-27 00:00:00), 1 only in pair_urls (2024-02-25 05:20:01)`. Label frame `i` is then raw frame `i`
  because both are the file of the `i`-th date and time, not because the counts are equal.
- **`count`** (optional): the number of frames the urls must name. Open raises with the number found and the
  first and last date and time or number when it is another.

## The array

- **Axes.** `tcyx` when the first frame has three colour samples per pixel, c = R, G, B; `tyx` when it has one.
  A single file is a series of one frame (`t` of 1).
- **Format by the first bytes**, not the name: a PNG named `.jpeg` is read as a PNG.
  - **JPEG**: 8 bit, one sample (grey) or three (colour). The decoder (`imagecodecs.jpeg_decode`, libjpeg-turbo)
    gives a YCbCr JPEG as RGB. An EXIF orientation is not applied: the pixels are as stored. A JPEG that does not
    end with its end-of-image marker (zero bytes after it are passed over) is refused, because the decoder fills
    what a cut file lacks with grey and reports nothing.
  - **PNG**: grey (colour type 0) or RGB (2) of 8 or 16 bit, values as stored; 16 bit is `uint16`. An RGB PNG
    with an alpha (colour type 6, or `tRNS`) gives its three colour samples when the alpha is opaque throughout
    and is refused otherwise. Palette PNGs, grey with alpha, 1, 2 and 4 bit grey (the decoder rescales them) and
    a grey PNG that names a transparent value are refused with what the file is.
- **Shape and dtype** from the header of the first frame's file (the JPEG's start-of-frame segment, the PNG's
  `IHDR`). Every other file is checked against it when it is read: a file of another size, sample count or bit
  depth is refused by name, nothing is padded or cast.
- **`voxel_size_nm`** `None`: a JFIF density and a PNG's `pHYs` are print sizes, and time has no entry.
- **`access`** `plane`: one file is one frame, and neither format decodes in part, so any box of a frame costs
  its file. `read` takes `t` as an index (one frame a read, SPEC §2), fetches that frame's file with `io.fetch`
  (a zip member is one request, stored or deflated, checked against the zip's CRC and kept in the dataset
  cache), decodes it and cuts the region out. The last decoded frame is kept, so the channels and the boxes of
  one frame cost one decoding.
- **Opening reads no pixels**: the zip's directory (`io.expand`), and the first frame's file for its header,
  which is not decoded.

## Measured on the record (zenodo.org, 2026-12-18)

- **`harness smoke`** on the example binding, empty cache: ok, raw `[10, 3, 1200, 1600]`, label
  `[10, 1200, 1600]`, no warnings, 2,679,875 bytes (the zip's last block of 771 kB with its directory, the first
  frame's JPEG and its mask).
- **Every frame of the test set.** With `independent_test_set.zip` fetched whole once (18,597,054 bytes; `io`
  then serves its members from that copy), all 10 raw frames read through the snippet equal the member
  `images/<stem>.jpeg` read with `zipfile`, and are within 2 grey levels of that JPEG's stored Y, Cb, Cr samples
  converted to RGB by the JFIF formula, which fixes c as R, G, B. All 10 label frames equal `masks/<stem>.png`
  decoded without a PNG library (zlib and the five row filters by hand). Boxes, single channels and strided
  boxes equal the same cut. Frame `i` of both is the `i`-th date and time: 2024-02-24 21:50:01 (t 0) to
  2024-02-26 08:45:01 (t 9).
- **The record's sample** `2024_02_25_17_45_01` is t 5: raw 0..255, mean 101.2; mask 34 ids, largest 38, as the
  record says. The frond counts over t are 29, 31, 32, 32, 33, 34, 32, 34, 33, 34.
- **Masks lie on their frames.** In every frame the pixels under the mask are dark green (mean R, G, B 27..38,
  32..46, 8..18) and those outside are the pink medium (107..131, 77..101, 93..125); in frame 0 each of the 29
  ids is low in blue (mean B 4..34, against 118 outside). (One id of frame 0 has a second, small piece on a
  reflection of the well's wall, as the source stores it.)
- **The test frames are petri-dish frames.** Each `images/<stem>.jpeg` has the size and CRC of
  `petri_dish/<stem>.jpeg` in the two zips' directories; they are frames 1245, 1335, 1364, 1394, 1424, 1484,
  1514, 1544, 1633 and 1663 of that series, 2.4 to 7.5 h apart.
- **`petri_dish.zip`** (3.15 GB, read by range): opens as `tcyx [1664, 3, 1200, 1600] uint8`, 2024-02-20
  14:05:01 to 2024-02-26 08:45:01; 1,662 steps of 5 min (299 to 301 s) and one of 10 min. All 1,664 members are
  deflated, 1.47 to 2.06 MB.
- **`microfluidics.zip`**: opens as `tcyx [115, 3, 1024, 251] uint8`, numbers 0 to 336. With the zip fetched
  whole (130 MB), all 115 frames read; five (t 0, 34, 35, 36, 114) equal the member decoded by hand. The number
  order is the order in time: neighbouring frames differ by 5.7 grey levels on average in number order, 8.8 in
  the text order of the names (which is also the zip's member order), and 17.7 at best in 200 random orders;
  frames 2, 5, 20 and 60 apart differ by 8.8, 17.0, 18.9 and 27.1.
- **`harness smoke`** on a binding of those two series (empty cache): ok, no warnings, 4,318,222 bytes. **`harness
  crop --n 4`** on it: 4 crops made from the petri-dish series (t 90), no errors, 1,854,414 bytes.
- **`harness crop --n 4`** on the example binding, empty cache: 4 crops made (two placed on an annotation), none
  rejected, no errors, 2,688,842 bytes. `harness verify` on them reports one thing per crop, `crop.json has no
  licence`: the record block of the issue, which the test ran with, has no `license`.
- **Time.** Zenodo answers many requests of a run with 429, which `io` waits out: a smoke took 1 to 4 min,
  almost all of it waiting.
- Away from the host, over the harness's local range server: colour and grey JPEGs, grey 8 and 16 bit PNGs, RGB
  8 and 16 bit PNGs and PNGs named `.jpeg`, in stored and deflated zips, by timestamp and by unpadded number,
  come in time order whatever the zip's order; member urls, plain urls and a directory index open; opening
  costs the directory and one file. A missing or misspelt `order`, a wrong `count`, a name without a date and
  time, a date that is none, two patterns, two files of one number, a label whose dates differ from its raw's,
  a glob that matches nothing, a file of another size or kind, an alpha that is not opaque, palette, 4 bit and
  `tRNS` PNGs, a file that is neither format, and cut PNG and JPEG files are each refused with the error
  described above.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.

## Limits

- One frame is one 2D image, and all frames of an array have one size and type. There is no z, and channels
  are a colour image's samples, never separate files.
- The order comes from the file name alone, in the two forms above. A date and time written without separators
  (`20240225174501`), an elapsed time (`01d06h00m`) or a number that is not the last one of the name
  (`t012_c1.png`) is not read; there is no param to name another place.
- `timestamp` reads the date and time as written, with no time zone: a series that crosses a clock change in
  local time would have an hour doubled or missing in `keys`, and frames taken in the doubled hour could be out
  of order.
- The array does not say how far apart its frames are. The bound test set is ten picks from a longer series, 2.4
  to 7.5 h apart: its t is their order, not an index into that series.
- Label ids are presented as stored, per frame. Nothing here relates an id in one frame to an id in the next.
- A JPEG with bytes other than zeros after its end-of-image marker is refused, not decoded.
- A read of a frame fetches its whole file (about 1.9 MB for a petri-dish JPEG), one request each; Zenodo limits
  requests, so a job that reads many frames waits.
