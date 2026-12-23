# jpeg-png-frame-files-split-zips-time-series-i1718

Reads **a time-lapse kept as one JPEG or PNG file per frame** as **one array with a t axis**, also where the
series is **split over several zips or folders**: `tcyx` for colour frames (c = R, G, B), `tyx` for grey ones, and
`tyx` for a two-valued mask whatever its files are (`mask`). The files are the members of zips that globs name,
member urls or plain urls. The order of the frames is read from their file names: a number, or a date and time.

Written for `github-xiao-ying-zebrafish-larvae-segmentation-tracking` (ten sequences, a zip of JPEG frames and a
zip of mask PNGs each, on raw.githubusercontent.com):

| files | array | params |
|---|---|---|
| `08_Part1.zip::08_Part1/img*.jpg` (400) and `08_Part2.zip::08_Part2/img*.jpg` (359) | `tcyx [759, 3, 960, 1280] uint8` | `order: number`, `parts: 2` |
| `NN.zip::NN/img*.jpg` (the other nine sequences, 110 to 461 frames) | `tcyx [n, 3, h, w] uint8` | `order: number` |
| `NN_GT.zip::NN_GT/img*[0-9].png` (masks; 8 of them JPEGs, 42 with a JPEG's noise) | `tyx [n, h, w] uint8`, values 0 and 255 | `order: number`, `mask: [0, 255]` |

It supersedes `jpeg-png-frame-files-zip-time-series-i1523`, which this is with two additions (`parts`, `mask`):
that one takes the files of two folders for two series and refuses them, so a series split over two zips could
only be read as two arrays, half a series each. With one folder and neither param this snippet reads what that
one reads. One thing is stricter: files of two zips whose folders have the same name are two folders here and
need `parts` (there only the member names were compared).

## Urls

A zip member glob, `<zip url>::08_Part1/img*.jpg` (it takes globs: `io.expand` resolves them, `*` also crosses
`/`), member urls or plain urls; a glob over an HTTP directory index expands to plain urls the same way. Several
urls are taken together as one series: **one url per part** of a split series, or several globs that together
name the frames wanted (`10/img[0-9][0-9].jpg`, `10/img[1-3][0-9][0-9].jpg`, ... for img01 to img460 of 461).
The order of the urls means nothing. Each zip is read by range: its directory, then one member per frame read.

A glob that matches nothing is answered with what the zip holds, its names grouped by the pattern they share
(every number written `#`): `'#_Part#/img#.jpg' x400 (e.g. '08_Part1/img01.jpg')`.

## The order of the frames: the file names

Nothing in these JPEGs and PNGs says when they were taken, the zips are not in frame order, and names sorted as
text are not either (`img100` sorts before `img11`). So the order is read from each file's own name (folders and
the extension are not searched), and `order` says how:

- **`number`**: the last run of digits of the file name before its extension (`img102.jpg` is 102), compared as
  a number, so `img01`, `img99`, `img100` come in that order. Frame `i` is the file with the `i`-th lowest.
- **`timestamp`**: the date and time in the file name, a year of four digits, then month, day, hour, minute and
  second of two digits each, with one separator between them: `2024_02_25_17_45_01.jpeg`. Frame `i` is the file
  with the `i`-th earliest. A name with no such date and time, with two, or with one that is no date is refused.

In both orders:

- **The file names are alike apart from the number (or date and time)**, in whatever folder the files lie:
  `img#.png` and `img41(#).png` together are refused with every pattern and its count. A glob for one reads it.
- **No two files have one number**, also across parts (`P1/img07` and `P2/img07`, or `img01` and `img1`):
  refused with the pairs. A second part numbered from 1 again is therefore not joined; nothing renumbers files.
- **The frames are the files there are.** The numbers need not be a run and the times need not be evenly spaced;
  `keys` has them. Where a label must have the same frames as its raw, `pair_urls` checks it.

## A series split over several zips or folders: `parts`

A **folder** is where a file lies: a zip and the folder in it (`08_Part1.zip::08_Part1/`), or a plain url's
directory. Files in more than one folder are refused, because a glob that reaches two folders usually reaches
two series:

