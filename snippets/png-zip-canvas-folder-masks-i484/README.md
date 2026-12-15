# png-zip-canvas-folder-masks-i484

Colour pictures of differing height and width in one zip, and their per-object masks: one binary PNG per object,
of its picture's size, in a folder beside the pictures. One picture per z plane; its masks merged into one plane
of instance ids.

Written for the Normal Colon Crypt Segmentation Dataset (Zenodo 23677445), one zip of 7.8 GB with 6,856 deflated
members, read by range:

```
training/raw_patches_wsi/{train,valid,test}/
  Images/<stem>.png                 221 / 24 / 48 pictures, 494 to 6281 high in valid
  Annotation/<stem>_<n>.png         crypt masks, one file per crypt
  Annotation_gland/<stem>_<n>.png   gland masks, one file per gland; 171 of them are named <stem>_<n>_.png
```

## What it returns

- Without `masks`: the pictures, `zcyx` uint8, c being R, G, B, one per z plane, sorted by member name.
- With `masks`: `zyx` uint16, plane k holding the masks of picture k as instance ids, 0 where no mask is.

Both have the shape `(pictures, [3,] canvas height, canvas width)`. `access` is `plane`, `voxel_size_nm` is None
(a PNG's pHYs and a JPEG's density are print sizes).

**A picture is a PNG or a JPEG by its first bytes**, whatever its name says (`valid/Images/50HD0006.png` starts
`ff d8 ff e1`). PNGs: 8-bit RGB, RGBA whose alpha is 255 everywhere (dropped; any other alpha raises), grey (given
as R = G = B). JPEGs as libjpeg decodes them to RGB. An EXIF orientation is not applied: pixels are as stored,
which is the grid the masks have.

**Every plane is a canvas.** The pictures differ in size and an array has one shape, so a picture sits unchanged
in the centre of its plane, at row `(height - h) // 2` and column `(width - w) // 2`, and the rest is 0. Its masks
are put at the same place. Nothing is cropped or resampled; a picture larger than the canvas raises when read.

**A mask must have its picture's height and width**, which the label array reads from the picture's header (the
start of the member). Any other size raises, naming both: nothing says where such a mask would lie.

**Ids.** The masks of a picture are numbered 1, 2, ... in name order, runs of digits compared as numbers
(`_2` before `_10`), and a pixel holds the number of the mask that covers it. Where masks overlap, the one
covering fewer pixels is on top. An id says which object of its picture, nothing else; the number in a file name
is not kept (`multi3` has masks 1, 2, 6, 7, 8, 9, which become 1 to 6). An empty mask file takes its number, and
that id does not occur.

**What counts as inside a mask.** A mask is a one-sample PNG; the object is where the value is at least half the
file's largest. Of the 2,489 masks of `raw_patches_wsi` 2,457 hold 0 and 255, 19 hold 0 and 249 or 251, 2 are
empty and 11 have a faint halo of low values around the object (`test/Annotation/50HD0127_1.png`: 8,789 pixels
of 255 and 2,903 of 1 to 79), which is left out. A file with more than 5% of its pixels between 0 and its largest
value raises: it is a picture or a label image, not one object. A label image of a few small ids would pass that
test and be read wrongly; this snippet is for one object per file.

**A picture without masks is a plane of zeros**, and nothing is read for it. That says no object was drawn, not
that there is none.

## Params

- `glob`: fnmatch pattern over the zip's member names for the pictures (`*` also crosses `/`). Without it, or when
  it matches nothing, the error lists the zip's folders with their file counts by extension.
- `masks` (label form): the pattern of a picture's mask files, from the picture's own folder: folders, each
  leading `../` one folder up, then a file name with `{stem}` once (the picture's file name without extension) and
  wildcards only after it. `../Annotation/{stem}_*.png` names, for `x/valid/Images/50HD0084.png`, the files
  `x/valid/Annotation/50HD0084_*.png`. Because it starts at the picture's folder, one glob over several split
  folders keeps each split's masks with its pictures. A file that fits two pictures raises with both.
  Chosen from the folder names in the `glob` error and from the `unclaimed` error, which lists file names.
- `unclaimed` (label form): **what is done with files that are the mask of no picture.** Every file directly in a
  masks folder (a picture of the array aside) must be the mask of one picture. If some are not, open raises
  with all of them listed (the first 24 by name, and the count), with how many pictures have masks and how many
  have none, and with the number to give. Giving that number as `unclaimed` leaves those files out; open raises
  again whenever the number found differs. Read the list first: masks of the chosen pictures under another
  spelling (`<stem>_1_.png` when the pattern says `{stem}_[0-9].png`) want a wider pattern, not this param.
  In this dataset, with `{stem}_*.png`: `train/Annotation` has 6 (5 masks of two pictures that are not in
  `train/Images`, and `1005467 (1, 8330, 22110, 1367, 609).png`), `valid/Annotation_gland` has 1
  (`1005465 (1, 10761, 27004, 1602, 634) 1_.png`), the other four folders none.
- `canvas`: `[height, width]`, the same for the raw and its labels. Leave it out once: open then reads the header
  of every picture (one request each) and raises with the sizes and the canvas that holds them all.

No param needs `harness describe`.

## Requests

Each url is a zip (`io.expand` resolves a glob over zips; a zip that cannot be read by range is fetched whole).
Open reads the zip's directory. A picture is one read of the zip from its local header to the next member's, which
`io` asks for in pieces of 8 MiB. Masks are not read one by one: the masks of the whole array that lie together in
the zip (no more than 64 KiB of other members between two of them) are one read of up to 8 MiB, kept while the next
plane needs it. Here each masks folder is one stretch of the zip, 0.4 to 3.5 MB, so all masks of a folder cost
one or two requests. A label plane also reads the first 256 KiB of its picture for the header; a harness job that
reads the raw plane as well has those bytes already. Members are inflated here and checked against the
directory's size and CRC.

## Limits

- One zip holds a picture and its masks. Masks are PNGs, one object per file, of the picture's size.
- 8-bit pictures only; a palette or 16-bit PNG raises.
- The fill around a picture is 0 in both arrays and cannot be told from data by its value. With pictures of very
  different sizes most of a plane is fill (valid: a 944x1151 picture on a 6281x5143 canvas).
- Ids are per picture and do not carry the file's number.
- A picture is decoded whole for any region of its plane; the last plane built is kept.
