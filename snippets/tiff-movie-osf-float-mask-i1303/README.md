# tiff-movie-osf-float-mask-i1303

Reads one plain multi-page TIFF of uncompressed grey pages, a movie whose pages are its frames, and presents it
as **one array with a t axis (`tyx`), every frame in it**. The file is given by its own URL, or by its path in
the storage of an OSF project, which the snippet finds through the OSF API's listing. A mask movie stored as
floats `0.0` and `1.0` is presented as `uint8` 0 and 1 (`binary: true`).

It was written for OSF component `k2d7q` (SingleCell_2D+t_HeLa, synthetic movies of single HeLa cells through
mitosis): 291 movies `images/synthetic_cell_id=<n>_stack.tif` (uint8, 90 pages of 96x96, 844,470 bytes each)
and their 291 masks `masks/annotated_cell_id=<n>_stack.tif` (float32, the values 0.0 and 1.0 only, 3,333,874
bytes each). The record has time, and no catalog snippet read both arrays: `tiff-shaped-axes-i1043` and
`tiff-pages-staged-frame-i853` read one time point per array, `tiff-timelapse-stacks-http-glob-i938` presents
the frames as z planes, `tiff-shaped-movie-i1219` reads the images as `tyx` but presents the masks as the
float32 they are stored as, which no label may be, and none of them finds a file of an OSF storage by its name.
None is superseded: each reads files this one does not.

## What it does

**The url** is one of:

