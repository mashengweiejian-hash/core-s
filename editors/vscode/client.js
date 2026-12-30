'use strict';

// Local stdio only. Session state, checking and all evidence belong to the CLI.
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { spawn } = require('node:child_process');
const { fileURLToPath } = require('node:url');
const { TextDecoder } = require('node:util');

const MIB = 1024 * 1024;
const windows = process.platform === 'win32';
const real = fs.realpathSync.native;
const object = v => v !== null && typeof v === 'object' && !Array.isArray(v);
const local = p => typeof p === 'string' && path.isAbsolute(p) &&
    (!windows || /^[a-z]:[\\/]/i.test(p));

function launch(file, roots) {
    const name = windows ? 'cargo-core.exe' : 'cargo-core';
    if (!local(file) || path.basename(file) !== name || roots.length < 1 || roots.length > 8) {
        throw new Error('UNAVAILABLE');
    }
    const folders = roots.map(({ uri }) => {
        const p = fileURLToPath(uri);
        if (!local(p)) throw new Error('UNAVAILABLE');
        return real(p);
    });
    const outside = p => folders.every(root => {
        const relative = path.relative(root, p);
        return path.isAbsolute(relative) || relative === '..' || relative.startsWith('..' + path.sep);
    });
    const exe = real(file);
    const base = real(os.tmpdir());
    // Resolve and check before creating anything, including our neutral cwd.
    if (path.relative(file, exe) || !outside(exe) || !outside(base) ||
        !fs.lstatSync(file).isFile() || !local(exe)) throw new Error('UNAVAILABLE');
    fs.accessSync(exe, fs.constants.X_OK);

    const env = { ...process.env, CARGO_NET_OFFLINE: 'true', RUSTUP_AUTO_INSTALL: '0' };
    for (const key of Object.keys(env)) {
        if (/^(RUSTC(_WORKSPACE)?_WRAPPER|CARGO_TARGET_DIR)$/i.test(key)) delete env[key];
        if (/^(CARGO|RUSTC|RUSTUP_HOME|CARGO_HOME)$/i.test(key)) {
            if (!local(env[key]) || !outside(real(env[key]))) throw new Error('UNAVAILABLE');
        }
        if (/^PATH$/i.test(key)) {
            env[key] = env[key].split(path.delimiter).filter(dir => {
                try { return local(dir) && outside(real(dir)); }
                catch { return false; }
            }).join(path.delimiter);
        }
    }
    const cwd = fs.mkdtempSync(path.join(base, 'core-s-'));
    try {
        const child = spawn(exe, ['core', 'lsp'], {
            cwd, env, shell: false, windowsHide: true, stdio: ['pipe', 'pipe', 'ignore']
        });
        child.once('close', () => remove(cwd));
        return child;
    } catch (e) {
        remove(cwd);
        throw e;
    }
}

function remove(dir) {
    // Never recurse, even if a misconfigured executable left a file here.
    try { fs.rmdirSync(dir); } catch { /* no workspace cleanup */ }
}

function compatible(reply, { rules, target, library }) {
    const info = reply?.serverInfo;
    const caps = reply?.capabilities;
    const sync = caps?.textDocumentSync;
    const folders = caps?.workspace?.workspaceFolders;
    const core = caps?.experimental?.core;
    return info?.name === 'Core S' && info.version === '1.0.0' &&
        caps?.positionEncoding === 'utf-16' && caps.hoverProvider === true &&
        sync?.change === 1 && sync.openClose === true && sync.save?.includeText === true &&
        folders?.supported === true && folders.changeNotifications === true &&
        core?.revision === true && core.trust === 'core/requestTrust' && core.status === 'core/status' &&
        core.witness === 'core/witness' && core.impact === 'core/impact' &&
        Array.isArray(core.rules) && core.rules.includes(rules) &&
        (!target || (core.receipts === 'core.agent.v3' && (!library || core.library === true) &&
            Array.isArray(core.targets) && core.targets.includes(target)));
}

class Client {
    constructor(executable, roots, onMessage, onExit, choice) {
        this.choice = choice;
        this.executable = executable;
        this.roots = roots.map(({ uri, name }) => ({ uri, name }));
        this.onMessage = onMessage;
        this.onExit = onExit;
        this.waiting = new Map();
        this.seq = 0;
        this.buffer = Buffer.alloc(0);
        this.decoder = new TextDecoder('utf-8', { fatal: true });
        this.phase = 'new';
    }

