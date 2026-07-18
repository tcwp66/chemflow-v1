# Golden fixture contract

`golden/` is the immutable, manually adjudicated benchmark namespace.  A
fixture becomes usable only after `placeholder: false`, evidence hashes and
locator paths are filled, and its answer is independently reviewed.  A
placeholder is deliberately treated as **not ready** by `test-readiness`.

Each `expected.yaml` records source evidence, structure boxes, reaction roles,
SMILES or an allowed no-definite-structure state, stereochemical status,
conditions, module terminal statuses, and the permitted release route.  The
fixture must never contain a guessed SMILES merely to make an automated test
pass.
