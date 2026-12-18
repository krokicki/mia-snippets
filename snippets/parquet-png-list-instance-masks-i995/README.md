# parquet-png-list-instance-masks-i995

Reads a **list column** of an Apache Parquet table whose elements are PNG files, one binary mask per object and
a different number of them in each row, and presents it as one instance-id label: `zyx`, z being the row of the
table, each row's masks merged into one plane. This is how Hugging Face datasets store a stack of instance masks:
a `List(Image)` column, a list of structs of `bytes` (the PNG file) and `path`.

It exists because `parquet-png-column-krokicki-132`, the only Parquet snippet, reads a column with one image per
row and refuses list columns. The two are made to be bound together: that one reads the `image` column as the
raw (`zcyx` or `zyx`, z = row), this one the `mask` column of the same files as its label, and they pair row by
row. No Parquet library is on the allowlist, so the snippet parses the file itself: the footer and the page
headers (Thrift compact structs), the offset index, and the data pages with their repetition and definition
levels.

- **URLs.** One or more Parquet files, plain urls or `<dir url>/::<glob>`; a zip member works too. Several
  files (the shards `train-00000-of-00008.parquet`, ...) are taken in the order of the urls, their rows one
  after another: z counts through all of them. Give the label the same urls in the same order as its raw.
- **`column`** (must be set): the list column that holds the masks, by its name (`mask`). The path of the
  stored column names the same one (`mask.list.element.bytes`, `mask.list.element`). **How to choose it:** bind
  the url without `column`; the error lists the table's rows and columns, the list columns of binary values
  first, which are the ones to choose from: `The table has 825 rows and these list columns of binary values (one
  could hold a list of mask files per row): 'mask'; its other columns: id (string), image.bytes (binary),
  image.path (string), mask.list.element.path (string, a list)`. The record or the dataset card says which
  holds the masks. A name the table does not have, and a column that is not a list of binary values (a string,
  a number, one image per row, a list of lists), raise the same error.
- **The plane of a row.** Element k of the row's list (k from 0) is written as id k + 1 where its PNG is not
  zero; everything else is 0. So the ids of a row are 1..(the number of its masks), in list order, and they
  start again at 1 in the next row: an id says nothing across rows.
  - **Overlap:** where two masks of a row overlap, the **later element of the list keeps the pixel** (the masks
    are written in list order, each over the ones before it). A plane holds one id per pixel, so the earlier
    object loses those pixels there: it can come out in two pieces where another crosses it, and one that lies
    wholly under later ones would not appear at all.
  - **An empty list and a null list** are a plane of zeros. **A null element** of a list (a null struct, or a
    struct whose `bytes` is null) keeps its place in the list: it writes nothing and its id is left unused.
  - **A mask's pixels:** a grey PNG (1, 2, 4, 8 or 16 bit) where its stored value is not zero, whatever the
    value (0/1, 0/255); an RGB PNG where any of its three samples is not zero.
- **Axes and shape.** `zyx`: z = the number of rows; y, x from the PNG header of the table's first mask. Every
  mask must be a PNG of that size: one that is not raises when its row is read, naming the row, the element and
  both sizes. Rows are not sorted, filtered or skipped.
- **dtype** `uint16`, whatever the PNGs' bit depth: the values are ids, not stored samples. A row with more
  than 65,535 elements raises.
- **Access** `plane`: a row is a list of PNG files, each decoded whole. A read finds the row's data page
  through the column's offset index (one small read; without an index the pages are walked from the start of
  the column chunk), reads that page, and the chunk's dictionary page where the page refers to one, and decodes
  the row's PNGs. The last page and the last plane are kept, so several crops of a row cost one page and one
  decoding.
- **Open** reads each file's footer (its last bytes) and the column's pages up to the first mask, usually the
  first page, for that PNG's header. No PNG is decoded. Rows with empty lists in front cost their pages, which
  hold no values.
- **Voxel size** `None`: the table states none, and z counts rows.
- **Parquet variants read:** data pages V1 and V2; PLAIN values and dictionary-encoded ones (`PLAIN_DICTIONARY`,
  `RLE_DICTIONARY`, with their dictionary page), also mixed within a chunk; pages uncompressed or compressed
  with snappy, gzip, brotli, zstd or lz4_raw; levels run-length encoded or bit-packed; the list written as
  Arrow and Hugging Face write it (`<name> (LIST) / repeated group list / element`, the element a binary value
  or a struct), as a repeated group, or as a bare repeated binary field; several row groups; files with and
  without an offset index. In a file without an index, V1 pages may end inside a row: the row's elements are
  then collected from the pages that follow. A server that does not serve ranges, and a deflated zip member,
  are fetched whole.

## Known limits

- PNG only, grey or RGB. A list of JPEG or TIFF files raises, naming the first bytes. Palette PNGs and PNGs
  with an alpha sample or a tRNS chunk are refused with an error that says so: whether a palette index or an
  alpha sample means "in the mask" is not something the file states.
