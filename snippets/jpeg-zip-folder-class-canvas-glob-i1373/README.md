# jpeg-zip-folder-class-canvas-glob-i1373

The class of each JPEG that a glob picks from the members of a zip, as a label for pictures that **differ in
height and width**: one member per z plane (`zyx`, `uint8`), every plane a canvas of `canvas` (height, width).
Plane k holds the id that `classes` gives the folder member k lies in, on the pixels picture k occupies in the
centre of its plane, and 0 on the canvas around it. It reads no picture.

It is the label of the planes `jpeg-zip-colour-canvas-glob-i726` reads. Given that array's urls and its `glob`,
`canvas`, `count`, `skip_larger`, `skip_fitting` and `staged`, it chooses the same members in the same order and
puts each id where that snippet puts the picture: rows `(H - h) // 2` to `(H - h) // 2 + h`, columns
`(W - w) // 2` to `(W - w) // 2 + w`, for a picture of h x w on a canvas of H x W.

Written for `mendeley-nc8k63t7mp-histoset-5x14` (issue #1373): 28,000 H&E pictures in one zip, 2,000 in each of
14 class folders (`HistoSet-5x14/breast_benign/breast_benign_1.jpg`), with the folder's name as the only
annotation. 24,585 are 512x512 and 3,415 are smaller (336x512, 384x512 and others), in nine of the folders. The
folder-class readers for JPEGs in a zip (`jpeg-zip-glob-folder-class-i972`, `jpeg-png-zip-folder-class-glob-i945`)
give every plane the first member's size and raise on a member of another; the class-on-canvas readers read
PNG, TIFF, RAR, a CSV table, a Hub or an S3 listing, or place the picture at the top left.

## What it reads

- **urls**: each names one zip, as `jpeg-zip-colour-canvas-glob-i726` takes it: a plain `<zip url>`, or
  `<outer zip url>::<inner zip member>` for a zip nested in another (an outer member glob is expanded with
  `io.expand`). Several zips are concatenated in binding order; a zip named twice raises. The pattern for the
  pictures is `glob`, never a second `::` part: a url with two `::` raises and says so.
- **the members**: those of each zip that `glob` matches (fnmatch, case-sensitive, `*` also crosses `/`), stored
  or deflated, sorted by member name as strings (`a_10.jpg` before `a_2.jpg`); member k is plane k. Folder
  entries are never members. Then the size params of the raw leave out what they leave out there
  (`skip_fitting`, `skip_larger`).
- **the size of a picture**: the height and width of its JPEG frame header (SOF0 to SOF15), found by walking the
  segments before it in the first 4,096 bytes of the member, or in the whole member where the header lies later
  (behind an EXIF block or a colour profile). Nothing is decoded. The number of components and the bit depth
  are not judged: the raw's reader does that.
- **the class**: the folder a member lies in, the last folder of its path: `lung_n` for `lung_n/a.jpg` and for
  `set/lung_n/a.jpg`. `classes` gives its id, 1 to 255.
- **the array**: `zyx` `uint8`, `(members, canvas height, canvas width)`; `z` is there for one member too, as
  the raw has it. `access` is `plane`, as the raw's; `voxel_size_nm` is None (a JPEG's JFIF density is a print
  size).

`open_array` reads each zip's directory, checks `glob` and `classes` against it, and then reads the frame header
of every member the glob matches. By range these are runs of the zip (members closer together than 1 MiB in one
request of at most 64 MiB), the runs the raw's open reads, so `io` holds them once for both arrays; from a staged
zip they are local reads. `read` fetches nothing: every size is known, and a region is built from numbers. A zip
that cannot be read by range (a deflated member of an outer zip, a server without Range) is staged whole with
`io.fetch`, once per job, as `staged: true` asks for any zip.

## Params, and how each is chosen

No param needs `harness describe`: each error of `harness smoke` says what the zip offers. The size params are
those of the raw this label pairs with, copied.

