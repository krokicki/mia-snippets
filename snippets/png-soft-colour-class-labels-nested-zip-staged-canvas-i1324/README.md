# png-soft-colour-class-labels-nested-zip-staged-canvas-i1324

Reads 8-bit RGB PNG pictures of many sizes and their colour-coded class labels, RGB PNGs too, from two folders
of a zip that lies **inside another zip** which is reached only by staging the outer zip whole. The raw array is
the pictures that have a label, on one canvas; the label array is their labels as **class ids**, each pixel the
id of the listed colour it is nearest to, placed on the canvas as the picture is.

Why it exists: `tiff-png-nested-zip-staged-glob-i715` reads such a nested zip, but its mask form gives a pixel's
largest colour sample, which merges colour-coded classes into one foreground, and it has no canvas, so a folder
of 182 sizes is 182 arrays. `png-colour-class-masks-zip-canvas-i439` has class colours and a canvas, but pairs a
picture with a mask of the same file name only, raises on any colour that is not listed exactly, and opens the
zip by range. Here the label names differ from the picture names by a number, and the labels' colours are soft
(13,750 distinct RGB triples in one label of three classes).

- **URL.** One url per array: `<outer zip url>::<inner zip member>`. The part after `::` is the exact name of
  one zip inside the outer zip, no glob. A plain `<zip url>` is read too, for a zip that holds the folders
  itself. An inner member that is not there raises with the outer zip's members.
- **Two forms, one set of planes.** The raw array names the pictures with `glob` and the labels with `partner`;
  the label array names the labels with `glob`, the pictures with `partner`, and says `mask: true`. Both give
  the same `key`, `canvas` and `skip`. The planes of both are the **pairs**: the pictures that have a label.
  Every label must have a picture (one without raises and is listed); pictures without a label are left out.
- **`key`.** A regular expression matched against the whole base name (extension included) of every picture
  and every label; a file's key is what its capture groups hold. A picture and its label have the same key, and
  the planes are ordered by key, digit runs comparing as numbers. Without it the key is the base name without
  its extension. Two files of one folder with one key raise. z is a file index, not a depth.
- **Files.** 8-bit RGB PNGs, or RGB with an alpha that is 255 on every pixel (a pixel that is not opaque raises
  at `read`). Grey, palette and 16-bit PNGs, and files that are not PNGs, raise at open and say what they are.
- **Raw form.** `zcyx` uint8, c = red, green, blue as stored.
- **Label form (`mask: true`).** `zyx` uint8. A pixel holds the position, counted from 1, of the colour in
  `colours` that its own colour is nearest to (Euclidean distance in R, G, B), or 0 where it is nearest to
  `background`. Of two listed colours equally near, the background wins, then the class listed first. Without
  `background` every pixel of a label is a class. No pixel has to be a listed colour exactly.
- **An unlisted colour raises at `read`.** A pixel is off the palette when it is farther than 96 from every
  listed colour. The blend along an edge between two listed colours is (it is up to half their distance from
  both), in a line a few pixels wide. A label that holds a square of 17 x 17 such pixels has a colour over an
  area that the binding does not list: the read raises with the place, the median colour there and the file's
  off-palette colours with their shares. Nearest never means that anything goes.
- **Canvas.** Every plane is `canvas` (height, width). Pixel (y, x) of a file is pixel (y, x) of its plane, and
  the rest of the plane is 0 (in a label: id 0). A canvas smaller than a file raises at open; nothing is cropped,
  turned or resampled.
- **A label must have its picture's size**, since that is what puts the two on the same pixels. `open_array`
  compares the headers of every pair, in both forms, and raises with every pair that differs: the key, both
  member names and both sizes, and whether height and width are swapped. **`skip`** lists the keys of pairs to
  leave out, the same in both arrays; the error gives the list. A pair that differs and is not named keeps
  raising, so a label is never read against a picture of another size.
