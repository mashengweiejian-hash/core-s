# Core S

Check Rust contracts on save using an explicitly selected local Core S language server. The extension includes no CLI, external JavaScript dependencies, downloads or telemetry.

1. Install the verified VSIX in desktop VS Code 1.85 or later.
2. Set `coreS.executable` in **User Settings** to the absolute path of your trusted `cargo-core` binary outside the workspace. Use the matching development build with LSP revision echo. An older 0.6.0 binary with the same package version cannot substitute for this capability. Prepare the stable Rust toolchain and the project's dependencies offline.
3. Open the local Cargo workspace root. Grant Workspace Trust only if you approve running the project's build tools. Save a Rust file, then inspect the diagnostics and hover over the contract entrypoint.

Use **Core S: Show Contract Witness** and **Core S: Show Affected Entrypoints** to inspect the current result. Edits invalidate evidence. Save all related documents before checking again.

In Restricted Mode, tools stay off. If the server is incompatible, select a compatible installation and run **Core S: Restart Language Server**. Use **Core S: Revoke Core S Trust** to stop this window’s checks. For lasting revocation, remove the grant under Manage Workspace Trust.

The client displays the server's evidence under the frozen v0.6 rules. A missing or stale result does not establish a contract.
