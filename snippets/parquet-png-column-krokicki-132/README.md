# parquet-png-column-krokicki-132

Reads one column of an Apache Parquet table whose values are PNG files, one image per row, and presents the
rows as one array stacked along z: `zyx` for grey PNGs, `zcyx` for colour ones. z is the row of the table, so
two columns of one table (an image and its mask) opened as two arrays pair row by row. This is how Hugging Face
datasets store images: an `Image` column is a struct of `bytes` (the PNG file) and `path`.

It exists because no snippet read Parquet. No Parquet library is on the allowlist, so the snippet parses the
file itself: the footer and the page headers (Thrift compact structs), the offset index, and the data pages.

- **URLs.** One or more Parquet files, plain urls or `<dir url>/::<glob>`; a zip member works too. Several
  files (the shards `train-00000-of-00004.parquet`, ...) are taken in the order of the urls, their rows one
  after another: z counts through all of them.
- **`column`** (must be set): the column that holds the images. A struct column with a binary field `bytes` is
  named by the struct (`image`, `mask`); any other binary column by its name, nested fields joined by dots
  (`image.bytes` is the same column as `image`). **How to choose it:** bind the url without `column`; the
  error lists the table's rows and columns, the binary ones first, which are the ones to choose from:
  `The table has 200 rows and these columns of binary values (one could hold image files): 'image', 'mask',
  'synthetic'; its other columns: id (string), image.path (string), ...`. The record or the dataset card says
  which is the image and which the label. A name the table does not have, and a column that is a string, a
  number or a list, raise the same error.
- **`samples`** (optional): `grey` when every row's PNG is a grey image or mask saved as colour (identical
  samples): sample 0 is returned and the array is `zyx`. A row whose samples differ raises when it is read.
  **How to choose it:** leave it out; set it on a label whose array opens as `zcyx`, since a label has to be on
  its raw's grid without a c axis. Without it the samples of a colour PNG are the c axis, in file order (R, G,
  B, and alpha where the file has it).
- **Axes and shape.** z = the number of rows; y, x and the number of samples from the first row's PNG header.
  Every row must be a PNG of that size, colour type and bit depth: a row that is not raises when it is read,
  naming the row and what it holds. Rows are not sorted, filtered or skipped.
- **Values** are the stored samples: `uint8`, or `uint16` for 16-bit PNGs. A 1-, 2- or 4-bit grey PNG is
  returned as its stored values (a 1-bit mask as 0/1), not the 0..255 the decoder stretches them to.
- **Access** `plane`: a row is one PNG file, decoded whole. A read finds the row's data page through the
  column's offset index (one small read; without an index the page headers are walked from the start of the
  column chunk), reads that page and decodes the one PNG. The last page and the last decoded row are kept, so
  the channels of a row and several crops of it cost one page and one decode.
- **Open** reads each file's footer (its last bytes) and the first data page of the column, for the first PNG's
  header. No PNG is decoded.
- **Voxel size** `None`: the table states none, and z counts rows.
- **Parquet variants read:** data pages V1 and V2; PLAIN values and dictionary-encoded ones (`PLAIN_DICTIONARY`,
  `RLE_DICTIONARY`, with their dictionary page); pages uncompressed or compressed with snappy, gzip, brotli,
  zstd or lz4_raw; optional and required columns, at any nesting of structs; several row groups; files with and
  without an offset index. A server that does not serve ranges, and a deflated zip member, are fetched whole.

## Known limits

- PNG only. A column of JPEG or TIFF files raises at open, naming the first bytes of row 0. Palette PNGs and
  PNGs with a tRNS chunk are refused, as `png-image` refuses them.
- One size and kind for all rows. A table whose images differ in size cannot be stacked, and a null row
  raises when it is read (`row N is null`); neither is skipped.
- Only the first row's header is read at open. A row that differs is found when it is read.
- A read costs the row's whole data page: Parquet pages cannot be read in part once compressed, and are read
  whole here in every case. Writers aim at 1 MiB pages, so a page holds one image or a few (about 6 here);
  `io` fetches in 1 MiB blocks.
- Without an offset index, reaching row N of a row group reads the page headers before it, which with `io`'s
  1 MiB blocks is most of the column chunk up to that row.
- Not read, each refused with an error that names it: the encodings `DELTA_LENGTH_BYTE_ARRAY` and
  `DELTA_BYTE_ARRAY`, lzo and Hadoop-framed lz4 compression, list columns (several images per row), encrypted
  files, column chunks stored in another file. Page CRCs are not checked (a PNG carries its own).
- The other columns (ids, paths, captions, class numbers) are not read, and nothing is taken from the Arrow or
  Hugging Face metadata in the footer.

## Example

`examples/hf-htw-ki-werkstatt-diffumt-irm-microtubule-masks.yaml`: DiffuMT, 200 patches of interference
reflection microscopy of microtubules with binary masks, one Parquet file of 59,779,908 bytes written by
parquet-cpp-arrow 24.0.0: one row group of 200 rows, columns `id` (string), `image`, `mask` and `synthetic`
(structs of `bytes` and `path`). The image columns are uncompressed PLAIN pages with an offset index
(`image` 31 pages, `mask` 1 page of 134,918 bytes, `synthetic` 40 pages); `id` is snappy with a dictionary.

- Raw: `column: image`, `zcyx` (200, 3, 256, 256) `uint8`.
- Label: `column: mask`, `zyx` (200, 256, 256) `uint8`, values 0 and 1 (11 of the 200 masks are empty).

What was checked on the real file:

- Every row of `image`, `mask` and `synthetic`, read whole and as a random region, equals the PNG found at
  the same position by an independent scan of the whole file for PNG signatures (600 PNGs in the data pages,
  200 per column, in row order).
- The same rows found by walking the page headers, with the offset index left out, are the same bytes.
- The `id` column, read with the snippet's page reader (snappy, a dictionary page, an `RLE_DICTIONARY` page with
  definition levels), gives `diffumt_00000` ... `diffumt_00199` in row order.
- Pairing: in the 189 rows whose mask has at least 50 pixels, the contrast between the pixels under the mask
  and the rest of the patch (absolute difference of the means, samples averaged) is 45.6 grey levels with the
  row's own mask and 2.5 with the mask of another row (row + 37); the own mask gives the larger contrast in
  all 189. The microtubules are the dark structures (G is 155 on the masks and 204 off them).
- Smoke fetched 2,108,228 bytes (the footer and the first 1 MiB block of each column); `harness crop --n 4`
  wrote four crops for 8,399,684 bytes, and the previews show the mask outlines on the microtubules.

A finding about the data, not the reader: the `image` PNGs are RGB with G = B in every pixel and R above G in
0.87% of the pixels (114,511 of 13,107,200), a red tint drawn over the grey image that is part of the stored
files. 38% of the tinted pixels lie on the mask and 19% of the mask pixels are tinted. The samples are returned
as stored (c = R, G, B); `samples: grey` raises on these files.

The variants this file does not have were run on synthetic Parquet files, written by hand for the test, over
the harness's local range server and through the loader: every combination of the six codecs, page V1/V2,
PLAIN/dictionary and with/without offset index (96 files, colour and grey, every row compared, levels and
dictionary indices both run-length and bit-packed); several row groups and several files; a glob over a
directory; plain binary columns, optional and required; page headers longer than the first read; a server
that ignores Range and a deflated zip member; `samples: grey`; 1-, 2-, 4- and 16-bit grey, grey+alpha and
RGBA; and the refusals above.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
