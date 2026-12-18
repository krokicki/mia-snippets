# csv-folder-class-png-zip-canvas-glob-i1095

Reads **the class of each picture**, from **a column of a CSV table** or from **the name of the picture's folder**,
as a label over **PNG pictures of differing height and width that are members of a zip**, on the canvas planes of
`png-zip-canvas-glob-krokicki-73`: plane `k` holds the class id of picture `k` on the pixels picture `k` occupies,
and 0 around them. A label only; the pictures are the raw snippet's.

It is for a classification set kept as a zip of crops, one per object and not all of one size:

| what the deposit holds | what it is | read by |
|---|---|---|
| PNG members of a zip (`Data/Day10/Day10_ph_A_02.jpgROI_0.png`) | the pictures | `png-zip-canvas-glob-krokicki-73`, one picture per z plane in the centre of a canvas |
| a table with one row per picture: a column with the picture's file name, a column with its class, no coordinates | a class per picture | this snippet with the table among its urls, `zyx` `uint8` |
| the folder a picture lies in (`Day10`, `NC2`) | a class per picture | this snippet without a table, `zyx` `uint8` |

`csv-image-class-png-zip-glob-i948` reads such a table over PNG members that all have one size and fills whole
planes; `csv-image-class-tiff-zip-canvas-glob-i1071` does it on a canvas for TIFF members, and refuses a picture
without a row. Here the pictures are PNGs that differ in size, so the label follows the raw's canvas, and a
picture the table does not list keeps an empty plane, counted in the binding.

## What it reads

- **URLs.** The zip that holds the pictures, exactly as the paired raw is bound (a plain `<zip url>`,
  `<outer zip url>::<inner zip>` for a zip in a zip, an outer glob `<outer zip url>::*/images.zip` expanded with
  `io.expand`; several zips are one set, in url order). The pictures are chosen by `params.glob`, not by a
  `::<glob>` on the url. For a table, one more url whose path ends `.csv` or `.tsv`: a plain URL or a zip member
  `<zip url>::<member>.csv`, which may be a member of the pictures' zip (a query string and a trailing `/content`
  are left out of that test). The urls may come in any order. No such url: the class is the folder name.
- **Planes.** As the raw's snippet makes them: the members of each zip that are no folder and match `glob`
  (`fnmatch`, `*` also crosses `/`), sorted by name as strings, then kept by the size params (`canvas`,
  `skip_larger`, `skip_fitting`) and counted (`count`), each exactly as `png-zip-canvas-glob-krokicki-73` takes it.
  So plane `k` of the label is plane `k` of the raw bound with the same urls and the same values of these five
  params. The order of the table's rows plays no part.
- **Placement.** A picture of height `h` and width `w` occupies rows `(H - h) // 2` to `+ h` and columns
  `(W - w) // 2` to `+ w` of its `H x W` plane, where the raw's snippet puts it. Those pixels hold the picture's
  class id; the rest of the plane is 0. `h` and `w` come from the PNG header (IHDR) of every matched picture, read
  at open over the byte runs the raw's snippet reads for the same members, so the two share what `io` has cached.
  No pixel is decoded, and `read` touches no file: `access` is `chunk`.
- **The table.** UTF-8 (a BOM is accepted), one header line, then one row per picture, separated by commas,
  semicolons or tabs (whichever cuts the header into the most fields); quoted cells may hold separators and line
  breaks. Names and cells lose the blanks around them, empty lines are passed over, and a row with another number
  of fields than the header raises with its line. It is fetched whole (`io.fetch`), at most 256 MiB.
- **A picture's row.** The row whose `image_column` cell equals the member's name or its end after a `/`:
  `Day10_ph_A_02.jpgROI_0.png`, `Day10/Day10_ph_A_02.jpgROI_0.png` and the whole member name all name
  `Live_vs_Dead/Data/Day10/Day10_ph_A_02.jpgROI_0.png`. The extension is part of the name. A cell that names
  several matched pictures (a file name that several folders share) raises, and so do two rows that give one
  picture different classes; two rows that agree are one.
- **A picture's class.** With a table, the `class_column` cell of its row, as text (`Dead`, `live`, or a number
  such as `0`). Without one, the name of the folder that holds the member directly (`Day10` for
  `Live_vs_Dead/Data/Day10/x.png`); a member in no folder raises. `classes` maps each class to its id, 1 to 255.
- **What is 0.** The fill around a picture, and the whole plane of a picture that no row names. The binding
  states how many such pictures there are (`images_without_row`) and how many rows name no matched picture
  (`rows_without_image`); both are 0 unless given, and another number makes open fail with the numbers found and
  the first 8 of each. So an empty plane is always one the binding's author has seen.
- `voxel_size_nm` is `None`: a class has no pixel size, and the raw's snippet reports none either.

## Params

Every param is declared optional so that the snippet, not the loader, answers a binding that leaves one out: its
errors list what the files offer. No param needs `harness describe`.

