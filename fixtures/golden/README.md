# Golden fixture contract

`golden/` is the immutable benchmark namespace. A fixture becomes usable only
after `placeholder: false`, evidence hashes and locator paths are filled, and
its answer is reviewed. A placeholder is deliberately treated as **not ready**
by `test-readiness`.

Each `expected.yaml` records source evidence, structure boxes, reaction roles,
SMILES or an allowed no-definite-structure state, stereochemical status,
conditions, module terminal statuses, and the permitted release route.  The
fixture must never contain a guessed SMILES merely to make an automated test
pass.

The first five fixtures are deliberately marked
`SYNTHETIC_REGRESSION_REFERENCE`: their evidence is a small, versioned test
description rather than a chemistry paper. They exercise fixed engineering
gates and can qualify the project for a bounded single-reaction smoke test;
they cannot qualify it for a real-paper benchmark or formal CSV release.
Future paper-derived fixtures must use `MANUALLY_ADJUDICATED` and retain the
original evidence asset plus its hash.
