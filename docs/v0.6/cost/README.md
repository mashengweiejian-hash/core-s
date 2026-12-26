# G5 · Public cost inputs

These two fixtures are separate from the real-project denominator. [Frozen inputs](frozen.json) pin the source, single edit, manifest, lockfile, SDK and expected proof footprint. Use an LF checkout of the M0 tree and the reviewed SDK. The [offline preparer](../../../scripts/v05/public.py) checks the four cached registry archives against the lockfile. No new trust is granted.

- [Starter](../../../examples/starter/src/lib.rs) keeps the original error guard. The edit reverses the spelling of the equivalent comparison. The full public adapter stays present. Only strict L1 is measured.
- [Concrete call](concrete.rs) uses the standard generic method `Option<u8>::unwrap_or` and a concrete helper with checked addition. The edit changes only the helper increment from one to two. Both versions must analyze the helper and its caller. This exercises an existing standard-library specialization. New support for user-defined generics must be costed separately when the baseline cannot finish.

## M0 comparability check

Use Python 3.12+ with two distinct, already built `cargo-core` executables. Set `RELEASE_CLI` to the published v0.5.0 executable and `DEV_CLI` to the development build. Run from the repository root.

```sh
python3 -B docs/v0.6/cost/check.py --release "$RELEASE_CLI" --dev "$DEV_CLI"
```

Each binary receives its own temporary workspaces, offline sources and empty proof storage. Both use explicit v0.5, native host, default features and development profile. Each case requires a verified initial pass, a direct proof hit, invalidation and full reanalysis after the edit, then restoration of the original snapshot. All four checks require zero suggestion attempts, builds and pool activity. M0 collects **zero** formal timing pairs.

## RC timing definition

Follow [G5](../GATES.md). Keep the original manifest, lockfile and SDK for both sides. Use the same strict invocation as M0, with the candidate selecting v0.6. Keep independent warmed workspaces per binary. In the warm series measure one unchanged check. In the edit series start from a checked original, apply the frozen edit, measure one check, then restore and recheck outside the timer. Time the entire foreground command. Freeze binary hashes, tools, host, inputs and policies before running. Alternate AB and BA for nine pairs per series, reversing the first order for the other fixture. Keep every sample. Stop on any missing proof, invalidation, version or digest mismatch.
