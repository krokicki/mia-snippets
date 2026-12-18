# parquet-class-column-png-zip-glob-i946

A label only: one class per image, read from two columns of an Apache Parquet table, and returned as `zyx` class
ids (uint8) on the grid of a stack of PNG files, one file per z plane. The pixels are read by
`png-zip-grey-glob-krokicki-92` (the same zip glob, no table); this snippet makes the label that pairs with it.
It is the Parquet counterpart of `star-particle-class-mrc-stack-krokicki-119` and `hdf5-patch-class-vector-i740`.

It exists because no snippet read a class from a Parquet table: `parquet-png-column-krokicki-132` reads a column
of PNG files, and a table of classes and embeddings has none.

## What it reads

`urls` are the table and the image files, in any order, told apart by the first bytes of each url's first file
(`PAR1` is a table, a PNG signature an image; anything else is refused):

- **the table**: one Parquet file, plain url or zip member (several files, the shards of one table, are read as
  one table, their rows together). One row per image. Two of its columns are read: `key_column`, whose value
  names the row's image file, and `class_column`, which holds the image's class as text or as an integer.
- **the image files**: PNG files as `<zip url>::<glob>`, `<dir url>/::<glob>` or plain urls. The planes are the
  files in the order `png-zip-grey-glob-krokicki-92` gives them: the urls in the binding's order, the files of a
  glob sorted by name, `skip` applied in the same way. Only the first file's PNG header is read, for the height
  and width; no pixel is read.

```
plane z of the label  =  the row whose key names file z
its value             =  1 + the position in `classes` of the row's value in `class_column`
```

Every pixel of a plane holds that one id: the class is a fact about the whole image, painted over it as a
per-tile class table is painted over its tile. `segmentation_type: semantic`, with a label key ending
`-semantic`. `harness preview` draws label boundaries and a filled plane has none: the overlay shows the raw
alone, and the class is in `labels/<label_key>.png`, one value over the crop.

**The key.** A table names its files in its own way, so the snippet tries three forms of each file's name against
the key column and takes the first in which *every* file has a row:

1. the whole name: a zip member's name with its folders, a plain file's url;
2. the file name (`cell_0001.png`);
3. the file name without the extension (`cell_0001`).

- A file without a row raises, with the number of files that have a row in each form and the first files that
  have none.
- A row that two files name (the same file name in two folders) raises.
- Two rows with one key are one row when their classes are the same, and raise when they differ and a bound file
  has that key.
- A row that no bound file names is passed over: a glob may take part of a table's images (one folder, one
  split), and a null key names no file.
- A row whose class is null gives its plane 0: the table states no class for that image.

Axes `zyx`, shape `[files, height, width]`, dtype `uint8`, `voxel_size_nm` `None` (neither file states one),
access `plane`.

## Params

None needs `harness describe` or a look into the file: left out or wrong, each raises an error that lists what
the table offers.

- **`class_column`** (must be set): the column that holds the class, nested fields joined by dots. **How to choose
  it:** bind the urls without it; the error lists the table's rows and its columns of one text or one integer per
  row, each with the value of its first row, and the other columns with their types:
  `The table has 12000 rows and these columns of one text or one integer per row (a key or a class is one of
  them): 'cell_id' (string, e.g. '1727213554383_912349010008_26_00'), 'run_id' (string, e.g. 'IR240924213224781'),
  'expected_class' (string, e.g. 'Monocytes'), '__index_level_0__' (int64, e.g. '20000'); its other columns:
  hfm.list.element (float, a list), ...`. Take the one the record's label describes.
- **`key_column`** (must be set): the column whose value names the row's image file. The same list is raised
  without it: take the column whose first value looks like the names of the image files (the record or the
  dataset card usually says which joins the two). A column that does not name the files raises with the counts
  per form, the first files without a row and the column's first values.
- **`classes`** (must be set): the values of `class_column` in class id order (id = position, from 1; at most
  255), each as the table writes it; values are compared as text, so a class number is written in quotes
  (`classes: ["0", "1"]`). It must hold every value the column has **in the whole table**, each once, so the ids
  do not depend on which files are bound. **How to choose it:** bind without it; the error lists the column's
  values with their row counts: `... has 3 values: 'CD4 T Cells' (4000 rows), 'Monocytes' (4000 rows), 'NK Cells'
  (4000 rows)`. The table gives no order: take the record's (its classes list, or the order in which its
  description names them). A column with more than 255 values is refused as not a column of classes.
- **`skip`** (optional): file name patterns of image files left out, exactly as `png-zip-grey-glob-krokicki-92`
  takes it. Set it only when the paired raw has a `skip`, to the same list, so both leave out the same planes.

## Cost

No Parquet library is on the allowlist, so the snippet parses the file itself: the footer and the page headers
(Thrift compact structs) and the data pages. An open reads the table's footer and the column chunks of the two
columns, each in one read, and nothing of the other columns: the embeddings of a 73 MB table are not fetched.
`io` fetches in 1 MiB blocks, so that is the block at the end of the file and the blocks the two chunks lie in.
Of the images it reads the zip's directory (which the raw reads too) and 33 bytes of the first file. Reads cost
no bytes. The two columns are held in memory as Python values: fine for millions of rows, not for billions.

## Parquet variants read

Data pages V1 and V2; PLAIN values and dictionary-encoded ones (`PLAIN_DICTIONARY`, `RLE_DICTIONARY`, with their
dictionary page, and a chunk that falls back from dictionary to PLAIN pages); pages uncompressed or compressed
with snappy, gzip, brotli, zstd or lz4_raw; optional and required columns, at any nesting of structs; string
(`BYTE_ARRAY` with a logical type), `INT32` and `INT64` columns; several row groups; several files. A server that
does not serve ranges, and a deflated zip member, are fetched whole.

