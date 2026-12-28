# primebrick-core (python)

Python implementation of the Primebrick core wire contracts — the innermost
library every Python brick and every upper library is built on. Measured
byte-exact against the language-neutral golden vectors of
`primebrick-v3-fabric-spec`; never assumed, never approximated.

## What lives here

- **ext-json** — the extended JSON codec: bigint, Decimal, dates and binary
  travel the wire losslessly, encoded exactly as the TypeScript reference
  encodes them. Cross-language byte-exactness is the conformance contract.
- **fabric crypto** — sealing, signing and canonicalization primitives
  (ed25519 manifest verification, HTTP provenance signing, vault wire
  formats) every secured channel is built from.
- **nav tree algebra** — the recursive navigation tree operations the
  derivation layer composes.
- **shared contract types** — the small vocabulary types the upper layers
  never redefine.

## Who needs this

Brick authors almost never call this library directly — the SDK and DAL
translate declarations into wire traffic, and the codec is already involved
invisibly. You reach for it when implementing a consumer outside the brick
model — a probe, an integration script, a test harness — that must speak to
the fabric in its own codec.

## Contract

Every primitive is pinned by language-neutral golden vectors in
`primebrick-v3-fabric-spec`: the TypeScript reference extraction is the
truth, and this implementation is measured byte-for-byte against it — in
both directions.
