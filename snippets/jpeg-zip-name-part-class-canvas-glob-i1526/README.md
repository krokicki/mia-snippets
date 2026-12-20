# jpeg-zip-name-part-class-canvas-glob-i1526

Reads **the class that each picture's member name states** as a label over **JPEG pictures of differing height and
width that are members of a zip**, on the canvas planes of `jpeg-zip-grey-canvas-glob-krokicki-91`: plane `k` holds
the class id of picture `k` on the pixels picture `k` occupies, and 0 around them. A label only; the pictures are
the raw snippet's.

It is for a classification set kept as a zip of JPEG crops, one per object and not all of one size, whose only
annotation is a class written into each picture's path:

| where the class stands | example | params |
|---|---|---|
| at the start of the file name | `set1/wild_N1/wild_VASSAL_N1_..._bbox_0.17_0.82_0.15_0.15.jpg` | `level: 0`, `separator: _` |
| elsewhere in the file name | `crops/img_0012_wild.jpg` | `level: 0`, `separator: _`, `field: -1` |
| the folder that holds the picture | `set1/wild/a.jpg` | `level: 1` |
| part of that folder's name | `set1/wild_N1/a.jpg` | `level: 1`, `separator: _` |
| a folder further up, the last one being the object's own | `set2/wild_N1/<grain>/<grain>_z3.jpg` | `level: 2`, `separator: _` |

`jpeg-zip-folder-class-canvas-glob-i1373` reads the class of a JPEG from the last folder of its path only, on the
planes of the colour raw `jpeg-zip-colour-canvas-glob-i726`; `csv-folder-class-png-zip-canvas-glob-i1095` does the
same for PNG members; `jpeg-zip-glob-folder-class-i972` needs pictures of one size. Here the pictures are grey
JPEGs that differ in size, and the class is a piece of the file name or of a folder that need not be the last.

## What it reads

- **URLs.** The zip that holds the pictures, exactly as the paired raw is bound (a plain `<zip url>`,
  `<outer zip url>::<inner zip>` for a zip in a zip, an outer glob `<outer zip url>::*/images.zip` expanded with
  `io.expand`; several zips are one set, in url order). The pictures are chosen by `params.glob`, not by a
  `::<glob>` on the url.
- **Planes.** As the raw's snippet makes them: the members of each zip that are no folder and match `glob`
  (`fnmatch`, `*` also crosses `/`), sorted by name as strings, then kept by the size params (`skip_fitting`,
  `canvas`, `skip_larger`) and counted (`count`), each exactly as `jpeg-zip-grey-canvas-glob-krokicki-91` takes it.
  So plane `k` of the label is plane `k` of the raw bound with the same urls and the same values of these five
  params. The raw's `fill` and `samples` choose no plane and are not params here.
- **Placement.** A picture of height `h` and width `w` occupies rows `(H - h) // 2` to `+ h` and columns
  `(W - w) // 2` to `+ w` of its `H x W` plane, where the raw's snippet puts it. Those pixels hold the picture's
  class id; the rest of the plane is 0. `h` and `w` come from the JPEG frame header (SOF0 to SOF15) of every
  matched picture, read at open over the byte runs the raw's snippet reads for the same members, so the two share
  what `io` has cached. No pixel is decoded, and `read` touches no file: `access` is `chunk`.
- **A picture's class.** One part of its member name, `level`: 0 the file name without its ending (what follows
  the last `.`), 1 the folder that holds the picture, 2 the folder that holds that one, and so on up. For
  `IMAGES/set2/wild_N1/grain7/grain7_z3.jpg`: 0 `grain7_z3`, 1 `grain7`, 2 `wild_N1`, 3 `set2`, 4 `IMAGES`. Without
  `separator` the whole part is the class. With it the part is cut at every occurrence of that text and the class
  is the piece `field`: 0 the first (the default), 1 the next, -1 the last. A part that does not hold the
  separator is one piece. `classes` maps each class to its id, 1 to 255.
- **What is 0.** The fill around a picture, and nothing else: every picture of the array has a class. A picture
  whose name has no such part or piece, or an empty one, and a class without an id make open fail.
- `voxel_size_nm` is `None`: a class has no pixel size, and the raw's snippet reports none either.

## Params

Every param is declared optional so that the snippet, not the loader, answers a binding that leaves one out: its
errors list what the files offer. No param needs `harness describe`.