- One id per pixel: overlapping masks cannot both be kept (see Overlap). A dataset that needs every mask whole
  needs one label per element, which this snippet does not give.
- One size for all masks. Only the first mask's header is read at open; one that differs is found when its row
  is read.
- List columns only, one level deep: a list of lists is listed among the other columns, and a column with one
  image per row is `parquet-png-column-krokicki-132`'s.
- A read costs the row's whole data page, and for dictionary pages the chunk's whole dictionary page (once per
  column chunk; kept while the array is open, as are the dictionaries of the other chunks read): Parquet pages
  cannot be read in part once compressed.
- Without an offset index, reaching row N of a row group reads what lies before it: the page headers for V2
  pages, the whole pages for V1 pages (a V1 header does not say how many rows its page holds; the repetition
  levels inside it do).
- Not read, each refused with an error that names it: the encodings `DELTA_LENGTH_BYTE_ARRAY` and
  `DELTA_BYTE_ARRAY`, `BIT_PACKED` levels, lzo and Hadoop-framed lz4 compression, encrypted files, column chunks
  stored in another file. Page CRCs are not checked (a PNG carries its own).
- The other columns (ids, paths) are not read, and nothing is taken from the Arrow or Hugging Face metadata in
  the footer.

## Example

`examples/hf-htw-synthmt-synthetic-irm-microtubules.yaml`: SynthMT, 6,600 synthetic IRM-like images of
microtubules, each with a list of instance masks, in 8 Parquet shards of 825 rows written by parquet-cpp-arrow
22.0.0 (5 row groups of 165 rows each). Columns: `id` (string), `image` (a struct of `bytes` and `path`), `mask`
(a list of such structs: `mask.list.element.bytes`, definition levels 0..4, repetition levels 0..1). The mask
column is snappy-compressed V1 pages with an offset index, 3 or 4 data pages per column chunk behind a
dictionary page of 1,539 to 1,938 PNGs (613 to 774 kB); of the 140 data pages 82 are `RLE_DICTIONARY` and 58
`PLAIN` (the writer leaves the dictionary when it is full), so both paths are read on the real files.

- Raw: `parquet-png-column-krokicki-132`, `column: image`, `zcyx` (6600, 3, 512, 512) `uint8`.
- Label: this snippet, `column: mask`, `zyx` (6600, 512, 512) `uint16`.

What was checked on the real files (all 8 shards, every row of the mask column):

- 74,470 masks in 6,600 rows, 5 to 20 per row (median 10), no empty list, no null. In shard 0 the 9,450
  elements the pages give are the sum of the five column chunks' `num_values` in the footer (1,987 + 1,806 +
  1,903 + 1,907 + 1,847), and row 0 has 6 masks, as the record says of the dataset viewer's row 0.
- Every mask is a 512x512 8-bit grey PNG; in shard 0 every one holds exactly the values 0 and 255.
- Each plane's nonzero pixels are the union of its row's masks decoded one by one (shard 0), its ids are within
  1..(the number of masks), and every mask keeps at least one pixel in its plane in all 6,600 rows. 2.1% of the
  pixels are labelled. In shard 0, 57,906 of the 4,600,442 mask pixels (1.3%) lie under more than one mask:
  microtubules cross, and there the later one of the list keeps the pixel. `harness describe --binding` on five
  planes finds 7 to 18 ids each, most of them one 4-connected component (median 1, at most 5: a microtubule
  crossed by later ones).
- Pairing: on 40 rows spread over the shards, the contrast between the pixels under the row's masks and the rest
  of the image (absolute difference of the means, samples averaged) is 83.5 grey levels with the row's own masks
  and 1.0 with the masks of another row (row + 37); the own masks give the larger contrast in all 40. An overlay
  of the label's outlines on the image shows one id along each dark filament.
- A region (`z` a stepped slice, `y` and `x` slices) equals the same region of the planes read whole.
- Opening raw and label over the 8 shards (smoke) fetched 8,653,013 bytes. Reading the mask column of all 8
  shards whole fetched about 57 MB; `harness crop --n 4` wrote four crops for 20,187,349 bytes, and the previews show
  the mask outlines on the microtubules.

The variants these files do not have were run on synthetic Parquet files, written by hand for the test, over the
harness's local range server and through the loader: every combination of the six codecs, page V1/V2,
PLAIN/dictionary and with/without offset index, for the three ways a list is written (48 combinations x 3, every
row compared, with null lists, empty lists and null elements among the rows, levels and dictionary indices both
run-length and bit-packed); V1 pages without an index cut every 1, 2, 3, 5 or 7 entries, so that rows run over
two pages and more; several row groups and several files; page headers longer than the first read; a server
that ignores Range; first rows that are null or empty; 1-bit and 16-bit grey and RGB masks; and the refusals
above (palette, alpha, another size, not a PNG, a table with no mask, not a Parquet file, the column names).

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
