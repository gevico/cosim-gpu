# NOTICE

## Zephyr documentation inspiration

The documentation information architecture, the shape of the RST page templates
and the general visual direction of this site are inspired by the Zephyr Project
documentation, with thanks to the Zephyr documentation maintainers.

- Source of inspiration: https://github.com/zephyrproject-rtos/zephyr (`doc/` tree)
- Theme implementation: `docs/_static/zephyr-condensed.css` is an original,
  hand-written Apache-2.0 stylesheet. It is an independent implementation of
  the same visual design; no Zephyr CSS text, comments, selector structure or
  other copyrightable expression is copied.
- License of this repository's theme and documentation content: Apache-2.0.

This attribution is source-only. It intentionally does not appear on any
rendered page, footer or landing page.

## Project code and content

Scripts, configuration and documentation content in this directory are part of
the cosim-gpu project and follow the repository license (Apache-2.0 unless
stated otherwise).

## Imported rocjitsu device model

`resources/devices/gpu/mi455x/rocjitsu-model.yaml` derives from
`ROCm/rocm-systems`, revision `ba26a04b852519fc840a0af7ebd74e3b91ec30f2`,
`emulation/rocjitsu/configs/gfx1250_mi455x.json`. The model retains its MIT license.
PCI identity is supplied separately by the device recipe. The upstream notice
is reproduced below.

MIT License

Copyright (c) 2025-2026 Advanced Micro Devices, Inc.

Permission is hereby granted, free of charge, to any person obtaining a copy of this software and
associated documentation files (the "Software"), to deal in the Software without restriction, including
without limitation the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is furnished to do so, subject to the
following conditions:

The above copyright notice and this permission notice shall be included in all copies or substantial
portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT
LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO
EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER
IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE
USE OR OTHER DEALINGS IN THE SOFTWARE.