| param | needed | how it is chosen |
|---|---|---|
| `glob` | always | The paired raw's `glob`. Left out, or matching nothing, the error lists the zip's folders with their file counts by ending and a first file of each. |
| `canvas` | always | The paired raw's `canvas`. Left out, the error states the range of the pictures' heights and widths and the smallest canvas that holds them all. |
| `count` | when the raw has it | The paired raw's `count`: the number of planes. Another number fails at open. |
| `skip_larger`, `skip_fitting` | when the raw has them | The paired raw's values, so both arrays leave out the same pictures. |
| `level` | always | The part of the member name that states the class. Left out (bind once without it), the error lists every level that all pictures have with the number of its distinct names, the names themselves with their pictures where they are at most 20, and each piece that `_`, `-`, a blank or `.` cuts the names into that takes 2 to 20 values, as `separator '_' field 0: 'domesticated' (x2460), 'wild' (x2460)`. Take the level, and the piece if any, whose values are the record's classes. |
| `separator` | when the class is a piece of the part | The text between the pieces, from the same error (any text may be given, not only the four the error tries). |
| `field` | when the piece is not the first | The piece's number in that error; from the end, -1 is the last. Not allowed without `separator`. |
| `classes` | always | `{class: id}`, ids from 1 to 255. Left out, or leaving out a class that a picture of the array has, the error lists every class with the number of its pictures. Take the record's class order, from 1: 0 is never a class. A name that no picture has is allowed, so that several arrays can share one mapping, and two names may share an id. Quote a class that YAML would read as a number or as true or false (`'0': 1`). |

The errors come in this order: the urls and the glob, the sizes (`canvas`, `skip_larger`, `skip_fitting`, `count`),
then `level`, `separator` and `field`, then `classes`. So a label bound with its raw's five params and nothing
else is told what the names offer.

## Grapevine pollen, wild and domesticated (Zenodo 20950985)

`IMAGES.zip` (283 MB, 24,720 members) holds two sets of grey 8-bit JPEG crops of single pollen
grains from 10 wild and 10 domesticated grapevine accessions, and 120 CSV split lists:

- `IMAGES/Dataset_grapevine_1pollen1image/<class>_N<id>/<class>_VASSAL_N<id>_<slide>_fovn_<n>_bbox_<x>_<y>_<w>_<h>.jpg`:
  4,920 focus-stacked composites, 246 in each of 20 folders, 178 to 476 pixels high and 188 to 484 wide.
- `IMAGES/Dataset_grapevine_1pollen4images/<class>_N<id>/<grain stem>/<grain stem>_z<k>.jpg`: 19,680 single focal
  planes, 4 in each of 4,920 grain folders, 172 to 472 pixels high and 180 to 472 wide.

`<class>` is `wild` or `domesticated`. What the snippet found there:

- The file name up to its first `_` (`level: 0`, `separator: _`) is `wild` on 2,460 composites and `domesticated`
  on 2,460; on the focal planes 9,840 each.
- The class folder gives the same class on every plane: `level: 1` in the first set, `level: 2` in the second,
  where the folder that holds a picture is the grain's own (4,920 distinct names at level 1).
- Against `jpeg-zip-grey-canvas-glob-krokicki-91` with the same urls, glob, canvas and count: the same member on
  every plane of both arrays; on 30 planes of each (the first, the last, the tallest, the widest, the smallest and
  24 at random) the label's rectangle is the rectangle the raw puts the picture in, and the raw holds only fill
  where the label is 0.
- Open reads about all of the zip once (278 MB for both sets, their headers lie throughout it), cached by `io` and
  shared with the raw, which reads the same runs.

## Known limits

- A label only. It reads no picture; the raw is `jpeg-zip-grey-canvas-glob-krokicki-91`, and the placement is that
  snippet's (centred). A raw whose snippet puts a picture at the top left of its plane, or chooses or orders its
  members otherwise, needs another label.
- One class per picture, on the whole rectangle of the picture: it says which class a crop is, not where the
  object is in it.
- The class is one piece of one part of the member name, cut at one separator. A class that spans several pieces
  (`zoea_larvae` in `train_zoea_larvae_roi2.jpg`), or that needs a pattern to find, is not read; neither is a class
  from a table.
- Every matched member must be a JPEG with a frame header that states its height (no DNL); its bit depth and its
  components are not checked, as the label does not depend on them, so the label opens where the raw's snippet
  refuses a file.
- The plane order is the raw's, by member name as strings (`_z10` before `_z2`).
- At level 0 the ending is what follows the last `.` of the file name; a file name without a `.` is taken whole.
- At most 255 class ids (`uint8`).

## Example

`examples/zenodo-20950985-grapevine-pollen-wild-vs-domesticated.yaml`: two raws (the composites and the focal
planes) and the label of each, `level: 0`, `separator: _`, `classes: {wild: 1, domesticated: 2}`.

```
MIA_HARNESS_JOB_BYTES=5000000000 MIA_HARNESS_ALLOWED_HOSTS=zenodo.org \
  harness smoke examples/zenodo-20950985-grapevine-pollen-wild-vs-domesticated.yaml --snippets . --record record.yaml --out smoke.json
```
