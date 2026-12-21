# Third-party notices

## SolidCraft (MIT OR Apache-2.0; used under MIT)

Davinci3D's MCP design follows SolidCraft's: a small core tool set in front of a searchable
command catalog, all-or-nothing batches with expect checks, a long-call `pending` tool, and
skills served on demand. `server/src/davinci3d/catalog.py` ports the word scorer and signature
writer of `crates/mcp/src/find.rs` to Python, and its argument checks (unknown parameters with
"did you mean", quoted booleans repaired) follow the behaviour of
`crates/mcp-server/src/schema.rs`, at commit f4ccd7c71a8676958d605c7a0ac72301e99619cc of
https://github.com/tangency-labs/solidcraft.
`server/src/davinci3d/bench.py` follows the design of SolidCraft's `bench-assistant`
(`apps/solidcraft-cli/src/bench_assistant.rs`): one fresh session per prompt, scored only on the
measured geometry. Its code is new, not a port.

    MIT License

    Copyright (c) 2026 SolidCraft contributors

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

SolidCraft's name, logo and icons are under a separate brand licence and are not used here.
Davinci3D is not affiliated with SolidCraft.

## Manifold (Apache-2.0)

Interference, clearance and independent watertightness checks use the `manifold3d` Python
package (https://github.com/elalish/manifold), Apache License 2.0. Blender's MANIFOLD boolean
solver is the same library, built into Blender.

## MCP Python SDK (MIT)

https://github.com/modelcontextprotocol/python-sdk

## Blender

Blender is a trademark of the Blender Foundation. Davinci3D is not affiliated with or endorsed
by the Blender Foundation. The add-on runs inside Blender and is GPL-3.0-or-later.
