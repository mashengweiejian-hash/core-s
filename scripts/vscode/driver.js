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

    async function verified() {
        const h = await hover(uri, range(doc, 'enqueue').start);
        check(['no_alloc', 'no_panic', 'L1 verified', 'v0.6', 'Scope'].every(q => h.includes(q)), 'PROOF_HOVER');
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
        await verified();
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
        await verified();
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

    const initial = await change('guard', good + '\n', good, 'PASS', []);
    await verified();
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
        await verified();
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
    if (!['restricted', 'edit', 'reload', 'incompatible', 'disabled', 'removed'].includes(phase)) return;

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
        const uri = vscode.Uri.joinPath(root, 'src', 'lib.rs');
        const extension = vscode.extensions.getExtension(id);
        if (phase === 'removed' || phase === 'disabled') {
            const doc = await workspace.openTextDocument(uri);
            await window.showTextDocument(doc, { preview: false });
            await delay(400);
            check(phase === 'removed' ? !extension : !extension?.isActive, 'EXTENSION_STILL_ACTIVE');
            check(!diagnostics(uri).length, 'DIAGNOSTICS_AFTER_STOP');
            const h = await hover(uri, range(doc, 'enqueue').start);
            check(!h.includes('Evidence: L1'), 'HOVER_AFTER_STOP');
            record(phase, { status: phase.toUpperCase(), version: doc.version });
        } else {
            check(!!extension && extension.packageJSON.version === '0.7.0', 'INSTALL_ID');
            const api = await extension.activate();
            check(extension.isActive && typeof api?.state === 'function', 'ACTIVATE');
            const doc = await workspace.openTextDocument(uri);
            const editor = await window.showTextDocument(doc, { preview: false });
            lastState = () => ({ status: api.state(uri)?.status, version: doc.version,
                dirty: doc.isDirty, codes: diagnostics(uri).map(diagnosticCode) });
            if (phase === 'edit' || phase === 'reload') {
                await exercise(api, doc, editor, input, record, dir);
            } else {
                const status = phase === 'restricted' ? 'RESTRICTED' : 'INCOMPATIBLE';
                const s = await until(() => {
                    const sample = api.state(uri);
                    return sample?.status === status && sample;
                }, 'LIMITED_STATE');
                await delay(400);
                check(!s.snapshot && s.text && api.state(uri).status === status, 'LIMITED_DISPLAY');
                if (phase === 'restricted') check(!workspace.isTrusted, 'AUTHORITY_CHANGED');
                if (!result.trusted) check(!s.pid, 'UNTRUSTED_PROCESS');
                check(!diagnostics(uri).length, 'LIMITED_DIAGNOSTICS');
                check(!(await hover(uri, range(doc, 'enqueue').start)).includes('Evidence: L1'), 'LIMITED_HOVER');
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
