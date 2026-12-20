# png-zip-sample-folders-named-labels-canvas-i1213

Samples that are folders of grey PNGs in one or more zips, and label PNGs in another zip that name the sample
folder they belong to, where only some folders have a label. The planes are the samples that have a label.

Written for the NCSU-CUB foraminifera set (PANGAEA 897873), seven zips on `hs.pangaea.de`:

```
NCSU-CUB_Foram_Images_01_<species>.zip          six species zips, 170 to 260 MB each
  NCSU-CUB_Foram_Images_<species>/<sample folder>/imgray_1.png ... imgray_16.png
  NCSU-CUB_Foram_Images_<species>/<sample folder>/<sample folder>/imgray_1.png ...   (173 folders lie inside another)
                                                 987 sample folders: one shell, 16 lighting directions, 8-bit grey
NCSU-CUB_Foram_Labels_01.zip                    2.9 MB
  NCSU-CUB Foram Labels 01/Labelim_<Species>_<sample folder>.png   454 files: 0, aperture 25, chambers 50, 75, ...
  NCSU-CUB Foram Labels 01/Edge_<Species>_<sample folder>.png      454 files: contours, 255
```

454 of the 987 folders have labels, the pictures and the labels are in different zips, one label covers 16
pictures, and the samples are 360 to 960 pixels high and wide. The readers that stack a glob take every folder;
the readers that pair by name take one picture per mask from one zip and threshold or renumber the mask.

## What it returns

- `array: images`: `zcyx`, one labelled sample per z plane, its pictures as channels in the order of the number
  in their file names (`imgray_1.png` is channel 0, `imgray_10.png` channel 9), stored values.
- `array: <set>`: `zyx`, plane k holding that set's label file of sample k, stored values unchanged (the
  binding's `segmentation_type` says what they mean).

All arrays of one raw have the shape `(labelled samples, [pictures,] canvas height, canvas width)` and the dtype
of their first file (`uint8` or `uint16`). `access` is `plane`: a file per sample and channel, and any region of
it costs the file. `voxel_size_nm` is None: a PNG states no pixel size of its specimen.

**URLs.** The first url is `<labels zip>::<pattern>` for the label files, every further url
`<images zip>::<pattern>` for the pictures in one zip of sample folders (`fnmatch`; `*` also crosses `/`). They
are member globs so that the harness fetches the files that are read and not the zips. A pattern that matches
nothing raises with the zip's folders. A sample folder is a folder that directly holds pictures a pattern
chooses, at any depth; its name is its last path part.

**Pairing.** `label_name` is a regular expression over a label file's name. Its group `folder` is the name of
the sample folder, and its group `set` what tells a sample's label files apart
(`(?P<set>Labelim|Edge)_[^_]+_(?P<folder>.+)[.]png`). A label belongs to the folder of exactly that name:

- a folder without a label is no plane, in any array (never a plane of zeros);
- a label whose folder is in none of the zips raises at open, with the nearest names among the folders that
  have no label. Nothing is paired by guessing: `folder_of` says which folder a label is, `leave_out` drops it;
- a folder name that the urls choose twice, two labels of one set for one folder, and a sample that lacks a
  label of one of the sets raise at open.

**Plane order.** The labelled samples in the order of their folders: url by url, then by folder path as text.
The urls and every param but `array` are the same on the raw and on its labels, so plane k of each is the same
sample, and open computes the same list for each.

**Channels.** A sample's pictures are ordered by the last whole number in their file names, and every labelled
sample must hold the same file names, so channel c is one file name throughout. What a channel shows is the
dataset's matter: here the lighting direction of `imgray_<c+1>.png`, which the record says is not the same
direction in every sample.

**Canvas.** The samples differ in size and an array has one shape. Every plane is `canvas` (height, width): a
picture sits unchanged in the centre, at row `(height - h) // 2` and column `(width - w) // 2`, its label at the
same place, and the rest is 0. Nothing is cropped or resampled; a file larger than the canvas raises at read.
The fill is not data: 0 in the pictures, and 0 (background) in the labels.

**A picture must have its label's size.** Each read of a picture compares its height and width with the header
of each of its sample's label files and raises when they differ, naming both. That is what puts a label on its
pictures pixel for pixel; a label array places its file by the file's own size.

**Files.** Grey PNGs of 8 or 16 bits, one bit depth per array. Any other PNG (RGB, palette, alpha, a
transparent colour, fewer bits) raises, saying what it is.

**Transit.** The host answers some requests with a 503 or very slowly, also after the harness's own tries. A
listing or a read that fails in transit (5xx, 429, 408, a timeout, a dropped connection, a body cut short) is
asked again after 5, 15, 45 and 90 seconds; any other error, the byte cap and a host that is not allowed among
them, is raised at once.

## Params and how they are chosen

None needs `harness describe`: each error lists what the zips or the files offer. Bind with the urls alone and
follow the errors.

- `label_name`: without it the error shows the first and last label file name and the first and last sample
  folder; an expression that does not match every label file lists the files it misses.
- `array`: `images`, or a set's name. Without it the error lists the sets `label_name` finds (`labels` when the
  expression has no group `set`).
- `folder_of`: `{name in the label: folder name}`. Given only in answer to the error that lists a label without
  a folder and the nearest folder names, and only after looking at the label over that folder's pictures.
- `leave_out`: folder names as the label files give them, left out of every array.
- `canvas`: leave it out once; open reads one label header per sample and raises with the range of sizes, the
  most frequent ones, the highest and the widest sample, and the canvas to give.

With all given, open reads the zips' directories and the header of the array's first file.

## Tested on

`pangaea-897873-foraminifera-led-illumination-seg`: six raws, one per species zip (85, 75, 75, 75, 77 and 67
labelled samples, 16 channels, `uint8`), each with its `Labelim` and its `Edge` label. Every plane of all 18
arrays, 454 samples x (16 pictures + 2 labels), was read through the snippet from the downloaded zips and
compared with the files decoded by another PNG decoder (pypng) and paired and placed independently. All 7264
pictures are 8-bit grey, hold the 16 names `imgray_1.png` to `imgray_16.png` and have their label's size. Two
G. bulloides labels spell their folder with its words in another order; the snippet raised on them and
`folder_of` names their folders, after the contours were looked at over the pictures. `harness smoke` and a
crop job of 4 ran against the host.

## Limits

- A label is found by its folder's exact name only; another spelling needs `folder_of`.
- One label file per sample and set, of the sample's size. Labels are returned as stored: no thresholding, no
  renumbering.
- The fill around a smaller sample is 0 and is not data; a few large samples make the canvas of their array
  large. `leave_out` drops them.
- Each file is fetched and decoded whole (a PNG has no smaller unit). A stored member is read by range, a
  deflated one staged with `io.fetch`.
- Grey PNGs only. A colour picture is not converted.
- The regular expression is the binding's: it is run on every label file name at open.
