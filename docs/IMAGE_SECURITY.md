# Image security

## December 31, 2026 follow-up

The runtime uses [urllib3 2.8.1](https://github.com/urllib3/urllib3/security/advisories/GHSA-8qhf-47q9-4g2j)
for bounded gzip decoding. The stricter HTTP framing checks still apply.
The SQLite update covers full-text search, shadow tables, query handling
and WAL recovery. It leaves the Unicode tokenizer and existing indexes alone.

The [OpenSSL patch set](../scripts/openssl_security_patches.json) includes
all four [December 29 fixes](https://openssl-library.org/news/secadv/20261229.txt)
for the 3.5 branch, plus callback lifetime and sorting fixes. The test provider
reports 3.5.10, so the CCM test requires the corrected behavior starting at
that version for this build. No change to the reported version is needed.

[Expat](../scripts/expat_security_patches.json) includes UTF-8, attribute,
entity and subparser corrections. The [Python socket build](python-socket-build.json)
includes descriptor lifetime, receive length and Unix address fixes.
The [cookie jar update](https://github.com/python/cpython/commit/5df0979d383175a3fdf0d17167e87937a6d29f70)
lets a matching expiration clear a host cookie while preserving domain checks.
Python 3.14.11 already includes the earlier domain policy correction.

The [CPython diagnostic callback fix](https://github.com/python/cpython/commit/8a9ed7cab4e81a67ce0dac2ff20761539a4447ae)
is pending in the vendor interpreter. Keep does not enable TLS message
tracing. Native validation checks that the default client context has no
message callback. Revisit this before enabling tracing or changing Python.

These changes do not extend any scanner deadline or approve new matches.

## December 30, 2026 review

The [2.40.2 evidence](https://github.com/brspoon/keep/releases/tag/2.40.2)
supports the same nine Python, five SQLite and two musl findings on amd64
and arm64 through January 13, 2027 UTC inclusive. The [current policy](image-exceptions.json)
defines the exact package, evidence and removal conditions for each finding.
Earlier release dates below are historical. Reviews do not renew automatically.

## December OpenSSL backports

Keep installs the signed Docker 3.5.10-r2 packages and rebuilds their
OpenSSL payloads with the [certificate verification fix](https://github.com/openssl/openssl/commit/7b8b76968ed09e0d9b9e4a920f269c4b639953f9)
and [DTLS fix](https://github.com/openssl/openssl/commit/efa1372d949a1ceb61063aa4cd9fb89caeca1257)
from the 3.5 branch. Each native build runs the upstream test suite and
checks the vendor and replacement files against the [build lock](openssl-build.json).

Grype still sees the original package versions. Through January 13, 2027
UTC inclusive, the CVE-2026-120664 review covers only the recorded matches
on openssl, libssl3 and libcrypto3 with the verified replacement. Changes in
fix metadata require review. CVE-2026-95690 has no exception. Recheck the
[advisory](https://openssl-library.org/news/secadv/20261222.txt) and both
vendor packages before retiring these patches.

## Alpine 3.24 musl update

The runtime and build headers use the signed `1.2.6-r5` packages for amd64
and arm64. The [Alpine recipe](https://github.com/alpinelinux/aports/blob/440576dfec0247bbf8648a7403ee55780f5d821d/main/musl/APKBUILD)
includes the fix for `OVE-20261229-0001` and both patches for
`CVE-2026-107891`. The [stable security database](https://secdb.alpinelinux.org/v3.24/main.json)
records `1.2.6-r5` for the new advisory. The [edge database](https://secdb.alpinelinux.org/edge/main.json)
records `1.2.6-r9` for that branch.

[Native qualification](https://github.com/brspoon/keep/actions/runs/52658644806)
verified the loaded libraries on both architectures. Scout 1.30.0 reported
High for the regex advisory with a fixed version of r6 and Unspecified for
the netlink advisory with r9. Both thresholds match edge. The original regex
patch, its follow-up and the netlink patch have identical checksums in the
two recipes. See [Scout issue 248](https://github.com/docker/scout-cli/issues/248).

The r3 exception is retired. Through January 13, 2027 UTC, only these two exact
Scout matches on signed Alpine 3.24 musl r5 can pass. Each requires the original
architecture-qualified package URL, severity, range and fixed version. Keep
the full reports and the unfiltered Docker Hub counts. Changed findings need
a new review. An older package cannot use either review.

## SQLite backports

Keep applies 143 upstream changes to the official SQLite 3.55.0
amalgamation. The [patch manifest](../scripts/sqlite_security_patches.json)
records each Git and Fossil revision and the exact source edits, including
the follow-up for CVE-2026-154740. The [build lock](sqlite-build.json)
pins the patched source and separate amd64 and arm64 library hashes.
The original Alpine package signature covers the input package only.

The first five changes address the five reviewed scanner findings. The next
11 protect against invalid position lists, out-of-order terms, truncated
document sizes and stale cursors. They also guard against recursive content
tables and nested index writes, validate schema-derived queries and pass
typed table pointers to the vocabulary module. This includes the
[cursor follow-up](https://github.com/sqlite/sqlite/commit/ba0c2b9d4a8f3a74f72b5b6ba05bfc3b711740ed)
to an earlier backport. An empty `advisories` list identifies a source fix
that grants no scanner exception.

The next 91 changes cover SQLite core and the other bundled modules.
The [Unix file lock fix](https://github.com/sqlite/sqlite/commit/cb28ed859db05209b0edaaa90fae808b525c1feb)
matters when the web threads and worker share a database. Closing one
connection could release another connection's lock. The changes also
address sorting, B-tree updates, journal recovery, schema changes,
auto-vacuum, text conversion, JSON, FTS3/4, R-Tree, Geopoly and Session.
The manifest records the runtime edits only. It omits upstream test
programs, new public APIs and unrelated feature work.

The next eight fixes cover stale cache entries when leaving WAL mode,
damaged FTS5 token data, FTS5 compiler compatibility, aggregate filters,
column lookup and IN queries with joins, collations or compound selects.
They add no scanner exceptions.

The last 28 changes include [FTS5 token handling](https://github.com/sqlite/sqlite/commit/50213e0d8dda34b37a3b9597b7b56b5e356756b3),
FTS3 snippet and recursion fixes, shadow table protections, foreign key
and query corrections, and [WAL recovery](https://github.com/sqlite/sqlite/commit/d30fb6519c578b377b473c1430ab1aa448e1b826).
Keep does not enable full-text indexes or require WAL mode. These paths
are included in the library and covered by the same source checks.

The signed [Alpine 3.55.0-r1 packages](https://github.com/alpinelinux/aports/commit/e36b4644865da1757126fdcbaed294cf9bc1b747)
include patches for CVE-2026-154739 and CVE-2026-154740. Keep builds its
replacement library from the original upstream archive, so both fixes
and the follow-up still belong in the patch manifest. Both vendor patches
are retained with the matching Alpine recipe.

Both native Grype scans cleared CVE-2026-154739 and CVE-2026-154740 on
January 1, 2027. The patches remain in the build. A new match for either
issue will block publication until it is reviewed.

The remaining SQLite [review](image-exceptions.json) covers CVE-2026-152923,
CVE-2026-154741 and CVE-2026-154742 for `sqlite-libs` 3.55.0-r1. It expires at the end of
January 13, 2027 UTC. It requires exact per-platform r1 matches,
the corresponding commits, image identity and qualified replacement
library. Native checks verify the loaded library and exercise FTS5 prefix
and phrase searches, vocabulary counts across rollback, ranking after
an index merge and index integrity. They also check file locks from an
independent process, wide sorts, auto-vacuum and database reopening,
FTS3/4, R-Tree and JSON. Scanner reports remain unmodified.

Before renewal or a build, review the full SQLite history since the
pinned release, including core code and all shipped extensions. Record
the upstream revision, compare changes against the manifest and check
prerequisites, follow-ups and fixes without advisory IDs. Distinguish
ordinary app and recovery paths from features that are only compiled in.
Report outstanding fixes and their applicability before requesting a build.
Check the live Alpine stable and edge security databases, aports recipe
and both signed packages before a native build. An index can lag the
published packages. Reassess any change in fix metadata or package identity.
Remove the patches once the chosen source includes all fixes, then
requalify both architectures and retire the reviews as the scans clear.

## Keep 2.31.3

Keep backports [CPython’s response framing fix](https://github.com/python/cpython/commit/03cc8bb1ea4d62d069124cebba437e2c7145021c)
for CVE-2026-147483. Both native builds check the loaded parser hash and
exercise conflicting and identical Content-Length fields, comma-separated
values, chunked responses and the decimal conversion limit.

The Grype review covers only the Medium APK finding for `python-3.14`
`3.14.11-r0` through December 23, 2026 UTC. Retire it when both native
scans clear the finding. Scout and hosted analysis requirements still apply.

## Keep 2.30.11

The [2.30.11 release](https://github.com/brspoon/keep/releases/tag/2.30.11)
includes the original security reports for Linux amd64 and arm64 and the
Docker Hub review. Both [native builds](https://github.com/brspoon/keep/actions/runs/49650409448)
passed. On each architecture, Grype reported seven findings reviewed as fixed
and two reviewed as not affected. Scout and Docker Hub each reported one High
finding, `CVE-2026-107891`. Alpine 3.24 includes the fix in musl `1.2.6-r3`.
Scout applied the `1.2.6-r6` threshold from Alpine edge.

The [review policy](image-exceptions.json) for this release contains ten
time-limited reviews through **December 23, 2026 UTC inclusive**. These cover
four Grype exceptions, four Grype backport reviews, one Grype component review
and the Scout musl exception. Each requires an exact match and supporting
evidence. Unmatched findings block publication. See
[exception review deadlines](#exception-review-deadlines) for renewal rules.
Earlier reviews below describe the packages and decisions at the time.

### Runtime and verification

Keep runs as UID 10001 on a digest-pinned Docker Hardened Python base. The
runtime uses Docker's signed Python `3.14.11-r0`, OpenSSL `3.5.10-r2` and CA
bundle `20261020-r0`, along with Alpine musl `1.2.6-r5` and zlib `1.4-r0`.
The Expat and SQLite builds use signed Alpine inputs `2.11.0-r0` and
`3.55.0-r1`. The build verifies packages offline and removes installation tools.

Python 3.14.11 already rejects embedded null bytes in `getaddrinfo`
(`CVE-2026-116566`). Keep rebuilds the compiled `_socket` extension from
the pinned 3.14.11 source. The [socket patch record](../scripts/python_socket_patches.json)
has identical input and output hashes and no patch hunks. The
[build record](python-socket-build.json) pins the original and rebuilt
extensions, configuration headers and compiler identities. Native probes
check the loaded extension and exercise both `_socket.getaddrinfo` and
`socket.getaddrinfo` with invalid and valid inputs.

Every architecture job verifies signed vendor provenance, runs checksum-pinned
Docker Scout `1.30.0` and an unsuppressed Grype scan, and executes all ten runtime
regression probes.
The HTTP framing group exercises both loaded `http.client` and the actual
Requests/urllib3 response path. Python's upstream correction `2eb2af8` and
whitespace follow-up `9f52b44` are replayed against the signed Python inputs;
urllib3 2.8.1 includes upstream `5feb993` for streaming chunk lengths and
the gzip decompression fix for [CVE-2026-141413](https://github.com/urllib3/urllib3/security/advisories/GHSA-8qhf-47q9-4g2j).
The runtime check reads a compressed response through Requests. Source
correction `keep-http-framing-bounds-v1` separately restricts padding to HTTP
whitespace and preserves unknown-length fallback when Python's decimal
conversion limit is reached; that limit is not disabled or increased. Source
hashes in `scripts/http_framing_sources.json` bind the loaded modules to those
reviewed corrections. Matching-source packaging replays the urllib3 patch from
its locked original source archive and retains the patched module and MIT
notices. These runtime changes do not patch the separate CI host interpreter.
The new group checks malformed numeric framing, connection closure, valid
length padding, chunk extensions, ordinary body reads and truncation. It adds
no new scanner scope.

Source hashes, base identity, complete scans, successful probes and the deadline
of each exception used by a finding are enforced by scripts/review_image.py.
Full JSON report contents are printed in the workflow logs under each
architecture's security-evidence groups. After all applicable gates pass, the
original report bytes are saved with the tested image in an unpublished
main-validation draft. A small immutable Actions index binds those reports to
their producing run and attempt, independently of log retention. A failed
main security run supplies log-derived findings, without a retained promotion archive;
reformatted log contents do not prove original report byte identity. Large
evidence and source archives stay out of Actions artifact storage.
The checksum-verified Scout executable also captures
the final image's complete SPDX SBOM as `candidate-sbom-<architecture>.json`.
The existing evidence reporter retains it alongside scans. License inventory
review remains a separate release gate; an SBOM or a zero-CVE report alone does
not establish redistribution compliance or image-layer privacy.
Native jobs also inventory installed license texts and package build metadata,
and inspect every exported layer (including overwritten/deleted files) against
its config diff ID. Known credential/private-file findings block the job; exact
reviewed synthetic examples remain visible in its evidence. See
[source distribution](SOURCE_DISTRIBUTION.md) for matching-source delivery
requirements. Layer heuristics do not certify arbitrary
secrets absent. Build-generated dependency bytecode is omitted; runtime source
and notices remain, with bytecode writes already disabled by the runtime environment.

The base contains OpenSSL `3.5.9-r0` and Expat `2.8.5-r0`. Native checks
verify the loaded OpenSSL and Expat libraries by path and hash and exercise
TLS and XML parsing. The Expat runtime hash must match Keep's reviewed build.
Neither package has a current exception.

Native jobs acquire corresponding package sources and original signature
evidence, verify the actual runtime package identities, and package versioned
source/notice archives with SHA-256 manifests before transferring an image.
The original Expat, Python, zlib, musl and CA certificate layers, runtime security patches and statically embedded wheel
libraries are included. Full OS and supplemental notices are also copied into
the image. See [source distribution](SOURCE_DISTRIBUTION.md) for matching
source downloads, verification, and retention requirements.

Tested main images remain in unpublished candidate storage until approved manual
publication restores them. Publication verifies successful original native jobs,
image configurations, retained evidence hashes and the original reports against
the current review policy and any needed exception deadlines, without rebuilding
or rerunning scanners. Archive revalidation uses `--check-only`. Aggregation and
final publication read and verify the original report bytes again, then reassess
the verified reports immediately before each native image or manifest push.
This applies the current deadlines even when publication queues or crosses a UTC
date boundary. The original evidence bytes, including the review result, remain
unchanged.

Approved images then pass through temporary run-and-attempt-specific registry tags;
the publication job receives immutable digests, validates source/runtime identity,
and retains them for a separate stable-promotion run. Before publishing release
tags, a maintainer must inspect Docker Hub's completed stored analysis for both
exact native digests and record truthful counts and every approved false positive.
Any unapproved finding blocks; the certifi Critical finding must be absent.
A CLI scan is not proof that Hub's stored analysis has completed. Missing,
pending, unapproved, stale or wrong-digest review records block stable promotion. After publication,
CI attempts to remove only its temporary tags, not their shared image manifests. If the CI
token lacks delete permission, it emits an explicit cleanup warning. A maintainer
can remove those exact tags with a separate deletion-capable credential after
verifying their digests and references. Never broaden the CI token merely for tag cleanup.
A passing gate is not a guarantee of no undiscovered
vulnerabilities.

For a release, review the successful native workflow for its exact source revision
and image digests. The exception policy, patch inputs and regression checks are
tracked in this repository; results for an older image do not validate a newer
candidate.

## Earlier Python reviews

[Keep 2.30.10](https://github.com/brspoon/keep/releases/tag/2.30.10)
introduced Python `3.14.11-r0` and retired the cookie handling and hashing
exceptions for `CVE-2026-124249` and `CVE-2026-119170`. A recurrence blocks
release. Native checks still verify the signed `_hashlib` extension, its
loaded path and hash, OpenSSL property handling, SHA-256, MD5, HMAC and PBKDF2.
[Both native builds](https://github.com/brspoon/keep/actions/runs/49460947764)
passed. Docker Hub reported only the reviewed musl finding on each architecture.

### Python 3.14.10-r1 review through November 18, 2026

The exact vendor Python 3.14.10-r1 `_hashlib` extension already enforces the
OpenSSL property boundary described by CVE-2026-119170. Native review run
43310515856 verified all 12 constructor, generic, alias, public and cache-order
cases on amd64 and arm64. The scanner's version-only match remains visible.
Release qualification now also binds this module to its signed APK payload,
checks its ordinary loaded path and hash, repeats the isolated native property
checks, and verifies ordinary SHA-256, MD5, HMAC and PBKDF2 behavior. Only this
exact High finding may pass through November 18 UTC inclusive with that proof;
no other existing scope or deadline changes. No replacement extension or FIPS
certification is claimed.

## Expat 2.10.0 maintenance (November 2)

The replacement uses the complete official [Expat 2.10.0 release](https://github.com/libexpat/libexpat/releases/tag/R_2_10_0).
It includes the earlier entity-expansion, parser-reset and literal-markup fixes,
plus CVE-2026-117610 (initial empty external-parser feed) and CVE-2026-118370
(attribute counter overflow). The Keep-local literal correction is retired in
favor of upstream handling. Signed Alpine 2.10.0-r0 input records remain separate
from the rebuilt 2.10.0 runtime library; no APK version or signature is relabeled.

The runtime gate preserves all earlier controls and adds the 36 adjacent literal
cases in UTF-8/UTF-16 with whole and seven-byte feeds, empty external-parser
feeds followed by processing instructions, ordinary/defaulted/namespaced
attributes, duplicate/unbound-prefix rejection and bounded repeated sections.
All probes retain fixed input and time bounds. The attribute cases exercise
compatibility paths, not the billion-attribute overflow itself: exact release
source hashes and reviewed `size_t` counters/`INT_MAX` narrowing checks provide
the overflow-fix evidence without unbounded memory allocation. Keep's bounded
XML responses and lack of an external-entity callback reduce app exposure but
do not justify shipping the older parser source.

Expat has no scanner exception. This update does not retire the Python or musl
exceptions or change their November 11 deadline. The complete matching-source,
license, provenance, native and unfiltered hosted-analysis gates still apply.

## Python, Expat and certificate maintenance (October 23)

The candidate adds CPython's complete [tarfile destination-boundary correction](https://github.com/python/cpython/commit/0901ad4ffb22605f12b705d1c1197f0a01f0ba0b)
for `CVE-2026-114583` to the existing exact source patch sequence. Both `tar`
and `data` filters must reject destination aliases outside the extraction root;
ordinary replacement of a safe link remains supported. The earlier hardlink,
fallback-filter, cleanup and descriptor-bound permission-reset protections remain.
These cases run within the existing nine loaded-runtime security probes.

Expat's [entity accounting correction](https://github.com/libexpat/libexpat/commit/c30145b28632b31f805d57f9838ba36b8db99367)
(`CVE-2026-115506`) and [parser-reset correction](https://github.com/libexpat/libexpat/commit/d8f31e647a4d1eda088e89354f4769b0dad303d3)
(`CVE-2026-113351`) are merged upstream. The reviewed signed packages predate
them. `docs/expat-build.json` therefore identifies a separate Keep build of the
exact Expat 2.9.0 release, the complete corrections and their two required type
prerequisites, followed by Keep's local literal-markup accounting correction.
The patch manifest records this correction as
`keep-expat-literal-markup-accounting-v1` with `source_kind: keep-local` and
`commit: null`; the upstream commits retain their separate identities. The full
local hunks and input/output hashes are replayed with the matching sources and
complete MIT notice. The build runs the upstream regression suite, preserves the
vendor ABI and compiler hardening, and checks architecture-specific compiler
and resulting library hashes. It replaces the canonical library behind the
existing SONAME; no loader override or package-version relabeling is used.
Alpine's signature authenticates the original package, not this replacement.
The [October 19 DHI 2.9.0-r1 recipe](https://github.com/docker-hardened-images/catalog/blob/23c35f5bf25a68e572707c62a33bcbce6a36b99a/package/apk/main/expat/alpine-3.24/2.yaml)
still selects the original release and Alpine recipe without these corrections;
its revision number alone does not establish a replacement fix.
The compiler uses isolated, verified Alpine `fortify-headers 3.0.1-r2` headers;
they are a build input, without an APK transaction or package-database change.
Both signed header payloads must match the complete source plus Alpine patch.
The build also needs matching signed DHI `g++` and `libstdc++-dev` inputs and
Alpine's Make and Bash tools for the unchanged upstream test suite. These are
installed offline in the build stage, with complete payload, dependency and
source/license checks. They are absent from the final runtime. The existing
compiler and runtime package cohort must remain unchanged by their installation.
The source gate also requires the development image's own original signed
SLSA proof for the pinned index and native child. Runtime-base provenance or a
compiler-driver hash alone cannot establish the compiler image's origin.

Preparatory builds only collect native output identities. Their manifests are
explicitly unqualified and cannot pass installation, source delivery or release
checks. Both native hashes must be reviewed and pinned before a normal build
can qualify. A fresh build must reproduce them. The dependency report binds the
actual mapped replacement to the lock and exact source replay, then runs bounded
entity-accounting and reset probes alongside ordinary XML, CDATA, comment and
processing-instruction controls. Retained
report revalidation requires the same proof without changing original bytes.

Certifi `2026.10.23` removes emSign C1 and C3 as well as G3; G1 remains. Its
118-root inventory now matches the reviewed system bundle. Certificate checks
require the exact source/wheel, full notices, both bundle hashes, effective
Requests and SMTP trust, and the hashed CA directory. Earlier 120-root certifi
receipts below describe the October 22 image only.

These source changes do not add scanner exceptions or renew existing approvals.
New unmatched Python or Expat findings still block even when source-level fixes
are present. Complete unsuppressed scans, source/license replay, all runtime and
functional checks on native amd64 and arm64 remain required. This candidate is
not a published or deployed security baseline.

The [native preparatory build](https://github.com/brspoon/keep/actions/runs/40009916008)
passed the upstream test suite, exact ABI, compiler hardening and signed build-input
checks on both architectures. It does not qualify the candidate. A separate
default-limit compatibility check found that the entity-accounting correction
rejects a valid 19,536-byte document whose CDATA output is only 3,072 bytes;
unpatched 2.9.0 accepts the same bytes. The preflight incorrectly counts literal
entity-reference text inside CDATA as expanded content. The runtime checks now
require this valid input to pass without changing parser limits. Native output
pins were left unset until review of the local correction and fresh native
preparation. Complete image qualification remains required. Do not drop the security
fix, loosen the amplification limits or treat a passing upstream test suite as
proof that this compatibility case passes.
The [native compatibility run](https://github.com/brspoon/keep/actions/runs/40011470324)
reproduced the same error 43 with zero output on amd64 and arm64. Both rebuilt
libraries were byte-identical to the earlier preparatory outputs, and both
upstream test suites passed again. Complete final-image qualification, scans and
source-distribution acceptance remain outstanding; preparation is not a release
approval.

The local correction makes the entity-size preflight use Expat's existing
tokenizers to account for literal CDATA, comments and processing instructions in
general-entity replacement text. Attribute references still use the reference
scanner, and parameter entities retain the DTD rules. This is a candidate
compatibility correction, not a merged upstream fix or a qualified replacement.
Its changed source identity invalidates the earlier preparatory output hashes;
fresh native builds, security and compatibility checks, and source/license
replay are required before either architecture can qualify.

The [corrected native preparation](https://github.com/brspoon/keep/actions/runs/40016910663)
at `e60589c295b661ac508c78c2fa26be1041a11de0` passed both upstream test suites
and all ten security/compatibility probe groups on amd64 and arm64. The original
outputs were independently checked for source replay, signed compiler-image
provenance, all 83 ABI exports and effective hardening before both library and
compiler hashes were pinned. The final images must reproduce those outputs and
pass the remaining application, scanner and source-delivery gates.

## Certificate trust and build-tool candidate (October 21)

The [certifi advisory](https://github.com/certifi/python-certifi/security/advisories/GHSA-6q48-6c7w-9gw2)
requires removing the compromised emSign trust path. This candidate pins certifi
`2026.10.19`, following the [Python Security announcement](https://discuss.python.org/t/information-for-python-users-regarding-emudhra-emsign-ca-certificate-security-incident/109576)
that recommends this release over `2026.10.18` to preserve unaffected roots and
requires pip `26.2.2` or newer. Updating the system CA store alone does not fix
older pip's vendored trust store.

Package inspection verifies the DHI-signed `ca-certificates-bundle 20261020-r0`
APK, its pinned key, metadata and payload hash for amd64 and arm64. The same
noarch APK bytes serve both platforms. The [pinned DHI recipe](https://github.com/docker-hardened-images/catalog/blob/6428625d5032aaa4bc4c05dfde7f49c1268424ce/package/apk/main/ca-certificates/alpine-3.24/20251003.yaml)
records the matching Alpine source. The development image upgrades the matching
`ca-certificates` management package and bundle together, with normal vendor
triggers enabled. Updating the bundle alone lets the older generator restore
stale roots. The runtime receives only the prebuilt bundle, without adding CA
management tools. The base image digests, Python package cohort,
cleanup backport and Keep permission guard remain unchanged.

Keep's default HTTPS Requests connections use certifi's bundle; SMTP SSL and
STARTTLS use `ssl.create_default_context()` and the system CA store. Certifi's
120-root bundle removes emSign ECC Root CA - G3 while retaining G1, C1 and C3.
The vendor system bundle has 118 roots: it also follows Mozilla NSS's separate
[C1/C3 removal](https://github.com/mozilla/nss/commit/15734105a44679969114534ac5ceaf08e9630dd3),
alongside the [G3 removal](https://github.com/mozilla/nss/commit/0a2b0c75fa036930d98331b721c0780693a3e17a),
and retains G1. Those extra vendor policy removals can affect certificates
chaining through C1/C3; they are distinct from certifi's compatibility choice.

The build verifies the installed CA generator, configuration, individual roots,
hashed certificate directory and effective trust after the transaction; a
trigger that hides its own failure cannot pass these checks. It refreshes its
system bundle before bootstrapping pip. It creates the
application environment with `--without-pip`, downloads the fixed pip `26.2.2`
wheel with normal HTTPS verification, checks its pinned SHA-256, and runs that
wheel to install itself offline. Only the fixed pip then downloads application
dependencies. Pip is removed before the environment enters the final runtime;
the bootstrap wheel is a build input. Older ensurepip bytes in immutable base
layers retain their existing source and notice coverage.

The native dependency report now requires retained certificate trust evidence:
exact certifi and system bundle hashes and root inventories, the signed CA
installation/source manifest binding, the active Requests and SMTP trust stores,
the OpenSSL certificate directory, and successful local handshakes with hostname
and untrusted-certificate rejection. Missing or modified proof blocks acceptance.
The pinned DHI base's exact `SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt`
setting is recorded and accepted because it names the verified default bundle.
Other CA file values, directory overrides and Requests/Curl overrides block
qualification and retained-evidence revalidation.
Archive readback and final promotion revalidate this evidence against the current
source map without changing the original report bytes.

The [native review](https://github.com/brspoon/keep/actions/runs/39719304568)
passed application, installation, recovery, all nine security regressions,
dependency/certificate trust checks, signed source acquisition and notice
preparation on amd64 and arm64. Both reports contain the exact 120-root certifi
and 118-root system inventories and successful TLS controls. The reviewed notice
union retains all 124 original text files unchanged and adds the new CA source
attributions. Rebuilt source archives must also pass their full member and
installed-notice checks before release.

Overall image security acceptance remains blocked by the separate musl finding
below. No new exception or deadline extension is introduced: the existing two
exact Python scopes and November 1, 2026 UTC inclusive deadline remain unchanged.

### October 21 musl release hold

The original complete Scout reports identify `CVE-2026-107891` against the pinned
base's musl `1.2.6-r2`. The [maintainer advisory](https://www.openwall.com/lists/musl/2026/10/21/1)
describes integer overflows in libc's regular-expression compiler; this finding
does not come from the CA update. The bounded source assessment does not establish
application-level exploitability, and that uncertainty does not waive the gate.

[Alpine 3.24 security data](https://secdb.alpinelinux.org/v3.24/main.json) records
the fix at `1.2.6-r3`; [edge data](https://secdb.alpinelinux.org/edge/main.json)
records it at `1.2.6-r6`. Scout's reports name Alpine 3.24 but use the edge
threshold. Correcting that threshold alone would still leave the installed r2
package affected. The musl candidate installs Alpine's exact signed `1.2.6-r3`
package in the runtime. Its build stage upgrades libc and the exactly coupled
`musl-dev` package together before creating the application environment; neither
the development package nor package-management tools enter the final runtime.
The inspected DHI delivery still offers r2, so the source records identify Alpine
signature/source binding explicitly and retain original DHI r2 provenance separately.

The [pinned Alpine recipe](https://github.com/alpinelinux/aports/blob/8f79d39391b46d6dbf1800fb68b8212a21d5ee2e/main/musl/APKBUILD)
retains the matching upstream `1.2.6` source and complete build context, including
the regex correction and every other checksum-listed patch. The loader's upstream
version stays `1.2.6`; its package revision, signed payload bytes and source identity
establish which correction is installed. Fresh interpreters must verify the loader
actually mapped by normal consumers, its inode/device/hash, libc alias and successful
bounded libc controls. The retained dependency report requires this evidence along
with all existing Python, TLS and dependency proofs; older reports cannot qualify
the changed candidate. All native application, installer/recovery and source gates
remain required.

The [musl notice-preparation run](https://github.com/brspoon/keep/actions/runs/39726218264)
passed both native builds, application, installation, recovery, all nine security
regressions, default loaded-libc checks and signed matching-source acquisition.
The reviewed two-architecture notice union adds r3 attribution and separates the
original DHI r2 provenance while retaining all 124 complete text files unchanged.
It contains 53 package/architecture groups with no attribution gaps.
Both original Scout `1.24.0` reports still matched the genuine r3 package against
the r6 threshold. Grype contained only the two existing exact Python scopes.

The [Scout 1.27.0 qualification](https://github.com/brspoon/keep/actions/runs/39728273258)
rebuilt both architectures, verified every source-archive member and installed
notice, and passed all functional, security, provenance and source/license checks.
It remained failed solely at Scout acceptance: the original complete reports
matched stable Alpine 3.24 musl `1.2.6-r3` against edge's `1.2.6-r6` threshold.
That failed run cannot qualify publication.

The October 22 review permits only `CVE-2026-107891`, `UNSPECIFIED`, exact PURL
`pkg:apk/alpine/musl@1.2.6-r3?os_name=alpine&os_version=3.24`, affected range
`<1.2.6-r6` and fixed version `1.2.6-r6`, through **October 25 UTC inclusive**.
[Alpine's stable feed](https://secdb.alpinelinux.org/v3.24/main.json) identifies r3
as fixed; edge uses r6. The signed APKs, immutable recipe and correction patch,
actual default-loader bytes, native probes and complete matching sources establish
the installed fix. This is a scoped false-positive approval, not approval to ship
unfixed musl. Old r2, other packages/distributions/versions/severities/thresholds,
and every unmatched finding still block.

The October 23 fresh review renews only that unchanged musl false-positive scope
through **November 1, 2026 UTC inclusive**. Current stable and edge advisory feeds,
the exact signed packages and complete upstream patch equivalence were rechecked.
[Native qualification](https://github.com/brspoon/keep/actions/runs/40017413915)
at `996b45565161ad9d71dfcade9956ebfaeff2711d` passed on both architectures,
including the actual default-libc hashes and bounded controls, complete
unsuppressed scans, provenance and checked source/license notice preparation.
The two existing Python deadlines remain unchanged. The checked notice union
must still be embedded and every source-archive member verified in the final
native run before release. The raw reports remain unchanged; this review does
not claim zero displayed Scout or Docker Hub findings or a scanner correction.

Fresh complete qualification on both architectures and exact-main validation
remain required. The original Scout reports remain unchanged and visible. Docker
Hub must be reviewed with completed, unfiltered analysis for both exact digests;
its counts remain truthful, including this finding if still present. The v2
receipt records each exact finding and binds acceptance to original native
source/provenance/runtime evidence. The native and hosted gates reapply the same
inclusive deadline before each publication push. A needed approval blocks on
October 26; an unused expired entry does not block a clean image. The two Python
approvals and their November 1 deadlines are unchanged.

[Scout issue #248](https://github.com/docker/scout-cli/issues/248) tracks the
correction. Remove the approval only after fresh complete native scans and actual
hosted analysis no longer report it, with all existing qualification checks
passing. Issue closure, a client announcement or suppressing the result does not
prove correction. Zero findings remains the default release goal; further false
positives need their own explicit, evidence-backed review and bounded approval.

## Vendor package replacement candidate (October 7)

The `2.23.3` source prepares Alpine's signed zlib `1.3.2-r1` and the complete
four-package DHI Python `3.14.8-r0` cohort for both native architectures. The
[Alpine recipe](https://github.com/alpinelinux/aports/blob/0afa2da0e8c8051c6f8f64a7a388e5a259904245/main/zlib/APKBUILD)
includes the zlib fix already supplied locally in `2.23.2`. Genuine APK
installation replaces both the library and the older APK inventory entry that
Docker Hub now reports. The [pinned DHI Python recipe](https://github.com/docker-hardened-images/catalog/blob/d65ec8748eef33c1ed9033563e0a0a146ef3c739/package/apk/main/python/alpine-3.24/3.14.yaml)
identifies the Python replacement; its signed native source/binary binding
passes the authenticated source acquisition gate on both architectures.

All eight candidate Python APKs and both zlib APKs have passed exact hashes,
official key hashes, RSA signature and signed payload checks. Public zlib build
context, fix, source and license bytes have been verified. These are package
inspection results; the native gates below determine qualification. The October 7
review below approves only three exact verified-fixed Grype scopes, retaining
the October 20 deadline. The existing Python cleanup backport
and Keep permission guard remain; changed ZIP contexts retain strict bounded-output behavior and
normal reads through EOF. Modified stdlib bytecode is removed before capture.
Normal TLS setup, hostname validation and a complete in-memory handshake with
an SNI context change are required alongside signed Python executable and
loaded-library identities.

The original pinned DHI base is unchanged. Its Python `3.14.7-r2`, zlib
`1.3.2-r0`, Expat `2.8.5-r0` and original ensurepip materials remain in immutable
earlier layers, so their exact original source records remain required. New
ensurepip and cache bytes are removed in the installation RUN before a new
layer is captured. Current runtime source records cannot replace that original
coverage. Native source acquisition regenerates both architectures' complete
notice union for explicit review before the final source-archive gate.
The unchanged development base builds the existing `cp314` application wheels;
their compatibility with the upgraded runtime must pass native CFFI, Argon2,
SQLite, application and recovery checks. Its Python development package has an
exact old-runtime dependency, so it is not partially upgraded with runtime APKs.

The October 7 [notice-preparation qualification](https://github.com/brspoon/keep/actions/runs/37654700878)
built both native architectures and passed application, installation, recovery,
all nine runtime probes and all three dependency families. Authenticated
matching-source collection passed for all 18 current OS origins and all three
overwritten base origins. It also verified the earlier ensurepip sources and
prepared the complete native notice inventories. Original-base zlib acquisition
uses its previously verified immutable native manifests, with unchanged APK
hashes and required signatures. The Python 3.14.8 provider context and malformed
upstream archive test fixtures retain exact archive, path, size and hash bindings;
other archives keep their normal traversal checks.

The reused timezone package tag no longer matches the historical binary. The
existing pinned IANA/Alpine source fallback retains the same full notice bytes,
including the three BSD headers and POSIXtz copyright. Its current attributions
explicitly record public source checks rather than claiming the old provider
signature. Earlier release evidence and its original notice manifest remain
unchanged; their signed attributions do not transfer to the fallback. The current
union preserves all 124 full notice texts and records 556 complete native
attributions across 22 current and earlier-layer origins on each architecture.

The [complete native qualification](https://github.com/brspoon/keep/actions/runs/37657188329)
at source revision `6cf7c2ca4b5ae86d46bdf21cee41b27069702e6d` rebuilt both
architectures with `prepare_notices=false`. Application, installation, recovery,
all nine runtime probes, all three dependency families, authenticated source
collection and complete source-archive checks passed. The committed notice
bytes and every required native attribution also passed. Scout reported zero
findings on both architectures. Grype reported `CVE-2026-87910`,
`CVE-2025-15367` and `CVE-2026-12345` against Python `3.14.8-r0`, so security
acceptance failed for both images under the then-required zero-Grype policy.
That failed run cannot provide publication images, and its original evidence
remains unchanged. The new review requires fresh successful native qualification
and complete exact-commit main validation before candidate publication.

Inspection of the signed DHI packages confirms the vendor's POP3 control-character
and tarfile filter fixes. The cleanup correction still comes from Keep's
verified backport, together with the Keep permission guard. Generic upstream
version ranges do not describe all these vendor backports. A controlled
comparison of Grype `0.118.0` and `0.120.1` against the unchanged native Python
package identities and CPEs, using the same current official database, returned
the same three findings. Updating the scanner alone does not resolve acceptance.
That focused comparison is diagnostic evidence, not a complete image scan or
replacement qualification. The full original native reports remain unchanged.

The October 7 review inspected the signed APK/source bindings, exact vendor
POP3 and tarfile fixes, Keep's applied cleanup backport and permission guard,
and both architectures' complete original scans, nine runtime probes, three
dependency families and matching-source/license evidence. It permits only
`CVE-2026-87910`, `CVE-2025-15367` and `CVE-2026-12345` at Medium severity,
APK package `python-3.14`, version `3.14.8-r0`. The cleanup approval applies
to the patched Keep runtime, not the unpatched vendor package. No additional
risk or later deadline is approved.

Publication must replay this policy against unchanged original evidence bytes.
Docker Hub's completed analysis must then show zero findings for both candidate
digests before release tags or stable promotion. Internal Grype approvals do
not change Hub's counts. A clean Hub result is time-bound evidence: newly
published advisories can change those counts.

The current [Python 3.15 release notice](https://www.python.org/downloads/release/python-3150rc3/)
identifies a production-unsuitable preview and schedules the final release for
October 9. That schedule does not establish package availability or qualification.
Keep must retain its required guards and pass both native security gates
before this candidate can be published. A scheduled upstream release does not
replace verification or extend an exception deadline.

### Alternate vendor assessment

The October 7 assessment also inspected the immutable native images in
Red Hat's `registry.access.redhat.com/hi/python:3.14` index
`sha256:9ad2603a9f39caba3ac4101788fcceb2d63569fd1f448821bacba7c922b8b144`.
The vendor's POP3 and tarfile fixes are present, but its cleanup sources still
require the reviewed backport and Keep permission guard. Inspected Red Hat
Python `3.12.15` and `3.13.16` sources also do not supply that cleanup correction.
Vendor advisory status or a newer version alone does not prove its inclusion.

Complete read-only Grype scans of both Red Hat 3.14 base images reported ten
matches across four CVEs: `CVE-2025-12781`, `CVE-2026-55856`,
`CVE-2026-95619` and `CVE-2026-84783`. Full catalog replays retained all 50
packages and 261 CPEs per architecture; Grype `0.118.0` and `0.120.1` each
returned the same ten matches with no ignored findings. Some records conflict
with Red Hat's [GCC](https://access.redhat.com/security/cve/CVE-2026-95619),
[OpenSSL](https://access.redhat.com/security/cve/CVE-2026-84783) and
[MariaDB](https://access.redhat.com/security/cve/CVE-2026-55856) records.
These are reported findings, not four independently validated defects. They still block the
zero-finding gate; source inspection cannot substitute for an official data
correction and complete unsuppressed rescanning.

No Red Hat Keep image was built or qualified. A base change would additionally
require authenticated source/build bindings, matching source and license
records, rebuilt native wheels, loaded-library integrity checks and all existing
functional, installation, recovery and runtime probes on both architectures.
The current candidate, scanner configuration, original evidence and historical
approval deadlines remain unchanged.

## October 18 verified-fixed review

Fresh [complete native qualification](https://github.com/brspoon/keep/actions/runs/39150602670)
at source revision `521c3376c058d0e2392e5b7ac2299666f82e5e3f`, attempt 1,
passed on amd64 and arm64. Scout reported zero findings. Complete unsuppressed
Grype reports contained only `CVE-2025-15367` and `CVE-2026-12345`, both Medium
severity against APK package `python-3.14` version `3.14.8-r0`. Application,
installation, recovery, all nine runtime probes, all three dependency families,
signed provenance, source acquisition, full source archive member integrity and
matching-source/license checks passed on both architectures.

Fresh inspection of the signed native APKs verifies the complete vendor POP3
control-character fix. This is signed-source inspection plus loaded-runtime
verification; the cleanup patch manifest does not supply POP3 patch hunks.
The seven cleanup correction hunks produce byte-identical production sources to
the merged [upstream 3.14 backport](https://github.com/python/cpython/commit/58ed0259cae509a19138795df302fe60b544dc74).
Keep's separately identified permission guard remains required: upstream still
allows pathname permission fallback. Approval is limited to the checked Linux
descriptor capabilities with no `chflags`. Unreadable or unbound entries fail
closed and can remain unremoved; ordinary cleanup must continue to pass.

The unused `CVE-2026-87910` tarfile exception is removed. Both fresh scanners omit
it and its vendor source checks and runtime regression remain required. If that
finding reappears, it blocks as unmatched until separately reviewed.
Only the two findings still reported receive a fresh verified-fixed review,
through **November 1, 2026 UTC inclusive**. Package, version, type, severity,
base, source integrity, scan completeness and runtime checks remain unchanged.
No unfixed finding or additional risk is accepted. Historical reviews and
published release evidence retain their original bytes; promotion rereads the
current policy and deadlines against those original reports.

The [DHI Python `3.14.8-r1` recipe](https://github.com/docker-hardened-images/catalog/commit/63431ba13a121bcaa4aa09975b91715103a3be9c)
patches pip's bundled urllib3. Its Python patch inputs are unchanged and both
signed native packages still need the cleanup correction and Keep guard.
Keep already pins urllib3 `2.8.1` and removes pip from the final runtime.
The revised package is not a qualified replacement for these protections.

Wolfi's [October 14 Python recipe change](https://github.com/wolfi-dev/os/commit/b284ec5596d7290b37ef0bcb6ea6d30cb3db6834)
contains the upstream cleanup correction. Its inspected source still lacks the
POP3 control-character fix and Keep's stricter permission guard, and its recipe
also changes to OpenSSL 4.0 with additional patches. It is an alternate-source
candidate requiring complete image, provenance, source/license and native
qualification; it is not a verified replacement for the current runtime.

No runtime package, patch or source/license input changes in this review.
Existing published images and releases retain their identities. New main
candidates still require complete exact-commit native validation before publication.

## Exception review deadlines

The October 28 policy permitted only the two reviewed Python `3.14.8-r0` Grype
scopes renewed on October 18. Earlier package approvals are preserved in Git history and original
release evidence; they are absent from the active exception dictionary.

Each exception records its reviewed scope and evidence in
docs/image-exceptions.json, with `review.approval`, `review.deadline` and
`review.remove_when` describing the current approval, deadline and removal
condition. Approval remains limited to the exact
finding ID, severity, package type, package name and installed version, with the
reviewed source hashes, pinned base provenance and all required runtime probes.
Unknown findings and mismatched packages, versions or severities block validation.

The UTC deadline is inclusive: a finding may use its matching exception on that date,
but it blocks validation and promotion afterward. Expiration applies only when a
scanner finding needs the exception. A clean scan with no exceptions or unused
expired exceptions can pass if every other security check passes. This does not
extend an approval or waive provenance, source integrity, scan completeness or
runtime checks. Existing published releases and running installations are
unaffected by these validation deadlines.

Run the dependency-free deadline check from the repository root:

```sh
python3 -B scripts/review_image.py --check-deadlines
```

It warns about every exception that expires within 14 days or has expired, even
if no current finding uses it. Use `--warning-days <days>` to adjust the notice
window. Warnings appear in Actions annotations and the step summary; they do not
fail the command. An invalid policy still fails. Contributor checks run this step
before installing dependencies, and **Review image-exception deadlines** runs
daily and on manual dispatch with read-only repository access, no dependency
installation, registry credentials, image build or publication. These notices
allow reviews to begin ahead of a deadline without blocking a clean candidate.

### October 28, 2026 review record

The October 28 joint review covers only the same two Python `3.14.8-r0`
findings and exact Alpine 3.24 musl `1.2.6-r3` Scout false positive through
**November 11, 2026 UTC inclusive**. Complete [native qualification](https://github.com/brspoon/keep/actions/runs/40725395019)
at `37b0b63b034e4685bf45a1a2636ed0b72246a3bf` passed both architectures,
all ten runtime groups, complete unsuppressed scans, provenance and every
functional, recovery, matching-source/archive/license gate. Original reports
still contain exactly these three needed scopes without suppression. The
original November 1 approval passes on November 1 and blocks on November 2;
renewal changes only the current exact scopes' inclusive deadline and reviewed
source bindings. Retired scopes remain retired and every unmatched finding blocks.

Both new deadline boundaries are tested: needed scopes may pass November 11
and block November 12; unused expired entries do not block clean candidates.
Earlier review and release evidence retains its original bytes. Promotion always
rereads current policy against original reports. No automatic future renewal is
permitted; unchanged vendor announcements alone cannot justify replacement.

## zlib delivery correction

The previously published image copied the patched zlib library to
`/lib/libz.so.1.3.2`, while Python's normal library lookup continued loading the
vendor file in `/usr/lib`. The original probe opened the patched copy by absolute
path, so it passed without detecting that the application loaded different bytes.
The Dockerfile now replaces `/usr/lib/libz.so.1.3.2` behind the existing SONAME
alias instead.

The strengthened zlib probe remains one of the nine required security checks.
It uses normal `libz.so.1` lookup after importing Python's consumers, verifies the
loaded mappings' file identity and SHA-256 against the build manifest, and rejects
divergent loader candidates. It also checks zlib and gzip round trips and
`binascii.crc32`.

The original retained reports remain unchanged. The supplementary October 5
database scan of each original native image archive reported the same eight
findings, with no ignored findings. Those scans and the original passing probes do not
validate the delivery correction. An isolated amd64 trial passed all nine security
probes and offline web/worker startup, restart and durable-data smoke checks.
These results are supplementary. Native arm64 execution is unavailable in the
current local checks. The corrected final recipe still requires complete native
amd64 and arm64 builds, signed provenance, all nine runtime checks with the
strengthened zlib probe, Scout and Grype scans, matching-source and license
evidence, and installation and recovery checks before release.

At that stage, release remained blocked pending complete native evidence and an
explicit review of the corrected source hashes and any needed exceptions. The
October 6 review below records the completed replacement evidence and renewed
exact scopes; successful current-main validation remains required before release.
The runtime correction requires a new release version; the previously published
image cannot be replaced under its immutable version tag.

### October 6 native qualification

Main validation [37479080905](https://github.com/brspoon/keep/actions/runs/37479080905)
built the corrected recipe on native amd64 and arm64. Both images passed all nine
runtime probes, including normal zlib loading, and the application, installation
and recovery checks. Vendor provenance, source hashes and scan completeness
passed before the finding assessment blocked both candidates.

The October 6 Grype database reported 13 new OpenSSL findings across
`libcrypto3`, `libssl3` and `openssl` at `3.5.8-r1`, plus the Werkzeug finding
fixed by `3.1.9`. Scout also reported Expat `CVE-2026-102633` and
`CVE-2026-77214`, requiring `2.9.0-r0`, and the same Werkzeug issue. These findings
are outside the existing approvals. Renewing the eight previously accepted
exceptions cannot qualify these images for publication.

Werkzeug is now pinned to `3.1.9` with matching source records. Final main
validation [37483049399](https://github.com/brspoon/keep/actions/runs/37483049399)
passed the nine runtime probes on both architectures and no longer reported the
Werkzeug finding. Each image still blocked on 39 OpenSSL package findings from
Grype and two Expat findings from Scout. Matching-source acquisition and final
image retention did not run after the security gate failed.

Authenticated vendor assessment
[37483114376](https://github.com/brspoon/keep/actions/runs/37483114376)
verified the documented newer DHI index, both native subjects, and Docker
signatures for the original build and source statements. The retained OCI
signature objects and statement bytes also passed offline verification against
the pinned Docker key and index.

Both native inventories contain Python `3.14.7-r2`, OpenSSL `3.5.9-r0` and
Expat `2.8.5-r0`. The authenticated package installation failed on both
architectures: the configured vendor repositories offer `expat` and `libexpat`
at `2.8.5-r0`, which cannot satisfy the exact `2.9.0-r0` requirement. Alpine subsequently published signed `2.9.0-r0` packages for both architectures
in its edge repository. The replacement recipe pins those four APK hashes and
trust keys, retaining their complete matching source/build/license inputs.
Package verification also checks all XML symbols required by the reviewed
Python extensions; native installation and ordinary library loading remain
mandatory. The newer base's Python, OpenSSL, CA certificate, timezone and xz
source records are updated together. The original DHI Expat layer retains its
own signed package-source coverage.

Python `3.14.8` alone does not replace every reviewed fix: the inspected upstream
release and DHI package still lack the temporary-directory cleanup correction.
The DHI package additionally carries a tar-link correction absent from the
upstream release. Retain cleanup, permission-reset and zlib defenses until
verified replacements supply them. Existing Python `3.14.7-r1` approvals did not
cover findings for `3.14.7-r2`. The completed review below approves only the seven
exact replacement tuples and the existing patched zlib tuple through October 20.

**Review vendor runtime candidate** retains its read-only main vendor assessment.
Its optional `qualification` input also builds and tests both native Keep images
on a maintainer branch, obtains checked sources and prepares small notice records
for review. This mode neither publishes nor retains images for promotion.
Original scanner reports and full notice inputs remain in its small seven-day
artifact, including source headers that need explicit attribution selection.
Security findings still fail the job; independent source preparation can finish
so matching notices can be committed and checked in a rebuilt candidate. Only
successful complete current-main validation can supply promotion images.
Disable `prepare_notices` after committing the checked notice union to verify
the rebuilt images' notices and complete source archives without retaining
images or enabling publication.

The replacement images in native qualification
[37499120809](https://github.com/brspoon/keep/actions/runs/37499120809) passed all
nine security probes and verified normal loading of Expat `2.9.0` and OpenSSL
`3.5.9` on both architectures. Scout reported zero findings; Grype reported the
seven Python findings at `3.14.7-r2` and the patched zlib finding. No OpenSSL or
Expat exception is needed. At that time, the Python findings blocked because the
approvals covered `3.14.7-r1`, not the replacement revision.

Source acquisition in
[37501921315](https://github.com/brspoon/keep/actions/runs/37501921315) completed
for all 18 installed OS origins on both architectures. Notice preparation then
exceeded a metadata size limit on the complete GCC inventory. The preparation
helper now uses a separate bounded inventory reader while preserving exact input
bytes. The subsequent native run
[37504275731](https://github.com/brspoon/keep/actions/runs/37504275731) completed
source acquisition and notice preparation on both architectures, with all nine
security probes passing. Its retained notice inputs reproduce the committed
124-text union after explicit copyright-header selection and the checked POSIXtz
license supplement. Native qualification
[37508957671](https://github.com/brspoon/keep/actions/runs/37508957671) then verified
the rebuilt installed notice manifest, all 124 complete notice texts, all 458
source attributions and every member of both source archives. Both architectures
passed all nine security probes, ordinary dependency loading, installation and
recovery checks. Grype reported the same eight findings and Scout reported none;
both jobs failed only the finding gate under the earlier r1 approvals.

The October 6 verified-fixed review now covers only those seven exact Python
`3.14.7-r2` findings and patched zlib `1.3.2-r0`, through October 20 UTC. Six Python
fixes are present in the verified base sources; Keep still supplies the cleanup
correction, permission guard and corrected zlib library. No unfixed finding,
additional finding ID or broader package/severity match is accepted. The original
qualification reports remain unchanged. New current-main validation must pass
every gate before its retained images and sources can be selected for separately
approved publication.

## Replacing patched dependencies

Assess a newer base by its immutable digest and both native architecture images.
A higher package version or an upstream release note alone does not prove that
all reviewed fixes are present. Before removing an individual patch or exception,
verify its exact source change in the replacement, run the corresponding runtime
probes on amd64 and arm64, and obtain complete unsuppressed scans. Keep local
hardening unless the replacement proves equivalent behavior at its boundaries.

Update the base identity, signed provenance, source locks, source hashes,
matching-source archives and exception evidence together for the candidate being
tested. Preserve original retained reports; a replacement image requires new
native validation rather than changed evidence for an older image. If a fix,
provenance or architecture cannot be verified, retain its patch and exception and
record that remaining release blocker. No newer base eliminating these exceptions
has yet been verified.

### October 5, 2026 base assessment

The public Docker Hub catalog identifies the following newer Python 3.14 Alpine
3.24 candidate. These are discovery identities; its OCI manifest bytes and signed
provenance have not been verified, and the Dockerfile pins remain unchanged.

| Stage | Catalog index digest | amd64 native digest | arm64 native digest |
| --- | --- | --- | --- |
| Runtime | `sha256:b945ad65f9dcea58d20d119a7a7d650517cb9d27ad26031ac5a6d3ceeaa972f7` | `sha256:fa220ee7ebeadd3e4d68f5fecb73dd29b69622684ce130157e59fd9811cbeb80` | `sha256:233127fc1adc0748f183e2341864e6c3caa2c9855819657c26b4a49c50fd7f06` |
| Development | `sha256:b718c87cdd7bb7dc88d6bbe347f81123b9cf6f2dac6eec6d4828c2cd8262582d` | `sha256:9ec93de838bc6840ec301a01141f9ab7df29eb13eee3aea75b2d42fe32ba85cf` | `sha256:9459339e3924445a7742d3e8d255847694025cb7a1ffae6f308e80e955a081b4` |

The [amd64 runtime catalog](https://hub.docker.com/hardened-images/catalog/dhi/python/images/python%2Falpine-3.24%2F3.14/sha256-fa220ee7ebeadd3e4d68f5fecb73dd29b69622684ce130157e59fd9811cbeb80)
and [arm64 runtime catalog](https://hub.docker.com/hardened-images/catalog/dhi/python/images/python%2Falpine-3.24%2F3.14/sha256-233127fc1adc0748f183e2341864e6c3caa2c9855819657c26b4a49c50fd7f06)
list Python `3.14.7-r2`, zlib `1.3.2-r0`, Expat `2.8.5-r0` and OpenSSL
`3.5.9-r0`. The catalog's zero runtime findings do not prove Keep's required fixes.

Static comparison of the public Python APK contents against every exact hunk in
the patch manifest gave the same result for both architectures:

| Reviewed change | Replacement package contents |
| --- | --- |
| `1e54caa`, `a0d023f`, `16dea1e`, `fb2f0bbc`, `31980e8` | All 17 fixed hunks present |
| `363aec1` in `shutil.py` and `tempfile.py` | All seven backport hunks still needed |
| `keep-tempfile-bound-permission-reset-v1` | Guard still needed after the backport |

The [amd64 Python APK](https://dhi.io/apk/alpine/v3.24/main/x86_64/python-3.14-3.14.7-r2.apk)
has SHA-256 `a6fa39d2a124caa7d96a092009e19ef6c5244cc11fce070f5728c9030c25f5b8`;
the [arm64 Python APK](https://dhi.io/apk/alpine/v3.24/main/aarch64/python-3.14-3.14.7-r2.apk)
has SHA-256 `1cf58f70edd7eb9a939d66c0853a17e85009173c44ea0d19e6340f708cc3f9f4`.
Both identify build commit `1add8ab3ef38366e0da70f01b8607a92326be82d`.
The existing manifest applies to those contents in memory. Package signatures,
binding to the candidate images and native runtime behavior remain unverified.

The public zlib APK bytes for both architectures still match the original package
hashes in `docs/os-package-sources.json`. The [provider recipe](https://raw.githubusercontent.com/docker-hardened-images/catalog/main/package/apk/main/zlib/alpine-3.24/1.yaml)
also retains the reviewed SHA-256
`e847c98224bdd96ea521ff76ba55f7dd2786867ee8d4e3f849a7e8d3d098c274`.
No replacement for Keep's `df84af25` zlib fix was proven.

DHI manifest and anonymous pull-token requests returned HTTP 401. Authenticated
manifest/provenance verification, native Linux amd64/arm64 builds, final-image
Scout/Grype scans and the nine runtime probes could not be run in this assessment.
No patch or exception was removed. A base change still requires coordinated
updates to `Dockerfile`, `inspect_candidate.py`, base/package source locks,
source hashes and original Expat-layer materials, followed by new native evidence.
At that assessment stage, the new Python package version could not use the old
version's exception approval. Findings needing an original October 7 exception
afterward required the new explicit review recorded above.

### Upstream and alternative-base blockers

The retained evidence from the [main validation run for `aea169a`](https://github.com/brspoon/keep/actions/runs/37379610092)
contains eight Grype findings on each native architecture: seven for Python and
one for zlib. All nine original runtime probes passed and Scout reported no
findings, but the original zlib probe did not verify the library used by Python.
These reports remain tied to the original image. Being within the October 7
deadlines does not authorize that image or prove the correction. The changed
recipe and probe source bindings require fresh corrected candidate evidence and
review; needed exceptions still block after their deadlines.

The unused `CVE-2026-4360` exception has been removed. The verified Python
`3.14.7-r2` packages contain the hardlink-target filtering fix from `5e0ef3f`.
Both native architectures passed its regression probe, and their original
unsuppressed Grype and Scout reports contain no finding for it. All nine runtime
probes and exact Python source assertions remain required; a future finding for
this retired exception blocks as unmatched.

As of October 5, the Python 3.14 directory-cleanup
[backport PR](https://github.com/python/cpython/pull/158430) remains open and
unmerged. Keep's pinned `363aec1` is an earlier revision of that pending backport.
The [Python 3.13 backport](https://github.com/python/cpython/pull/158429) is also
unmerged, and the [Python 3.12 backport was reverted](https://github.com/python/cpython/commit/e1f3590f155c6d66007e958c98c9d69316551993)
after premature merging. The examined Python 3.14.8 upstream source and DHI APKs
still lack the seven reviewed cleanup hunks and Keep's permission-recovery guard.
The newer APKs also have changed zipfile contexts, so the existing complete patch
manifest cannot simply be carried forward unchanged. Moving to an older Python
series does not establish remediation.

The examined DHI Alpine and Debian Python 3.13/3.14 candidates do not establish
an exception-free replacement. Their catalog results are discovery information,
not signed package-to-image binding or final-image validation. In particular,
a catalog with zero findings does not prove the cleanup behavior.

Wolfi's [zlib recipe](https://github.com/wolfi-dev/os/blob/main/zlib.yaml) builds
`1.3.2.1_rc20260917` from a source revision containing the reviewed `df84af25`
fix. That provides a candidate for replacing Keep's separate zlib build with a
vendor-maintained package. Its examined [Python 3.14 recipe](https://github.com/wolfi-dev/os/blob/main/python-3.14.yaml)
uses `3.14.8_git20261001`, whose source still lacks the cleanup correction.
Neither the complete alternative image nor its signed native materials, runtime
behavior and unsuppressed scans have been verified. No base switch, patch removal
or new exception is justified by this assessment.

### Dependency maintenance

Prefer supported vendor packages that contain the required fixes and accurately
identify their installed versions. Keep the small, non-root production image,
immutable base pins, source/provenance checks and native regression tests.
Automated dependency-update proposals should feed this review process; updates
to the private base also need coordinated native provenance, package-source and
matching-source changes. A Dockerfile digest update alone is incomplete.

Remove each local patch and scanner exception only after the replacement proves
the corresponding source fix, runtime behavior and complete final-image scans
on both architectures. Do not filter unfixed vulnerabilities or relabel installed
packages to obtain a clean report. The unresolved prerequisite for a vendor-only
runtime is a package containing the reviewed Python cleanup correction and safe
permission recovery. Until a replacement is verified, the existing approval
limits and deadlines remain in force.

### Optional vendor qualification

A future vendor upgrade can reduce local patches and scanner exceptions. Prefer
an updated DHI image when it contains the required fixes; evaluate alternatives
as complete images with their own libc, package identities, notices and sources.
Do not mix a replacement library from another distro into the existing runtime.

Update immutable base and native identities, signed provenance, source locks and
notices together. Remove a patch or exception only after its replacement passes
source inspection, all required native probes and complete unsuppressed scans on
both architectures. Retain Keep's cleanup guard until equivalent behavior is
proven. Dependency-update proposals must pass the same coordinated review.
The October 6 qualification records the earlier replacement libraries and eight
historical scopes. The October 7 package replacement retires those scopes; only
three exact Python `3.14.8-r0` findings remain approved, with the same deadline.
They still require their reviewed fixes, complete native evidence and a valid
per-entry deadline.

## Directory cleanup

The runtime applies the exact Python 3.14 backport hunks from
[commit 363aec1](https://github.com/python/cpython/commit/363aec1fd31ecbd92c3c7d0a40af4e90b4613e19)
to `shutil.py` and `tempfile.py` for CVE-2026-12345. The new probe exercises
permission recovery while a fixture directory is replaced with a symbolic link,
then checks that the sibling fixture retains its contents, inode and permissions.
The original eight probes remain required. Use of this pinned backport requires
review against the actual native candidate evidence and the current upstream
advisory; the pinned commit alone does not establish upstream acceptance.

Keep also applies its separately identified `keep-tempfile-bound-permission-reset-v1`
guard. Permission recovery requires an open directory descriptor and a safe
non-following operation. It raises instead of falling back to pathname permission
changes when that operation is unavailable or fails. Unreadable entries or a
permission-denied root can therefore leave cleanup incomplete; ordinary cleanup
continues to work. The probe verifies these boundaries against disposable fixtures.

The narrow scanner rule for this package still requires successful regression
evidence on both native architectures, the exact reviewed source hashes and, when
a finding needs the exception, its existing review deadline. A local probe alone
does not validate a rebuilt release.

## Python 3.14.10 vendor update candidate (November 1)

The candidate uses the complete signed DHI Python `3.14.10-r1` package cohort,
including the compiled intermediate-SPKI denylist. Native dependency checks
explicitly trust the synthetic upstream fixture root and require rejection of
its denylisted key with `X509_V_ERR_CERT_REJECTED`, alongside the ordinary
verified TLS handshake. The fixture is copied unchanged from
`Python-3.14.10/Lib/test/certdata/distrusted.zip` in the checksum-pinned Python
source archive; it is PSF-2.0 test material covered by `docs/PYTHON_LICENSE.txt`.
Its public test credentials are used offline and excluded from the final image.

The separate native `_socket` overlay applies the reviewed null-byte correction
to the exact 3.14.10 source. Existing HTTP framing corrections, remaining ZIP
checks and the descriptor-bound permission-reset guard remain required. Patches
already present in vendor source are accepted only through their exact reviewed
after-contexts. Original vendor source and license records remain separate from
the overlay's complete corresponding source and compiler records.

Preparation is not qualification. Both native output pins, matching source and
license archives, complete unsuppressed scanner reports and every original
functional/security gate must pass before this candidate is ready. Existing
Python exceptions name `3.14.8-r0`; they do not approve `3.14.10-r1` findings.

## Exact Python finding review (November 1)

Both complete new reports still identify POP3 CVE-2025-15367 at Medium and HTTP
framing CVE-2026-103995 at Low for APK `python-3.14` version `3.14.10-r1`.
The signed vendor POP3 source contains the reviewed control-character rejection;
both loaded HTTP parsers retain the exact upstream and Keep corrections. Native
regressions pass on amd64 and arm64, and all original findings remain visible.

Only those two exact verified-fixed scopes are approved through November 11,
2026 UTC inclusive. This replaces the old Python package scopes and retires
CVE-2026-12345, which is absent with the vendor cleanup fix and Keep guard still
present. CVE-2026-87910 remains retired. Either retired finding blocks if it
returns. The exact musl approval and its deadline are unchanged. No certificate
or socket exception is added, and no deadline is extended. Full rebuilt source
archives, native qualification, exact-main validation and hosted analysis remain
mandatory before the applicable release stages.

## zlib 1.4 candidate

The candidate installs Alpine 3.24's signed zlib `1.4-r0` packages on both
architectures. The complete pinned aports context, upstream archive and full
Zlib license remain part of the source bundle. Upstream 1.4 includes the earlier
gzwrite failure-path correction and additional core-library fixes; no separate
gzwrite patch is applied. The collector independently checks the integrated
`gzwrite.c` bytes as well as the complete archive and recipe checksums.

The ordinary `libz.so.1` alias must resolve to the exact signed
`/usr/lib/libz.so.1.4` payload. Python's loaded runtime version, mapped-library
hashes, gzip/zlib behavior and all existing qualification gates remain required.
CVE-2026-4738 concerns the separate contrib/infback9 code; it is not the identity
of the additional core-library fixes. No new exception or deadline extension
is included in this candidate.

## Signed SQLite package candidate

The candidate installs the exact Alpine `sqlite-libs 3.55.0-r1` package before
applying Keep's existing hardened SQLite 3.55.0 build. APK metadata comes from
that signed installation. The vendor APK signature covers its input library;
it does not cover Keep's rebuilt output. Both native builds check the signed
vendor library's exported API, compile options, source ID, threading and limit
defaults before checking the hardened replacement.

Alpine's 64-bit SQLite 3.55.0 raises the maximum memory mapping size to
64 GiB. Keep explicitly retains the previous ceiling of 0x7fff0000 bytes.
Both builds default to zero mapped bytes. Native verification compares each
library with its exact compile options. The previous Grype component review
for CVE-2026-119586 has been removed from active policy.

Vendor and replacement now share `/usr/lib/libsqlite3.so.3.55.0`. Installation
authenticates the original bytes and exact SONAME family, atomically replaces
the canonical file, and verifies the final hash without deleting that file.
Original DHI SQLite package/source evidence remains retained for earlier layers.
The exact all-layer command-line-shell detector and every existing SQLite,
backup, recovery and ordinary-loader gate remain required. Package availability
alone does not qualify a replacement or authorize a new finding approval.

## OpenSSL November backports

Keep rebuilds OpenSSL 3.5.9 with the five fixes in the
[November 10 advisory](https://openssl-library.org/news/secadv/20261110.txt).
The original upstream patches, exact source inputs and outputs, vendor auxv
patch, complete patched tree and native build configuration are retained.
Both architectures must pass the complete upstream test suite and reproduce
the reviewed output hashes before a qualified receipt can be written.

The replacement preserves the vendor ABI and replaces the canonical libraries,
CLI, engines and legacy provider. Configuration and certificate trust are
preserved. Native Keep checks bind the ordinarily mapped libssl and libcrypto
bytes and exercise TLS, hostname checking, trust and hashing. Build-only Perl
is separately authenticated against its signed Alpine APK and complete matching
source recipe; its sources and full notices are retained outside the runtime
notice union. No Perl toolchain or FIPS module is added to the runtime.

Original vendor APK metadata and source records remain unchanged. Their
signatures do not cover Keep's rebuilt outputs. The exact five Scout matches
may pass only with complete source-bound native replacement evidence and the
existing review deadline; raw findings and hosted counts remain visible.
No FIPS certification is claimed. Other finding scopes and deadlines remain
unchanged, and all release, source, notice and hosted-image gates still apply.

### Docker OpenSSL 3.5.10-r2 diagnostic

[Run 47224448495](https://github.com/brspoon/keep/actions/runs/47224448495)
installed the signed Docker OpenSSL, libssl3 and libcrypto3 APKs over the
published Keep 2.30.8 native images. Both architectures loaded the pinned
OpenSSL 3.5.10 libraries, passed the TLS checks, and reported zero OpenSSL
findings in the unfiltered Scout and Grype reports. This tests the APK
replacement in disposable images. Qualification still requires the regular
Keep build and its package source, native runtime, and scanner checks.

Grype also reported CVE-2026-107784 at Medium on both architectures for
Python 3.14.10-r1 through its generic CPE matcher, with no fixed version in the
report. The [CPython issue](https://github.com/python/cpython/issues/161323)
identifies Windows-specific tarfile behavior. Keep uses Linux containers.
The finding still blocks automated qualification under the current policy
until the scanner corrects the match or an exact review is approved.

[Run 47225596228](https://github.com/brspoon/keep/actions/runs/47225596228)
repeated the diagnostic using the vendor candidate target built from Keep
source at commit `4390c46`. The native jobs again verified the mapped library
hashes, passed TLS, and found zero OpenSSL matches in either scanner. Scout
reported only the existing musl match. Grype reported ten Python matches
(including CVE-2026-107784) and one SQLite match on each architecture. These
were diagnostic scans, so the successful jobs do not indicate policy approval
or release qualification.

[Run 47229398187](https://github.com/brspoon/keep/actions/runs/47229398187)
confirmed that the signed Python runtime uses Linux `posixpath` inside
`tarfile` on both architectures. Both images loaded the same `tarfile.py`
(SHA-256 `c475c3fa509ae8ceb39564ad2e849185d51e4ea71a5926850587103e59376d00`).
Grype still matched CVE-2026-107784 on both images. This records the platform
evidence for an upstream correction to the match. It adds no policy exception.

### Docker Python 3.14.10-r5 package review

The amd64 and arm64 Python APKs are available from Docker. Both verified
against Keep's pinned Docker signing key, and their architecture, version and
payload hashes matched the signed metadata. The Docker recipe explicitly
lists patches for CVE-2026-103995 and CVE-2026-116566. The signed `http.client`
and `_socket` files changed on both architectures compared with r1.
The arm64 `_hashlib` extension is byte-identical to r1. The amd64 extension
changed, which alone supplies no evidence of a fix for CVE-2026-119170.
There is no verified replacement for all four existing Python exceptions.

- amd64 APK SHA-256: `96c80264aadda2ec695ffd10bd52cc47ccad3bff2ef3b59587ea3d640d953b45`
- arm64 APK SHA-256: `2f711ee63798b08725aff9b8152210822ee775a9a58f8d29f8ee09f97568369e`

### Scanner correction drafts

- **Grype, CVE-2026-107784.** The APK matcher falls back to a generic NVD
  CPython CPE for Alpine 3.24 Python 3.14.10-r1. The CPython issue identifies
  Windows drive-relative path behavior. The exact Keep Linux runtime uses
  POSIX path handling on both architectures (run 47229398187). Please review
  whether the generic CPE matches can honor the Windows applicability condition.
- **Docker Scout, CVE-2026-107891.** Scout reports an affected range below
  1.2.6-r6 for the Alpine 3.24 musl package. Alpine's 3.24-stable APKBUILD
  records the fix at 1.2.6-r3, the version in the Keep reports. Please use the
  stable branch fix version for Alpine 3.24.
- **Grype, CVE-2026-119586.** Grype reports the SQLite shell's `.recover` issue
  against Alpine 3.24 `sqlite-libs` 3.54.1-r0. Keep's reviewed package and
  image evidence show the library without the shell. Please review component
  matching so a library-only image does not inherit the shell finding.

### Docker Static source attestation

[Run 47254507464](https://github.com/brspoon/keep/actions/runs/47254507464)
verified Docker's signature on the amd64 Static source statement and its
exact image subject. The statement identifies source image
`dhi.io/static@sha256:00191fa767be3960861eb0f7fedab7316b5855bd3e2343222ee62a01dbbd119c`.
It does not list the OpenSSL APK hashes. In
[run 47255669353](https://github.com/brspoon/keep/actions/runs/47255669353),
the source image manifest fetch failed with `empty challenge header` after
the statement passed signature and subject verification. The signed statement
therefore supplies no verified link to the three APKs Keep installs.

The full Docker Python 3.14.10-r5 cohort has now been checked for both native
architectures. All eight APK downloads verified against the pinned Docker
key, and each signed control record identified the expected package,
version, architecture (or noarch) and compressed payload hash. All records
name package build commit `d290c042f8ae009640a6c069bbfd6e0918c542d2`.

| APK | amd64 SHA-256 | arm64 SHA-256 |
| --- | --- | --- |
| pyc-3.14 | `bedb6e523fb6c440d7a1187bc47075522cf231f1c09bef3a2e5187268bc9945a` | `bedb6e523fb6c440d7a1187bc47075522cf231f1c09bef3a2e5187268bc9945a` |
| python-3.14 | `96c80264aadda2ec695ffd10bd52cc47ccad3bff2ef3b59587ea3d640d953b45` | `2f711ee63798b08725aff9b8152210822ee775a9a58f8d29f8ee09f97568369e` |
| python-3.14-pyc | `d09e4736399d72b7cfcb20606424bdbf5bd7430bfb913465cf395286012f4607` | `d09e4736399d72b7cfcb20606424bdbf5bd7430bfb913465cf395286012f4607` |
| python-3.14-pycache-pyc0 | `9726d680740ffeeae81727d8146bb483016b5b3e6fcc2c98f1959ea3e2981966` | `c15e7694bf7b7c0e2dd9a3f0ac04a982dd64efc24d1c1ed6f3051e4515f20018` |

The OpenSSL default qualification's arm64 retry failed again while acquiring
musl sources, with `Network is unreachable`. The error did not identify a
specific download URL. No complete final arm64 bundle was produced by that
run.
