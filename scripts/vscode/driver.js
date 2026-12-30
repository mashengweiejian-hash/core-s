'use strict';

// Installed in an isolated test profile as a separate extension. This driver is
// never shipped to users. Exercise the VS Code document, not a mock editor.
const vscode = require('vscode');
const path = require('node:path');
const fs = require('node:fs');
const { setTimeout: delay } = require('node:timers/promises');

const id = 'core-s.core-s';
const { workspace, window, commands, languages } = vscode;
const terminal = new Set(['PASS', 'REJECT', 'UNKNOWN']);
const chain = ['meter::enqueue', 'meter::emit::<meter::Buffer>',
    '<meter::Buffer as meter::Sink>::put', '::std::vec::Vec::push'];

function check(value, code) {
    if (!value) throw new Error(code);
}

async function until(get, code, timeout = 15000) {
    const limit = Date.now() + timeout;
    while (Date.now() < limit) {
        const result = get();
        if (result) return result;
        await delay(25);
    }
    throw new Error(code);
}

function gone(pid) {
    try { process.kill(pid, 0); return false; }
    catch (err) { return err.code === 'ESRCH'; }
}

function range(doc, token, from = 0) {
    const i = doc.getText().indexOf(token, from);
    check(i >= 0, 'FIXTURE_TOKEN');
    return new vscode.Range(doc.positionAt(i), doc.positionAt(i + token.length));
}

function point(p) {
    return [p.line, p.character];
}

function same(a, b) {
    return a && a.line === b.line && a.character === b.character;
}

function diagnosticCode(item) {
    return typeof item.code === 'object' ? item.code.value : item.code;
}

function diagnostics(uri) {
    return languages.getDiagnostics(uri).filter(d => d.source === 'Core S');
}

async function hover(uri, pos) {
    const results = await commands.executeCommand('vscode.executeHoverProvider', uri, pos);
    return (results || []).flatMap(item => item.contents)
        .map(data => typeof data === 'string' ? data : data.value)
        .join('\n').replaceAll('\\', '');
}

async function cannotJump(api, item) {
    let jumped = false;
    try { jumped = await api.jump(item); } catch { return; }
    check(jumped === false, 'STALE_JUMP');
}

