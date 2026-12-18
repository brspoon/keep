# Keep dependency archive

This branch preserves signed Alpine packages and public verification keys by SHA-256. The initial files come from the [Keep 2.30.11 source bundles](https://github.com/brspoon/keep/releases/tag/2.30.11). Each architecture manifest records the original URLs and the bundle digest.

Keep existing objects and commits reachable. Add new files only after checking the package digest, Alpine signature, architecture, metadata, and payload against the reviewed build inputs. Include the applicable notices and a new provenance manifest. Never replace existing objects or rewrite this history.

Consumers must pin the full commit and verify the bytes independently against the application source. The archive supplies no new trust roots.