| param | needed | how it is chosen |
|---|---|---|
| `glob` | always | The paired raw's `glob`. Left out, or matching nothing, the error lists the zip's folders with their file counts by extension. |
| `canvas` | always | The paired raw's `canvas`. Left out, the error states the range of the matched pictures' heights and widths and the smallest canvas that holds them all. |
| `count` | when the raw has it | The paired raw's `count`: the number of planes. Another number fails at open. |
| `skip_larger`, `skip_fitting` | when the raw has them | The paired raw's values, so both arrays leave out the same pictures. |
| `image_column` | with a table | The column that names the pictures. Left out, or not a column, the error lists the columns whose cells name pictures that `glob` matches, with how many rows of each do. A table that names two kinds of picture in two columns (here `Names` for the phase crops and `filename` for the fluorescence crops) offers only the one that fits the glob. |
| `class_column` | with a table | The column that holds the class. The same error lists every column of at most 20 distinct values with each value and its rows. Which of several is the label is the record's to say (here `Cell_type`; `Live_vs_Dead` holds the same as 0/1, `extracted_value` the day). |
| `classes` | always | `{class: id}`, ids from 1 to 255. Left out, or leaving out a class that a matched picture has, the error lists every class with the number of its pictures. Take the record's class order, from 1: 0 is never a class. A name that no picture has is allowed, so that several arrays can share one mapping, and two names may share an id. Quote a class that YAML would read as a number or as true or false (`'0': 1`). |
| `images_without_row` | with a table, when the error asks | The number of matched pictures that no row names, as the error of a wrong number states it (with the first 8). Give the reason: what those pictures are. If it is most of the pictures, `image_column` or `glob` is wrong, not this number. |
| `rows_without_image` | with a table, when the error asks | The number of rows that name no matched picture, as the same error states it: a table that also lists another array's pictures (another folder, another split). |

`image_column`, `class_column`, `images_without_row` and `rows_without_image` raise without a table among the
urls.

## scCamAge Datasets (Zenodo 14191724)

`Live_vs_Dead.zip` (104 MB) holds 8,250 PNG crops of single yeast cells under `Live_vs_Dead/Data/Day<N>/`
(culture days 2 to 20): 4,134 phase-contrast crops `Day<N>_ph_*.png` and 4,116 PI fluorescence crops
`Day<N>_f_*.png`, 54 to 354 pixels high and 41 to 302 wide, and the table
`Live_vs_Dead/Final_Features_PI_dead_vs_live.csv`: 4,116 rows and 145 columns, comma separated, with quoted cells
that hold line breaks. `Names` holds the phase crop's file name, `filename` the fluorescence crop's, `Cell_type`
`Dead` (2,114 rows) or `live` (2,002), `Live_vs_Dead` the same as 0/1. `Stress_dataset.zip` holds 6,484 phase
crops under `Data/<condition>/` (`H2O2_1mM` 771, `H2O2_4mM` 1450, `HU_100mM` 907, `HU_200mM` 1210, `NC2` 1340,
`Temp` 806).

What the snippet found there:

- Every row names one phase crop and one fluorescence crop, and no two rows name the same one.
- The fluorescence crops and the rows are the same 4,116 pictures. Of the 4,134 phase crops, 18 have no row: Day20
  files named `... - Copy.png` (`Day20_ph_B_64.jpgROI_1 - Copy.png` and 17 more). Their planes are 0, and the
  binding says `images_without_row: 18`.
- The label of the phase crops, `{Dead: 1, live: 2}`: 2,114 planes with id 1, 2,002 with id 2, 18 empty.
- Without the table, the folder gives the culture day (`Day2` 626 phase crops ... `Day20` 684) and, in
  `Stress_dataset.zip`, the condition.

## Known limits

- A label only. It reads no picture; the raw is `png-zip-canvas-glob-krokicki-73`, and the placement is that
  snippet's (centred). A raw whose snippet puts a picture at the top left of its plane needs another label.
- One class per picture, on the whole rectangle of the picture: it says which class a crop is, not where the
  object is in it.
- Every matched member must be a PNG (its signature and IHDR are read); the bit depth and colour type are not
  checked, as the label does not depend on them. Open reads a header per matched picture: for pictures that
  lie throughout a zip that is about all of it once (96 MB of `Live_vs_Dead.zip`), cached by `io` and shared with
  the raw.
- The plane order is the raw's, by member name as strings (`Day10` before `Day2`). It does not follow the table.
- A table cell names a picture by the end of its member name only: a table that names pictures without their
  extension, by a number, or by a path that is not the end of the member name is not read.
- Without a table the class is the last folder of the member's path, not one further up.
- At most 255 classes (`uint8`).
- Tables in another encoding than UTF-8, with another separator than comma, semicolon or tab, without a header
  line, or over 256 MiB are refused.

## Example

`examples/zenodo-14191724-sccamage-yeast-aging-phase.yaml`: three raws (phase crops, fluorescence crops, stress
crops) and five labels: live or dead from the table on the phase crops (`image_column: Names`,
`images_without_row: 18`) and on the fluorescence crops (`image_column: filename`), the culture day from the
folder on both, and the stress condition from the folder on the stress crops.

```
MIA_HARNESS_JOB_BYTES=5000000000 MIA_HARNESS_ALLOWED_HOSTS=zenodo.org \
  harness smoke examples/zenodo-14191724-sccamage-yeast-aging-phase.yaml --snippets . --record record.yaml --out smoke.json
```