- **Access.** `plane`. `open_array` stages the whole outer zip with `io.fetch` (its full size counts against
  the job's byte cap once), inflates the inner zip into memory (kept for the other array of the job) and reads
  29 bytes of every picture and label it pairs. No pixel is decoded, except by the error that offers `colours`.
  `read` inflates and decodes the members of the planes it is asked for, cuts the region and keeps the last
  plane; a PNG cannot be read in part.
- **Voxel size.** `None`. The files state none (no pHYs chunk).

## Choosing the params

Nothing here needs `harness list` or `harness describe <file>`, which cannot read a zip inside a staged zip.
Each error says what the zip offers; bind, run `harness smoke`, read the error, add the param.

1. **The url's inner zip.** Bind the outer zip url alone with any `glob` and `partner`: the error lists the
   outer zip's members and says how to name one in the url.
2. **`glob` and `partner`.** Bind a pattern that cannot match (`glob: nothing-matches-this`). The error lists
   the inner zip folder by folder: file counts by extension and the first three names
   (`'label_aug/': 319 .png ('DZT_dj_020-94-new.png', 'DZT_dj_021-95-new.png', 'DZT_dj_030-91-new.png', ...)`). The pictures' folder is the raw's `glob` and the
   label's `partner`; the labels' folder the other way round.
3. **`key`.** Start without. If the names of a picture and its label differ, the error says how many labels
   have no picture with their key, lists the first, and shows the picture whose name starts most like the
   first one's (`'label_aug/DZT_dj_020-94-new.png'` and `'data_aug/DZT_dj_020-87-new.png'`); write an expression
   whose groups hold what the two names share (`^(.*)-\d+-new\.png$`) and give it to both arrays.
4. **`skip`.** Leave it out. If labels differ in size from their pictures, the error lists each such pair with
   both sizes and ends with the `skip` list to give to both arrays. Say in `reasons` why they are left out.
5. **`colours` and `background`.** Bind the label with `mask: true` and no `colours`. The error decodes 6 labels
   and lists their colours, each sample rounded to 0, 64, 128, 191 or 255, with pixel shares
   (`[0, 0, 0] 45.75%, [255, 0, 0] 37.24%, [255, 255, 0] 13.94%, [191, 0, 0] 0.79%, ...`). The colours with a
   large share are the classes and the background; the small shares between them are edge blends and need no
   entry. Which class a colour is, and their order, come from the record (`classes`) or the dataset's
   documents, not from the file. A class that the 6 labels lack shows later as a read error that names its
   colour; append it.
6. **`canvas`.** Leave it out: the error gives the largest height and width among the pairs, the sizes with
   their counts and the share of the canvas that would be fill. Give those two numbers to both arrays.

## Tested on

`mendeley-mnh5hhg7r2-coal-maceral-labels` (Mendeley Data mnh5hhg7r2, "A coal maceral dataset with corresponding
labels"): the whole-dataset zip (1,488,170,480 bytes) holds the deflated member
`A coal maceral dataset with corresponding labels/coal maceral dataset.zip` (1,487,772,370 bytes) with
`data_aug/` 697 PNG and `label_aug/` 319 PNG, all 8-bit RGB. Every label stem has a picture; 4 labels have the
height and width of their picture swapped (`JZTA_gj_zg_061`, `JZTB_gj_zg_061`, `QZT_dj_202`, `QZT_dj_223`) and
are left out with `skip`, which leaves 315 pairs of 181 sizes on a canvas of 1584 x 1584 (43 % fill).

What was looked at before the reader was written, over all 319 labels (not through the harness):

- **Colours.** 51.2 % of the pixels are exactly a pure colour, 89.0 % within 8 of one (largest sample
  difference), 97.1 % within 32; 1.4 % are farther than 64. Pixels farther than 96 from black, red, yellow and
  blue are 0.6 % of a label at the median and 5.2 % at most, along the edges of the regions; the thickest blob
  of them in any label holds a 9 x 9 square and no 11 x 11 one. Pixels nearest to green, cyan, magenta or white
  are 0.017 % of all, scattered (at most 26 in any 40 x 40 cell of the two labels with the most white): there
  is no fifth colour, and no label trips the 17 x 17 check.
- **Alignment.** For each pair the picture's gradient on the label's region boundaries was compared for the
  label as stored, rotated by 180 degrees and flipped either way: as stored is best in all 315 same-size pairs
  (one ties with a flip). For the 4 swapped pairs one quarter turn fits far better than the other three ways
  (ratio 3.5 to 6.2 against 0.9 to 1.3): clockwise for `JZTA_gj_zg_061` and `QZT_dj_202`, counter-clockwise for
  `JZTB_gj_zg_061` and `QZT_dj_223`. The deposit does not say so, and the snippet turns nothing.

Through the snippet, from data.mendeley.com: `harness smoke` on the example passed (shapes `[315, 3, 1584,
1584]` and `[315, 1584, 1584]`; the outer zip staged in 32 s, 4 s once cached); `harness crop --n 16` made 16
crops (3 draws rejected by the content filter) and `harness verify` complained only that `crop.json has no licence`
(the issue's record block carries none); the label outlines of `harness preview` lie on the macerals. All 315
planes of both arrays were read and compared with a separate decoding of the members and a separate
nearest-colour mapping (0.04 s a raw plane, 0.06 s a label plane), with region reads. The binding without
`skip` raises at open with the 4 pairs in both forms, after ordinary pairs have passed the same check; with two
of them named it raises with the other two.

A stored inner zip, a plain (not nested) zip, RGB with alpha (opaque and not), an unlisted colour over an area
and in a line, ties, a missing background and every error above were exercised on synthetic zips with a
stand-in for `io.fetch` only.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding cannot name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.

## Known limits

- The job's byte cap must admit the whole outer zip, and the inner zip is held in memory, inflated, for as
  long as the job runs (1.5 GB here; about 2 s to inflate). An inner zip of many GB fails with `MemoryError`.
- One level of nesting, one url, two folders (patterns) of one zip.
- 8-bit RGB PNG only: no grey or palette labels (their values are ids already; other snippets read them), no
  JPEG or TIFF pictures.
- An unlisted colour is caught only where it fills a 17 x 17 square. A smaller patch, a thin line or burnt-in
  text of another colour takes the id of the nearest listed colour without an error. A label whose edge blends
  are wider than 16 pixels (a strongly blurred or much enlarged label) raises although it holds no other colour;
  the constants are not params.
- Nearest by Euclidean distance in R, G, B is right for classes painted in well separated colours. A pixel
  halfway along the blend of two classes can be nearer to a third (halfway between yellow and blue is grey,
  about as near to black and red), so an edge may carry a line, one or two pixels wide, of a class that is on
  neither side.
- Pairs left out with `skip` are not read at all; the snippet has no param that turns a label.
- The fill is 0 in the raw and in the label, so it cannot be told from black background by value. Crops that
  lie on fill are for the harness's content filter.
- Whatever is burnt into the pictures stays: scale bars, captions on a white margin, maceral names. The
  labels of this dataset repeat such text as background.
