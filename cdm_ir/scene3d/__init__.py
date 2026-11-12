"""Runtime 3D assembly (``docs/scene3d-assembly.md``): component cards from the runtime extractors,
placed in the skeleton's unified frame and vertical system, joined by code rules, written as a
3D_Shower scene package for ``view.render.scene``.

- ``cards``: card fields and checks; ``registry``: per-family sources (``sources/<family>.py``,
  ``cards(ctx) -> list[dict]``; ``beams`` optional);
- ``context``: what a source gets (``AssemblyContext``, ``VerticalSystem``);
- ``junctions``: construction rules v1; ``scene``: cards → scene objects and package;
- ``assemble``: one run; ``service``: input-hash cache and background builds.
"""
