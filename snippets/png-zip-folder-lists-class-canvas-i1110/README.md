# png-zip-folder-lists-class-canvas-i1110

Grey PNG frames of the folders that text lists name, all members of one zip, one frame per z plane (`zyx`) on a
canvas the binding gives, and the class of each folder's list as a label on the same planes.

Written for `zenodo-10069635-bacteria-phase-contrast-traps` (issue #1110): phase-contrast time-lapses of
bacteria in the traps of a microfluidic chip, one folder of 30 to 35 16-bit PNG frames per trap
(`.../Pos258/trap-34_id-2348-12/phase-04.png`, about 1483 x 52 pixels, each trap of its own size) inside one
17.8 GB zip of 128,518 members. The species of a trap is not in its folder's name or in a table: 35 text members
of the same zip (`data/img/selections/selected_traps_<experiment>/single_species_loc_{488,CY3,cy5,txr,empty}`)
each hold one trap folder path per line, and the list a trap is in is its class. `png-zip-canvas-glob-i323`
reads the frames by glob but has no label, and `jpeg-png-s3-list-class-canvas-i791` takes a class from a
folder's name in an S3 listing.

## What it reads

- **urls**: the lists, each `<zip url>::<member>`, or a glob over such members (`<zip url>::<pattern>`, which
  `io.expand` resolves). All lists of one array are members of one zip, the zip that holds the folders.
- **a list**: UTF-8 text, one folder path per line. The space around a line and a closing `/` are dropped,
  blank lines are skipped, and a folder named twice by lists of one name counts once. The **class** of a list is
  its file name (`single_species_loc_488`), so lists of the same name in different folders are one class.
- **the folders**: a listed path is relative to a prefix of the member names (`root`). By default it is the one
  prefix under which listed folders with files lie in the zip; `root` is needed only when there are several.
- **the planes**: the files directly in the listed folders whose file name matches `frames`, sorted by member
  name as strings (folder, then file name); file k is plane k. A folder that no list names has no plane. z is
  the order of the files: for a time-lapse, the frames of one folder after the other, not depth.
- **a frame**: an 8- or 16-bit grey PNG (`uint8`, `uint16`), its samples as stored. Any other PNG (RGB,
  palette, alpha, 1/2/4 bits) raises and says what the file is; a frame whose type differs from the first
  frame's raises when it is read.
- **the canvas**: the frames differ in height and width and an array has one shape, so every plane is `canvas`
  `[height, width]`: the frame unchanged at rows `0..h`, columns `0..w`, and 0 beyond. Nothing is cropped or
  resampled; a frame larger than the canvas raises with its size.
- **the label** (`classes` given): `zyx uint8`, the same planes. Plane k holds the id that `classes` gives the
  list naming frame k's folder, over the height x width of frame k (read from its PNG header; no pixel is
  decoded), and 0 beyond. It is a class for the whole frame, not an outline of anything in it.

`access` is `plane`; `voxel_size_nm` is `None` (a PNG's pHYs chunk is not read).

## What open and read cost

Open reads the zip's directory (`io.list`), each list (`io.fetch` of the member, a few kB), and, for the pixels,
the first frame, whose header gives the dtype. A label opens without reading a frame. Open never reads a header
per frame: in the dataset this was written for that is 106,843 requests to a host that limits them (it answered
about five a minute while this was written), which is why a glob snippet's header pass did not finish.

A plane is one `io.fetch` of its member: the member's own bytes (about 125 kB here), checked by the harness
against the zip's CRC and kept in the dataset cache, so the label of a plane whose pixels were read costs no
further request.

The price of not reading every header is that `canvas` is not checked against every frame at open. A frame
larger than the canvas raises when its plane is read. Because a frame sits at the top left of its plane, a
binding with a larger canvas moves no pixel.

## Params and how they are chosen

No param needs `harness describe`: each error names the choices.

| param | how it is chosen |
|---|---|
| `frames` | A pattern (`fnmatch`, no `/`) for the file names in a listed folder. Left out or matching nothing, the error lists the file names found in the listed folders with the number of folders holding each (`fluor-488.png (3397), ..., phase-00.png (3397), ...`). |
| `canvas` | `[height, width]`. Left out, the error measures the first frame of at most 48 folders, evenly spaced in plane order, and gives the canvas that holds them and the range of their heights and widths, saying that the other frames are not measured. Choose that or a stated bound of the record; a margin costs only fill. |
| `classes` | Makes the array the label: list file name -> id from 1 to 255. A list among the urls without an id raises; the error names every list with its number of lines and planes. The raw array is the same urls and params without `classes`. |
| `root` | Only when the error asks for it (listed folders lie under several prefixes); it names them with the number of folders under each. With its closing `/`, as member names start. |
| `absent` | The number of listed folders with no file that `frames` matches. Open fails on another number (default 0) and gives the number by list and the first of them. They have no plane. |
| `conflicting` | The number of listed folders with frames that lists of different names name. Open fails on another number (default 0) and names them with their lists. They are left out of pixels and label alike; the other way to settle them is to leave a list out of the urls. |
| `count` | Pins the number of planes; open fails on another number and gives the planes by list. |

`absent`, `conflicting` and `count` are worked out from the zip's directory and the lists alone, so raw and label
with the same urls and params have the same planes.

## Tested on

`zenodo-10069635-bacteria-phase-contrast-traps` (`examples/`), all 35 lists by one glob url:

- the lists name 4,618 different folders; 3,397 hold frames, which is every trap folder of the zip. The 1,221
  others are named only by `single_species_loc_empty` lists: the zip holds no folder for the traps selected as
  empty (`absent: 1221`);
- one folder with frames is in two lists, `single_species_loc_488` and `single_species_loc_empty`
  (`conflicting: 1`); it is left out;
- raw `zyx (106811, 1500, 54) uint16`, label the same shape `uint8`; planes by list: 488 21,400, CY3 23,989,
  cy5 40,213, txr 21,209, empty 0;
- the plane of the record's sample (`.../Pos258/trap-34_id-2348-12/phase-04.png`) reads as 1483 x 52 with values
  437 to 56023, as the record says, 0 beyond, and its label is the id of `single_species_loc_txr`;
- without `canvas`: "canvas [1493, 54] holds the first frame of 48 of the 3396 folders (every 71th in plane
  order): heights 1410 to 1493, widths 50 to 54".

## Limits

- `canvas` is the binding's statement, checked frame by frame only as planes are read (see above). The
  example's `[1500, 54]` is the bound the record quotes from the paper; the 48 measured folders lie within it.
- A label plane is the class of the folder over the whole frame. The lists say nothing about where cells are.
- Grey PNGs only; one zip per array; a list is read whole into memory (they are a few kB).
- A class is a list's file name. Lists whose names differ only by folder are one class; to tell them apart, bind
  them as separate arrays.
