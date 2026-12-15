# Fusion replay fixtures

Recorded on 14 December 2026 with Fusion 2707.1.23 and a millimetre grid. Tests run offline. They need neither Fusion nor a local exports directory.

- `schematic-pages.json` and `board-pages.json` contain actual electronics read responses for the open temp design. Each entity maps requested offsets to responses, including terminal empty pages. The original limit was 1,000. Repeated identical requests share an entry. These are entity reads, not HTTP transcripts.
- The four `temp_*-thomson-export-*.json` files come from the independently saved Python capture of the same design. They preserve component, pin, geometry, layer and DRC relationships. Comparisons omit volatile capture fields. Additional tests change copies in memory for cases the design lacks, such as mirrored parts.
- The issue 26 schematic-only file is an actual empty design export from 5 December. The legacy fields are a projection of the 11 July Comet exports for comparison with the ULP-era format. Only shared net flags and reference-to-package mappings are compared across revisions. No test runs a ULP inside Fusion.

Local paths, user names, cloud identifiers and library metadata have been removed or replaced. Free text, links, prices and author attributes use placeholders. Some unconsumed fields such as wire editor metadata are omitted. Object IDs remain consistent within each capture.

When updating, record both editors of the same design, retain the page boundaries and units, and sanitize both input and output consistently. Verify key facts independently, including U1 VSS on GND, the U1 pin 9 to C3 pin 1 distance of 2.27 mm, the 1/2/303/304 copper order and two waived DRC errors. Do not regenerate expected results from the test replay itself.

The export-1.1 fields from the Nov2026 merge (components' `populate`, `locked` and `not_populated_because`, signals' `airwire_count` and `fusion_total_length_mm`, and the net-class `clearance_mm`, now read from Fusion) were added to the two expected export files on 14 December 2026. Their values come from a separate live capture of temp on Fusion 2707.1.23, not from the replay. The replay produced the same values for every field.

Every signal's `trace_segments` (layer, end points, width, length) were added to the expected board export on 14 December 2026. Their values come from a live capture of temp, which matched Fusion's raw wire rows net by net. The replay gives the same values.

The descriptions of U2 and J1 changed on 15 December 2026, when a part's `DESCRIPTION` attribute began to win over the library headline (issue #44). Their values come from a live capture of temp.
