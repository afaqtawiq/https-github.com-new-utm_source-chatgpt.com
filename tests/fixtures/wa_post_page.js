// Offline DOM double for the runner's actual WA_ROWS_JS. No browser or network.
const assert = require('node:assert/strict');
const readRows = eval('(' + JSON.parse(require('node:fs').readFileSync(0, 'utf8')) + ')');
global.Node = {ELEMENT_NODE: 1, TEXT_NODE: 3};
const text = value => ({nodeType: Node.TEXT_NODE, textContent: value});

class Element {
    constructor(tag, attrs = {}, parent = null, value = '') {
        this.tag = tag; this.attrs = attrs; this.parentElement = parent;
        this.nodeType = Node.ELEMENT_NODE;
        this.childNodes = value ? [text(value)] : [];
        if (parent) parent.childNodes.push(this);
    }
    get id() { return this.attrs.id || ''; }
    getAttribute(key) { return this.attrs[key] ?? null; }
    get classList() { return {contains: value => (this.attrs.class || '').split(' ').includes(value)}; }
    get innerText() { return this.childNodes.map(n => n.nodeType === Node.TEXT_NODE ? n.textContent : n.innerText).join(''); }
    matches(selectors) {
        return selectors.split(',').some(selector => {
            const match = selector.trim().match(/^([a-z]+)?(?:\.([\w-]+))?((?:\[[^\]]+\])*)$/);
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
    getClientRects() { return [{}]; }
    click() { this.onClick?.(); }
    remove() { this.parentElement.childNodes = this.parentElement.childNodes.filter(node => node !== this); }
}
const root = new Element('main', {id: 'main'});
global.document = {querySelectorAll: selector => {
    assert.equal(selector, '#main [data-id]');
    return root.querySelectorAll('[data-id]');
}};
global.fetch = () => assert.fail('network not allowed');
const row = (id, cls, parent = root) => new Element('div', {'data-id': id, class: cls}, parent);
const body = (parent, value) => new Element('span', {class: 'selectable-text'}, parent, value);
const emoji = (parent, alt) => new Element('img', {class: 'emoji', alt}, parent);
const snapshot = () => Object.fromEntries(readRows().map(r => [r.id, r]));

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
const long = row('long', 'message-out');
const partial = body(long, 'كشف حسابات…');
const more = new Element('button', {}, long, 'Read more');
more.onClick = () => { partial.childNodes = [text('كشف حسابات كاملة')]; more.remove(); };
const incoming = row('incoming-long', 'message-in');
body(incoming, 'كشف حسابات…');
new Element('button', {}, incoming, 'قراءة المزيد').onClick = () => assert.fail('incoming clicked');

const before = snapshot();
assert.deepEqual(before.sent, {id: 'sent', direction: 'outgoing', text: '⚠\nالمبلغ 50 👍', truncated: false});
assert.equal(before.received.direction, 'incoming');
assert.equal(before.jumbo.text, '👍');
assert.equal(before.quoted.text, 'مختلف');
assert.equal(before.reaction.text, '');
assert.equal(before.unknown.direction, null);
assert.equal(before.conflict.direction, null);
assert.equal(before.false_id.direction, null);
assert(!before.nested && !before.composer);
assert.equal(before.long.truncated, true);
readRows(['long', 'incoming-long']);
const after = snapshot();
assert.equal(after.long.truncated, false);
assert.equal(after.long.text, 'كشف حسابات كاملة');
assert.equal(after['incoming-long'].truncated, true);
console.log('PASS row direction, message body, emoji, exclusions and scoped expansion');
