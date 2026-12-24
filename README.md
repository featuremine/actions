# actions
common Featuremine github actions

## Release maintenance

[Maintenance builds](maintenance/README.md) let a project merge CI and documentation
changes without a version bump, select platforms to rebuild from a published tag,
and optionally add missing GitHub release assets after merge. Maintenance is
disabled by default.

## macOS signing and notarization

See the [macOS actions guide](macos/README.md) for reusable Developer ID signing
setup, Apple notarization, organization configuration, and usage examples.

## CMake package builds

`package/build` configures CMake, builds the selected configuration and runs CTest
on Windows, Linux and macOS. Set up Python before calling the action.

- `cmake_version`: optional exact version installed with pip. Empty (the default)
  uses the CMake already on PATH.
- `cmake_generator`: optional generator name, such as `Visual Studio 18 2026`.
  Empty (the default) preserves CMake's generator selection. Windows uses x64
  for the default/Visual Studio generator; other generators use their toolchain.
- `build_type` selects both the build and CTest configuration (default `Release`).
- `jobs` controls `cmake --build --parallel` (default `2`).
- `wheel: true` also installs `setuptools` and `wheel` on Windows.
- Existing `docs`, `wheel`, `extra_options` and `upload` inputs remain supported.
  Set `upload: false` for build/test-only jobs.

The `Test package build action` workflow checks command arguments and a minimal
CMake/CTest project on all three operating systems. To run locally, install
PyYAML and run `python -m unittest discover -s tests -p test_package_build.py -v`
with Bash, CMake and a suitable native build tool on PATH.

## building containers

Maintain the runner Dockerfiles in `assets/ci/images/` in
`featuremine/ansible-playbooks`. See the
[runner image build and publish instructions](https://github.com/featuremine/ansible-playbooks/blob/main/assets/ci/README.md#build-and-publish-an-image).