```
urls: the 759 files, named alike apart from their number ('img#.jpg'), lie in 2 folders
('08_Part1.zip::08_Part1/' x400 with numbers 1 to 400, '08_Part2.zip::08_Part2/' x359 with numbers 401 to 759).
The files of one folder are one series. Where the record says that these folders are the parts of ONE series,
split over several zips or folders, set params.parts to 2 ...
```

`parts: 2` says that they are one series. Then the frames are the files of both, in the order of their numbers,
and open still checks what makes them one series:

- the files lie in exactly `parts` folders (another number is refused with the folders, their counts and ranges);
- the file names are alike apart from the number, and no number occurs twice (above);
- **each part ends before the next begins**: folders whose numbers cross (1, 3, 5 ... and 2, 4, 6 ...) are
  refused; they may be two channels or two recordings, and this snippet does not interleave them;
- **every part has the frame size and type of the first**: open reads the first file of each part for its
  header, and names both files when they differ.

The opened array carries `parts`: per part, in t order, its folder, the frames `[t, end)` it holds and its first
and last number.

## A two-valued mask: `mask`

`mask: [0, 255]` names the two values the files of a binary mask hold. The array is then `tyx`, one plane a
frame, with those two values and no other:

- **A file is grey, or grey stored as RGB** (three equal samples, with or without an alpha that is opaque
  throughout). A file whose samples differ raises at its read with the number of such pixels and the first.
- **A file is a PNG or a JPEG by its first bytes**, whatever its name, and the frames of one mask may be of
  both kinds, with one, three or four samples.
- **Each pixel is read as the nearer of the two values.** A mask that a file keeps lossy (a JPEG, or a PNG made
  from one) holds values near the two, 0..46 and 207..255 in this record, where the others hold 0 and 255;
  read as stored, the noise around 0 would be foreground under a binary label (nonzero). A pixel in the middle
  half between the two values (64..191 for `[0, 255]`) raises at its read, with the count and the range: a
  two-valued mask has none (this record has none in 2,888 files), so a grey picture is not read as a mask.

Without `mask` the frames are read as stored: colour files as `tcyx`, grey files as `tyx` with their stored
values (a grey 8 or 16 bit PNG of ids), and a file of another sample count than the first is refused.

## Params

None of them needs `harness describe`: each is chosen from the record, `harness list` of the zips, or the error
this snippet raises.

- **`order`** (`number` or `timestamp`; every array needs it). Left out or misspelt, open raises with what each
  order would make of the names: `'number': 759 of the 759 names have one, 759 different, 1 to 759; 'timestamp':
  no name has one`. Choose the one in which every name has one and all are different, and which the record says
  is the frame number or capture time. A label takes the order of its raw.
