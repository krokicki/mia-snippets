# png-zip-canvas-stem-paired-masks-i947

Pictures of differing height and width in one zip and their binary masks, paired by file stem, where pairing is
partial: some pictures have no mask and some masks no picture. The planes are the pictures that have a mask.

Written for the Diatom Life Cycle Dataset (figshare 18551300), one zip of 41 MB with 1,880 PNG members, read by
range:

```
dataset/{train,val,test}/<NNN_Genus_species>/<stem>.png   976 pictures in 42 folders, 25 to 183 high, 68 to 704 wide
masks/<stem>_imag_res_fill.png                            904 masks in one flat folder
```

799 pictures have a mask, 177 have none, and 105 masks have no picture. A mask's name differs from its picture's
in the folder and in a suffix, and the pictures' folders differ by split and species, so no text replacement and
no glob pairs them: the stem does.

## What it returns

- `array: pictures`: `zcyx` uint8, c being R, G, B, one paired picture per z plane.
- `array: masks`: `zyx` uint8, plane k holding the mask of picture k, 1 inside and 0 outside.

Both have the shape `(paired pictures, [3,] canvas height, canvas width)` and the same plane order, the pictures'
member names sorted as strings. `access` is `plane`, `voxel_size_nm` is None (no file states a pixel size).

**Pairing.** The pictures are the members `glob` matches. The mask of a picture is the member `masks` names when
`{stem}` is the picture's file name without its extension: with `masks/{stem}_imag_res_fill.png`, the mask of
`dataset/train/001_Eunotia_tenella/001_Eunotia_tenella_0001.png` is
`masks/001_Eunotia_tenella_0001_imag_res_fill.png`. Two chosen pictures with one stem raise.

**A picture without a mask is not a plane**, in either array. It is never a plane of zeros: each picture here
shows a valve, and zeros would label it as background. **A mask without a picture is not read.** Neither is left
out silently: open raises with the names of both kinds until the binding states their numbers
(`unpaired_pictures`, `unpaired_masks`), and again whenever the numbers found differ.

**Files.** Pictures and masks are 8-bit PNGs of colour type grey or RGB; any other PNG (16-bit, palette, alpha, a
transparent colour) raises, saying what it is. A grey picture is given as R = G = B; an RGB picture's samples are
given as stored (972 of the 976 here are grey stored as RGB, four differ by up to 4 levels).

**A mask is read as one sample per pixel.** One stored as RGB must have its three samples equal at every pixel,
which each read checks; where they differ the read raises with the first such pixel. A mask holds 0 and at most
one other value (0 and 255 in all 904 here) and is 1 where the file is not 0; a file with more values raises with
them. A mask that is 0 everywhere raises too, naming its picture for `leave_out`: this snippet's planes are
pictures with an object marked.

**Every plane is a canvas.** The pictures differ in size and an array has one shape, so a picture sits unchanged
in the centre of its plane, at row `(height - h) // 2` and column `(width - w) // 2`, and the rest is 0. Its mask
is put at the same place. Nothing is cropped or resampled; a picture larger than the canvas raises when read.

**A mask must have its picture's height and width**, which the label array reads from the picture's header at
each read. Any other size raises, naming both.

## Params

Raw and label take the same params except `array`.

- `array`: `pictures` (raw) or `masks` (label). Without it the error names the two.
- `glob`: fnmatch pattern over the zip's member names for the pictures (`*` also crosses `/`), not the masks.
  Without it, or when it matches nothing, the error lists the zip's folders, each with its file counts by
  extension and one file name. A glob that also takes mask files raises.
- `masks`: the member name of a picture's mask from the zip's root, with `{stem}` once in the file name and no
  wildcard. Chosen by comparing the file names the `glob` error shows for the pictures' and the masks' folders
  (`001_Eunotia_tenella_0001.png`, `001_Eunotia_tenella_0001_imag_res_fill.png`). When it fits no picture, the
  error names the mask it looked for and lists what the pattern's folder holds.
- `unpaired_pictures`, `unpaired_masks`: the number of chosen pictures without a mask, and the number of files
  directly in the masks' folder (chosen pictures aside) that are the mask of no chosen picture, whatever their
  names. Open raises with both lists (the first 12 of each, and the counts) and the numbers to give. Read the
  lists first: if the listed files are masks of the listed pictures under another name, `masks` is wrong.
  Here: 177 and 105.
- `leave_out`: member names of paired pictures left out of both arrays with their masks, for a pair whose mask
  does not mark what the picture shows. A mask that is 0 everywhere says so itself (reading it raises with the
  name to add); any other is found by looking at the masks. Here two: the mask of
  `011_Sellaphora_blackfordensis_0021` is 0 everywhere and that of `008_Nitzschia_amphibia_0016` is 18 pixels at
  the picture's edge; the other 797 paired masks cover 30% to 87% of their picture.
- `canvas`: `[height, width]`. Leave it out once: open then reads the header of every picture of the array and
  raises with the sizes and the canvas that holds them all. It is measured over the pictures that are planes
  (here `[177, 696]`), not over everything the glob matches (`[183, 704]`).

No param needs `harness describe`.

## Requests

The url is the zip (a zip that cannot be read by range is fetched whole). Open reads the zip's directory and,
with `canvas` given, nothing else. Members are read through `io`'s range file, which asks for the zip in blocks
of 1 MiB and keeps them, so a picture costs the block or two it lies in and neighbours in the zip come with it;
the 904 masks here lie together at the end of the zip in under 1 MiB. A label plane reads its mask and the first
64 bytes of its picture. Members are inflated by `zipfile`, which checks each against the directory's CRC.
Measuring the canvas reads a header in every block that holds a picture, here nearly the whole zip (40.9 MB).
`harness smoke` on the example binding fetched 1.6 MB.

## Limits

- One zip holds the pictures and the masks; one mask per picture, of the picture's size, named from its stem.
- 8-bit grey and RGB PNGs only.
- A mask is binary. Which pairs are worth keeping beyond "the mask is not empty" is the binding's `leave_out`.
- The fill around a picture is 0 in both arrays and cannot be told from data by its value. With pictures much
  smaller than the canvas most of a plane is fill (a 30x79 picture on the 177x696 canvas).
- A picture is decoded whole for any region of its plane; the last plane built is kept.
