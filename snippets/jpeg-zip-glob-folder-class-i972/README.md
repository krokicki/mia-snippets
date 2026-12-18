# jpeg-zip-glob-folder-class-i972

The class of each JPEG that a glob picks from the members of a zip, as a label: one member per z plane, the
plane filled with the id that `classes` gives the folder the member lies in. It reads no picture. The pictures
are read by `jpeg-zip-glob`, and this snippet makes the label that pairs with them: given the same url and the
same `glob`, it takes the same members in the same order.

Written for `zenodo-18446012-cedar-cypress-pollen-durham` (issue #972): 1,480 crops of single airborne
particles, 512x512 RGB JPEGs in one zip with a folder per class (`cedar/`, `cedar_brst/`, `cypre/`,
`cypre_brst/`, `dust/`). The folder's name is the class an expert gave the picture, and nothing outlines the
grain. `jpeg-zip-glob` reads the pictures and has no label mode; `jpeg-png-s3-list-class-canvas-i791` makes
such a label for the folders of an S3 listing and cannot be given a zip; `jpeg-tile-class-csv-i290` reads a
table of tiles beside one image.

## What it reads

- **urls**: each names one zip, as `jpeg-zip-glob` takes it: a plain `<zip url>`, or
  `<outer zip url>::<inner zip member>` for a zip inside another (an outer member glob is expanded with
  `io.expand`). Several zips are concatenated in binding order. The pattern for the pictures is `glob`, never a
  second `::` part.
- **the members**: those of each zip that `glob` matches (fnmatch, `*` also crosses `/`), sorted by name;
  member k is plane k. Folder entries are never members.
- **the class**: the folder a member lies in, the last folder of its path: `cedar` for `cedar/a.jpg`, and for
  `set1/cedar/a.jpg`. `classes` gives its id.
- **the array**: `zyx` `uint8`, `(members, height, width)`; `yx` when the glob matches one member, since
  `jpeg-zip-glob` has no z axis then. Plane k holds the id of member k's folder on every pixel. Height and
  width are those of the first member's JPEG frame header (SOF).
- `access` is `plane`; `voxel_size_nm` is None (a JPEG's JFIF density is a print size).

`open_array` reads each zip's directory and the frame header of the first member. `read` returns the region it
is asked for and reads, for each plane in it, that member's frame header, once: the first 64 KiB of the member
(all of it only when the header lies further in), walked segment by segment up to the SOF. Nothing is decoded.
A member that is not a JPEG, or whose height x width is not the first member's, raises there and names itself;
`jpeg-zip-glob` raises on the same plane of the raw. The zip is read by range through `io.open` (1 MiB blocks,
the same blocks the raw's read of that member takes), or staged whole with `io.fetch` when it cannot be (a
deflated inner zip).

## Params, and how each is chosen

Neither needs `harness describe`: the errors of `harness smoke` say what the zip offers.

- `glob` (required): the `glob` of the raw this label pairs with, anchored at a folder (`cedar/*.jpg`). A glob
  that matches nothing raises with the folders of the zip, the number of members in each and what their names
  end in, e.g. `no member of <url> matches params.glob 'ceder/*.jpg'; its 1480 members lie in the folders
  'cedar/' (592 member(s): .jpg x592), 'cedar_brst/' (253 member(s): .jpg x253), ...`.
- `classes` (required): folder name -> id, 1 to 255. Take the names from the folders (the record's layout, or
  the error below) and the ids from the record's class list, in its order where it gives none. The same
  mapping goes on the label of every folder of a dataset: the snippet takes each member's own folder from it,
  and names no matched member lies in are ignored. A matched member in a folder it does not name raises:
  `params.classes gives no id to ['dust']: the 1480 members that params.glob '*/*.jpg' matches lie in the
  folders 'cedar' (592 member(s): .jpg x592), ..., 'dust' (251 member(s): .jpg x251), and params.classes names
  ['cedar', 'cedar_brst', 'cypre', 'cypre_brst']`. A folder named by a number may be written as one
  (`{0: 1, 1: 2}`); YAML reads it as a number and it is taken as the name.

One label may span several folders (`*/*.jpg` gives 1,480 planes, each with its own folder's id), where the
raw is bound that way.

## What the example was tested on

`examples/zenodo-18446012-cedar-cypress-pollen-durham.yaml`: five raws read with `jpeg-zip-glob`, one per
class folder, and their five labels, `{cedar: 1, cedar_brst: 2, cypre: 3, cypre_brst: 4, dust: 5}`:
`zyx` `(592, 512, 512)`, `(253, ...)`, `(292, ...)`, `(92, ...)`, `(251, ...)` beside raws of the same planes.

Checked on a separate download of the deposit while the snippet was written:

- the zip holds 1,480 members, all deflated, no folder entries, none outside the five folders; every one is a
  baseline JPEG (SOF0) of 3 components, 8 bits, 512x512, with its frame header at byte 158 at the latest;
- every plane of the five labels, and of one label over `*/*.jpg`, was read and holds the id of its member's
  folder on all 512x512 pixels, the members in the order `jpeg-zip-glob` gives them;
- all 1,480 rows of `features_labels_5classes.csv` name one member each (`filename`) and give its folder in
  both `type` and `label_from_name` (the table has no column named `label`, which the deposit's README
  promises). The class in the table is the class of the folder, so this snippet does not read the table.

## Known limits

- **The label is a class of the whole picture**, painted over every pixel of its plane. It outlines no grain:
  the background around a grain carries the id too, and so does a second particle in the same crop.
- **A plane is never 0.** Every picture has a class, so a filter that asks for a labelled crop passes every
  crop.
- **The folder's name is the class**, and only the last folder of the path. A deposit that keeps the class
  elsewhere (a table, a part of the file name, a folder further up) needs another snippet.
- **JPEG only.** The size of a plane comes from a JPEG frame header; a PNG or TIFF member raises as not a JPEG.
  A JPEG whose height is given after the scan (DNL) raises.
- **Sizes are checked plane by plane.** Only the first member's header is read at open; a member of another
  size raises when its plane is read. Members of several sizes are bound as an array per size.
- **The check of a plane reads the start of the member, not all of it**, so the zip's CRC of that member is not
  verified by the label; the raw's read of the same member verifies it.
- **z is not depth.** It is a picture's place among the sorted member names.
- **Ids are 1 to 255** (`uint8`); 0 is not a class.