    get pid() { return this.child?.pid; }

    async start(acceptTrust) {
        if (this.phase !== 'new') throw new Error('UNAVAILABLE');
        this.phase = 'starting';
        this.trust = acceptTrust;
        this.unasked = new Set(this.roots.map(r => r.uri));
        let child;
        try { child = this.child = launch(this.executable, this.roots); }
        catch { this.phase = 'closed'; throw new Error('UNAVAILABLE'); }
        this.closed = new Promise(resolve => child.once('close', resolve));
        child.once('error', () => this.fail('UNAVAILABLE'));
        child.stdin.on('error', () => this.fail('DISCONNECTED'));
        child.stdout.on('error', () => this.fail('DISCONNECTED'));
        child.once('exit', () => this.fail('DISCONNECTED'));
        child.stdout.once('end', () => this.fail('DISCONNECTED'));
        child.stdout.on('data', chunk => {
            try { this.read(chunk); }
            catch { this.fail('INCOMPATIBLE'); }
        });
        try {
            const result = await this.rpc('initialize', {
                processId: process.pid, rootUri: null, workspaceFolders: this.roots,
                capabilities: {
                    ...(this.choice.target ? { experimental: { core: { receipts: 'core.agent.v3' } } } : {}),
                    general: { positionEncodings: ['utf-16'] },
                    workspace: { workspaceFolders: true },
                    textDocument: { publishDiagnostics: { versionSupport: true } }
                }
            });
            if (this.phase !== 'starting' || !compatible(result, this.choice)) throw new Error();
            this.send({ method: 'initialized', params: {} });
            this.phase = 'active';
        } catch {
            await this.stop();
            throw new Error(this.failure || 'INCOMPATIBLE');
        }
    }

    send(body) {
        const bytes = Buffer.from(JSON.stringify({ jsonrpc: '2.0', ...body }));
        const stream = this.child.stdin;
        if (!stream.writable || bytes.length > MIB || stream.writableLength > 4 * MIB) {
            throw new Error('DISCONNECTED');
        }
        stream.write(Buffer.concat([Buffer.from('Content-Length: ' + bytes.length + '\r\n\r\n'), bytes]));
    }

    notify(method, params) {
        if (this.phase !== 'active') return false;
        try { this.send({ method, params }); return true; }
        catch { this.fail('DISCONNECTED'); return false; }
    }

    request(method, params) {
        if (this.phase !== 'active') return Promise.reject(new Error('DISCONNECTED'));
        return this.rpc(method, params);
    }

    rpc(method, params) {
        return new Promise((resolve, reject) => {
            if (this.waiting.size >= 64) return reject(new Error('BUSY'));
            const id = ++this.seq;
            const timer = setTimeout(() => this.fail('DISCONNECTED'), 10000);
            this.waiting.set(id, { resolve, reject, timer });
            try { this.send({ id, method, params }); }
            catch { this.fail('DISCONNECTED'); }
        });
    }

    read(chunk) {
        this.buffer = Buffer.concat([this.buffer, chunk]);
        while (this.buffer.length) {
            const split = this.buffer.indexOf('\r\n\r\n');
            if (split < 0 && this.buffer.length <= 80) return;
            if (split < 0 || split > 80) throw new Error();
            const header = this.buffer.toString('latin1', 0, split);
            const match = /^Content-Length: ([1-9][0-9]*)$/.exec(header);
            if (!match || Number(match[1]) > 16 * MIB) throw new Error();
            const end = split + 4 + Number(match[1]);
            if (this.buffer.length < end) return;
            const value = JSON.parse(this.decoder.decode(this.buffer.subarray(split + 4, end)));
            this.buffer = this.buffer.subarray(end);
            this.receive(value);
        }
    }

