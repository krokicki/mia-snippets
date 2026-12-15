# png-colour-class-masks-zip-canvas-i439

Pictures of differing height and width and their colour-coded class masks, members of one zip:

```
HCCI Dataset .zip
├── Classes.txt                 the palette: class name -> (r, g, b)
├── Images/<n>.png              774 pictures, 8-bit RGBA, 12 sizes from 1762x2476 to 2019x2889
└── Masks/<n>_Mask.png          774 masks, 8-bit RGB, one colour per class, of their picture's size
```

One snippet reads both arrays of such a binding:

| form | params | array |
|---|---|---|
| pictures (raw) | `glob`, `canvas`, maybe `alpha` | `zcyx` uint8, c = R, G, B |
| class masks (label) | the same `glob` and `canvas`, `masks`, `colours`, maybe `background` | `zyx` uint8 class ids |

Each url names one zip (a plain URL, or `<outer zip>::<inner zip>`). `open_array` reads the zip's directory and
nothing else once the params are given; `read` inflates the files it needs through `zipfile`, which checks their
CRC. `access` is `plane`: one file per z plane, decoded whole for any region of it, and kept for the next patch of
the same plane.

## What the planes are

In both forms the planes are the **pictures** `glob` chooses, sorted by member name as strings. The label form
does not sort the masks by their own names, because that order is another one: `Images/1.png` is before
`Images/10.png` (`.` sorts before `0`), but `Masks/1_Mask.png` is after `Masks/10_Mask.png` and after
`Masks/19_Mask.png` (`_` sorts after every digit). In the set this was written for, two globs sorted separately
pair 772 of 774 pictures with another picture's mask. Here the mask of a picture is the member `masks` names for
it, so plane k of the label is the mask of plane k of the raw by construction, whatever the names sort like.

An array has one shape and the files differ in size, so every plane is `canvas` [height, width]. A picture sits
unchanged in the centre of its plane, at row `(height - h) // 2` and column `(width - w) // 2`, its mask at the
same place, and the rest of the plane is 0 in both arrays: pixels the files do not hold. Nothing is cropped or
resampled; a file larger than the canvas raises at read. This is the placement of `jpeg-png-zip-sizes-glob-i565`
with `canvas` (and of `jpeg-png-zip-canvas-glob-krokicki-65`).

A mask must have the height and width of its picture, since the two are put on the same pixels by their sizes
alone. `read` checks it for every label plane on the picture's header (the first bytes of the picture, not the
picture) and raises on a difference.

## The label values

A mask pixel becomes the position of its colour in `colours`, counted from 1: `colours[0]` is id 1. Id 0 is kept
for what no class covers, which the harness reads as unlabelled: the plane around a mask, and the pixels of the
one colour `background` names, if the masks have such a colour. Every other colour raises at read with the
colours and their pixel counts, so a table that lacks a class is never read as a class or as background, and
smoothed edges between two classes (colours that are in no table) are noticed. The table is the binding's and
not collected from the files: a colour has the same id in every plane, whichever colours a file happens to hold.

Mask files are 8-bit RGB PNGs. An alpha sample (the file's own, or one a `tRNS` chunk makes) is left out when it
is 255 on every pixel; a mask pixel that is not opaque raises. Palette and grey PNGs raise: their ids are their
stored indices or values, which other snippets read.

## The pictures

A picture is a PNG (8-bit grey, grey with alpha, RGB, RGB with alpha) or a JPEG, by its first bytes. A grey
picture is given as R = G = B. An alpha sample is left out when it is 255 on every pixel. Otherwise the picture
raises at read with the number of pixels that are not opaque, their alpha values, the rows and columns they lie
in and the stored samples under them, and the binding decides: `alpha: ignore` reads the stored R, G, B samples
of every pixel as they are. That is right where the pixels are few and at an edge - a picture that was rotated
or shifted when it was registered to others has a sliver of partly transparent pixels there, and its stored
samples under them are still the picture. It is not right where alpha cuts a shape out of the picture; this
snippet has no param for that.

In the set this was written for, 12 of the 774 pictures have such a sliver, at most 0.26% of a picture and never
more than 18 pixels from its edge: `Images/100.png` has 1298 of 5,580,516 pixels (0.02%) with alpha 0..254 in
rows 0..1. `jpeg-png-zip-sizes-glob-i565` and `jpeg-png-zip-canvas-glob-krokicki-65` open these pictures and
raise when they read such a plane.

## Params and how each is chosen

None needs `harness describe`: every missing or unfitting param raises an error that lists what the zip offers.

- `glob`: the pictures, as an fnmatch pattern over the member names (`*` also crosses `/`), the same in the raw
  and the label. Without it, or when nothing matches, the error lists the zip's folders with the number of files
  of each extension. Anchor it at the pictures' folder so that it matches neither the masks nor macOS sidecars
  (`Images/._8.png`): `Images/[0-9]*.png`. A glob that also matches the masks raises.
- `masks` (selects the label form): the name of a picture's mask from the picture's own folder, with `{stem}`
  for the picture's file name without its extension and a leading `../` for each folder up:
  `../Masks/{stem}_Mask.png`. No wildcards: a picture has one mask. Chosen from the zip's listing (the error for
  a missing `glob` shows the folders). When the zip lacks the named mask of any chosen picture, open raises with
  those pictures, the names it looked for and what the named folder holds instead.
- `colours` (label form): the class colours in id order, the first is id 1. Without it open decodes the first
  mask and raises with its colours and their pixel counts, and names the zip's text files (`Classes.txt`) that
  may say which colour is which class; one file rarely holds every class, and a read names each colour the table
  still lacks. The order and the names come from the dataset's own palette; say so in the binding's reasons.
- `background` (label form, optional): the one colour of pixels of no class, read as 0. Leave it out when every
  colour is a class, as in the set this was written for; a colour that is listed nowhere then raises.
- `alpha` (picture form, optional): `ignore`, only after reading the error a picture with non-opaque pixels
  raises, as said above.
- `canvas`: the largest height and the largest width among the pictures, the same in the raw and the label.
  Without it open reads the header of every picture (of every mask in the label form, which is the cheaper way
  to learn it: the masks are small and lie together in the zip) and raises with each size, its number of files,
  the canvas that holds them all and the share of it that would be fill.

## Limits

- The canvas adds pixels the files do not hold (0 in raw and label); the error for a missing `canvas` says how
  much. A set of a few sizes can instead be bound as one array per size by a snippet that selects by size; this
  one has no such form.
- Every picture needs exactly one mask in its own zip, named from the picture's stem. A picture without a mask
  raises at open; narrow `glob` (in the raw too) if some pictures are unannotated.
- At most 255 classes (uint8 ids). Colours are matched exactly: masks saved as JPEG or resampled with smoothing
  hold blends that raise.
- A label plane costs its mask and the first bytes of its picture (one 1 MiB block of the zip, which the raw
  array's read of the same picture shares in a job that reads both).
- Voxel size is None: a PNG's `pHYs` is a print size, and the pixel size of such sets is in a table beside the
  files, if anywhere.
- The JPEG branch (pictures only) is covered by synthetic tests; the real set it was tested on is all PNG.