- a file's own URL, e.g. `https://osf.io/download/2xrpf/`, with no `path`;
- the page of an OSF project's storage, `https://osf.io/<node>/files/osfstorage`, with `path`, the file's path
  in that storage. A binding's urls are on the record's hosts, and the page is on `osf.io`. It lists nothing
  itself (it is the OSF web app's shell), so the snippet reads the node and the storage from the url and asks
  the OSF API, `https://api.osf.io/v2/nodes/<node>/files/osfstorage/`, for the listing: a JSON:API document,
  100 entries a page, which `io.list` and a glob url cannot read. It follows the folders of `path` one listing
  at a time and reads no other folder;
- the OSF API's listing of the storage or of a folder in it, `https://api.osf.io/v2/nodes/<node>/files/osfstorage/`
  or `.../osfstorage/<folder id>/`, with `path` below that folder, for a record whose hosts include
  `api.osf.io`.

A file found through the listing is read at its storage URL (`links.upload` of its entry, `files.<region>.osf.io`),
the address that `https://osf.io/download/<id>/` redirects to; that address redirects once more, to the object
store. The job needs all of these hosts (for `k2d7q`: `osf.io`, `api.osf.io`, `files.de-1.osf.io` and
`idvyorynw6xy.compat.objectstorage.eu-frankfurt-1.oraclecloud.com`).

**One file is one array.** Each movie of a deposit is its own raw, and its mask file its own label. Movies of
different cells are never joined along t.

**The frames are the pages, in the order they have in the file** (the IFD chain): frame i is page i. Nothing
is sorted and nothing is taken from a file name. For `k2d7q`, an image file and its mask file both state
`[90, 96, 96]`, and frame i of the mask is frame i of the image: the two are written from arrays of one shape
(the paper's 96x96x90 volumes of 90 frames centred on one cell). Which mask belongs to which image is the
binding's: the same cell id `<n>` in both names.

**The number of frames** is what the file states:

- the shape of the description tifffile writes with an array, `{"shape": [90, 96, 96]}` (`[y, x]`: a movie of
  one frame). Open then costs the file's first block, which holds the first IFD, and no other IFD is read;
- for a file without such a description, the number of its pages. Open then walks the IFD chain, which for a
  file whose IFDs lie between its pages costs most of the file.

**Open** reads no pixel. **A read** returns the region it is asked for. Before the first pixel is returned,
every page's IFD is read: each must describe a page like page 0 (size, sample type, stored raw in strips of
whole rows), and the number of pages must be the stated one. No offset is computed from page 0. The rows a
read covers are byte ranges at the offsets the page's own IFD gives.

**What a read costs (`access`).** A file of up to 8 MiB, which `io` gets in one request, is taken in one
request when it is first read, and `access` is `file`. By range such a file costs its host a request for its
start, one for its IFDs (tifffile writes them behind the pixels) and one for each further part a frame lies
in, and the OSF file host refuses a client after a few requests in a row (429, with no time to wait named: 12
of the 25 requests of one smoke run while this snippet was tested, which `io` asked again). A longer file is read by range, the rows of each
read, and `access` is `chunk`. A host that gives no size or ignores Range has its file staged whole (`file`).

What the reads of the example cost (three movies and their masks, a fresh cache):

| | bytes | requests |
|---|---|---|
| the storage's page, once a job | 4,207 | HEAD, GET to `osf.io` |
| the listing of the storage and of one folder of 291 files, once a job | about 600,000 a folder | HEAD and GET for each of 1 + 3 pages, to `api.osf.io` |
| open of an image file (844,470 bytes) | 844,470: the file | HEAD, GET |
| open of a mask file (3,333,874 bytes) | 1,048,576: its first block | HEAD, GET |
| the first read of a mask file | 2,285,298: the rest of it | GET |
| any further read of either | 0 | none |

The OSF API allows a client without a token 100 requests an hour, so the listings matter more than the bytes: a
job reads each listing page once however many arrays it opens.

`voxel_size_nm` is `None`: such a file states none (tifffile's resolution tags, 1/1 with no unit, describe a
print size). Take it from the record.

## Params

Neither needs `harness describe`: `harness smoke` on a binding that names the snippet prints the snippet's
error, and the error states what the storage or the file offers.

- **`path`**: with the page of an OSF storage or an API listing as the url, the path of the movie's file below
  it, folders and name as the storage shows them: `images/synthetic_cell_id=00002_stack.tif`. Bind without it
  once and the error lists every folder of the storage with its files; where the names of a folder differ in
  one part only, all of them are given as that part's values:

  ```
  params.path is needed, the path of the movie's file below this storage, such as
  'images/synthetic_cell_id=00002_stack.tif': the bound folder has the folder(s) images/, masks/; images/ has 291
  file(s): synthetic_cell_id=<n>_stack.tif with <n> one of 00002, 00009, 00012, ...
  ```

  A path the storage does not have raises with what the folder holds where the path stops. A label takes the
  path of the mask of the same movie: for `k2d7q`, `masks/annotated_cell_id=<n>_stack.tif` for
  `images/synthetic_cell_id=<n>_stack.tif`, the record's pairing by cell id. The ids are not consecutive
  (00002, 00009, 00012, ..., 01606). `path` is not taken with a file's own url.
- **`binary`**: `true` on a mask stored as floats (or whole numbers) of the values 0 and 1 only: the array is
  `uint8` 0 and 1. A label needs it where the file is of a float type, which the harness refuses for a label
  (`dtype float32 is not an integer type`). Every value a read takes is checked, and one that is neither 0 nor
  1 raises with the frame and the values found (`0.5`, `255`, `nan`); nothing is rounded, thresholded or
  rescaled. That a mask is binary comes from the record (`encoding: binary`, `value_range: [0.0, 1.0]`).
  Without it the array has the file's own sample type, which is right for a raw.

## Example

`examples/osf-k2d7q-diffusion-synthetic-hela-single-cell-2dt.yaml` binds three of the 291 pairs (cell ids
00002, 00721 and 01606), each movie as a raw of shape `[90, 96, 96]` uint8 and its mask as a label of the same
shape, uint8 0 and 1. A frame is smaller than a crop of 256, so a crop is a whole frame.

## Limits

- Grey pages stored raw in strips of whole rows, of whole numbers of 8 to 64 bits or floats. Compressed,
  tiled or colour pages raise with what the page is: a compressed page is not read by range.
- ImageJ and OME TIFFs raise: they state their axes themselves and are another reader's. So does a shaped
  description of more than `[frames, y, x]` (`tiff-shaped-movie-i1219` names the axes of such a shape), and one
  that names the axis of its pages as something other than time (`"axes": "ZYX"`).
- The pages are presented as frames because the binding says the file is a movie, by choosing this snippet; a
  plain stack of z planes looks the same in the file and is not this snippet's.
- `binary` checks the values a read takes, not the whole file: a value other than 0 and 1 in a frame that no
  crop touches is not found.
- A storage is listed 100 entries a page, 40 pages an open at most; a folder with more files than that is
  bound by the API listing of a folder further down.
- The pairing of a mask with its image is the binding's, by the two paths; the snippet opens one file and
  cannot compare names across arrays. The harness refuses a label whose shape differs from its raw's.
