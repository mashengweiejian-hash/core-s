# Core S

Check Rust contracts on save using an explicitly selected local Core S language server. The extension includes no CLI, external JavaScript dependencies, downloads or telemetry.

1. Install the verified `core-s-0.8.0.vsix` in desktop VS Code 1.85 or later.
2. Set `coreS.executable` in **User Settings** to the absolute path of your trusted `cargo-core` binary outside the workspace. Use the matching Core S 0.8.0 CLI. The client checks the server version and revision echo before accepting diagnostics. Prepare the stable Rust toolchain and the project's dependencies offline.
3. Open the local Cargo workspace root. Grant Workspace Trust only if you approve running the project's build tools. Save a Rust file, then inspect the diagnostics and hover over the contract entrypoint.

Use **Core S: Show Contract Witness** and **Core S: Show Affected Entrypoints** to inspect the current result. Edits invalidate evidence. Save all related documents before checking again.

In Restricted Mode, tools stay off. If the server is incompatible, select a compatible installation and run **Core S: Restart Language Server**. Use **Core S: Revoke Core S Trust** to stop this window’s checks. For lasting revocation, remove the grant under Manage Workspace Trust.

Host checks default to v0.8. The extension rejects a 0.7.0 server. To check a bare-metal library, select a bare target in `coreS.bareTarget` and explicitly enable `coreS.displayBoundaries` in User Settings. The server must support the v3 receipt protocol. The setting permits display only. Each trusted boundary still requires an external, target-specific owner grant. Clear the target to return to the v0.8 host check.

A CONDITIONAL workspace includes at least one TRUSTED root. Only PROVED roots count towards the independent proof rate. Edits and target changes withdraw the current result. A missing or stale result does not establish a contract.