async function exerciseQueue(api, doc, editor, input, record) {
    const { good, bad, guard, targets, expected } = input;
    const uri = doc.uri;
    const state = () => api.state(uri);
    const [arm, x86] = targets;
    const cfg = () => workspace.getConfiguration('coreS');
    const setting = (key, val) => cfg().update(key, val, vscode.ConfigurationTarget.Global);
    const empty = () => !state().snapshot && !state().coverage && !diagnostics(uri).length;
    const ready = async (target, old) => {
        const s = await until(() => {
            const x = state();
            return x.status === 'STALE' && x.epoch && x.pid && x.target === target &&
                x.epoch !== old?.epoch && x.version === doc.version && x;
        }, 'TARGET_AUTHORITY', 30000);
        check(empty(), 'STALE_DISPLAY');
        if (old) await until(() => gone(old.pid), 'OLD_SERVER');
        // Keep even a short-lived session alive until the independent
        // process observer has seen its launch in this editor's tree.
        const ticket = path.join(process.env.CORE_G4, 'observe-' + s.pid);
        fs.writeFileSync(ticket, '', { flag: 'wx', mode: 0o600 });
        await until(() => fs.existsSync(ticket + '.seen'), 'OBSERVE_LAUNCH');
        check(state().pid === s.pid && state().epoch === s.epoch && empty(), 'SESSION_CHANGED');
        record('grant', s, { target });
    };
    async function save(target, variant) {
        const removed = variant === 'removed';
        const source = removed ? bad : good;
        const before = state();
        const ref = expected[target][variant];
        const text = doc.getText();
        check(!doc.isDirty && text !== source && before.target === target, 'ORIGIN');
        let first;
        const listener = workspace.onDidChangeTextDocument(e => {
            if (!first && e.document === doc && e.contentChanges.length)
                first = { ...state(), cleared: empty(), dirty: doc.isDirty };
        });
        try {
            check(await editor.edit(b => removed ? b.delete(range(doc, guard)) :
                b.replace(new vscode.Range(doc.positionAt(0), doc.positionAt(text.length)), source)), 'EDIT');
        } finally { listener.dispose(); }
        check(first?.cleared && first.dirty && first.status === 'DRAFT' && first.version === doc.version &&
            doc.getText() === source && empty(), 'RETRACT');
        record('draft', first, { target, cleared: true });
        check(!(await hover(uri, range(doc, 'front').start)).includes('Evidence: L1'), 'DRAFT_HOVER');
        check(await doc.save() && fs.readFileSync(uri.fsPath, 'utf8') === source, 'SAVE');
        const s = await until(() => {
            const v = state();
            if (['ERROR', 'INCOMPATIBLE', 'DISCONNECTED', 'RESTRICTED'].includes(v.status))
                throw new Error('OS_' + v.status);
            if (v.snapshot && v.status !== ref.status) throw new Error('OS_GRADE_' + v.status);
            return v.status === ref.status && v.version === doc.version &&
                diagnostics(uri).filter(d => diagnosticCode(d) === 'trusted_boundary').length === 2 &&
                (!removed || diagnostics(uri).some(d => diagnosticCode(d) === 'PANIC')) && v;
        }, 'OS_SAVED', 120000);
        check(s.target === target && s.epoch === before.epoch && s.generation > before.generation &&
            s.pid === before.pid && s.snapshot === ref.snapshot, 'COLD_IDENTITY');
        const c = s.coverage;
        check(c.R === 8 && c.T === 2 && c.U === 0 && c.F === (removed ? 2 : 0) &&
            c.V === (removed ? 4 : 6), 'COVERAGE');
        for (const [name, family] of [['dequeue', 'spin'], ['irq_enqueue', 'irq']]) {
            const h = await hover(uri, range(doc, name).start);
            check(['TRUSTED (T)', family, target, 'v0.8'].every(x => h.includes(x)), 'GUARD_HOVER');
        }
        record(variant, s, { target, counts: [c.V, c.T, c.U, c.F], input: ref.input });
        if (!removed) {
            check((await hover(uri, range(doc, 'front').start)).includes('PROVED (V)'), 'PROOF');
            return;
        }
        const read = range(doc, 'q.ring[q.head]');
        const w = await api.witness(uri, range(doc, 'front').start);
        check(w?.code === 'PANIC' && w.complete && w.snapshot === s.snapshot &&
            w.hops.length === 2 && w.hops[0].symbol === 'console_queue::front' &&
            w.hops[1].symbol === 'console_queue::peek', 'OS_WITNESS');
        check(diagnostics(uri).some(d => diagnosticCode(d) === 'PANIC' &&
            d.message.includes('OUT_OF_BOUNDS') && d.range.intersection(read) &&
            !d.range.intersection(read).isEmpty && same(d.range.start, w.site.range.start)), 'OS_SITE');
        const callers = await api.impact(uri, range(doc, 'peek').start);
        check(callers?.direct.some(d => d.symbol === w.hops[0].symbol), 'OS_REVERSE');
        check(await api.jump(w.hops[1]), 'OS_JUMP');
        await until(() => window.activeTextEditor.selection.start.isEqual(range(doc, 'peek').start), 'OS_LOC');
        record('shortest', s, { target, path: w.hops.map(d => d.symbol), site: point(w.site.range.start) });
        return w.hops[1];
    }

    if (input.phase === 'edit') {
        await ready(arm);
        await save(arm, 'saved');
        for (const target of targets) {
            if (target === x86) {
                const old = state();
                await setting('bareTarget', x86);
                await ready(x86, old);
            }
            const item = await save(target, 'removed');
            await save(target, 'saved');
            await cannotJump(api, item);
        }
        const last = state();
        await setting('bareTarget', arm);
        await ready(arm, last);
        await setting('displayBoundaries', false);
        await until(() => !state().pid && state().status === 'RESTRICTED' && empty(), 'DISPLAY_REVOKE');
        record('display-denied', state());
        await setting('displayBoundaries', true);
        await ready(arm);
    } else {
        await ready(arm);
        const previous = JSON.parse(fs.readFileSync(path.join(process.env.CORE_G4, 'edit.json'), 'utf8'));
        check(previous.ok && previous.events.every(e => e.epoch !== state().epoch), 'RELOAD_EPOCH');
        await until(() => previous.pids.every(gone), 'RELOAD_PROCESS');
        await save(arm, 'removed');
        await save(arm, 'saved');
        const old = state();
        await commands.executeCommand('coreS.revoke');
        await until(() => gone(old.pid) && !state().pid && state().status === 'RESTRICTED', 'REVOKE');
        check(empty() && !(await hover(uri, range(doc, 'dequeue').start)).includes('TRUSTED (T)'), 'REVOKED');
        record('revoked', state());
    }
}

