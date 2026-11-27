# Third-party notices

## CMF tangent-frame decoding

`carbon_cmf/tangents.py` decodes the quaternion `PackedTangent` and angle-based
`PackedTangentLegacy` packings of CMF tangent frames. It was written from
observed behaviour, before Carbon's source was published, and decodes to the
same results as Carbon's codecs in `src/cmf/tangents.cpp` of CarbonEngine's
`mesh` repository (<https://github.com/carbonengine/mesh>, MIT, Fenris
Creations); no code is ported from them. The `carbon-gr2` adapter shares the
legacy angle implementation.

## meshoptimizer reference decoder

The pure-Python meshoptimizer decoder in `carbon_cmf/meshopt.py` is ported
from meshoptimizer's MIT-licensed reference decoder.

Copyright (C) 2016-2026 Arseny Kapoulkine

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in
all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
