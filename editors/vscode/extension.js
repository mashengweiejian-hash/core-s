'use strict';

// VS Code owns consent and document lifetimes. Only the language server
// decides contracts, findings, call paths and evidence levels.
const vscode = require('vscode');
const path = require('node:path');
const { pathToFileURL, fileURLToPath } = require('node:url');
const { Client } = require('./client');
const { workspace, window, commands, languages } = vscode;
const url = uri => pathToFileURL(uri.fsPath).href;
const directory = uri => workspace.getWorkspaceFolder(uri)?.uri;
const position = p => new vscode.Position(p.line, p.character);
const range = r => new vscode.Range(position(r.start), position(r.end));
const terminal = new Set(['PASS', 'REJECT', 'UNKNOWN', 'CONDITIONAL']);
const label = status => 'Core S · ' + status;
const reasons = {
    UNAVAILABLE: 'Choose an absolute, trusted cargo-core path outside the workspace in User Settings.',
    INCOMPATIBLE: 'Incompatible Core S server. Select the matching v0.7 development CLI with editor revision support.',
    DISCONNECTED: 'Core S disconnected. Restart the language server to check again.',
    ERROR: 'Check failed. Verify your local toolchain, dependencies and lockfile.',
    RESTRICTED: 'Workspace access is restricted. No current proof.'
};

function trusted() {
    // A disabled Workspace Trust feature is not an affirmative decision.
    return workspace.isTrusted && workspace.getConfiguration('security.workspace.trust').get('enabled') === true;
}

function configured() {
    return workspace.getConfiguration('coreS').inspect('executable')?.globalValue;
}

// No workspace-provided build selection, including in a trusted folder.
function libraryChoice() {
    const cfg = workspace.getConfiguration('coreS');
    const rules = cfg.inspect('rules')?.globalValue ?? 'v0.8';
    const pkg = cfg.inspect('libraryPackage')?.globalValue ?? '';
    const features = cfg.inspect('features')?.globalValue ?? '';
    if (rules === 'v0.8') return pkg || features ? null : undefined;
    const name = s => typeof s === 'string' && /^[A-Za-z0-9_][A-Za-z0-9_-]*$/.test(s);
    if (rules !== 'v1.0' || !name(pkg) || typeof features !== 'string' ||
        (features && !features.split(',').every(name))) return null;
    return { package: pkg, lib: true, ...(features ? { features } : {}) };
}

function targetChoice() {
    const cfg = workspace.getConfiguration('coreS');
    const t = cfg.inspect('bareTarget')?.globalValue ?? '';
    const lib = libraryChoice();
    if (lib === null || (lib && !t)) return null;
    if (t === '') return '';
    if (lib && t === 'aarch64-unknown-none-softfloat') return cfg.inspect('displayBoundaries')?.globalValue === true ? t : null;
    return ['aarch64-unknown-none', 'x86_64-unknown-none'].includes(t) &&
        cfg.inspect('displayBoundaries')?.globalValue === true ? t : null;
}

function bound(f, p, status) {
    if (!f.target) return p.rules === 'v0.8' && !p.target && !p.coverage && status !== 'CONDITIONAL';
    const c = p.coverage;
    if (f.library && (p.library?.package !== f.library.package || p.library.lib !== true ||
        p.library.features !== f.library.features || c?.scope?.selected?.package !== f.library.package ||
        c.scope.workspace_complete !== false || !Array.isArray(c.scope.uncovered) ||
        JSON.stringify(f.library) !== JSON.stringify(libraryChoice()))) return false;
    if (f.target !== targetChoice() || p.rules !== (f.library ? 'v1.0' : 'v0.8') || p.target !== f.target ||
        p.display_target !== f.target || p.platform?.triple !== f.target ||
        !c?.complete || !['V', 'T', 'U', 'F'].every(k => Number.isSafeInteger(c[k]) && c[k] >= 0) ||
        c.R !== c.V + c.T + c.U + c.F || p.workspace_status !== status) return false;
    return status === (f.library && !c.R ? 'UNKNOWN' : c.F ? 'REJECT' : c.U ? 'UNKNOWN' : c.T ? 'CONDITIONAL' : 'PASS');
}

