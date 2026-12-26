# Third-party components

This release bundles a portable offline runtime. It does not alter the upstream
components. Their own license texts and package metadata are included under
`runtime/` (for example `runtime/python/LICENSE.txt`, `runtime/pydeps/*/LICENSE*`,
and `*.dist-info`). If a license field is only an SPDX identifier, the full license
templates below cover the common licenses.

| Component | Version | License / notice |
|---|---:|---|
| Python | 3.12 portable | Python Software Foundation License — `runtime/python/LICENSE.txt` |
| MaaFramework (maafw Python package) | 5.13.0 / 6.1.0-rc.1 metadata bundled upstream | MIT License — https://github.com/MaaXYZ/MaaFramework |
| MaaAgentBinary | 1.0.1 | upstream MIT notices in its package metadata |
| RapidOCR ONNX Runtime | 1.4.4 | Apache License 2.0 |
| ONNX Runtime | 1.32.0 | MIT License — `runtime/pydeps/onnxruntime/LICENSE` |
| OpenCV Python | 5.1.0.95 | Apache License 2.0 — `runtime/pydeps/cv2/LICENSE.txt` and `LICENSE-3RD-PARTY.txt` |
| NumPy | 2.5.x | BSD-3-Clause and component notices in dist-info |
| Pillow | 13.0.0 | MIT-CMU — `runtime/pydeps/pillow-13.0.0.dist-info/licenses/LICENSE` |
| protobuf | 7.37.1 | BSD-3-Clause — `runtime/pydeps/protobuf-7.37.1.dist-info/LICENSE` |
| flatbuffers | 26.12.11 | Apache License 2.0 — dist-info licenses |
| Shapely | 2.2.0 | BSD-3-Clause — license and GEOS notices in dist-info |
| pyclipper | 1.4.0 | MIT License — dist-info license |
| PyYAML | 6.0.5 | MIT License — dist-info license |
| colorama | 0.4.6 | BSD-3-Clause — dist-info license |
| packaging | 26.4 | Apache-2.0 or BSD-2-Clause — dist-info licenses |
| tqdm | 4.70.2 | MPL-2.0 and MIT — dist-info licenses |
| json-with-comments / StrEnum | 1.3.0 / 0.4.15, 0.5.0 | MIT / MIT — package metadata |

Third-party packages are included solely as runtime dependencies. Their authors
do not endorse this program. All trademarks and game assets belong to their
respective owners; this project includes no game files.

## Common license texts

### MIT

Permission is hereby granted, free of charge, to any person obtaining a copy of
this software and associated documentation files (the "Software"), to deal in
the Software without restriction, including without limitation the rights to
use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of
the Software, and to permit persons to whom the Software is furnished to do so,
subject to inclusion of the copyright and permission notice. THE SOFTWARE IS
PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED.

### Apache License 2.0

Licensed under the Apache License, Version 2.0 (the "License"); you may not use
this component except in compliance with the License. A copy is available at
https://www.apache.org/licenses/LICENSE-2.0. Unless required by law or agreed to
in writing, software is distributed on an "AS IS" BASIS, WITHOUT WARRANTIES OR
CONDITIONS OF ANY KIND.

### BSD 3-Clause

Redistribution and use in source and binary forms, with or without modification,
are permitted provided that the copyright notice, this list of conditions, and
the disclaimer are retained; neither the name of the copyright holder nor names
of contributors may be used to endorse derived products without permission.
THE SOFTWARE IS PROVIDED "AS IS" WITHOUT WARRANTY OF ANY KIND.