async function exerciseBoard(api, doc, editor, input, record) {
    const { targets, expected } = input;
    const uri = doc.uri;
    const state = () => api.state(uri);
    const [arm] = targets;
    const cfg = () => workspace.getConfiguration('coreS');
    const setting = (key, val) => cfg().update(key, val, vscode.ConfigurationTarget.Global);
    const empty = () => !state().snapshot && !state().coverage && !diagnostics(uri).length;
    const ready = async (target, old) => {
        const s = await until(() => {
            const x = state();
            return x.status === 'STALE' && x.epoch && x.pid && x.target === target &&
                x.epoch !== old?.epoch && x.version === doc.version && x;
        }, 'TARGET_AUTHORITY', 30000);
        check(empty(), 'STALE_DISPLAY');
        if (old) await until(() => gone(old.pid), 'OLD_SERVER');
        // Keep even a short-lived session alive until the independent
        // process observer has seen its launch in this editor's tree.
        const ticket = path.join(process.env.CORE_G4, 'observe-' + s.pid);
        fs.writeFileSync(ticket, '', { flag: 'wx', mode: 0o600 });
        await until(() => fs.existsSync(ticket + '.seen'), 'OBSERVE_LAUNCH');
        check(state().pid === s.pid && state().epoch === s.epoch && empty(), 'SESSION_CHANGED');
        record('grant', s, { target });
    };
    const { sources } = input;
    async function reload(target, key, value) {
        const old = state();
        await setting(key, value);
        await ready(target, old);
        check(empty(), 'PREVIOUS_AUTHORITY');
    }

    async function save(target, variant) {
        const source = sources[variant];
        const ref = expected[target][variant];
        const before = state();
        check(!doc.isDirty && before.target === target, 'ORIGIN');
        let first;
        const listener = workspace.onDidChangeTextDocument(e => {
            if (!first && e.document === doc && e.contentChanges.length)
                first = { ...state(), cleared: empty(), dirty: doc.isDirty };
        });
        try {
            if (doc.getText() === source)
                check(await editor.edit(b => b.insert(doc.positionAt(0), '\n')), 'TOUCH');
            check(await editor.edit(b => b.replace(new vscode.Range(doc.positionAt(0),
                doc.positionAt(doc.getText().length)), source)), 'EDIT');
        } finally { listener.dispose(); }
        check(first?.cleared && first.dirty && first.status === 'DRAFT' && empty(), 'RETRACT');
        record('draft', first, { target, cleared: true });
        check(!(await hover(uri, range(doc, 'front').start)).includes('Evidence: L1'), 'DRAFT_HOVER');
        check(await doc.save() && fs.readFileSync(uri.fsPath, 'utf8') === source, 'SAVE');
        const s = await until(() => {
            const x = state();
            if (['ERROR', 'INCOMPATIBLE', 'DISCONNECTED', 'RESTRICTED'].includes(x.status))
                throw new Error('BOARD_' + x.status);
            if (x.snapshot && x.status !== ref.status) throw new Error('BOARD_GRADE_' + x.status);
            return x.status === ref.status && x.version === doc.version &&
                diagnostics(uri).filter(d => ['verified', 'trusted_boundary', 'violation', 'unknown']
                    .includes(diagnosticCode(d))).length === x.coverage.R && x;
        }, 'BOARD_SAVED', 120000);
        check(s.target === target && s.epoch === before.epoch && s.generation > before.generation &&
            s.pid === before.pid && s.snapshot === ref.snapshot, 'COLD_IDENTITY');
        const c = s.coverage;
        check(c.scope.selected.package === 'logic' && c.scope.workspace_complete === false &&
            c.scope.uncovered.some(x => x.target.package === 'boot' && x.target.kind[0] === 'bin') &&
            c.scope.features.includes('proof') === (variant !== 'off') &&
            ref.counts.every((n, i) => n === c['VTUF'[i]]), 'BOARD_SCOPE');
        for (const [symbol, grade] of Object.entries(ref.grades)) {
            const pos = range(doc, 'fn ' + symbol.split('::').at(-1) + '(').start.translate(0, 3);
            check(diagnostics(uri).some(d => d.message.includes(symbol + ' ' + grade) &&
                d.range.contains(pos)), 'GRADE_LOCATION');
        }
        const { isDeepStrictEqual } = require('node:util');
        check(isDeepStrictEqual(JSON.parse(JSON.stringify(c.scope)), ref.scope), 'COLD_SCOPE');
        // The fixture is ASCII. LSP UTF-16 offsets and source byte positions
        // coincide here. Multiple roots can share one failing statement.
        check(Buffer.byteLength(source) === source.length, 'COLUMN_ENCODING');
        for (const issue of ref.issues) {
            check(diagnostics(uri).some(d => diagnosticCode(d) === issue.code &&
                d.message.includes(issue.reason) && doc.offsetAt(d.range.start) === issue.start &&
                doc.offsetAt(d.range.end) === issue.end), 'COLD_DIAGNOSTIC');
        }
        const h = await hover(uri, range(doc, 'dispatch').start);
        check(['TRUSTED (T)', 'spin', target, 'v1.0'].every(x => h.includes(x)), 'GUARD_HOVER');
        record(variant, s, { target, counts: [c.V, c.T, c.U, c.F], input: ref.input });
        if (variant === 'saved')
            check((await hover(uri, range(doc, 'front').start)).includes('PROVED (V)'), 'PROOF');
        if (variant !== 'bounds') return;
        const site = range(doc, 'q.slots[slot]');
        const w = await api.witness(uri, range(doc, 'front').start);
        check(w?.code === 'PANIC' && w.complete && w.snapshot === s.snapshot &&
            w.hops.length === 2 && w.hops[0].symbol === 'logic::front' &&
            w.hops[1].symbol === 'logic::peek', 'BOARD_WITNESS');
        check(diagnostics(uri).some(d => diagnosticCode(d) === 'PANIC' &&
            d.message.includes('OUT_OF_BOUNDS') && d.range.intersection(site) &&
            !d.range.intersection(site).isEmpty && same(d.range.start, w.site.range.start)), 'BOARD_SITE');
        const callers = await api.impact(uri, range(doc, 'peek').start);
        check(callers?.direct.some(d => d.symbol === w.hops[0].symbol), 'BOARD_REVERSE');
        check(await api.jump(w.hops[1]), 'BOARD_JUMP');
        record('shortest', s, { target, path: w.hops.map(d => d.symbol), site: point(w.site.range.start) });
        return w.hops[1];
    }

    // Withhold an actual response in this test host only. Do not change the
    // installed package, its protocol or the returned payload.
    async function switchLibrary(target) {
        const ext = vscode.extensions.getExtension(id);
        // Drive the module already used by the installed extension. On
        // Windows an absolute require with a different drive-letter case
        // can instantiate a second class, leaving the real request untouched.
        const physical = file => {
            const real = fs.realpathSync.native(file);
            return process.platform === 'win32' ? real.toLowerCase() : real;
        };
        const expectedFile = physical(path.join(ext.extensionPath, 'client.js'));
        const loaded = Object.values(require.cache).filter(m => m?.loaded && typeof m.filename === 'string' &&
            path.basename(m.filename) === 'client.js' && fs.existsSync(m.filename) &&
            physical(m.filename) === expectedFile);
        check(loaded.length === 1 && typeof loaded[0].exports.Client === 'function', 'ACTIVE_CLIENT');
        const proto = loaded[0].exports.Client.prototype;
        const issued = state();
        let intercepted = false;
        let received = false;
        let completed = false;
        const request = proto.request;
        let release;
        let pending;
        try {
            proto.request = async function (method, params) {
                if (method !== 'core/impact' || params.snapshot !== issued.snapshot ||
                    params.epoch !== issued.epoch || params.generation !== issued.generation)
                    return request.call(this, method, params);
                intercepted = true;
                const result = await request.call(this, method, params);
                received = result?.snapshot === issued.snapshot && result.epoch === issued.epoch &&
                    result.generation === issued.generation && result.direct?.some(x => x.symbol === 'logic::front');
                if (received && !release) await new Promise(done => { release = done; });
                return result;
            };
            pending = api.impact(uri, range(doc, 'peek').start).finally(() => { completed = true; });
            await until(() => intercepted || completed, 'REQUEST_START');
            check(intercepted, 'NO_IMPACT_REQUEST');
            await until(() => release || completed, 'LATE_REPLY');
            check(received && release && !completed, 'NO_REAL_RESPONSE');
            await reload(target, 'libraryPackage', 'other');
            release();
            check(!(await pending) && empty(), 'LATE_ACCEPTED');
        } finally {
            proto.request = request;
            release?.();
        }
        record('late-dropped', state(), { target, received, previous: issued.snapshot });
        const other = vscode.Uri.joinPath(workspace.workspaceFolders[0].uri, 'other', 'src', 'lib.rs');
        const alt = await workspace.openTextDocument(other);
        const view = await window.showTextDocument(alt, { preview: false });
        const original = alt.getText();
        check(await view.edit(b => b.insert(alt.positionAt(0), '\n')), 'OTHER_EDIT');
        check(await view.edit(b => b.delete(new vscode.Range(alt.positionAt(0), alt.positionAt(1)))) &&
            alt.getText() === original && await alt.save(), 'OTHER_SAVE');
        await until(() => state().coverage?.scope?.selected.package === 'other' &&
            state().status === 'PASS' && diagnostics(other).length, 'OTHER_SCOPE', 60000);
        check(!diagnostics(uri).length && (await hover(other, range(alt, 'idle').start)).includes('PROVED (V)'), 'OTHER_HOVER');
        record('other', state(), { target });
        editor = await window.showTextDocument(doc, { preview: false });
        await reload(target, 'libraryPackage', 'logic');
        check(!diagnostics(other).length, 'OTHER_RETRACT');
    }

    await ready(arm);
    if (input.phase === 'edit') {
        for (const target of targets) {
            if (target !== arm) await reload(target, 'bareTarget', target);
            await save(target, 'saved');
            for (const variant of ['endian', 'copy', 'bounds', 'opaque', 'locked', 'lost']) {
                const item = await save(target, variant);
                await save(target, 'saved');
                if (item) await cannotJump(api, item);
            }
            await reload(target, 'features', '');
            await save(target, 'off');
            await reload(target, 'features', 'proof');
            await save(target, 'saved');
            await switchLibrary(target);
            await save(target, 'saved');
            const old = state();
            await setting('displayBoundaries', false);
            await until(() => gone(old.pid) && !state().pid && state().status === 'RESTRICTED' && empty(), 'DISPLAY_REVOKE');
            record('display-denied', state(), { target });
            await setting('displayBoundaries', true);
            await ready(target);
        }
        await reload(arm, 'bareTarget', arm);
    } else {
        const previous = JSON.parse(fs.readFileSync(path.join(process.env.CORE_G4, 'edit.json'), 'utf8'));
        check(previous.ok && previous.events.every(e => e.epoch !== state().epoch), 'RELOAD_EPOCH');
        await until(() => previous.pids.every(gone), 'RELOAD_PROCESS');
        for (const target of targets) {
            if (target !== arm) await reload(target, 'bareTarget', target);
            await save(target, 'saved');
            const old = state();
            await commands.executeCommand('coreS.revoke');
            await until(() => gone(old.pid) && !state().pid && state().status === 'RESTRICTED', 'REVOKE');
            check(empty() && !(await hover(uri, range(doc, 'dispatch').start)).includes('TRUSTED (T)'), 'REVOKED');
            record('revoked', state(), { target });
            await commands.executeCommand('coreS.restart');
            await ready(target, old);
            await save(target, 'saved');
            record('reconnected', state(), { target });
        }
        await reload(arm, 'bareTarget', arm);
    }
}