- `glob`: the `glob` of the raw, anchored at a folder (`HistoSet-5x14/lung_n/*.jpg`). Without it, or when it
  matches nothing, the error lists the zip's folders with the number of files of each ending and a first file:
  `no member of <url> matches params.glob 'sett/*.jpg'; its 10 members lie in the folders 'set/' (1 .txt; e.g.
  set/readme.txt); 'set/benign/' (4 .jpg; e.g. set/benign/benign_1.jpg); ...` (at most 40 folders, then their
  number). A bare `*.jpg` also matches macOS sidecars (`__MACOSX/set/a/._b.jpg`), which are not JPEGs and make
  open fail, naming the file.
- `classes`: folder name -> id from 1 to 255. Take the names from the folders (the record's layout, or the error
  below) and the ids from the record's class list, in its order where it gives none. The same mapping goes on
  the label of every folder of a dataset: the snippet takes each member's own folder from it, and names no
  matched member lies in are ignored. Without it, or with a value that is no such mapping (`{}`, an id of 0 or
  256), and with a matched member in a folder it does not name, the error lists the folders the matches lie in:
  `params.classes gives no id to ['normal']: the 8 members that params.glob 'set/*/*.jpg' matches lie in the
  folders 'benign' (4 .jpg; e.g. set/benign/benign_1.jpg); 'malign' (2 .jpg; ...); 'normal' (2 .jpg; ...), and
  params.classes names ['benign', 'malign']`. A folder named by a number may be written as one (`{0: 1, 12: 2}`):
  YAML reads it as a number and it is taken as the name. 0 is not a class: it is the canvas around a picture.
- `canvas`: the `canvas` of the raw. Without it the error states the sizes: `the 8 pictures are 17 to 80 pixels
  high and 9 to 64 wide (height x width; the most frequent sizes are 64x64 (2), 42x64 (1), ...); the tallest is
  set/normal/n_1.jpg (80x64), the widest set/benign/benign_1.jpg (64x64). The smallest canvas that holds them
  all is canvas: [80, 64]`. A picture larger than the canvas makes open fail with the same statement and the
  first such file, unless `skip_larger` is true.
- `count`: the `count` of the raw: the planes the array must have. Another number raises with the number found.
- `skip_larger`, `skip_fitting`: those of the raw, where it has them (it binds one glob as size classes with
  them). They are applied as that snippet applies them: `skip_fitting` first leaves out the pictures that fit
  one of its sizes, then pictures larger than the canvas raise, or are left out with `skip_larger: true`.
- `staged`: that of the raw. Either way the two arrays read one copy of the zip.

