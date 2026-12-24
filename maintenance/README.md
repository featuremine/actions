# Release maintenance

Use maintenance for a same-repository `dev` → `main` pull request that updates
CI or documentation while keeping the released product unchanged. For example,
Titan can supply a missing Windows installer for `v1.0.4` without rebuilding Linux
or macOS. Existing consumers need no changes unless they opt in.

## Request a build

Apply `maintenance` and any desired modifiers to the PR. The latest run must
succeed with the final labels before merge.

| Label | Effect |
| --- | --- |
| `maintenance` | Validate only. No product builds, version bump or draft. |
| `maintenance:windows`, `maintenance:linux`, `maintenance:macos` | Build any combination of supported platforms. |
| `maintenance:all` | Build all platforms configured by the project. |
| `maintenance:publish` | After merge, attach missing assets for the selected platforms. Requires at least one platform. |

For Titan's missing installer, use `maintenance`, `maintenance:windows` and
`maintenance:publish`. Without the last label, installers stay in Actions.
Unknown modifiers and unsupported platforms fail validation. Removing or adding
labels requires another successful run. Never rely on a previously built
artifact after changing the request.

## Eligibility

Both actions require a published `vX.Y.Z` matching `VERSION`. The PR base,
head and merge result must each match that tag outside the following files:

- `.github/workflows/*.yml` and `.github/workflows/*.yaml` directly in that directory
- `README.md`
- Markdown files under `docs/` including subdirectories

Only ordinary non-executable files qualify. Changes to application code, tests,
packaging, dependencies, submodules or `VERSION` require the normal release process.
The optional `maintenance_paths` input takes one exact path per line and can
only narrow this list. Keep workflow review and existing signing environment
protections in place. Workflows themselves run code and can access secrets.

## Integrate the PR workflow

Use the `pull_request` event. Include `opened`, `synchronize`, `reopened`, `labeled`
and `unlabeled` so label changes update the build. Keep concurrency per PR.
Avoid triggering a second release build for unrelated labels by filtering
label events **before** the workflow's build and release steps.

These excerpts show the shared wiring. Retain the project's runner setup,
dependency installation, build flags and credentials.

```yaml
utility:
  runs-on: ubuntu-24.04
  outputs:
    release-check: ${{ steps.check.outputs.release-check }}
    source-sha: ${{ steps.check.outputs.source-sha }}
    artifact-prefix: ${{ steps.check.outputs.artifact-prefix }}
    build-windows: ${{ steps.check.outputs.build-windows }}
    build-linux: ${{ steps.check.outputs.build-linux }}
    build-macos: ${{ steps.check.outputs.build-macos }}
  steps:
    - id: check
      uses: featuremine/actions/utility@v9
      with:
        gh_token: ${{ secrets.GITHUB_TOKEN }}
        utility_token: ${{ secrets.UTILITY_COMMIT_TOKEN }}
        maintenance: true
        maintenance_platforms: windows,linux,macos
```

`release-check` is `regular`, `release` or `maintenance`. On ordinary PRs the
Linux and Windows flags are true. The macOS flag is true for releases.
On maintenance PRs only requested flags are true. Compare each output
explicitly to the string `'true'`. The additional outputs `release-tag` and
`publish-missing` identify the existing release and publication request.

```yaml
build-windows:
  needs: utility
  if: needs.utility.outputs.build-windows == 'true'
  runs-on: windows-2025-vs2026
  steps:
    - uses: actions/checkout@v6
      with:
        ref: ${{ needs.utility.outputs.source-sha }}
        submodules: recursive
    # Preserve project setup and CMake options here.
    - uses: featuremine/actions/package/build@v9
      with:
        gh_token: ${{ secrets.GITHUB_TOKEN }}
        maintenance_source: ${{ needs.utility.outputs.source-sha }}
        upload: ${{ needs.utility.outputs.release-check == 'release' }}
    - uses: actions/upload-artifact@v4
      with:
        name: ${{ needs.utility.outputs.artifact-prefix && format('{0}-windows', needs.utility.outputs.artifact-prefix) || 'installers-build-windows' }}
        path: build/output/titan-*-Windows-*.exe
        if-no-files-found: error
```

The maintenance checkout uses the original tag's commit. The build action
checks that commit and requires `upload: false` when `maintenance_source` is
set. Normal builds get an empty ref and use the usual checkout. Projects
remain responsible for pinning external dependencies and validating installers.

Use one artifact per selected platform named `<artifact-prefix>-<platform>`.
Include exactly the configured assets at the artifact root. For macOS, stage
the final signed and notarized files, keep direct release uploads disabled
during maintenance and allow the notarization job to run when Linux is
intentionally skipped. Preserve normal release dependencies and signing gates.

## Integrate the post-merge workflow

Run `release` on `pull_request` with `types: [closed]` after a merge to `main`.
Use the same platform and optional path configuration as the utility job.
Both actions use Python 3, Git and the GitHub CLI on the utility/release runner.

```yaml
publish-release:
  if: github.event.pull_request.merged && github.base_ref == 'main'
  runs-on: ubuntu-24.04
  permissions:
    actions: read
    contents: write
  steps:
    - uses: featuremine/actions/release@v9
      with:
        gh_token: ${{ secrets.GITHUB_TOKEN }}
        maintenance: true
        maintenance_platforms: windows,linux,macos
        maintenance_workflow: cmake-pr.yml
        maintenance_assets: |
          {
            "windows": ["titan-{version}-Windows-AMD64.exe"],
            "linux": ["titan-{version}-Linux-x86_64.AppImage"],
            "macos": ["titan-{version}-Darwin-arm64.pkg"]
          }
```

Use exact basenames with a literal `{version}` placeholder, without a leading
`v` in the substituted number. Configure every platform that can publish.
The release action checks the successful PR workflow for the exact head SHA.
The artifact name binds the repository, PR, head, release ID, source commit,
platforms and publication labels. The action validates all selected file sets
before uploading anything. Existing names are skipped. Missing or expired
artifacts, empty files and immutable upload targets fail the job.
Maintenance never publishes a draft, mirrors to a destination or uploads wheels
to PyPI. Standard version bumps keep the existing draft publication path.

## Local tests

With PyYAML installed, run
`python3 -B -m unittest discover -s tests -p test_maintenance.py -v` from the
repository root. Fixtures use temporary Git repositories and a simulated GitHub CLI.