// Edit only at a verified step of this controlled public fixture.
async function exercise(api, doc, editor, fixtures, record, resultDir) {
    const uri = doc.uri;
    const { good, bad, dynamic, both, phase } = fixtures;
    const state = () => api.state(uri);
    const codes = () => diagnostics(uri).map(diagnosticCode).sort();
    const empty = () => check(!diagnostics(uri).length, 'RESIDUAL_DIAGNOSTIC');
    const waitState = (status, timeout) => until(() => {
        const s = state();
        return s?.status === status && s;
    }, 'WAIT_' + status, timeout);

    async function change(name, before, after, expected, wanted, edit) {
        check(!doc.isDirty && doc.getText() === before, 'EDIT_ORIGIN');
        const v = doc.version;
        const base = state();
        let seen;
        // Observe the very first change callback, before any save or timer. The
        // installed product's listeners were registered before this observer.
        const sub = workspace.onDidChangeTextDocument(evt => {
            if (!seen && evt.document === doc && evt.contentChanges.length)
                seen = { ...state(), codes: codes(), dirty: doc.isDirty, versionSeen: doc.version };
        });
        try {
            const ok = await editor.edit(edit || (builder => {
                builder.replace(new vscode.Range(doc.positionAt(0), doc.positionAt(before.length)), after);
            }));
            check(ok, 'EDIT_FAILED');
        } finally {
            sub.dispose();
        }
        check(doc.version > v && doc.isDirty && doc.getText() === after, 'EDIT_MISMATCH');
        check(seen && seen.dirty && seen.versionSeen === doc.version && !seen.codes.length &&
            ['STALE', 'DRAFT'].includes(seen.status) && !seen.snapshot, 'FIRST_PAINT');
        check(!terminal.has(state().status), 'DRAFT_REACTIVATED');
        record(name + '-unsaved', seen, { dirty: true, version: doc.version, diagnostics: [] });
        empty();
        check(!(await hover(uri, range(doc, 'enqueue').start)).includes('Evidence: L1'), 'DRAFT_HOVER');
        check(await doc.save(), 'SAVE_FAILED');
        check(!doc.isDirty && fs.readFileSync(uri.fsPath, 'utf8') === after, 'DISK_MISMATCH');
        const done = await until(() => {
            const s = state();
            if (['DISCONNECTED', 'INCOMPATIBLE', 'ERROR'].includes(s.status))
                throw new Error('CHECK_FAILED');
            if (s.status !== expected || s.version !== doc.version ||
                JSON.stringify(codes()) !== JSON.stringify(wanted)) return false;
            return s;
        }, 'SAVED_' + expected, 120000);
        check(done.snapshot && done.epoch === base.epoch && Number.isInteger(done.generation) &&
            done.generation > base.generation && done.text && done.text.includes(expected), 'SAVED_IDENTITY');
        check(Number.isInteger(done.pid) && done.pid > 1 && done.pid === base.pid, 'PROCESS_CHANGE');
        record(name, done, { dirty: false, diagnostics: codes() });
        return done;
    }

    async function verified(rules) {
        const h = await hover(uri, range(doc, 'enqueue').start);
        check(['no_alloc', 'no_panic', 'L1 verified', rules, 'Scope'].every(q => h.includes(q)), 'PROOF_HOVER');
        empty();
    }

    async function checkUnknown() {
        const issue = diagnostics(uri).find(d => diagnosticCode(d) === 'UNKNOWN');
        check(issue?.severity === vscode.DiagnosticSeverity.Warning &&
            issue.message.includes('UNSUPPORTED_SIGNATURE'), 'MISSING_UNKNOWN');
        const w = await api.witness(uri, range(doc, 'enqueue').start);
        check(w && w.code === 'UNKNOWN' && !w.complete && w.missing &&
            w.hops.length === 2 && w.hops[0].symbol === chain[0] &&
            w.hops[1].symbol === 'meter::emit', 'UNKNOWN_EDGE');
    }

    check([good, bad, dynamic, both].every(x => typeof x === 'string' && x.length > 0), 'BAD_INPUT');
    await until(() => {
        const s = state();
        return ['STALE', 'DRAFT'].includes(s.status) && !!s.epoch && !!s.pid;
    }, 'SYNCHRONIZE');
    record('ready', state(), { version: doc.version });
    empty();
    if (phase === 'reload') {
        const old = JSON.parse(fs.readFileSync(path.join(resultDir, 'edit.json'), 'utf8'));
        check(old.ok && old.events.every(e => e.epoch !== state().epoch), 'RELOAD_EPOCH');
        await until(() => old.pids.every(gone), 'RELOAD_PROCESS');
        const current = await change('after-reload', both, good, 'PASS', []);
        await verified('v0.8');
        await commands.executeCommand('coreS.revoke');
        const restricted = await waitState('RESTRICTED');
        check(!restricted.snapshot, 'REVOKED_SNAPSHOT');
        record('revoked', restricted, { version: doc.version });
        empty();
        await until(() => gone(current.pid), 'REVOKED_PROCESS');
        check(!(await hover(uri, range(doc, 'enqueue').start)).includes('Evidence: L1'), 'REVOKED_HOVER');
        await commands.executeCommand('coreS.restart');
        const next = await until(() => {
            const s = state();
            return s.status === 'STALE' && s.epoch && s.epoch !== current.epoch &&
                s.pid && s.pid !== current.pid && s;
        }, 'RESTART_AUTHORITY');
        check(!next.snapshot, 'RESTART_REUSE');
        record('new-session', next, { version: doc.version });
        await change('loss-probe', good, bad, 'REJECT', ['ALLOC']);
        const w = await api.witness(uri, range(doc, 'enqueue').start);
        check(w?.hops?.length === 4 && w.complete, 'LOSS_PROBE');
        const restored = await change('before-loss', bad, good, 'PASS', []);
        await verified('v0.8');
        // Terminate only this idle, authenticated, isolated window's own child.
        const owned = state();
        check(owned.pid === restored.pid && owned.pid === next.pid && owned.pid !== process.pid &&
            owned.status === 'PASS' && owned.epoch === restored.epoch, 'LOST_OWNERSHIP');
        process.kill(owned.pid, 'SIGTERM');
        const offline = await waitState('DISCONNECTED');
        check(!offline.snapshot, 'LOST_SNAPSHOT');
        record('lost', offline, { version: doc.version });
        empty();
        await cannotJump(api, w.hops[0]);
        check(!(await hover(uri, range(doc, 'enqueue').start)).includes('Evidence: L1'), 'LOST_HOVER');
        await until(() => gone(owned.pid), 'LOST_PROCESS');
        return;
    }

    const first = await change('default', good + '\n', good + '\n\n', 'PASS', []);
    await verified('v1.0');
    await workspace.getConfiguration('coreS').update('rules', 'v0.8', vscode.ConfigurationTarget.Global);
    await until(() => {
        const s = state();
        return s.status === 'STALE' && s.rules === 'v0.8' && s.epoch && s.epoch !== first.epoch &&
            s.version === doc.version && !s.snapshot && gone(first.pid);
    }, 'RULES_AUTHORITY');
    empty();
    const initial = await change('guard', good + '\n\n', good, 'PASS', []);
    await verified('v0.8');
    const guard = '        if self.bytes.len() == self.bytes.capacity() {\n            return false;\n        }\n';
    check(good.includes(guard) && good.replace(guard, '') === bad, 'GUARD_ONLY');
    const fault = await change('unguarded', good, bad, 'REJECT', ['ALLOC'],
        b => b.delete(range(doc, guard)));
    check(fault.snapshot !== initial.snapshot, 'GUARD_SNAPSHOT');
    const finding = diagnostics(uri)[0];
    const write = range(doc, 'self.bytes.push(byte)');
    check(finding.severity === vscode.DiagnosticSeverity.Error && finding.range.isEqual(write) &&
        finding.message.includes('CAPACITY_GROWTH'), 'ALLOC_POSITION');
    const w = await api.witness(uri, range(doc, 'enqueue').start);
    check(w?.code === 'ALLOC' && w.complete && w.snapshot === fault.snapshot &&
        w.generation === fault.generation && w.epoch === fault.epoch &&
        w.hops.length === chain.length, 'WITNESS');
    const expected = [range(doc, 'enqueue'), range(doc, 'emit'),
        range(doc, 'put', bad.lastIndexOf('fn put')), write];
    for (const [index, node] of w.hops.entries()) {
        const r = expected[index];
        check(node.symbol === chain[index] && node.location &&
            same(node.location.range.start, r.start) && same(node.location.range.end, r.end), 'HOP_TARGET');
        check(await api.jump(node), 'HOP_REFUSED');
        await until(() => window.activeTextEditor?.document === doc &&
            window.activeTextEditor.selection.start.isEqual(r.start), 'HOP_LOCATION');
        record('jump-' + (index + 1), state(), {
            symbol: node.symbol, start: point(r.start), end: point(r.end)
        });
    }
    const impact = await api.impact(uri, write.start);
    check(impact?.symbol === chain[2] && impact.direct.some(c => c.symbol === 'meter::emit'), 'DIRECT_CALLER');
    const entry = impact.transitive.find(c => c.symbol === chain[0]);
    check(entry?.location && same(entry.location.range.start, expected[0].start), 'REVERSE_ENTRY');
    check(await api.jump(entry), 'REVERSE_JUMP');
    await until(() => window.activeTextEditor?.document === doc &&
        window.activeTextEditor.selection.start.isEqual(expected[0].start), 'REVERSE_LOCATION');
    record('reverse', state(), { symbol: entry.symbol, start: point(expected[0].start) });

    let lateDiagnostic = false;
    const watcher = languages.onDidChangeDiagnostics(ev => {
        if (ev.uris.some(u => u.toString() === uri.toString()) && diagnostics(uri).length)
            lateDiagnostic = true;
    });
    try {
        const restored = await change('restore', bad, good, 'PASS', []);
        check(restored.generation > fault.generation && restored.snapshot !== fault.snapshot, 'RESTORE_SNAPSHOT');
        await verified('v0.8');
        await cannotJump(api, w.hops[3]);
        await delay(250);
        check(!lateDiagnostic && state().status === 'PASS', 'LATE_DIAGNOSTIC');
        empty();
    } finally {
        watcher.dispose();
    }
    await change('dynamic', good, dynamic, 'UNKNOWN', ['UNKNOWN']);
    await checkUnknown();
    await change('mixed', dynamic, both, 'REJECT', ['ALLOC', 'UNKNOWN']);
    await checkUnknown();
    const other = diagnostics(uri).find(d => diagnosticCode(d) === 'ALLOC');
    check(other?.severity === vscode.DiagnosticSeverity.Error &&
        other.message.includes('independent'), 'MASKED_VIOLATION');
}