One label may span several folders (`HistoSet-5x14/*/*.jpg`: each plane takes its own folder's id), where the raw
is bound that way.

## What the example was tested on

`examples/mendeley-nc8k63t7mp-histoset-5x14.yaml`: 14 raws read with `jpeg-zip-colour-canvas-glob-i726`, one per
class folder, `zcyx` `(2000, 3, 512, 512)`, and their 14 labels, `zyx` `(2000, 512, 512)` `uint8`, ids 1 to 14.
The url is the inner zip (2,869,732,776 bytes, 28,000 deflated JPEG members and 15 folder entries) as a
deflated member of the Mendeley whole-dataset zip (2,867,749,827 bytes), so it is staged whole, once for all 28
arrays.

- `harness smoke`: ok, no errors, 2,868,692,648 bytes fetched, 1 min 45 s from a cold cache; the warnings are
  `record has no dtype for role 'label'` for each label (the record describes no label array).
- `harness describe --binding ... --planes 5` on the whole binding: ok, no errors (51 s, 0 bytes with the zip
  staged). The planes that `jpeg-zip-glob-folder-class-i972` raised on measure as the issue asks: label 0
  (`breast_benign`) plane 600, `breast_benign_1539.jpg`, 336x512: fraction_nonzero 0.65625, one id, 1; label 1
  (`breast_malignant`) planes 200 and 600, `breast_malignant_1179.jpg` and `_1539.jpg`, 336x512: 0.65625, id 2;
  label 8 (`oral_oscc`) planes 200 and 600, `oral_oscc_1179.jpg` and `_1539.jpg`, 384x512: 0.75, id 9. Every
  other measured plane is 1.0 with its folder's id, as is plane 0 of each label (`breast_benign_1.jpg`, 512x512).
- `harness crop --n 6`: 6 crops, none rejected for content or as unlabelled, no errors; `harness verify` faults
  them only for `crop.json has no licence` (the record block of the issue states none).
- Every plane, against an independent decode: the staged zip was read with `zipfile` and each of the 28,000
  JPEGs decoded with `imagecodecs`; plane k of each label equals the folder's id on the decoded picture's
  height x width in the centre of the canvas and 0 elsewhere, in the order of the sorted member names. On the
  3,520 planes the raw was read on (every picture smaller than the canvas, and every 250th plane), the raw is
  the decoded picture where the label is its id and 0 in all three channels where the label is 0.
- The sizes, from that decode: 24,585 pictures are 512x512 and 3,415 are smaller, none larger; 44 sizes in all,
  194 to 512 high and 225 to 512 wide: 336x512 1,680, 384x512 1,020, 512x384 238, 317x512 64, the rest 41 or
  fewer each. 3,156 are lower than the canvas only, 238 narrower only (512x384, in the two oral folders) and 21
  both (340x504 among them), so the centring is exercised along both axes. By folder: `breast_benign` 547,
  `breast_malignant` 1,146, `oral_normal_oral_cavity` 290, `oral_oscc` 934, `ovarian_clear_cell` 100,
  `ovarian_endometri` 98, `ovarian_mucinous` 100, `ovarian_non_cancerous` 100, `ovarian_serous` 100, and none
  in the colon and lung folders. 3.7% of the 28 arrays' pixels are canvas.
- On zips made for the purpose, through the loader and the harness's range server: stored and deflated members
  at a plain url and an inner zip stored or deflated in an outer one, each with `staged` true and false, give
  the same planes, which are nonzero exactly where the raw's are; after the raw's open the label's open fetches
  nothing (30 bytes for a stored inner zip: `io` asks for its local header at every open); reads fetch nothing
  and cut as numpy cuts (indices, negative indices, steps, empty ranges); `skip_larger` and `skip_fitting` (one
  size and two) choose the raw's planes; two zips are taken in binding order; a frame header behind a 60,000
  byte APP1 block is found; and each error above reads as quoted.

## Known limits

- **The label is a class of the whole picture**, painted over every pixel of it. It outlines no tissue: the
  white background of a slide carries the id too.
- **Every plane is labelled.** A picture always has a class, so a filter that asks for a labelled crop passes
  every crop that meets a picture; only the canvas around a smaller picture is 0.
- **The folder's name is the class**, and only the last folder of the path. A deposit that keeps the class
  elsewhere (a table, a part of the file name, a folder further up) needs another snippet.
- **JPEG only.** A member's size comes from a JPEG frame header; a PNG or TIFF member raises at open as not a
  JPEG. A JPEG whose height is given after the scan (DNL) raises.
- **Centred, as `jpeg-zip-colour-canvas-glob-i726` places a picture.** A raw read by a snippet that places the
  picture elsewhere (top left) does not pair with this label on pictures smaller than the canvas.
- **The frame header is trusted for the size.** The label does not decode a picture, so a file whose pixels
  decode to another size than its header states is not noticed here; the raw's reader raises on it.
- **Open reads a header per matched member.** From a staged zip that is 2,000 local reads for an array here;
  by range it is the part of the zip that holds the matched members, which the raw's open reads anyway. A zip
  of very many small pictures read without its raw is cheaper with a reader that opens lazily.
- **A member's CRC is not checked**: only the start of a member is read. The raw's read of the same member
  checks it.
- **z is not depth.** It is a picture's place among the sorted member names.
- **Ids are 1 to 255** (`uint8`); 0 is the canvas.
