# Release policy

## What's New

For a major or minor release, write a short summary of the most useful changes
in `templates/shared_whats_new.html`. Keep entries specific to each user's
permissions. Set `ANNOUNCEMENT_VERSION` in `app.py` to a fresh identifier for
that summary. Keep shows it until the user dismisses it. Check automatic opening,
dismissal, and reopening from About as the owner. Verify that household users
can reopen the same announcement from FAQ without accessing admin pages.

For a maintenance patch, keep the same identifier and summary. Describe fixes
in the changelog. Users who already dismissed the announcement stay undisturbed.

Before opening the release PR, commit the version and summary changes and run
`python -c "from scripts.ci_changes import check_announcement; check_announcement('.')"`
with complete history and release tags. The same check runs in CI against the
latest merged stable version tag. Work on an already tagged version can proceed
before the version bump. Changes to the dialog layout alone do not count as a
new summary.

## Validation and publication

Every pull request receives read-only Python, JavaScript and Windows installer
checks without repository secrets. After merging, the main-push workflow builds
and fully validates amd64 and arm64 once. Native security, installation, recovery,
and matching-source checks remain required before publication. Pull requests
never receive the credentials used to obtain the pinned base and source materials.

The workflow first classifies the complete Git diff. Only explicitly allowlisted
prose and screenshots for an already published version may skip native image
validation. Python, JavaScript and Windows installer checks still run, and the
Actions summary explains which validation path was selected. Build inputs,
dependencies, installers, tests, source locks, security policies and license
materials receive full native validation. Unknown paths, missing diff information
or unavailable release metadata also require full validation. An unpublished
version needs exact-commit native validation even for documentation changes;
no image or source evidence is borrowed from another commit.

Independent OS and Python source downloads use up to four workers. Each source
still passes its original identity, checksum, signature, architecture and coverage
checks, and reports retain their deterministic order. This does not introduce a
persistent source cache or reuse an earlier successful verification result.