## Known limits

- PNG images only: the height and width come from a PNG header. Only the first file's is read; a file of another
  size is the raw's to refuse when its plane is read.
- The key must be one of the three forms of the file's name, the same for all files. A table that names its files
  by a path relative to some other folder, by a number, or by two columns together is refused with what it holds.
  A percent-encoded url file name is not decoded.
- One class per image, 255 classes at most. A column of lists (several classes per image) is not offered.
- A Hugging Face `ClassLabel` column is read as its integers; the names in the footer's Hugging Face metadata are
  not read (`classes` then lists the numbers, in quotes).
- Not read, each refused with an error that names it: the encodings `DELTA_BINARY_PACKED`,
  `DELTA_LENGTH_BYTE_ARRAY`, `DELTA_BYTE_ARRAY` and `BYTE_STREAM_SPLIT`, lzo and Hadoop-framed lz4 compression,
  boolean, float and unannotated binary columns as key or class, encrypted files, column chunks stored in
  another file. Page CRCs are not checked.
- The other columns (embeddings, run ids) are not read, and nothing is taken from the Arrow or pandas metadata
  in the footer.

## Example

`examples/hf-deepcell-brightfield-immune-cells.yaml`: Deepcell brightfield immune cells, 12,000 grey 256 x 256
PNGs of single unstained cells in `images_bf_ic.zip` (24,002 entries with the `__MACOSX/` copies the glob leaves
out) and `embeddings_bf_ic.parquet` (73,419,920 bytes, written by parquet-cpp-arrow 20.0.0): one row group of
12,000 rows, columns `cell_id`, `run_id`, `expected_class` (strings), three embedding list columns (`hfm`,
`imagenet`, `cp`: 73.2 MB) and `__index_level_0__`. The three string columns are snappy pages with a dictionary
(`RLE_DICTIONARY`, V1; one dictionary page and one data page each) in the first 176,574 bytes of the file.

- Raw: `png-zip-grey-glob-krokicki-92`, `zyx` (12000, 256, 256) `uint8`.
- Label: `class_column: expected_class`, `key_column: cell_id`, `classes: [CD4 T Cells, NK Cells, Monocytes]`,
  `zyx` (12000, 256, 256) `uint8`, ids 1, 2, 3 on 4,000 planes each. `cell_id` is the member's file name without
  the extension.

What was checked on the real files:

- The three string columns, read with this snippet's chunk reader, equal row by row what the page reader of
  `parquet-png-column-krokicki-132` (merged, another code path: one page at a time through its page walk) gives
  for them: 12,000 rows, 12,000 different `cell_id`.
- The file's own page headers agree: the dictionaries of `cell_id`, `run_id` and `expected_class` hold 12,000, 6
  and 3 values, and the statistics the writer left give `cell_id` from `1727213554383_912349010008_26_00` to
  `1745514879707_912301010001_107227_01`, the first and the last member of the glob, and `expected_class` from
  `CD4 T Cells` to `NK Cells`.
- The ids of all 12,000 planes equal a join written apart from the snippet (member name -> file name without
  `.png` -> the row of that `cell_id` -> `expected_class`). The table is in the members' sorted order, so the
  join is the identity here; the synthetic tables below are shuffled.
- The classes follow the runs the file names carry. The second field of a file name is an instrument run number
  and `run_id` a run: each of the six (run number, `run_id`) pairs is 2,000 images of one class (912349010008:
  Monocytes, NK Cells, CD4 T Cells; 912301010001: CD4 T Cells, NK Cells, Monocytes), which is how a set of
  purified populations imaged one after another looks.
- Pixels against classes: the number of pixels more than 25 grey levels from their plane's median, median over 40
  planes drawn per class, is 1302 for CD4 T Cells, 1401 for NK Cells and 1774 for Monocytes: the monocytes are
  the larger cells, as they are.
- Either order of the two urls gives the same label; reads of single planes, z ranges with a step and regions in
  y and x return the plane's id over the region asked for.
- `harness smoke` from an empty workspace fetched 4,798,121 bytes for the raw and the label together; the label's
  open alone 1,068,176 (the table's first and last block; the zip's directory was cached by then).
  `harness crop --n 4` wrote four crops (planes 9994, 3280, 7270, 5839 with ids 2, 2, 1, 1, as the runs above
  say), and `harness verify` found nothing but the licence that the issue's copy of the record leaves out.

The variants this file does not have were run on synthetic Parquet tables, written by hand for the test (rows
shuffled against the file order), over the harness's local range server and through the loader: every combination
of the six codecs, page V1/V2, PLAIN/dictionary, required/optional with null classes, and run-length/bit-packed
levels and indices (96 tables, two row groups and several pages each; every value of a string key, a string
class, an int64 and an int32 class and a class nested in a struct compared, and the label of each); V2 pages left
uncompressed in a compressed chunk; a chunk that falls back from dictionary pages to PLAIN ones; null keys on rows
whose files are not bound; the three key forms; stored and deflated image members; plain image urls,
with a query, and a glob over an HTTP directory index; two shards; the table as a stored and as a deflated zip member; a server that ignores Range; a glob
over part of the files; `skip`; and the refusals above (a file without a row, a row named twice, two rows with
one key, more than 255 values, unfitting `classes`, a missing or wrong column, urls without a table or without
images, an unread encoding, a damaged page header, a file that is not Parquet). A table with 9 MiB of another
column after the two cost 1.9 MB to open.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
