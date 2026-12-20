# csv-sidecar-class-jpeg-png-zip-glob-i1267

The class of each picture of a zip in which every picture lies in a folder beside a small CSV that names its
class, as a label: one z plane per picture file, filled with the id that the binding gives the class name in the
table of the picture's folder (`zyx`, `uint8`). It is the label of a raw that `jpeg-png-zip-rgb-glob` reads from
the same zip with the same glob. It decodes no pixel: the class is in the table, the plane's size in the
picture's header.

Written for `kaggle-lithos-petrography-thin-section-grains` (issue #1267): 105,802 patch folders
`LITHOS_DATASET_P/LITHOS_DATASET/GMAS_LOTE*/<section>/<patch>/`, each with `ppl-0.png`, `xpl-0.png` (256x256
RGB) and `center_component.csv`, a header line and one row whose `Multiclass_label_name` is the class of the
grain the patch is centred on. The raws had a reader and the class had none:
`jpeg-png-zip-folder-class-glob-i945` takes the class from the folder's name (here the patch number), and
`csv-image-class-png-zip-glob-i948` reads one table with a row per picture (the deposit's `Fold*` tables list
the pictures and no class).

## What it reads

- **URLs.** As `jpeg-png-zip-rgb-glob`: each URL names one zip that holds the pictures and their tables, a
  plain `<zip url>` or `<outer zip url>::<inner zip member>` for a zip nested in another (an outer member glob
  is expanded with `io.expand`). Several URLs are concatenated in binding order; a zip named twice and a URL
  with two `::` raise. Give the label the URLs of the raw it pairs with.
- **The planes.** The members of each zip that `glob` matches (`fnmatch`, `*` also crosses `/`), folder entries
  left out, sorted by name as strings within a zip. This is the rule and the order of `jpeg-png-zip-rgb-glob`,
  so with the raw's URLs and glob plane k of the label belongs to plane k of the raw.
- **The class of a picture** is in the table named `sidecar` that lies in the picture's own folder
  (`.../GMAS_LOTE/1/0/center_component.csv` for `.../GMAS_LOTE/1/0/ppl-0.png`). The table is comma separated,
  UTF-8 (a byte order mark is passed over), with a header line and one row; quoted cells may hold commas. The
  cell of the row under the column `class_column` is the class name, taken as written without the spaces around
  it; `classes` maps it to an id from 1 to 255, and the picture's plane holds the id at every pixel. Two
  pictures of one folder (`ppl-0.png` and `xpl-0.png`, were one glob to match both) share the folder's table.
- **A table that is not one row.** Several rows give a class only where all of them name the same one; rows
  that differ raise, as do a table with no row, an empty class cell, a column name the header lacks or holds
  twice, a file that is not UTF-8 text, and a table longer than 1 MiB. Each names the file.
- **The size of a plane** is the height and width of the first picture. Every other picture must have the
  same, as it must for the raw; one that differs raises when its plane is read, naming the file and both sizes.
  The size is read from the picture's header, told to be a PNG or a JPEG by its first bytes and not by its
  name: a PNG's IHDR (the first 24 bytes) or a JPEG's frame header (SOFn, found by walking the segments before
  it). A file that is neither raises and names itself.
- **macOS files are never planes.** A glob that matches anything under `__MACOSX/`, a `._*` file or a
  `.DS_Store` raises at open, with the number matched and what the zip holds: the paired raw would have them
  as planes, so the two arrays would no longer line up.
- `axes` `zyx`, `shape` `(files, height, width)`, `dtype` `uint8`, `access` `plane`, `voxel_size_nm` `None` (a
  JPEG's JFIF density and a PNG's pHYs are print sizes). The z axis is a stack of separate pictures in name
  order, not depth.

## What open reads and what read reads

`open_array` reads each zip's directory, checks from it that every picture the glob matches has a file named
`sidecar` in its folder (one without raises, with how many lack it and what lies beside the pictures), and reads
the first picture's header and the first picture's table: the column must be one of its columns and its class
must have an id.

It reads no other table. A deposit of this kind has one table per picture (105,802 here, spread through 20 GB),
so the table of a plane is read when the plane is, once: `read` reads the header of the plane's picture and the
table of its folder and returns the region asked for, filled with the id; the plane is not built to cut the
region from it. **A class name that `classes` lacks therefore raises at read, not at open**, naming the table,
its row, the picture and the plane.

A zip that `io.open` can read by range is read that way. A table or a header costs the 1 MiB block it lies in;
the table lies beside its picture in the zip (in the example directly before `ppl-0.png`), in the block the
raw's read of the same plane needs anyway or in the one before. A deflated inner zip, or a server that ignores
Range, is staged whole with `io.fetch`.

## Params, and how each is chosen

None needs `harness describe`: bind without a param, or with one that does not fit, and the error of `harness
smoke` says what the zip offers. They are asked for in this order.

- `glob` (needed): the paired raw's glob, anchored at the pictures' top folder. Bound without it, or with a
  pattern that matches nothing, the error lists the zip's folders with the number of files in each (up to 40),
  the name endings and the first names.
- `sidecar` (needed): the file name of the table, without a folder. Bound without it, the error lists the names
  of the files that lie in the pictures' folders beside them, each with the number of pictures that have one:
  `beside the 105802 pictures the glob matches (e.g. '.../GMAS_LOTE/1/0/ppl-0.png'), their folders hold files
  named 'center_component.csv' (105802 pictures), 'xpl-0.png' (105802 pictures)`. The table is the one every
  picture has.
- `class_column` (needed): the column that holds the class name. Bound without it, or with a name that is no
  column, the error lists the first table's columns with their values: `'Multiclass_label_name' ('Olivine'),
  'Multiclass_label' ('25'), 'Binary_label_name' ('Non-Quartz'), 'Binary_label' ('0'), 'major-axis'
  ('1.5419999999999998'), ...`. Where a table holds a fine and a coarse class, which one is the label is the
  record's to say. A column of numbers can be bound as well (`Multiclass_label`, with `classes` `{'1': 1, ...}`):
  its values are names like any other.
- `classes` (needed): class name -> id, 1 to 255. 0 is "no class" to the harness, so a deposit's class 0 gets
  another id (the example gives each name the deposit's own number plus 1, because the deposit numbers
  `Monocrystalline` 0). Bound without it, the error gives the class names of 16 tables spread evenly through
  the planes, each with one whole row, which shows a column of the deposit's own class numbers where there is
  one (about 16 MiB of reads): `'Monocrystalline' in 6 (e.g. the row Multiclass_label_name='Monocrystalline',
  Multiclass_label='0', Binary_label_name='Quartz', ...); 'Olivine' in 1 (...)`. **This is a sample, not the
  list**: the names of all the tables are in no listing, so the full set comes from the deposit's own list of
  classes (its page, its paper, a class file), and a name that is still missing shows when its plane is read.
  The mapping may name classes no picture has.
- `count` (optional): the number of planes the array must have, the paired raw's `count`; open fails on another
  number.

The snippet is declared with no required param so that the loader lets it open and say these things.

## What the example was tested on

`examples/kaggle-lithos-petrography-thin-section-grains.yaml`: the Kaggle bundle of
`paolaruizpuentes/lithos-dataset` (`archive.zip`, 20,029,690,253 B, every member deflated), two raws
(`jpeg-png-zip-rgb-glob`, `zcyx (105802, 3, 256, 256)`: the plane-polarized and the cross-polarized patches)
and the class of each as a label (`zyx (105802, 256, 256)`), 29 class names -> 1..29.

Read from a download of the zip, apart from the snippet:

- 317,408 files: 105,802 folders (61,317 under `GMAS_LOTE/`, 44,485 under `GMAS_LOTE2/`, 580 sections), each
  with exactly `center_component.csv` (330 to 458 B), `ppl-0.png` and `xpl-0.png`, and two `Fold*` tables at
  the root. The zip's directory is 43.8 MB.
- All 211,604 PNG headers: 256x256, 8 bit, colour type 2 (RGB), not interlaced.
- All 105,802 tables: the same 12 columns and exactly one row. `Multiclass_label_name` takes 29 values, each
  with one `Multiclass_label` from 0 to 28 (the record says 25 minerals; the classes include fossils, rock
  fragments and `Other`). `Binary_label_name` is `Quartz` for the classes Monocrystalline, Polycrystalline and
  Quartz and `Non-Quartz` for the 26 others.
- `Fold1_complete_info_allclasses.csv` and `Fold2_complete_info_allclasses.csv` have the single column
  `Sec_patch` (52,792 and 53,010 rows) and no class; together they name each patch once.

Read through the snippet:

- All 105,802 planes of each of the two labels, from the downloaded zip: every plane is 256x256 and holds, at
  every pixel, 1 + the `Multiclass_label` that a separate read of its folder's table gave; the order of the
  files was compared with the list `jpeg-png-zip-rgb-glob` builds for the same glob (identical). Planes per
  id are in the binding's reasons.
- From `www.kaggle.com` (which redirects to a signed `storage.googleapis.com` URL): `harness smoke` (ok, 44.9
  MB fetched, nearly all of it the zip's directory), `harness crop --n 4` (4 made, 2 of each raw, none rejected
  for content or for lack of a label, 50.1 MB) and `harness verify` on those crops, whose one complaint is
  `crop.json has no licence`: the issue's Record block names none, which is the record's and not a reader's.
  Each crop's label was compared with the table of its folder in the download.
- The errors of the missing params, from the same host: without `classes` 60.6 MB (the directory and the 16
  sampled tables), without `class_column` or `sidecar` 44.9 MB.

Synthetic zips over the harness's range server covered what the deposit does not have: JPEGs and a JPEG named
`.png`, a picture of another size, a file that is no picture, a picture without its table, a class without an
id at open and at read, tables with a byte order mark, CRLF, spaces around cells, several rows (agreeing and
not), no row, an empty class cell, a semicolon table, bytes that are not UTF-8, a repeated column and a table
over 1 MiB, every missing or unfit param, a glob that matches macOS files, stored and deflated nested zips,
several URLs, and a server that ignores Range.

## Known limits

- **The label is a class of the whole picture.** Every pixel of a plane holds the id; nothing inside a patch
  is outlined, and a crop's label is one flat value. The example's tables also hold a grain's position and
  axes (`x_annot`, `y_annot`, `x_inter`, `y_inter`, `path_1`, `path_2`), in coordinates of the whole
  thin-section image, which the release does not hold; they are not read.
- **`classes` is checked plane by plane.** Only the first table is read at open, so a mapping that lacks a
  rare class opens and fails later, on the plane that has it. The example's mapping is complete because every
  table of the download was read; a binding written without that takes the names from the deposit's
  documentation.
- **Ids carry no names** beyond the binding's `classes`.
- **One table per folder, named alike in every folder.** A table named after its picture (`a.png` / `a.csv`),
  one table for many pictures, or the class in a JSON or text file needs another snippet. Only comma-separated
  UTF-8 tables with a header line are read.
- **One height and width per array**, as for the raw, checked plane by plane: a set of several sizes is bound
  as one array per size, each with a glob that matches its files only. There is no `numbers` param as
  `jpeg-png-zip-rgb-glob` has.
- **The picture is not decoded.** The label states a file's height and width, not that it decodes: a picture
  the raw refuses still gets its plane here, and the raw raises on it.
- **At most 255 classes** (`uint8`).
- Read by range, the first read of a plane costs the 1 MiB block or blocks its picture's header and its table
  lie in; reading every plane of the example would cost most of the zip (20 GB).
- JPEG pictures, nested zips, several zips in one array and a server without Range were exercised on synthetic
  data only; the example is PNG patches in one plain zip URL with deflated members.