Both architectures also run the installer against real Docker containers,
checking startup, HTTP setup cookies and owner-preserving reruns. An independent
Windows job validates PowerShell 5.1 syntax and native filesystem permissions,
locking and launcher behavior in the same main validation run. Full Windows Docker
Desktop, LAN-device tests and sign-in with each supported media server
remain separate checks. See
[development testing](DEVELOPMENT_TESTING.md#installation-platforms).

Native validation retains portable backup, restore, failed-upgrade, and installer
checks. Future releases do not include a host maintenance helper archive or
require helper lifecycle trials or a helper support flag. The
`keep.validated-native-build.v2` and `keep.native-evidence.v2` layouts record that
change explicitly. Earlier layout
records remain readable only with their original evidence bytes and checksums;
historical maintenance reports do not qualify a new release.

Candidate publication runs only from a manual `workflow_dispatch` on `main`, with
`publish_release` set to `true`, confirmation set to `release-stable`, and
`validation_run_id` identifying the successful main-push run for that exact commit.
Main pushes never publish an image, even when `VERSION` changes. Both native
jobs must pass, the tested source commit must still be current main, and the
publisher may use only their retained tested images. `candidate_only` defaults to
`true`: this dispatch stages the two exact native images under temporary registry
tags and retains their original source and evidence bytes, then stops. It creates
no version, commit or stable tag. The manual workflow restores
and verifies the original files; it does not build, rescan or repeat the long native
tests. Published Keep releases and images are public.

Promotion is a separate dispatch with `candidate_only=false`, the original
`candidate_run_id` and `candidate_run_attempt`, and a fresh
`hub_analysis_review` JSON receipt. The original candidate attempt must have
completed successfully on the exact current main commit, with both native
stage/archive jobs, aggregation and main-validation preflight successful and
release publication skipped. Promotion reuses that attempt's original registry
digests and draft assets; it does not restage or rewrite the native evidence.

Version and commit tags are immutable. The publisher verifies the native child
digests in the multi-platform indexes and promotes mutable `stable` last.
An existing version skips new image publication, so a documentation-only change
does not create a new runtime release. Runtime or image-input changes require a
version bump; documentation and release-tooling changes outside the image inputs
do not.

## Release files

Main validation saves each tested image, matching source archive, checksum, and
original security, installation and recovery evidence in an unpublished candidate
draft named for the full source commit and validation run. These draft assets are
available to maintainers; validation never uploads an unapproved image to Docker Hub.
Only a small immutable index is uploaded as an Actions artifact, retained for
90 days. It binds the original producer job and attempt to the draft asset IDs,
sizes and SHA-256 hashes. Large image and source archives stay out of Actions
artifact storage.

Approved publication checks the successful primary-repository main workflow and
its required jobs, verifies the index and original assets, and restores the exact
image configuration. It stages the original source archives and evidence in the
version's separate draft release. Aggregation checks both original build identities,
asset hashes and current publication transfer tags. The publisher checks loaded
image configurations and native manifest digests before creating version or commit
indexes and promoting stable. Original scanner reports must still satisfy the
checked-in review policy. Each exception needed by a matching finding must still
be within its inclusive review deadline on the promotion date; unused expired
exceptions do not block a clean scan. Scanners are not rerun. Candidate staging
verifies the original retained file hashes and reapplies current approval
deadlines before registry access and immediately before uploading each temporary
candidate tag. Revalidation uses
`scripts/review_image.py --check-only` when archiving. Aggregation and final
publication read and verify the original retained report bytes again and apply
the current review policy. The verified reports are reassessed immediately before
each native image or manifest push, including stable, so a queued publication or
UTC date change cannot reuse an earlier deadline decision. The original reports
and review evidence remain byte-for-byte unchanged.

The former standalone `publish_portable.py --execute` path is disabled. Its
read-only tag plan remains available; publication must use the gated candidate
and promotion workflow.

Before promotion, a maintainer must review the actual Docker Hub hosted-analysis
view for each native digest. The completed view must identify the full expected
digest and Linux architecture, have no active filters or suppressed findings,
and explicitly show truthful Critical, High, Medium, Low and Unspecified counts.
Zero remains the default. Only an exact, unexpired verified-fixed false-positive
scope in `scout_exceptions` may pass with nonzero counts; all other findings block.
The two Alpine 3.24 musl r5 reviews require the native package URL from the
original Scout report, including its architecture. The old r3 review is
retired. Pending, unavailable, incomplete or unapproved analysis blocks promotion.
A local scan or `docker scout cves registry://...` result does not
establish that Docker Hub's stored analysis completed.
Docker documents [hosted analysis](https://docs.docker.com/scout/explore/analysis/)
and its [image details view](https://docs.docker.com/scout/explore/image-details-view/),
but the supported Hub API does not document a hosted-analysis status/count
endpoint. This gate therefore records maintainer verification; it does not claim
to query such an API automatically.

The receipt uses `format: keep-hub-analysis-review-v1`,
`review_source: docker-hub-ui`, the exact `image` and `revision`, `reviewed_by`
matching the dispatching GitHub actor,
and a UTC `reviewed_at` timestamp in `YYYY-MM-DDTHH:MM:SSZ` form. Its
`architectures` object must contain exactly `amd64` and `arm64`. Each entry must
contain the matching `platform` (`linux/<architecture>`) and full native `digest`,
`status: complete`, `unfiltered: true`, and a `counts` object with explicit
integer zeros for `critical`, `high`, `medium`, `low`, and `unspecified`.
This v1 format remains zero-only. A reviewed false positive requires
`format: keep-hub-analysis-review-v2`, adding a `findings` list to each
architecture entry. Every finding has exactly `id`, `severity`, `purl`,
`affected_version` and `fixed_version`; all five must match the current approved
scope. Counts must equal the complete findings list by severity, including any
approved finding. Nonzero reviews require the verified original native reports,
signed provenance, reviewed source hashes and successful dependency/runtime
evidence for both architectures. Suppression, relabeling and fabricated zero
counts are not permitted. Both gates reapply current UTC deadlines, including
before every permanent push. Unused expired approvals do not block clean images.
Missing or unknown counts are never interpreted as zero. The review must be no
more than one hour old and cannot be future-dated. It is rechecked immediately
before every permanent image or index push, together with current-main identity
and the original security policy. The exact receipt bytes and checksum are
uploaded and read back as separate publication-run assets before any permanent
tag is pushed. They do not replace the original native evidence.

Read-only deadline checks warn in contributor runs and in the daily/manual
**Review image-exception deadlines** workflow. These warnings are advisory,
including for unused expired exceptions. They do not approve additional risk or
replace native image validation. See [image security](IMAGE_SECURITY.md) for
deadline behavior and dependency replacement requirements.

Maintainers can use **Review vendor runtime candidate** with `qualification`
enabled to test both native images and prepare checked notice bytes on a
maintainer branch. It has read-only repository access and never retains a
promotion image. Failed security review still fails qualification, while checked
source preparation can produce reviewable notice records. Commit the verified
notice union, rebuild, and complete normal main validation before publication.
The seven-day qualification artifact retains original scanner and runtime
reports, installation and recovery proofs, plus checked notice inputs including
source headers awaiting selection.
It contains no image or source archives and cannot authorize promotion.
After committing the checked notice union, disable `prepare_notices` for a
second qualification run. This rebuilds both images and verifies every source
archive member and installed notice. Only its small source manifest is retained;
image eligibility still requires successful complete main validation.

After verification, finalize the version draft as a normal GitHub release,
preserving all assets. Candidate storage remains unpublished. A draft is temporary
staging, not a release for users to install.
GitHub release immutability is enabled for future releases. Attach and verify every
source, checksum, notice and evidence asset before publishing the version draft:
publication locks its assets and source tag. Assets cannot be added, replaced or
deleted afterward; corrections require a new release. Release titles and notes
remain editable. Releases published before this setting was enabled are not
retroactively locked. See [GitHub's immutable-release guidance](https://docs.github.com/en/code-security/concepts/supply-chain-security/immutable-releases).
Finalized release notes, source archives, notices, checksums and
image tags must be accessible without authentication. Source delivery requirements
are described in [source distribution](SOURCE_DISTRIBUTION.md).

Matching source archives and original verification evidence are retained for
every distributed version, independently of container tag cleanup or support
status. CI log expiry is not a source-retention policy. See
[source distribution](SOURCE_DISTRIBUTION.md).

## Branches and merge methods

`main` tracks stable releases. `brspoon/develop` tracks the next release.
Keep both branches protected and require current, passing checks on every
pull request. Choose the merge method by the history the PR carries.

| Change | Target | GitHub merge method |
| --- | --- | --- |
| A feature or fix on a short-lived development branch | `brspoon/develop` | Squash and merge |
| A production fix on a short-lived branch from `main` | `main` | Squash and merge |
| A stable release from tested development work | `main` | Create a merge commit |
| A stable fix or completed release returning to development | `brspoon/develop` | Create a merge commit |

For a release, start from the tested development commit. For a sync, start
from the verified `main` commit. Use a temporary branch for release edits
or conflict resolution. If the target has advanced, merge its latest tip
into that temporary branch, review the result and rerun checks. Preserve
active preview versions and work in progress when bringing back a hotfix.
Keep the merge commit method even when a temporary branch carries the PR.
Squashing or rebasing would lose the link between the two histories.

After a stable release or hotfix, bring `main` back into development by PR
if its tip is missing. Verify the result from freshly fetched branches.

```sh
git fetch origin main brspoon/develop
git rev-list --left-right --count origin/main...origin/brspoon/develop
git diff --stat origin/main origin/brspoon/develop
```

The first count must be zero after synchronization. The second may include
the sync commit itself. With no pending development work, the direct diff
must be empty. Otherwise review every remaining change against the expected
development work. Never reset or force-push a protected branch to clear a count.

## Public previews

Use pull requests into the protected `brspoon/develop` branch for the next
release. Keep production fixes on `main` and bring them back into development
by pull request. Merging a development change publishes nothing. Test new
features in isolation before making the first public beta.

Use **Qualify and publish Keep previews** on `brspoon/develop`. To inspect a
proposed tag set and current retention without building or writing anything, run

```sh
gh workflow run preview.yml --ref brspoon/develop -f operation=plan -f plan_version=3.0.0-beta.1
```

Use a new numbered version such as `3.0.0-beta.1` or `3.0.0-rc.1` in
`VERSION` and the corresponding installer and Compose pins. Leave the stable
installation example on Docker Hub unchanged. Each operation below needs the
same full development commit SHA in `revision`. If the branch advances,
qualify the new head before continuing.

1. Run `validate` with `confirmation=validate-preview`. Check the application,
   Windows installer and both native builds. Retain the exact images, sources,
   notices, test results and scanner evidence in the private validation draft.
2. Run `stage` with `confirmation=stage-preview` and the successful
   `validation_run_id`. This transfers the retained images to temporary
   `preview-transfer-*` tags for hosted review. Record the successful staging
   run ID and attempt. Check both Docker Hub results against the original
   evidence using the same review procedure as stable.
3. After approval, run `release` with `confirmation=release-preview`, the
   same `validation_run_id`, `candidate_run_id`, `candidate_run_attempt`,
   fresh `hub_analysis_review` JSON and reviewed `release_notes`. Verify
   the numbered tag, `preview-sha-<commit>` and finally `preview` resolve to
   the same two tested images. Check that GitHub shows a prerelease on the
   exact commit and the latest stable release is unchanged.

Never reuse a published number. If a run stops after writing any tag, preserve
its evidence and reconcile the registry and GitHub state before proceeding.
Run `python3 scripts/preview_registry.py` with any additional active version
numbers as arguments to review retention. Preserve the latest three previews,
the newest RC, active tests, referenced digests and unreviewed transfers.
This report never deletes tags. Review the complete manifest graph before
any cleanup. Keep the stable rollback inventory separate.

For the final release, change to the numeric version, review the development
changes in a pull request to `main`, create a merge commit and follow the
stable process below using the resulting `main` SHA.
After verifying publication, run `sync` on `main` with its full released SHA
and `confirmation=sync-preview` to point an existing preview at the same
digest. This skips rebuilding and refuses to replace a newer preview with
an older maintenance release. This operation only updates the registry.
Follow [the branch sync procedure](#branches-and-merge-methods) separately
and retain the protected development branch for the next cycle.

## Publishing a validated main commit

1. Wait for the main-push **Validate Keep and publish retained images** run to
   succeed. Copy its numeric run ID from the Actions URL (`/actions/runs/<id>`).
2. Review that commit and its original validation evidence, then obtain publication
   approval. A successful validation run alone does not authorize publication.
3. Select **Run workflow** on `main`, enter that ID as `validation_run_id`, enable
   `publish_release`, keep `candidate_only=true`, and enter `release-stable` as
   confirmation. This existing confirmation value authorizes only the selected
   stage; candidate-only mode cannot promote stable. Leave candidate-run and Hub
   review inputs empty. Wait for the complete candidate dispatch to succeed.
4. Review both exact native digests in Docker Hub and record the complete,
   unfiltered result with truthful counts and exact reviewed false positives,
   if any. Every other finding must be absent. Start another dispatch on the same current main
   commit with the same `validation_run_id`, `publish_release=true`,
   `candidate_only=false`, the successful candidate run and attempt, the fresh
   JSON receipt in `hub_analysis_review`, and confirmation `release-stable`.
5. Review the promotion result and finalize the version draft with its original
   source and evidence assets. Verify public downloads and image identities before
   announcing the release.

Candidate continuation selects one complete successful publication attempt;
mixed or incomplete attempts are rejected. Interrupted candidate publication
retains its temporary images and draft evidence for investigation. Existing
evidence assets and immutable release tags are never replaced to make a retry
pass. If a promotion stops after creating an immutable tag, resolve that partial
publication explicitly before attempting another release; an existing version
still prevents automatic publication.

If a native job fails, investigate the failure and use **Re-run failed jobs** after
it is understood and safe to retry. A successful architecture can retain its
original attempt's image; restoration verifies each architecture's producing job,
attempt and retention steps independently, and requires the entire selected run
to finish successfully. Do not rerun successful jobs just to publish.

Missing, expired, altered or wrong-commit records stop publication. There is no
fallback build or substitution from another commit. When the 90-day index has
expired, explicitly request new main validation before publication. Keep candidate
drafts intact while their validation may be used; deleting one prevents promotion.
Already published versions retain their durable source and evidence assets
independently of candidate/index expiry.

## Build deprecation checks

Keep artifact uploads pinned to the same reviewed Node.js 24 action across
native validation, runtime review and source collection. Preserve the default
ZIP format so existing index downloads still work.

The socket build runs CPython’s configure script but compiles only `_socket`.
Both preparation and release builds must select system libmpdec. Check
config.status because configure can accept a bundled fallback
after printing a warning.
The native jobs check that importing `_decimal` in the finished image loads
the system `libmpdec` matching the module’s reported version.

Cosign 3.1.3 still needs `--experimental-oci11` to request OCI 1.1 signature
lookup during verification. Before removing the deprecated flag, verify that
the replacement discovers the same signatures for the pinned vendor images
and package sources on both architectures. Keep the digest and signing-key
checks in place.

## Temporary validation storage

The **Clean superseded validation drafts** workflow runs after main validation
completes, with a daily catch-up run. It protects all candidates for current main
and the latest usable successful native build, even
when a later documentation commit skipped image validation. It leaves storage
alone while validation or publication is active. Superseded or abandoned failed
candidates are eligible immediately, without an extra grace period. If no
currently usable index remains, it conservatively protects the latest successful
candidate until replacement validation exists.

Older retained builds used the earlier finding-check name and did not produce
the separate dependency-loading report. Cleanup recognizes that exact historical
layout, verifies every original required step and index/asset binding, and treats
the build as unavailable for current qualification. It still protects current-main
candidates and the latest successful fallback. Unknown layouts, missing common
checks, failed gates or changed evidence stop cleanup. Publication always requires
the current complete validation layout.

Cleanup verifies the primary-repository producer, draft namespace, creator,
original indexes and exact provider IDs before removing a candidate's temporary
indexes and draft. It rechecks mutable state before deletion and refuses changed
or ambiguous metadata. It never deletes version releases, their distributed
source/evidence assets, Git tags or registry objects. Cleanup, main validation
and publication share a queue with cancellation disabled.

Maintainers can select **Run workflow** for a read-only inventory. The manual
`execute` input defaults to `false`; enable it only to apply the scoped retention
plan. The local command `python3 scripts/validation_retention.py` also defaults to
an inventory and requires authenticated read access to drafts. Deletion is
restricted to the trusted retention workflow on current main.

### Preview validation drafts

Preview drafts use the `preview-candidate-` prefix. They stay separate from
automatic main cleanup. In **Clean superseded validation drafts**, choose
`preview` and leave **execute** off to review the plan. For a local inventory,
run `python3 scripts/validation_retention.py --preview` with read access to
drafts and Actions artifacts.

The plan protects the development tip, commits used by numbered previews,
the newest usable preview build and drafts with incomplete validation evidence.
Active validation or publication in either channel blocks removal. Check each
remaining draft against test installations and recovery plans before retiring
its private builds.

For an approved cleanup, run the workflow on `main` again with `preview`,
enter the exact comma-separated draft release IDs in `preview_draft_ids`
and enable **execute**. Review the resulting inventory. Only the selected
drafts and their verified Actions indexes are eligible. If a check stops the
run, inspect the remaining evidence before planning another attempt.

## Upgrades and registry retention

Publication does not restart an installation. Operators upgrade both Keep
services together after backing up their data and deployment configuration.
Portable Compose does not install automatic upgrade or backup
schedules. See [upgrades](MIGRATION.md) and [backup and restore](PORTABLE_BACKUP.md).

Only the latest stable release receives fixes. Older release images retained for
rollback are recovery aids, as described in [supported versions](../SUPPORT.md).
Container tag retention does not limit retention of matching source archives,
notices, checksums or original verification evidence.

Before removing temporary registry artifacts, verify their exact tags, digests
and references. Preserve image indexes and native manifests referenced by retained
tags, and leave active or unrecognized build artifacts intact. CI removes only its
own temporary publication tags; see [image security](IMAGE_SECURITY.md) for its
credential boundaries.

## Before announcing a release

Maintainers should verify the release before announcing availability:

- Check the exact source commit's required native tests, current image-security
  review and source/license materials. A passing run for another commit is not
  evidence for this release.
- Record browser, integration, installation and recovery observations separately
  from automated tests. Document any untested platform or deferred manual trial.
- Review repository history, release files, workflow logs and image layers for
  credentials, private data and internal operational records before exposing them.
- Verify branch protections, release/tag permissions and publication credential
  scope.
- Keep GitHub private vulnerability reporting enabled.
  Test the form and maintainer notification with a non-maintainer account before
  accepting external reports. If unavailable, configure and test a confidential
  reporting channel before announcement; never solicit vulnerability details in
  public issues. See [SECURITY.md](../SECURITY.md).
- Verify the documented installer, both architecture images, and every source and
  checksum download without authentication. Finalize staged releases so the linked
  assets are accessible, then check their identities and hashes.

Main's own checks must pass as well as the manually dispatched release workflow.
Publishing an image does not establish that any installation has upgraded.
