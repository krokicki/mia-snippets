# png-list-cell-colour-puncta-masks-i1295

Rendered segmentation PNGs read as ids, and the images they belong to, paired by the rows of one BioStudies
file list: one row per z plane, whatever folders the files lie in.

Written for `s-biad2260-idr-condensate-hek293t-puncta-masks` (issue #1295). Each `*_midslice_masks.png` of
S-BIAD2260 is an 8-bit RGB picture of a PunctaTools segmentation, not a label image:

- every Cellpose cell is filled with one flat colour on black. The colours come from a palette and are chosen
  file by file, so no table of colours holds for two files;
- the LoG puncta are drawn over the cells in plain white, `[255, 255, 255]`, with hard edges;
- a white scale bar (10 px thick) with the caption `10 µm` below it sits in the lower right corner. The caption
  is anti-aliased: its rim holds blends of white with the colour under it (a cell's colour or black). These are
  the only blends of a file, a few dozen colours of 1 to 5 pixels each;
- the top-left pixel of most files holds a value of its own, `[0, g, b]`, near black and of no cell.

No snippet in the catalog turned this into ids: read as colours, every blend and every punctum became an
object and the puncta were holes in their cells.

## What it reads

- **url**: exactly one, the tab-separated form of a BioStudies file list (UTF-8): a first line of column names,
  then one line per file. An annotation list names the mask in `Files` and its image in `source_image`. The
  `.json` form, a glob, a zip member or a folder raises. The list is fetched whole, once (1.05 MB here).
- **the files**: the cell of `column` is a file's path below `root`, by default the submission's `Files/` folder
  (the url of the list up to its last `/Files/`), percent-encoded by the snippet. Two kept rows that name the
  same file raise.
- **the planes**, in the list's order; `z` counts rows, it is not a depth. Two arrays that take the same list
  with the same `rows` and `drop` hold the same rows in the same order, so a mask and its image pair by the
  list's own word. `layer` says what a plane is:

  | `layer` | the file | plane |
  |---|---|---|
  | `image` | an 8-bit PNG, grey or colour | the samples as stored: `zcyx` `uint8` with the samples as `c` in file order (`zyx` for grey) |
  | `cells` | a rendered mask (RGB) | `zyx` `uint32`: 0 on black, else the id of the pixel's cell |
  | `puncta` | a rendered mask (RGB) | `zyx` `uint8`: 1 where the mask is white, the scale bar and its caption left out, else 0 |

`open_array` reads the list and the header of the first file (33 bytes by range). `read` fetches the file of
each plane it is asked for, whole, and decodes it whole (`access` is `plane`): a PNG is inflated from its start,
and an id depends on the regions before it. Every array of one size must be bound by itself: a file of another
height or width than the first raises at its plane and names both.

## How a mask becomes ids

1. **Scale bar.** Found in each file, never assumed: of the pixels that lie in an all-white window 6 px tall and
   48 px wide, the largest 4-connected region that fills its bounding box and is at least 8 times as wide as
   tall. A punctum that touches the bar is narrower than the window and stays a punctum. A mask without such a
   bar raises and names its white regions.
2. **Caption.** Looked for in the box below the bar, in the bar's columns, down to 3 times its thickness. There
   a pixel is caption when it is white or of a colour that no pixel outside the bar and the box has (a blend).
   A flat cell colour inside the box is found outside it too and stays a cell.
3. **Top-left pixel.** When its colour is neither black nor white and no other pixel of the file has it, it is
   treated as drawn over the picture, like the caption.
4. **Cells.** Every remaining colour but black and white is a cell's colour, however few pixels it has.
5. **Hidden pixels.** The puncta, the bar, the caption and that top-left pixel hide what is under them.
   `cells` gives each hidden pixel the id of the nearest pixel that is not hidden, cell or background, counted
   in steps to a 4-neighbour through hidden pixels. A punctum inside a cell is that cell, so cells have no
   holes where puncta are; one that lies across a cell's border is divided between the two sides; one on the
   background stays background. Of several equally near, the id held by more of the pixel's neighbours of the
   ring before wins, then the lower id (background first).
6. **Ids** (`same_colour`). `split`, the default: every 4-connected piece of one colour, after step 5, is an
   object with its own id, in the order of the pieces' first pixels (top row first, left to right). `merge`:
   all pixels of one colour share one id, in the order of the colours' first pixels. Ids are per plane.
7. **Puncta.** 1 where the mask is white outside the bar and the caption. No pixel is thresholded: the puncta
   have no blend pixels.

Why `split` is the default here: the renderer gives the last colour of its palette, `[17, 101, 82]`, to more
than one cell (two separate whole cells of that colour in 19 of the first 490 masks, always the lowest cells of
the picture), and `merge` would join them. The price is that a cell which the segmentation left in several
pieces (a body and slivers of 1 to 40 px along a neighbour's edge, a median of 5 extra pieces per mask over all masks) is
several objects. The pixels do not say which of the two a second piece is; `merge` is there for a source whose
colours are known to be one per cell.

## Params, and how each is chosen

None needs `harness describe`: bound without `layer` or `column`, or with a pattern that matches nothing, the
snippet's error lists the layers, or the list's columns with their cells.

- `layer`: `image` for the raw, `cells` and `puncta` for the two labels of a rendered mask.
- `column`: the column of the list whose files make the array: `source_image` for the images, `Files` for the
  masks.
- `rows`, `drop`: column -> fnmatch pattern or list of patterns. `rows` keeps the rows that match one of the
  patterns in each named column, `drop` then leaves out those that match. Used to bind each image size by
  itself and to leave out a row whose file the server does not have. The same on every array of a pair.
- `count`: the number of planes the array must have; a changed list then fails at open instead of shifting z.
- `root`: only when the list's paths are not below its submission's `Files/` folder.
- `same_colour`: `split` (default) or `merge`, see above.

## Limits

- The label is what the picture shows. A punctum hides the cell border under it, so a border under a punctum
  is placed halfway; puncta inside the caption's box (91 x 30 px or 154 x 30 px here) cannot be told from the
  caption and are not read; two cells of one colour that touch are one object.
- A cell whose colour is exactly white, or a file with another kind of drawing over it (a legend, a second
  bar), is not handled: the first reads as puncta, the second as cells or puncta.
- `image` returns the PNG as stored. The signal PNGs of S-BIAD2260 are renderings too and carry the same scale
  bar and caption in their pixels; this snippet does not remove them from an image.
- `voxel_size_nm` is `None`: a PNG states none. The drawn bar is a statement of scale that a person can use
  (its width in pixels for the caption's 10 µm), but the snippet does not read a caption.
- 8-bit PNGs only; a palette PNG or a 16-bit one raises. One list per array.
- Every request that fails in transit (a timeout, a cut connection, a proxy's 502, a 5xx or 429) is tried again,
  8 times over more than three minutes; one that still fails raises an error that names its url.
