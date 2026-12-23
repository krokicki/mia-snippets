# png-grey-value-class-ids-i1711

Reads one greyscale PNG whose grey values are classes as a `yx` label of class ids. It was written for semantic
maps saved as grey pictures in which **a real class is stored as 0** (black): a reader that returns the stored
values presents that class as unlabelled, since the harness takes a label's nonzero pixels for labelled.
`class_ids` says which id each stored value is read as, 0 included.

- **URLs.** Exactly one file per array, at a plain URL. Maps of different sizes cannot share an array (an `Array`
  has one shape and a reader does not pad), so a binding lists each map as its own `labels` entry with
  `pairs_with` naming its image. Two urls raise. Globs are not taken.
- **Files.** 8 and 16 bit greyscale PNGs (colour type 0), which the decoder returns as their stored values. Any
  other PNG raises at open with its bit depth and colour type: RGB, RGB with alpha and grey with alpha have
  samples to choose between, a palette PNG stores indices, and 1-, 2- and 4-bit grey is stretched by the decoder.
  A file that does not start with the PNG signature raises at open, whatever its name, and a grey file with a
  `tRNS` chunk raises at `read` (the decoder turns it into an alpha sample the header does not announce).
- **Array.** `yx`, `uint8`, the height and width the header states, for 16 bit files too: the values are ids.
- **Open reads the header only**: the file's first 33 bytes (signature and `IHDR`), one range read. The map
  itself is checked at open (see below), the file's values at `read`.
- **Access.** `file`: a PNG is one deflate stream, so any region costs getting and decoding the whole file.
  `read` returns the region asked for, as a copy. The last two mapped files of the job are kept (the two label
  maps of one image), so several crops of one map cost one decode, and memory does not grow with the number of
  arrays a binding lists.
- **Voxel size.** `None`. A `pHYs` chunk is not read: it is a print density more often than a pixel size.

## `class_ids`

A mapping from each grey value the file stores to the class id the array presents for it:

```yaml
params:
  class_ids: {0: 1, 128: 2, 255: 3}
```

- Keys are stored values, 0..255 (0..65535 for a 16 bit file); ids are 0..255. Keys may be written as numbers or
  as text (`"128"`, what a mapping's keys are after JSON); a value listed twice raises.
- **Id 0 is unlabelled** to the harness. Give every class a nonzero id, and 0 only to a stored value that marks
  no class (unannotated, outside the region).
- **Several stored values may share an id** (two greys of one class): `{64: 1, 128: 2, 191: 2, 255: 3}`.
- **Every value a file holds must be listed.** One that is not raises at `read`, naming the unlisted values and
  every value of the file with its pixel count (the 24 most frequent of each, and how many more there are), and
  what the map lists. Nothing is thresholded or rounded to a listed value, so an anti-aliased or resaved map is
  noticed.
- **A listed value the file does not hold is no error**, so one map serves a set of files of which some lack a
  class, or of which the documentation and the files disagree on a grey (192 in a table, 191 in the files: list
  both).

**How it is chosen.** Leave `class_ids` out (or give `{}`): open then decodes the file and raises with every value
it stores and its pixel count, e.g. `stores the values 255 (15033049 px), 0 (5159681 px), 128 (1516070 px)`. That is
what the file offers; no other tool is needed. Which class each value is the file does not say: take it from the
record's `classes` or the deposit's tables, and say in the binding's reasons where each id comes from. Use the
same ids for the same classes across the label arrays of one dataset.

## Known limits

- The whole file is fetched and decoded for any region; a map of 3648 x 7232 pixels is 26 MB decoded. A PNG
  cannot be read in part.
- Tested on real data with 8 bit files at a plain https URL only (the example: 14 maps of 265 kB or less, three
  and four values each). The 16 bit path, the `tRNS` refusal and the fallback to `io.fetch` for a file that ranges
  cannot read were tested on files made in `test_snippet.py`. A zip member would go through the same `io` calls
  (a deflated one staged whole at open) but was never tried, so `containers` names `http` only.
- The ids are the binding's statement. The snippet checks that every stored value is mapped, not that the map
  is right: two classes given one id, or a class given 0, read without an error.
- A mask whose size differs from its image's is not cropped or resampled here; the harness refuses the pair, so
  leave it out of the binding (`ground_truth/F_42.png` of the example dataset).

## Tests

`test_snippet.py` (not loaded by the harness) runs the cases above on PNGs made in memory, and, when
`MIA_HARNESS_ALLOWED_HOSTS` includes `ftp.ebi.ac.uk`, reads `masks/F_40.png`, then `masks/F_42.png` (another
size) and `ground_truth/F_40.png` of the example dataset and compares the pixel count of every id:

```
cd harness && MIA_HARNESS_ALLOWED_HOSTS=ftp.ebi.ac.uk pixi run python -m pytest ../snippets/png-grey-value-class-ids-i1711/test_snippet.py
```
