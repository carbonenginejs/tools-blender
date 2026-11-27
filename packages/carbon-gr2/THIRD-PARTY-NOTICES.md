# Third-party notices

## Granny animation-curve decompression - `src/carbon_gr2/curves.py`

**MIT.** Authored by **cppctamber**, written by hand while reading
[Norbyte/lslib](https://github.com/Norbyte/lslib) (`LSLib/Granny/Model/CurveData`), with fixes. First
written for ccpwgl2 (`src/core/reader/granny/curves`). The curve-format decoders, their D4n scale and
offset tables and the knot-scale reconstruction follow LSLib's, so LSLib's copyright and permission
notice apply:

```
The MIT License (MIT)

Copyright (c) 2015 Norbyte

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

 The GR2 adapter reuses the
shared packed tangent-frame implementation shipped by `carbon-cmf`; see that
distribution's third-party notices.
