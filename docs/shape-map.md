# Shape map, version 1

A shape map tells any program which shapes are on a generated wallpaper and where.
[PRG](https://github.com/XanterProject/abstract-art-generator) writes it, [BassBlizzard](https://github.com/XanterProject/BassBlizzard) reads it to lay snow on the shapes.
This file and the sample files next to the tests are the same in both repositories. Change them together.

## Where it is

Inside the wallpaper PNG, as one private chunk `shMP` before the first `IDAT`. Programs that do not know it skip it. The upper-case fourth letter marks it "unsafe to copy": an editor that follows the PNG rules drops it when it changes the picture. The pixels of the wallpaper are not affected. If there are several such chunks, the first one counts.

## Contents

Numbers are big-endian.

| bytes | meaning |
|---|---|
| 1 | format version, `1` |
| 4 | `H`, length of the header in bytes, unsigned, at most 1048576 |
| `H` | header: a JSON object in UTF-8 |
| rest | one zlib stream that unpacks to exactly `width * height` bytes: rows from top to bottom, one byte per pixel |

Header keys:

- `width`, `height`: required integers, 1 to 16384, equal to the size of the PNG;
- `shapes`: required list, at most 255 items. Item `i`, counted from 0, describes id `i + 1`: `{"kind": "gear"}`;
- `generator`: optional text.

Readers ignore keys they do not know. New optional keys do not change the version; any other change does.

## Pixel values

`0` is background. `1` to `255` is the id of the front-most shape at that pixel of the finished picture, after every effect that moves pixels.

- Ids go from back to front: a bigger id lies in front.
- A shape covers a pixel if its own mask is at least half full there (128 of 255). The transparency of its fill does not matter.
- Shadows, glow and outlines are not shapes.
- An id may be absent (the shape is hidden) or lie in several separate places (kaleidoscope).
- With more than 255 shapes the rearmost ones share id 1, with the kind `mixed`.
- Effects that shift colour channels apart do not move the map.

Every value in the map is at most the number of items in `shapes`.

## Upper edges

A pixel with id `s > 0` is an upper edge of its shape exactly when the pixel above it has an id smaller than `s`. A bigger id above means that the shape goes on behind another one. The top row has no upper edges.

## Finding the map of a monitor on Windows

`IDesktopWallpaper`: `GetMonitorRECT` and `GetWallpaper` give the rectangle and the picture file of each monitor. Use the map only if its size equals the size of the monitor in physical pixels; the picture is then shown one to one.

## Errors

A missing or damaged map is normal: the reader behaves as if there were none and does not bother the user. That covers a missing file, a file that is not a PNG, no chunk, another version, a wrong checksum, a cut or too long stream, a bad header, a wrong size and a value above the number of shapes. A reader never unpacks more than `width * height` bytes plus one to notice excess.
If the writer cannot make the map, it saves the wallpaper without one.