    receive(msg) {
        if (!object(msg) || msg.jsonrpc !== '2.0') throw new Error();
        const { id, method, params } = msg;
        if (method === undefined) {
            if (this.phase === 'stopping' && id !== this.seq) return;
            const pending = this.waiting.get(id);
            if (!pending || ('error' in msg) === ('result' in msg)) throw new Error();
            if ('error' in msg && !Number.isInteger(msg.error?.code)) throw new Error();
            clearTimeout(pending.timer);
            this.waiting.delete(id);
            if ('error' in msg) {
                pending.reject(Object.assign(new Error('REQUEST_FAILED'), { code: msg.error.code }));
            } else pending.resolve(msg.result);
            return;
        }
        if (this.phase === 'stopping') return;
        if (this.phase !== 'active' || !object(params) || 'result' in msg || 'error' in msg ||
            typeof params.uri !== 'string') throw new Error();
        if (method === 'core/requestTrust' && typeof id === 'string') {
            const uri = params.uri;
            const trusted = this.unasked.delete(uri) && this.trust(uri) === true;
            const { rules, target, library } = this.choice;
            const grant = { uri, trusted };
            if (trusted && (target || rules === 'v0.8')) grant.rules = rules;
            if (trusted && target) Object.assign(grant, {
                target, display_target: target, evidence: 'core.agent.v3', library
            });
            this.send({ id, result: grant });
            return;
        }
        if (id !== undefined ||
            (method !== 'core/status' && method !== 'textDocument/publishDiagnostics')) throw new Error();
        this.onMessage(method, params);
    }

    cancelPending() {
        for (const p of this.waiting.values()) {
            clearTimeout(p.timer);
            p.reject(new Error('DISCONNECTED'));
        }
        this.waiting.clear();
    }

    fail(code) {
        if (this.phase === 'closed' || this.phase === 'stopping') return;
        const active = this.phase === 'active';
        this.failure = !active && code === 'DISCONNECTED' ? 'INCOMPATIBLE' : code;
        this.phase = 'closed';
        this.cancelPending();
        if (this.child.pid && this.child.exitCode === null && this.child.signalCode === null) {
            this.child.kill('SIGKILL');
        }
        if (active) this.onExit(this.failure);
    }

    stop() {
        if (this.phase === 'closed' || this.phase === 'stopping') return this.closed || Promise.resolve();
        const active = this.phase === 'active';
        this.phase = 'stopping';
        this.cancelPending();
        if (!this.child) return Promise.resolve();
        // The server owns the cancellable process groups / Windows job.
        // EOF and server death also trigger the worker's parent watch.
        const timer = setTimeout(() => this.child.kill('SIGKILL'), 1500);
        this.closed.then(() => {
            clearTimeout(timer);
            this.cancelPending();
            this.phase = 'closed';
        });
        if (active) {
            this.rpc('shutdown', {}).then(() => {
                this.send({ method: 'exit', params: {} });
                this.child.stdin.end();
            }).catch(() => this.child.stdin.destroy());
        } else this.child.stdin.destroy();
        return this.closed;
    }
}

function matchesEvidence(f, p, status, choice) {
    if (!choice || f.rules !== choice.rules || p.rules !== f.rules || f.target !== choice.target) return false;
    if (!f.target) return !p.target && !p.coverage && status !== 'CONDITIONAL';
    const c = p.coverage;
    if (f.library && (p.library?.package !== f.library.package || p.library.lib !== true ||
        p.library.features !== f.library.features || c?.scope?.selected?.package !== f.library.package ||
        c.scope.workspace_complete !== false || c.scope.selected.kind?.[0] !== 'lib' ||
        !Array.isArray(c.scope.features) ||
        (f.library.features && !f.library.features.split(',').every(x => c.scope.features.includes(x))) ||
        !Array.isArray(c.scope.uncovered) || c.scope.uncovered.some(x => !x?.target?.package || !x.target.name || !x.reason) ||
        JSON.stringify(c.scope) !== JSON.stringify(p.platform?.scope) ||
        JSON.stringify(f.library) !== JSON.stringify(choice.library))) return false;
    if (p.target !== f.target ||
        p.display_target !== f.target || p.platform?.triple !== f.target ||
        !c?.complete || !['V', 'T', 'U', 'F'].every(k => Number.isSafeInteger(c[k]) && c[k] >= 0) ||
        c.R !== c.V + c.T + c.U + c.F || p.workspace_status !== status) return false;
    return status === (f.library && !c.R ? 'UNKNOWN' : c.F ? 'REJECT' : c.U ? 'UNKNOWN' : c.T ? 'CONDITIONAL' : 'PASS');
}

module.exports = { Client, matchesEvidence };
