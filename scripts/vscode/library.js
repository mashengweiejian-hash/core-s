'use strict';

// Exercise the shipped receipt filter with real saved-workspace LSP messages.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { matchesEvidence } = require('../../editors/vscode/client');
const replies = JSON.parse(fs.readFileSync(0, 'utf8'));
assert.equal(replies.length, 4);
for (const response of replies) {
    const { target, library } = response;
    const folder = { rules: 'v1.0', target, library };
    const accepts = (p, choice = library) => matchesEvidence(folder, p, 'PASS', { ...folder, library: choice });
    assert(accepts(response));
    assert(!accepts({ ...response, rules: 'v0.8' }));
    assert(!accepts({ ...response, target: '' }));
    assert(!accepts({ ...response, library: { ...library, package: 'different' } }));
    assert(!accepts(response, { ...library, features: 'different' }));
    const scope = { ...response.coverage.scope, workspace_complete: true };
    assert(!accepts({ ...response, coverage: { ...response.coverage, scope } }));
    for (const prior of replies) {
        if (prior.target !== target || prior.library.package !== library.package ||
            prior.library.features !== library.features) assert(!accepts(prior));
    }
}

for (const rules of ['v0.8', 'v1.0']) {
    const host = { rules, target: '' };
    const other = { rules: rules === 'v1.0' ? 'v0.8' : 'v1.0', target: '' };
    assert(matchesEvidence(host, { rules }, 'PASS', host));
    assert(!matchesEvidence(host, { rules }, 'PASS', other));
    assert(!matchesEvidence(host, { rules: other.rules }, 'PASS', host));
    assert(!matchesEvidence(host, { rules }, 'CONDITIONAL', host));
}
