// Offline DOM/media double for the runner's actual page.evaluate scripts.
// Node supplies real Blob, object URLs, fetch, AbortController and base64.
const assert = require('node:assert/strict');
const scripts = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
const begin = eval('(' + scripts.BLOB_HOOK_JS + ')');
const read = eval('(' + scripts.LAST_BLOB_JS + ')');
const cleanup = eval('(' + scripts.VOICE_CLEANUP_JS + ')');

class Element {
    constructor(tag, attrs = {}, parent = null) {
        this.tag = tag; this.attrs = attrs; this.parent = parent;
        this.children = []; this.isConnected = true;
        if (parent) parent.children.push(this);
    }
    get id() { return this.attrs.id || ''; }
    get parentElement() { return this.parent; }
    get src() { return this.attrs.src || ''; }
    getAttribute(key) { return this.attrs[key] ?? null; }
    matches(s) {
        if (s === '[data-id]') return this.getAttribute('data-id') !== null;
        if (s === '[aria-controls]') return this.getAttribute('aria-controls') !== null;
        if (s === 'button') return this.tag === 'button';
        if (s === '[role="button"]') return this.attrs.role === 'button';
        if (s === 'audio' || s === 'video' || s === 'source') return this.tag === s;
        if (s.startsWith('#')) return this.id === s.slice(1);
        if (s.startsWith('[data-icon')) return ['play', 'audio-play', 'ptt-play'].includes(this.attrs['data-icon']);
        if (s.startsWith('[aria-label')) return /^(play|تشغيل)( |$)/i.test(this.attrs['aria-label'] || '');
        throw new Error('Unexpected selector: ' + s);
    }
    closest(selector) {
        for (let el = this; el; el = el.parent)
            if (selector.split(',').some(s => el.matches(s.trim()))) return el;
        return null;
    }
    querySelectorAll(selector) {
        const all = this.children.flatMap(c => [c, ...c.descendants()]);
        return all.filter(el => selector.split(',').some(s => el.matches(s.trim())));
    }
    descendants() { return this.children.flatMap(c => [c, ...c.descendants()]); }
    click() { this.onClick?.(); }
}
class Audio extends Element {
    constructor(parent, attrs) {
        super('audio', attrs, parent);
        this.currentSrc = ''; this.paused = true; this.ended = false;
        this.muted = false; this.currentTime = 0; this.volume = 0.7; this.playbackRate = 1;
    }
    get src() { return this.attrs.src || ''; }
    set src(value) { this.attrs.src = value; this.currentSrc = value; }
    play() { this.paused = false; return Promise.resolve(); }
    pause() { this.paused = true; }
}
global.HTMLAudioElement = Audio;
global.CSS = {escape: value => value};  // Fixture IDs are simple ASCII.
const nativeFetch = global.fetch;
const urls = [];
const objectURL = (bytes, type = 'audio/wav') => {
    const url = URL.createObjectURL(new Blob([bytes], {type}));
    urls.push(url); return url;
};
// A minimal PCM WAV with one sample (distinct sample per message).
const wav = n => {
    const buf = Buffer.alloc(46);
    buf.write('RIFF'); buf.writeUInt32LE(38, 4); buf.write('WAVEfmt ', 8);
    buf.writeUInt32LE(16, 16); buf.writeUInt16LE(1, 20); buf.writeUInt16LE(1, 22);
    buf.writeUInt32LE(8000, 24); buf.writeUInt32LE(16000, 28);
    buf.writeUInt16LE(2, 32); buf.writeUInt16LE(16, 34); buf.write('data', 36);
    buf.writeUInt32LE(2, 40); buf.writeInt16LE(n, 44); return buf;
};
function page() {
    global.window = {};
    const document = new Element('document');
    const main = new Element('main', {id: 'main'}, document);
    const query = document.querySelectorAll.bind(document);
    document.querySelectorAll = s => s === '#main [data-id]' ? main.querySelectorAll('[data-id]') : query(s);
    global.document = document;
    global.fetch = nativeFetch;
    const row = id => new Element('div', {'data-id': id}, main);
    const button = (r, fn, attrs = {}) => {
        const el = new Element('button', {'aria-label': 'Play', ...attrs}, r);
        el.onClick = fn; return el;
    };
    return {document, row, button};
}
const start = (id, token = id) => begin({id, token});
const expected = (id, bytes) => ({status: 'ok', id, audio: bytes.toString('base64')});
const state = a => [a.paused, a.muted, a.currentTime, a.volume, a.playbackRate];
let cases = 0;
async function test(name, fn) {
    await fn(); cases++; console.log('PASS ' + name);
}
(async () => {
    await test('two concurrent reads keep exact IDs and existing playback state', async () => {
        const p = page();
        const a = new Audio(p.row('A')), b = new Audio(p.row('B'));
        a.src = objectURL(wav(1)); b.src = objectURL(wav(2));
        a.currentTime = 3; a.muted = true; await b.play(); b.currentTime = 6;
        const sa = state(a), sb = state(b);
        assert.equal(start('A'), 'ready'); assert.equal(start('B'), 'ready');
        // The other player starts AGAIN while both local Blob reads are pending.
        const pa = read('A'), pb = read('B'); await b.play();
        assert.deepEqual(await pa, expected('A', wav(1)));
        assert.deepEqual(await pb, expected('B', wav(2)));
        assert.equal(cleanup('A'), true); assert.equal(cleanup('B'), true);
        assert.deepEqual(state(a), sa); assert.deepEqual(state(b), sb);
        assert.equal(window.__afaqVoiceCaptures.size, 0);
    });
    await test('lazy target is muted and restored; simultaneous other audio is ignored', async () => {
        const p = page(), r = p.row('A'), a = new Audio(r), b = new Audio(p.row('B'));
        b.src = objectURL(wav(2)); a.currentTime = 2;
        const initial = state(a);
        p.button(r, () => { a.src = objectURL(wav(1)); a.currentTime = 4; a.play(); });
        assert.equal(start('A'), 'ready'); assert.equal(a.muted, true);
        await b.play(); b.currentTime = 9; const other = state(b);
        assert.deepEqual(await read('A'), expected('A', wav(1)));
        assert.equal(cleanup('A'), true);
        assert.deepEqual(state(a), initial); assert.deepEqual(state(b), other);
    });
    await test('lazy target does not interrupt an already playing other message', async () => {
        const p = page(), r = p.row('A'), a = new Audio(r), b = new Audio(p.row('B'));
        p.button(r, () => assert.fail('should not click'));
        await b.play(); assert.equal(start('A'), 'busy');
        assert.equal(cleanup('A'), true); assert.equal(a.muted, false); assert.equal(b.paused, false);
    });
    await test('two overlapping lazy loads are not allowed to race', async () => {
        const p = page(), ra = p.row('A'), rb = p.row('B');
        const a = new Audio(ra), b = new Audio(rb);
        p.button(ra, () => {}); p.button(rb, () => assert.fail('second lazy click'));
        assert.equal(start('A'), 'ready');
        assert.equal(start('B'), 'busy');
        assert.equal(cleanup('B'), true); assert.equal(cleanup('A'), true);
        assert.equal(a.muted, false); assert.equal(b.muted, false);
    });
    await test('watchdog cleans up a disconnected runner', async () => {
        const p = page(), r = p.row('A'), a = new Audio(r);
        const initial = state(a);
        p.button(r, () => { a.src = objectURL(wav(1)); a.currentTime = 4; a.play(); });
        const originalTimer = global.setTimeout;
        let watchdog;
        global.setTimeout = (fn, delay, ...args) => {
            if (delay === 15000) { watchdog = fn; return 0; }
            return originalTimer(fn, delay, ...args);
        };
        try { assert.equal(start('A'), 'ready'); } finally { global.setTimeout = originalTimer; }
        assert.equal(a.muted, true);
        watchdog();
        assert.deepEqual(state(a), initial);
        assert.equal(window.__afaqVoiceCaptures.size, 0);
        assert.deepEqual(await read('A'), {status: 'unbound'});
    });
    await test('unbound, ambiguous, and shared players fail closed', async () => {
        const p = page(), ra = p.row('A'), rb = p.row('B');
        const a = new Audio(p.document, {id: 'external'}); a.src = objectURL(wav(1));
        p.button(ra, () => assert.fail('unbound button clicked'));
        assert.equal(start('A'), 'unbound');
        const owner = p.button(ra, null, {'aria-controls': 'external'});
        assert.equal(start('A'), 'ready');
        assert.deepEqual(await read('A'), expected('A', wav(1)));
        assert.equal(start('A', 'duplicate'), 'unbound');
        p.button(rb, null, {'aria-controls': 'external'});
        assert.deepEqual(await read('A'), {status: 'unbound'});
        cleanup('A'); assert.equal(start('A'), 'unbound');
        owner.attrs['aria-controls'] = 'none';
        new Audio(ra); new Audio(ra);
        assert.equal(start('A'), 'unbound');
    });
    await test('invalid type, empty, too large, and non-local URL are refused', async () => {
        const p = page(), a = new Audio(p.row('A'));
        for (const [bytes, type] of [[Buffer.from('video'), 'video/mp4'],
               [Buffer.from('nonsense'), ''], [Buffer.from('video'), 'audio/wav'],
               [Buffer.from('not audio'), 'audio/mpeg'], [wav(1), 'audio/mp4'],
               [wav(1).subarray(0, 44), 'audio/wav'], [Buffer.alloc(0), 'audio/wav'],
               [Buffer.alloc(4200000), 'audio/wav'], [Buffer.from('not audio'), 'application/ogg'],
               [Buffer.from('not audio'), 'audio/ogg']]) {
            a.src = objectURL(bytes, type);
            assert.equal(start('A'), 'ready');
            assert.deepEqual(await read('A'), {status: 'invalid'});
            cleanup('A');
        }
        a.src = 'https://example.invalid/never-fetch';
        global.fetch = () => assert.fail('remote fetch attempted');
        assert.equal(start('A'), 'ready');
        assert.deepEqual(await read('A'), {status: 'invalid'});
        cleanup('A');
    });
    await test('valid Opus Ogg (including application/ogg) passes the format gate', async () => {
        const p = page(), a = new Audio(p.row('A'));
        const opus = Buffer.alloc(47); opus.write('OggS'); opus[5] = 2; opus[26] = 1; opus[27] = 19;
        opus.write('OpusHead', 28); opus[36] = 1; opus[37] = 1;
        for (const type of ['audio/ogg; codecs=opus', 'application/ogg']) {
            a.src = objectURL(opus, type); assert.equal(start('A'), 'ready');
            assert.deepEqual(await read('A'), expected('A', opus)); cleanup('A');
        }
        // A second, non-audio logical stream must not pass just because the
        // first stream is audio or the MIME claims to be audio.
        const video = Buffer.from(opus);
        video.writeUInt32LE(2, 14); video.write('theora!!', 28);
        for (const bytes of [Buffer.concat([opus, video]), opus.subarray(0, 40)]) {
            a.src = objectURL(bytes, 'audio/ogg');
            assert.equal(start('A'), 'ready');
            assert.deepEqual(await read('A'), {status: 'invalid'}); cleanup('A');
        }
    });
    await test('pending, failed click and failed fetch all restore target state', async () => {
        const p = page(), r = p.row('A'), a = new Audio(r);
        const initial = state(a);
        const button = p.button(r, () => {});
        assert.equal(start('A'), 'ready'); assert.equal(a.muted, true);
        assert.deepEqual(await read('A'), {status: 'pending'});
        assert.equal(cleanup('A'), true); assert.deepEqual(state(a), initial);
        button.onClick = () => { a.play(); throw Error('click error'); };
        assert.throws(() => start('A'), /click error/);
        assert.equal(cleanup('A'), true); assert.deepEqual(state(a), initial);
        button.onClick = () => { a.src = objectURL(wav(1)); a.play(); };
        assert.equal(start('A'), 'ready');
        global.fetch = async () => { throw Error('fetch error'); };
        assert.deepEqual(await read('A'), {status: 'invalid'});
        assert.equal(cleanup('A'), true); assert.deepEqual(state(a), initial);
    });
    await test('stale currentSrc or changed source during fetch cannot be attributed', async () => {
        const p = page(), a = new Audio(p.row('A'));
        const first = objectURL(wav(1)), second = objectURL(wav(2));
        a.src = second; a.currentSrc = first;
        assert.equal(start('A'), 'ready');
        assert.deepEqual(await read('A'), {status: 'pending'});
        a.currentSrc = second;
        global.fetch = async (...args) => { const res = await nativeFetch(...args); a.src = first; return res; };
        assert.deepEqual(await read('A'), {status: 'unbound'});
        cleanup('A');
    });
    await test('orphaned or replaced child source cannot expose stale currentSrc', async () => {
        const p = page(), a = new Audio(p.row('A'));
        const first = objectURL(wav(1)), second = objectURL(wav(2));
        a.src = first; delete a.attrs.src;
        assert.equal(start('A'), 'ready');
        assert.deepEqual(await read('A'), {status: 'pending'}); cleanup('A');
        const child = new Element('source', {src: second}, a);
        assert.equal(start('A'), 'ready');
        assert.deepEqual(await read('A'), {status: 'pending'});
        a.currentSrc = second;
        assert.deepEqual(await read('A'), expected('A', wav(2)));
        // The source may change between returning the bytes and finally.
        child.attrs.src = first;
        assert.equal(cleanup('A'), false);
        // A player with multiple not-yet-selected sources may only select
        // from the sources present when capture began.
        a.currentSrc = '';
        new Element('source', {src: second}, a);
        assert.equal(start('A'), 'ready');
        const third = objectURL(wav(3));
        child.attrs.src = third; a.currentSrc = third;
        assert.deepEqual(await read('A'), {status: 'unbound'});
        cleanup('A');
    });
    await test('already bound source is pinned before read, even across other playback', async () => {
        const p = page(), a = new Audio(p.row('A')), b = new Audio(p.row('B'));
        a.src = objectURL(wav(1)); b.src = objectURL(wav(2));
        assert.equal(start('A'), 'ready');
        a.src = b.src; await b.play();
        assert.deepEqual(await read('A'), {status: 'unbound'});
        cleanup('A'); assert.equal(b.paused, false);
    });
    await test('expired, reassigned or unrestored sessions cannot commit', async () => {
        const p = page(), r = p.row('A'), a = new Audio(r);
        p.button(r, () => { a.src = objectURL(wav(1)); a.play(); });
        assert.equal(start('A'), 'ready');
        assert.deepEqual(await read('A'), expected('A', wav(1)));
        a.pause = () => {}; // Media state did not actually change.
        assert.equal(cleanup('A'), false);
        assert.equal(a.muted, false);
        // A subsequent cleanup (e.g. watchdog already closed the session)
        // must not claim that restoration succeeded.
        assert.equal(cleanup('A'), null);
        assert.equal(start('A'), 'ready');
        assert.deepEqual(await read('A'), expected('A', wav(1)));
        a.src = objectURL(wav(2));
        assert.equal(cleanup('A'), false);
    });
    await test('navigation or cleanup during a fetch discards its result', async () => {
        const p = page(), r = p.row('A'), a = new Audio(r);
        a.src = objectURL(wav(1)); assert.equal(start('A'), 'ready');
        global.fetch = async () => { cleanup('A'); return {ok: true, blob: async () => new Blob([wav(1)], {type: 'audio/wav'})}; };
        assert.deepEqual(await read('A'), {status: 'unbound'});
    });
    await test('legacy global hook is never called', async () => {
        const p = page(), r = p.row('A'), a = new Audio(r);
        window.__afaqHook2 = true; p.button(r, () => assert.fail('legacy play'));
        assert.equal(start('A'), 'legacy'); cleanup('A'); assert.equal(a.muted, false);
    });
    console.log(cases + ' offline page scenarios passed');
})().catch(err => { console.error(err); process.exitCode = 1; })
    .finally(() => urls.forEach(url => URL.revokeObjectURL(url)));
