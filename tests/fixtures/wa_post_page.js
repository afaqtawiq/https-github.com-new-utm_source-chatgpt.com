// Execute the actual WA_ROWS_JS against a small offline DOM double.
// Browser integration tests separately use Playwright and local HTML.
const assert = require('node:assert/strict');
const readRows = eval('(' + JSON.parse(require('node:fs').readFileSync(0, 'utf8')) + ')');
global.Node = {ELEMENT_NODE: 1, TEXT_NODE: 3};
const text = value => ({nodeType: Node.TEXT_NODE, nodeValue: value});

class Element {
    constructor(tag, attrs = {}, parent = null, value = '') {
        this.tag = tag; this.attrs = attrs; this.parentElement = parent;
        this.nodeType = Node.ELEMENT_NODE;
        this.childNodes = value ? [text(value)] : [];
        if (parent) parent.childNodes.push(this);
    }
    get tagName() { return this.tag.toUpperCase(); }
    get hidden() { return this.attrs.hidden === true; }
    get id() { return this.attrs.id || ''; }
    getAttribute(key) { return this.attrs[key] ?? null; }
    get classList() { return {contains: value => (this.attrs.class || '').split(' ').includes(value)}; }
    get innerText() { return this.childNodes.map(n => n.nodeType === Node.TEXT_NODE ? n.nodeValue : n.innerText).join(''); }
    matches(selectors) {
        return selectors.split(',').some(selector => {
            selector = selector.trim();
            if (selector === '#main [data-id]') {
                return this.matches('[data-id]') && !!this.parentElement?.closest('#main');
            }
            if (selector === '#main') return this.id === 'main';
            const match = selector.match(/^([a-z]+)?(?:\.([\w-]+))?((?:\[[^\]]+\])*)$/);
            assert(match, 'unexpected selector: ' + selector);
            const [, tag, cls, attrs] = match;
            if (tag && tag !== this.tag || cls && !this.classList.contains(cls)) return false;
            return [...attrs.matchAll(/\[([\w-]+)(?:([*]?=)"([^"]*)")?\]/g)].every(([, attr, op, value]) => {
                const actual = this.getAttribute(attr);
                return actual !== null && (!op || (op === '=' ? actual === value : actual.includes(value)));
            });
        });
    }
    closest(selector) {
        for (let el = this; el; el = el.parentElement)
            if (el.matches(selector)) return el;
        return null;
    }
    descendants() {
        return this.childNodes.filter(node => node.nodeType === Node.ELEMENT_NODE)
            .flatMap(el => [el, ...el.descendants()]);
    }
    querySelectorAll(selector) { return this.descendants().filter(el => el.matches(selector)); }
    contains(el) { return el === this || this.descendants().includes(el); }
    getClientRects() { return this.hidden ? [] : [{}]; }
    click() { this.onClick?.(); }
    remove() { this.parentElement.childNodes = this.parentElement.childNodes.filter(node => node !== this); }
}
const root = new Element('main', {id: 'main'});
global.document = {querySelector: selector => { assert.equal(selector, '#main'); return root; }};
global.getComputedStyle = el => ({display: el.hidden ? 'none' : 'block', visibility: 'visible'});
global.fetch = () => assert.fail('network not allowed');
const row = (id, cls, parent = root) => new Element('div', {'data-id': id, class: cls}, parent);
const body = (parent, value) => new Element('span', {class: 'selectable-text'}, parent, value);
const emoji = (parent, alt) => new Element('img', {class: 'emoji', alt}, parent);
const snapshot = arg => Object.fromEntries(readRows(arg).map(r => [r.id, r]));

const wrapped = row('sent', '', new Element('div', {class: 'message-out'}, root));
const msg = body(wrapped, '⚠');
new Element('br', {}, msg);
new Element('b', {}, msg, 'المبلغ');
msg.childNodes.push(text(' 50 '));
emoji(msg, '👍');
new Element('span', {}, wrapped, '22:01');
const other = row('received', '');
body(new Element('div', {class: 'message-in'}, other), '👍');
emoji(row('jumbo', 'message-out'), '👍');
const quote = row('quoted', 'message-out');
body(new Element('div', {'data-testid': 'quoted-message'}, quote), '👍');
body(quote, 'مختلف');
const reaction = row('reaction', 'message-out');
emoji(new Element('div', {'data-testid': 'reactions'}, reaction), '👍');
body(row('unknown', ''), '👍');
body(new Element('div', {class: 'message-out'}, row('conflict', 'message-in')), '👍');
body(row('false_id', 'message-out'), '👍');
body(row('nested', 'message-out', row('parent', 'message-in')), '👍');
body(row('composer', 'message-out', new Element('footer', {}, root)), '👍');
body(row('header', 'message-out', new Element('header', {}, root)), '👍');
const long = row('long', 'message-out');
const partial = body(long, 'كشف حسابات…');
let clicks = 0;
const more = new Element('button', {}, long, 'Read more');
more.onClick = () => { clicks++; partial.childNodes = [text('كشف حسابات كاملة')]; more.remove(); };
const incoming = row('incoming-long', 'message-in');
body(incoming, 'كشف حسابات…');
new Element('button', {}, incoming, 'قراءة المزيد').onClick = () => assert.fail('incoming clicked');

for (let i = 0; i < 2; i++) {
    const duplicate = row('duplicate', 'message-out');
    body(duplicate, 'كشف حسابات…');
    new Element('button', {}, duplicate, 'Read more').onClick = () => assert.fail('duplicate clicked');
}
const hidden = row('hidden', 'message-out');
body(hidden, 'كشف حسابات…');
new Element('button', {hidden: true, 'data-testid': 'read-more'}, hidden).onClick = () => assert.fail('hidden clicked');
const noArg = readRows();
for (const arg of [null, undefined, [], 'long', {id: 'long'}, 123, [null, '']]) {
    assert.deepEqual(readRows(arg), noArg, 'invalid or empty input must be a read-only snapshot');
}
assert.equal(clicks, 0);
const before = snapshot();
assert.deepEqual(before.sent, {id: 'sent', outgoing: true, text: '⚠\nالمبلغ 50 👍', collapsed: false});
assert.equal(before.received.outgoing, false);
assert.equal(before.jumbo.text, '👍');
assert.equal(before.quoted.text, 'مختلف');
assert.equal(before.reaction.text, '');
assert.equal(before.unknown.outgoing, false);
assert.equal(before.conflict.outgoing, false);
assert.equal(before.false_id.outgoing, false);
assert(!before.nested && !before.composer && !before.header);
assert.equal(before.long.collapsed, true);
assert.equal(before.hidden.collapsed, true);
assert.deepEqual(readRows(['long', 'incoming-long', 'duplicate', 'hidden', 'long']), []);
const after = snapshot(null);
assert.equal(clicks, 1);
assert.equal(after.long.collapsed, false);
assert.equal(after.long.text, 'كشف حسابات كاملة');
assert.equal(after['incoming-long'].collapsed, true);
console.log('PASS null/omitted arguments, directions, message bodies, emoji, scoped expansion and duplicate ids');
