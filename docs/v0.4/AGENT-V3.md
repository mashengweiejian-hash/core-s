# core.agent.v3 · M2 local contract

Use `--rules v0.4 --schema core.agent.v3 --json` together. A consumer must check the schema, command, snapshot, workspace status, **target** evidence and process status independently. Older schemas refuse workspaces that declare mixed mode or trust proposals. For the v0.4.0 advisory and invariant extensions, see the [release protocol](../protocol.md).

| Command | Additional fields and semantics |
|---|---|
| check | `workspace_status`, `coverage`, `roots` (canonical ID to root summary), `inventory` (unique support and skipped names, expansion sites), `diagnostics` |
| query | `result` is the symbol row including `evidence` and `boundaries`. Exit 0 means an index lookup succeeded. |
| impact | `result` contains reverse calls, `dependent_roots`, `recheck`, `roots` with full witness sets. A boundary is addressed with `boundary:<id>`. |
| verify / replay | `l1`, `l2` and `workspace_status` remain distinct. A verified target may run independently. A conditional or unproved target gets `NOT_RUN`. |

Without a waiver, `strict_exit_code` and `effective_exit_code` match the actual process exit. With a waiver, only `effective_exit_code` matches it. Workspace status ordering is ERROR (3), REJECT (1), UNKNOWN (2), CONDITIONAL (2), PASS (0). Query/impact success and BOUNDED_PASS are command results only. STALE (2) returns no prior evidence. Failed inventory has `coverage.complete=false` with no ratios. Complete coverage has `N,R,V,T,U,F,support,skipped,generated,V_over_R,V_over_N`. Ratios with zero denominators are null. Expansion sites do not contribute to N. Roots have priority over support. A source root has one state among `verified`, `trusted_boundary`, `unknown` and `violation`.

Each local boundary row carries `id,version,digest,requires,sites,reason`. Sites retain source span and call path. Only authorized direct calls may use assumed effects. Unknown external calls remain unresolved. Conditional and failed evidence only lives in a fresh command index. M2 never writes a v3 proof cache or proposes repairs from mixed evidence. Missing capability is not an exhaustive empty suggestion set.

The full local response is private. For restricted consumers the M2 projection is a separate allowlist over previously authenticated local responses. It retains only permitted roots, permitted boundary IDs, restricted evidence and `permitted_subset` counts. Hidden dependencies never strengthen evidence. The M3 agent workflow and advisory mode are out of scope.