- **`parts`** (optional): the number of folders the one series lies in. Set it to the number the error above
  gives, and only where the record says the folders are parts of one series (its layout: "seq 8 split:
  08_Part1.zip img1-400, 08_Part2.zip img401-759"), never to join folders that are series of their own.
- **`mask`** (optional, labels only): the two values of a two-valued mask, from the record's classes or value
  range. Not for a raw, and not for a label of ids.
- **`pair_urls`** (optional; set it on every label): the urls of the array this one pairs with, a list or one
  url. Open reads that array's numbers (or times) from its names with the same `order`, opening none of its
  files, and raises unless they are this array's, listing those on one side only: `0 only in the urls (none),
  359 only in pair_urls (401, 402, ...)`. Frame `i` of both is then one time point because both are the file
  of the `i`-th number, not because the counts are equal. The folders of the pair's files are not looked at
  (its own opening checks them).
- **`count`** (optional): the number of frames the urls must name. Open raises with the number found and the
  first and last number when it is another.

## The array

- **Axes.** `tcyx` when the first frame has three colour samples, c = R, G, B; `tyx` when it has one, and
  always with `mask`. A single file is a series of one frame.
- **JPEG**: 8 bit, one sample or three; the decoder (`imagecodecs.jpeg_decode`, libjpeg-turbo) gives a YCbCr
  JPEG as RGB. An EXIF orientation is not applied. A JPEG that does not end with its end-of-image marker is
  refused, because the decoder fills what a cut file lacks with grey and reports nothing.
- **PNG**: grey or RGB of 8 or 16 bit, values as stored. An RGB PNG with an alpha gives its colour samples when
  the alpha is opaque throughout and is refused otherwise. Palette PNGs, grey with alpha and 1, 2 and 4 bit
  grey are refused with what the file is.
- **Shape and dtype** from the header of the first frame's file; every other file is checked against it when it
  is read (the first file of each part at open). Nothing is padded or cast.
- **`voxel_size_nm`** `None`: a JFIF density and a PNG's `pHYs` are print sizes.
- **`access`** `plane`: one file is one frame and neither format decodes in part. `read` takes `t` as an index,
  fetches that frame's file with `io.fetch` (a zip member is one request, checked against the zip's CRC),
  decodes it and cuts the region out. The last decoded frame is kept.
- **Opening reads no pixels**: the zips' directories, and the first file of each part for its header.

## Measured on the record (raw.githubusercontent.com, 2026-12-20)

- **`harness smoke`** on the example binding (ten raws, ten labels), empty cache: ok, no warnings, 9,844,471
  bytes; sequence 8 opens as `[759, 3, 960, 1280]` with its label `[759, 960, 1280]`.
- **`harness crop --n 4`**, empty cache: 4 crops made (two of sequence 5 at t 22, two of sequence 8 at t 518, in
  its second part; in the preview the mask's outline lies on the larva), no errors,
  9,939,998 bytes. `harness verify` reports one thing per crop, `crop.json has no licence`: the record block of
  the issue, which the test ran with, has no `license`.
- **Every frame.** With the 21 zips fetched whole, all 2,888 raw frames read through the snippet equal the zip
  member of their number decoded with `zipfile` and `imagecodecs`, and all 2,888 label frames equal that
  member's first sample cut at 128. Raw and label of every frame have one number.
- **Sequence 8 is one series.** Frames 1 to 759 in number order; the mean grey difference between neighbouring
  frames is 0.41 (median), at most 1.15, and 0.38 across the two parts (t 399 to 400).
- **Masks lie on their frames.** In every sequence the fish is darker than the well: raw under the mask minus
  outside is -26 to -67 grey levels (median per sequence) and negative in 2,887 of 2,888 frames. Shifting the
  label against the raw by 1, 5 or 20 frames either way weakens that in every sequence (sequence 8: -55.0
  at 0, -53.2 and -54.3 at 1, -44.1 and -45.6 at 5, -22.6 and -25.3 at 20).
- **The mask files.** 2,838 hold only 0 and 255. 8 are JPEGs named `.png` (02_GT img85, 175, 178, 201, 218,
  219; 07_GT img20; 08_GT img08) and 42 of 08_GT are RGB PNGs with an opaque alpha that hold a JPEG's noise;
  in those 50, about 2,000 pixels a frame are stored 1..46 and read as 0. No file has a pixel from 64 to 191 or
  samples that differ.
- **Raw.** Sequences 1, 3, 7 and 10 are grey stored as RGB (equal samples in every frame); the others are colour.
- **Errors on the record**: no `parts`, `parts: 3`, `parts: 2` on one part, no `order`, a wrong `count`, a label
  paired with one part alone, `07_GT/*.png` (two extra files named `img41(2).png`, `img100(2).png`) and a glob
  that matches nothing are each refused with the errors quoted above.
- **`test_snippet.py`** (this directory; `cd harness && pixi run python -m pytest ../snippets/<this>/test_snippet.py`)
  runs the same on zips made in the test, through the harness's loader and `io` over its local range server: a
  split series in number order whatever the order of the urls and members, the refusals above, two folders of
  one zip, plain urls in two directories, one zip by number and by timestamp, masks from grey, RGB, RGBA-with-noise
  and JPEG-named-`.png` files, and what open costs (the directories and one file per part).

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.

## Limits

- One frame is one 2D image, and all frames of an array have one size and type. There is no z, and channels are
  a colour image's samples, never separate files.
- Parts are joined only as runs that follow one another, by the numbers the files have: a part numbered from 1
  again, or folders whose numbers alternate, are refused, not renumbered or interleaved.
- The order comes from the file name alone, in the two forms above; a number that is not the last one of the
  name (`t012_c1.png`) is not read, and there is no param to name another place.
- `mask` reads two values. A mask of more classes, or one whose lossy files blur further than a quarter of the
  way between the two values, is refused at the read.
- The array does not say how far apart its frames are; label ids are presented per frame.
- A read of a frame fetches its whole file (18 to 58 kB for a frame of this record), one request each.