function activate(context) {
    const diagnostics = languages.createDiagnosticCollection('core-s');
    const bar = window.createStatusBarItem('coreS.contracts', vscode.StatusBarAlignment.Left, 30);
    bar.name = 'Core S contracts';
    const roots = new Map();
    const destinations = new WeakMap();
    let client, lifecycle = 0, revoked = false, ending = Promise.resolve();
    let fallback = 'RESTRICTED';
    const watch = item => context.subscriptions.push(item);
    watch(diagnostics);
    watch(bar);

    function folder(uri) {
        if (uri?.scheme !== 'file') return;
        const root = directory(uri);
        if (root) return roots.get(url(root));
    }

    function state(uri) {
        const f = folder(uri);
        const status = !trusted() || revoked ? 'RESTRICTED' : (f?.status || fallback);
        const doc = f?.docs.get(url(uri));
        return { status, text: label(status), pid: client?.pid, version: doc?.version,
            target: f?.target, coverage: terminal.has(status) && f?.coverage ? { ...f.coverage } : null,
            epoch: f?.epoch, generation: f?.generation, snapshot: terminal.has(status) ? f?.snapshot : null };
    }

    function render() {
        const uri = window.activeTextEditor?.document.uri;
        if (!uri || !folder(uri) || !uri.fsPath.endsWith('.rs')) return bar.hide();
        const s = state(uri);
        bar.text = s.text;
        bar.tooltip = reasons[s.status] || (terminal.has(s.status)
            ? 'Saved workspace only · L1 · rules v0.8' : 'No current proof. Save all related documents.');
        if (s.coverage) {
            const c = s.coverage;
            bar.text += ' · ' + s.target;
            const selected = c.scope?.selected;
            const scope = selected ? 'v1.0 · ' + selected.package + ' (lib only)' : 'v0.8';
            bar.tooltip = 'Saved library · L1 ' + scope + ' · ' + s.target + ' · PROVED ' + c.V + '/' + c.R +
                ' · TRUSTED ' + c.T + ' · UNKNOWN ' + c.U + ' · REJECT ' + c.F;
            if (selected) {
                bar.text += ' · ' + selected.package + ' (lib)';
                bar.tooltip += ' · Uncovered: ' + c.scope.uncovered.map(x => x.target.package + '/' + x.target.name).join(', ');
            }
        }
        bar.show();
    }

    function clear(f, status) {
        f.picker?.cancel();
        for (const uri of f.shown) diagnostics.delete(uri);
        f.shown.clear();
        f.status = status;
        f.snapshot = null;
        f.coverage = null;
        f.token = null;
        render();
    }

    function drop(status) {
        fallback = status;
        client = undefined;
        for (const f of roots.values()) clear(f, status);
        diagnostics.clear();
        render();
    }

    function transmit(f, method, doc) {
        const uri = url(doc.uri);
        const name = 'textDocument/' + method;
        const textDocument = { uri, version: doc.version };
        const params = { textDocument, coreRevision: ++f.revision };
        if (method === 'didClose') f.docs.delete(uri);
        else {
            f.docs.set(uri, doc);
            if (method === 'didOpen') Object.assign(textDocument, { text: doc.getText(), languageId: 'rust' });
            if (method === 'didChange') params.contentChanges = [{ text: doc.getText() }];
            if (method === 'didSave') params.text = doc.getText();
        }
        clear(f, method === 'didChange' || doc.isDirty ? 'DRAFT' : 'STALE');
        client?.notify(name, params);
    }

    function sync(method, doc) {
        const f = folder(doc.uri);
        if (!f?.ready || !client || !trusted() || !/(?:\.rs|[\\/](?:Cargo\.toml|Cargo\.lock|rust-toolchain(?:\.toml)?|config(?:\.toml)?))$/i.test(doc.uri.fsPath)) return;
        const prior = f.docs.get(url(doc.uri));
        if (method === 'didOpen' ? prior : prior !== doc) return;
        transmit(f, method, doc);
    }

    function current(f, token) {
        return !!client && trusted() && !revoked && token && f.token === token &&
            token.client === client && token.revision === f.revision &&
            [...f.docs.values()].every(d => !d.isDirty && !d.isClosed &&
                token.versions[path.relative(f.path, d.uri.fsPath).split(path.sep).join('/')] === d.version);
    }

    function status(p) {
        const f = roots.get(p.uri);
        if (!f || !Number.isSafeInteger(p.generation) || p.generation < f.generation) return;
        if (p.status === 'RESTRICTED') {
            f.generation = p.generation;
            f.ready = false;
            f.docs.clear();
            clear(f, 'RESTRICTED');
            return;
        }
        if (f.epoch && f.epoch !== p.epoch) return;
        if ((p.coreRevision ?? 0) !== f.revision) return;
        f.epoch = p.epoch;
        f.generation = p.generation;
        if (!f.ready) {
            if (p.status !== 'STALE') return;
            f.ready = true;
            clear(f, 'STALE');
            for (const doc of workspace.textDocuments) {
                if (folder(doc.uri) === f) sync('didOpen', doc);
            }
            return;
        }
        if (!terminal.has(p.status)) {
            f.checking = p.status === 'CHECKING' ? p.generation : null;
            return clear(f, p.status);
        }
        if (f.status !== 'CHECKING' || f.checking !== p.generation || !p.snapshot || !p.versions ||
            Object.keys(p.versions).length !== f.docs.size) return clear(f, 'STALE');
        if (!bound(f, p, p.status)) return clear(f, 'INCOMPATIBLE');
        f.coverage = p.coverage;
        f.token = { client, revision: f.revision, versions: p.versions };
        if (!current(f, f.token)) return clear(f, 'STALE');
        f.status = p.status;
        f.snapshot = p.snapshot;
        render();
    }

    function publish(p) {
        const f = roots.get(p.core?.root);
        if (!f || !current(f, f.token) || p.core.generation !== f.generation ||
            p.core.epoch !== f.epoch || p.core.snapshot !== f.snapshot) return;
        if (!bound(f, p.core, f.status)) return clear(f, 'INCOMPATIBLE');
        const uri = vscode.Uri.file(fileURLToPath(p.uri));
        if (folder(uri) !== f || p.version !== f.docs.get(url(uri))?.version) return;
        const items = p.diagnostics.map(row => {
            const d = new vscode.Diagnostic(range(row.range), row.message, row.severity - 1);
            d.source = row.source;
            d.code = row.code;
            return d;
        });
        f.shown.add(uri);
        diagnostics.set(uri, items);
    }

    async function lookup(uri, pos, method) {
        const f = folder(uri);
        const token = f?.token;
        const doc = f?.docs.get(url(uri));
        if (!doc || !current(f, token)) return;
        const identity = { epoch: f.epoch, generation: f.generation, snapshot: f.snapshot };
        try {
            const result = await client.request(method, {
                ...identity, textDocument: { uri: url(uri), version: doc.version },
                position: { line: pos.line, character: pos.character }
            });
            if (!current(f, token) || !result) return;
            if (method === 'textDocument/hover') {
                const text = new vscode.MarkdownString();
                text.appendCodeblock(result.contents.value, 'text');
                return new vscode.Hover(text, range(result.range));
            }
            if (Object.keys(identity).some(k => identity[k] !== result[k])) return;
            for (const group of ['hops', 'direct', 'transitive', 'uncovered']) {
                for (const item of result[group] || []) {
                    if (item.location) destinations.set(item, { f, token, uri, pos, method,
                        location: JSON.stringify(item.location), symbol: item.symbol, group });
                }
            }
            return result;
        } catch { return undefined; }
    }

    async function jump(item) {
        const d = destinations.get(item);
        if (!d || !current(d.f, d.token)) return false;
        // A picker can stay open while files change outside the editor.
        const fresh = await lookup(d.uri, d.pos, d.method);
        const match = fresh?.[d.group]?.find(node => node.symbol === d.symbol &&
            JSON.stringify(node.location) === d.location);
        if (!match || !current(d.f, d.token)) return false;
        const dest = vscode.Uri.file(fileURLToPath(match.location.uri));
        if (folder(dest) !== d.f) return false;
        await window.showTextDocument(dest, { selection: range(match.location.range), preview: false });
        return true;
    }

    async function choose(method) {
        const editor = window.activeTextEditor;
        if (!editor) return;
        const f = folder(editor.document.uri);
        const token = f?.token;
        const result = await lookup(editor.document.uri, editor.selection.active, method);
        if (!result) return window.showInformationMessage('Core S: no current, uniquely located result here.');
        const choices = [];
        for (const group of ['hops', 'direct', 'transitive', 'uncovered']) {
            for (const item of result[group] || []) choices.push({
                label: item.symbol, description: [group, item.reason].filter(Boolean).join(' · '), item
            });
        }
        if (!f || !current(f, token) || editor !== window.activeTextEditor) return;
        f.picker?.cancel();
        const picker = f.picker = new vscode.CancellationTokenSource();
        let pick;
        try {
            pick = await window.showQuickPick(choices, { title: result.symbol,
                placeHolder: result.complete ? 'Choose a source location' : 'Incomplete coverage · known locations only'
            }, picker.token);
        } finally {
            if (f.picker === picker) f.picker = undefined;
            picker.dispose();
        }
        if (pick && !await jump(pick.item)) window.showInformationMessage('Core S: stale or unavailable source location.');
    }

    function stop(status) {
        ++lifecycle;
        const old = client;
        drop(status);
        if (old) ending = Promise.allSettled([ending, old.stop()]);
        return ending;
    }

    async function restart() {
        const done = stop('RESTRICTED');
        const ticket = lifecycle;
        await done;
        if (ticket !== lifecycle) return;
        roots.clear();
        const folders = workspace.workspaceFolders || [];
        if (!folders.length || folders.some(r => r.uri.scheme !== 'file') || vscode.env.remoteName) return;
        const target = targetChoice();
        const library = libraryChoice();
        for (const r of folders) roots.set(url(r.uri), { uri: url(r.uri), name: r.name, path: r.uri.fsPath,
            target, library, docs: new Map(), shown: new Set(), revision: 0, generation: 0, status: 'RESTRICTED' });
        render();
        if (!trusted() || revoked || target === null) return;
        if (!configured()) return drop('UNAVAILABLE');
        const allowed = uri => ticket === lifecycle && trusted() && !revoked && roots.has(uri);
        function failed(code) {
            if (ticket !== lifecycle) return;
            drop(code);
            window.showWarningMessage('Core S: ' + reasons[code]);
        }
        const conn = new Client(configured(), [...roots.values()], (method, params) => {
            if (ticket !== lifecycle || conn !== client || !trusted() || revoked) return;
            if (method === 'core/status') status(params);
            else publish(params);
        }, failed, target, library);
        client = conn;
        try { await conn.start(allowed); }
        catch (e) { failed(e.message === 'INCOMPATIBLE' ? e.message : 'UNAVAILABLE'); }
    }

    watch(window.onDidChangeActiveTextEditor(render));
    watch(workspace.onDidGrantWorkspaceTrust(restart));
    watch(workspace.onDidChangeWorkspaceFolders(restart));
    watch(workspace.onDidChangeConfiguration(e => {
        if (e.affectsConfiguration('coreS.executable') ||
            ['coreS.rules', 'coreS.libraryPackage', 'coreS.features'].some(key => e.affectsConfiguration(key)) ||
            e.affectsConfiguration('coreS.bareTarget') || e.affectsConfiguration('coreS.displayBoundaries') ||
            e.affectsConfiguration('security.workspace.trust.enabled')) return restart();
    }));
    watch(workspace.onDidOpenTextDocument(doc => sync('didOpen', doc)));
    watch(workspace.onDidChangeTextDocument(e => {
        if (e.contentChanges.length) sync('didChange', e.document);
    }));
    watch(workspace.onDidSaveTextDocument(doc => sync('didSave', doc)));
    watch(workspace.onDidCloseTextDocument(doc => sync('didClose', doc)));
    // Drop the entire prior generation before accepting a new path identity.
    watch(workspace.onDidRenameFiles(() => { if (client) return restart(); }));
    watch(languages.registerHoverProvider({ scheme:'file', pattern:'**/*.rs' }, {
        provideHover(doc, pos, token) {
            return lookup(doc.uri, pos, 'textDocument/hover').then(h => token.isCancellationRequested ? undefined : h);
        }
    }));
    const witness = (uri, pos) => lookup(uri, pos, 'core/witness');
    const impact = (uri, pos) => lookup(uri, pos, 'core/impact');
    watch(commands.registerCommand('coreS.witness', () => choose('core/witness')));
    watch(commands.registerCommand('coreS.impact', () => choose('core/impact')));
    watch(commands.registerCommand('coreS.revoke', () => { revoked = true; return stop('RESTRICTED'); }));
    watch(commands.registerCommand('coreS.restart', () => { revoked = false; return restart(); }));
    finish = () => stop('RESTRICTED');
    restart();
    return Object.freeze({ state, witness, impact, jump });
}

let finish;
module.exports = { activate, deactivate: () => finish?.() };
