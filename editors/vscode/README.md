# Core S

Check Rust contracts on save using an explicitly selected local Core S language server. The extension includes no CLI, external JavaScript dependencies, downloads or telemetry.

1. Install the verified `core-s-1.0.0.vsix` in desktop VS Code 1.85 or later.
2. Set `coreS.executable` in **User Settings** to the absolute path of your trusted `cargo-core` binary outside the workspace. Use the matching Core S 1.0.0 CLI. The client checks the server version and revision echo before accepting diagnostics. Prepare the stable Rust toolchain and the project's dependencies offline.
3. Open the local Cargo workspace root. Grant Workspace Trust only if you approve running the project's build tools. Save a Rust file, then inspect the diagnostics and hover over the contract entrypoint.

Use **Core S: Show Contract Witness** and **Core S: Show Affected Entrypoints** to inspect the current result. Edits invalidate evidence. Save all related documents before checking again.

In Restricted Mode, tools stay off. If the server is incompatible, select a compatible installation and run **Core S: Restart Language Server**. Use **Core S: Revoke Core S Trust** to stop this window’s checks. For lasting revocation, remove the grant under Manage Workspace Trust.

Host checks use `v1.0` by default. To use the previous stable rules, set `coreS.rules` to `v0.8` in User Settings. Both rules require the 1.0.0 CLI.

For bare-metal checks, select a target in `coreS.bareTarget` and enable `coreS.displayBoundaries`. Under `v1.0`, set `coreS.libraryPackage` to the package name and optionally list comma-separated features in `coreS.features`. The result covers only the selected library. Under `v0.8`, leave both fields empty and choose a target other than softfloat. Clear the target, package, and features to return to host checks.

Bare-metal checks require v3 receipts. The display setting permits display only. Each trusted boundary still requires an external, target-specific owner grant.

A CONDITIONAL workspace includes at least one TRUSTED root. Only PROVED roots count towards the independent proof rate. Edits and target changes withdraw the current result. A missing or stale result does not establish a contract.