function line(err) {
    // Never send absolute paths, arbitrary command output or source to CI.
    const match = [...String(err?.stack || '').matchAll(/driver\.js:(\d+):/g)].find(m => +m[1] > 30);
    return match ? Number(match[1]) : 0;
}

exports.activate = () => { setImmediate(drive); };

async function drive() {
    const dir = process.env.CORE_G4;
    if (!dir || !path.isAbsolute(dir)) return;
    const file = path.join(dir, 'input.json');
    const input = JSON.parse(fs.readFileSync(file, 'utf8'));
    const { phase } = input;
    if (!['restricted', 'edit', 'reload', 'mismatch', 'incompatible', 'disabled', 'removed'].includes(phase)) return;

    let lastState;
    const events = [];
    const pids = new Set();
    const out = path.join(dir, phase + '.json');
    const record = (step, s, extra = {}) => {
        if (Number.isInteger(s.pid) && s.pid > 1) pids.add(s.pid);
        events.push({
            step, status: s.status, version: s.version ?? null,
            generation: s.generation ?? null, snapshot: s.snapshot ?? null,
            epoch: s.epoch ?? null, pid: s.pid ?? null, ...extra
        });
    };
    const result = { ok: false, phase, version: vscode.version, trusted: workspace.isTrusted, events };
    try {
        // Canonical root resolution can finish after extension host startup.
        if (phase !== 'restricted') {
            await until(() => workspace.isTrusted, 'HOST_TRUST');
            result.trusted = workspace.isTrusted;
        }
        check(result.trusted === (phase !== 'restricted'), 'HOST_TRUST');
        check(workspace.workspaceFolders?.length === 1, 'ROOT_COUNT');
        const root = workspace.workspaceFolders[0].uri;
        check(root.scheme === 'file' && !path.relative(root.fsPath, input.root), 'LOCAL_ONLY');
        const uri = vscode.Uri.joinPath(root, ...(input.mixed ? ['logic'] : []), 'src', 'lib.rs');
        const extension = vscode.extensions.getExtension(id);
        if (phase === 'removed' || phase === 'disabled') {
            const doc = await workspace.openTextDocument(uri);
            await window.showTextDocument(doc, { preview: false });
            await delay(400);
            check(phase === 'removed' ? !extension : !extension?.isActive, 'EXTENSION_STILL_ACTIVE');
            check(!diagnostics(uri).length, 'DIAGNOSTICS_AFTER_STOP');
            const h = await hover(uri, range(doc, input.mixed ? 'schedule' : 'enqueue').start);
            check(!h.includes('Evidence: L1'), 'HOVER_AFTER_STOP');
            record(phase, { status: phase.toUpperCase(), version: doc.version });
        } else {
            check(!!extension && extension.packageJSON.version === '1.0.0', 'INSTALL_ID');
            const api = await extension.activate();
            check(extension.isActive && typeof api?.state === 'function', 'ACTIVATE');
            const doc = await workspace.openTextDocument(uri);
            const editor = await window.showTextDocument(doc, { preview: false });
            lastState = () => ({ status: api.state(uri)?.status, version: doc.version,
                dirty: doc.isDirty, codes: diagnostics(uri).map(diagnosticCode) });
            if (phase === 'edit' || phase === 'reload') {
                const rules = workspace.getConfiguration('coreS').inspect('rules');
                const legacy = !input.mixed && (input.targets || phase === 'reload');
                check(rules.defaultValue === 'v1.0' && rules.globalValue === (legacy ? 'v0.8' : undefined),
                    'RULES_SETTINGS');
                if (input.mixed) await exerciseBoard(api, doc, editor, input, record);
                else if (input.targets) await exerciseQueue(api, doc, editor, input, record);
                else await exercise(api, doc, editor, input, record, dir);
            } else {
                const status = ['restricted', 'mismatch'].includes(phase) ? 'RESTRICTED' : 'INCOMPATIBLE';
                const s = await until(() => {
                    const sample = api.state(uri);
                    return sample?.status === status && (phase !== 'mismatch' || sample.pid && sample.generation > 0) && sample;
                }, 'LIMITED_STATE');
                await delay(400);
                check(!s.snapshot && s.text && api.state(uri).status === status, 'LIMITED_DISPLAY');
                if (phase === 'restricted') check(!workspace.isTrusted, 'AUTHORITY_CHANGED');
                if (!result.trusted) check(!s.pid, 'UNTRUSTED_PROCESS');
                check(!diagnostics(uri).length, 'LIMITED_DIAGNOSTICS');
                const tip = await hover(uri, range(doc, input.mixed ? 'schedule' : 'enqueue').start);
                check(!/Evidence: L1|TRUSTED \(T\)|PROVED \(V\)/.test(tip), 'LIMITED_HOVER');
                record(phase, s, { version: doc.version });
            }
        }
        if (phase === 'edit') {
            fs.writeFileSync(file, JSON.stringify({ ...input, phase: 'reload' }), 'utf8');
        }
        result.ok = true;
    } catch (err) {
        result.code = /^[A-Z][A-Z0-9_]{1,48}$/.test(err?.message) ? err.message : 'HOST_EXCEPTION';
        result.line = line(err);
        result.trusted = workspace.isTrusted;
        result.observed = lastState?.();
    }
    // Let the native app finish its first window startup before asking it
    // to quit. The enclosing host deadline includes this settling interval.
    if (process.platform === 'darwin' && phase !== 'edit') await delay(2500);
    result.pids = [...pids];
    fs.writeFileSync(out, JSON.stringify(result), { flag: 'wx', mode: 0o600 });
    await commands.executeCommand(result.ok && phase === 'edit' ? 'workbench.action.reloadWindow' : 'workbench.action.quit');
}
