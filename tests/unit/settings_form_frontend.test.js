// Run with: node --test tests/unit/settings_form_frontend.test.js
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const template = fs.readFileSync(path.join(__dirname, '../../WebGui/templates/settings_form.html'), 'utf8');
const source = template.slice(template.indexOf('        // A rendered baseline belongs'), template.indexOf('        // --- Docs Tab ---'));

function deferred() {
    let resolve;
    const promise = new Promise(r => { resolve = r; });
    return {promise, resolve};
}
function response(data, status = 200) {
    return {ok: status >= 200 && status < 300, status, json: async () => data};
}
const tick = () => new Promise(resolve => setImmediate(resolve));

class Element {
    constructor(tag = 'DIV') {
        this.tagName = tag;
        this.style = {};
        this.dataset = {};
        this.listeners = {};
        this.children = [];
        this.disabled = false;
        this.readOnly = false;
        this.value = '';
        this.validity = {valid: true};
        this._text = '';
    }
    set textContent(value) { this._text = value; this.children = []; }
    get textContent() { return this._text + this.children.map(child => child.textContent).join(''); }
    addEventListener(event, callback) { (this.listeners[event] ||= []).push(callback); }
    dispatch(event) { for (const callback of this.listeners[event] || []) callback.call(this); }
    appendChild(child) { this.children.push(child); }
    blur() { this.dispatch('change'); this.ownerDocument.activeElement = null; }
}

function harness(specs, handler) {
    const ids = {};
    for (const id of ['applyRestartBtn', 'changesStatusText', 'changesStatusLight', 'changesList', 'pendingChangesList']) ids[id] = new Element();
    const groups = specs.map(spec => {
        const group = new Element();
        group.dataset = {field: spec.name, type: spec.kind || 'text', sensitive: String(!!spec.sensitive)};
        if (!spec.sensitive) group.dataset.baseline = JSON.stringify(spec.baseline);
        const field = new Element(spec.select ? 'SELECT' : 'INPUT');
        field.name = spec.name;
        field.type = spec.inputType || 'text';
        field.value = spec.value ?? String(spec.baseline ?? '');
        field.checked = !!spec.checked;
        field.options = (spec.options || []).map(value => ({value}));
        const status = new Element();
        group.querySelector = query => query === '.field-save-status' ? status : field;
        group.field = field;
        group.status = status;
        return group;
    });
    const document = {
        activeElement: null,
        querySelectorAll: selector => selector === '.settings-field' ? groups : [],
        getElementById: id => ids[id],
        createElement: tag => new Element(tag.toUpperCase()),
        createTextNode: text => { const element = new Element(); element.textContent = text; return element; }
    };
    groups.forEach(group => { group.field.ownerDocument = document; });
    const requests = [];
    const fetch = (url, options = {}) => {
        requests.push({url, options, body: options.body && JSON.parse(options.body)});
        return handler(url, options, requests);
    };
    const context = vm.createContext({document, fetch, console, setTimeout, clearTimeout});
    vm.runInContext(source, context);
    const run = expression => vm.runInContext(expression, context);
    return {groups, ids, document, requests, run};
}

test('initial fetch cannot overwrite a concurrent edit; save uses rendered CAS baseline', async () => {
    const initial = deferred();
    const h = harness([{name: 'Mode', baseline: 'Photo'}], (url, options) => {
        if (url.endsWith('/current')) return initial.promise;
        if (url.endsWith('/update')) return Promise.resolve(response({success: true, value: 'Video'}));
        return Promise.resolve(response({changes: {Mode: 'Video'}, restart_requested: false}));
    });
    h.run('setupAutoSave()');
    const field = h.groups[0].field;
    field.value = 'Video'; field.dispatch('input'); field.dispatch('change');
    await tick();
    initial.resolve(response({values: {Mode: 'Photo'}}));
    await tick();
    assert.equal(field.value, 'Video');
    assert.deepEqual(h.requests.find(r => r.url.endsWith('/update')).body, {field: 'Mode', value: 'Video', expected: 'Photo'});
});

test('apply waits for blur-triggered save and never overwrites Mode or reloads', async () => {
    const save = deferred();
    const h = harness([{name: 'Mode', baseline: 'Photo'}], url => {
        if (url.endsWith('/current')) return Promise.resolve(response({values: {Mode: 'Photo'}}));
        if (url.endsWith('/update')) return save.promise;
        if (url.includes('apply-and-restart')) return Promise.resolve(response({success: true, restart_requested: true}));
        return Promise.resolve(response({changes: {}, restart_requested: true}));
    });
    h.run('setupAutoSave()'); await tick();
    const field = h.groups[0].field;
    h.document.activeElement = field;
    field.value = 'Video'; field.dispatch('input');
    const applying = h.run('applyAndRestart()');
    await tick();
    assert.equal(h.requests.filter(r => r.url.includes('apply-and-restart')).length, 0);
    save.resolve(response({success: true, value: 'Video'}));
    await applying; await tick();
    assert.equal(h.requests.filter(r => r.url.endsWith('/update')).length, 1);
    assert.equal(h.requests.filter(r => r.url.includes('apply-and-restart')).length, 1);
    assert.match(h.ids.changesStatusText.textContent, /Restart requested.*not verified/);
});

test('failed save and unfinished edits block restart', async () => {
    const h = harness([{name: 'x', baseline: 'a'}, {name: 'y', baseline: 'b'}], url => {
        if (url.endsWith('/current')) return Promise.resolve(response({values: {x: 'a', y: 'b'}}));
        if (url.endsWith('/update')) return Promise.resolve(response({error: 'bad'}, 500));
        return Promise.resolve(response({changes: {x: 'a'}, restart_requested: false}));
    });
    h.run('setupAutoSave()'); await tick();
    const x = h.groups[0].field;
    x.value = 'bad'; x.dispatch('input'); x.dispatch('change'); await tick();
    assert.match(h.groups[0].status.textContent, /Save failed/);
    await h.run('applyAndRestart()');
    assert.match(h.ids.changesStatusText.textContent, /resolve unsaved/);
    assert.equal(h.requests.filter(r => r.url.includes('apply-and-restart')).length, 0);
    const y = h.groups[1].field;
    y.value = 'unfinished'; y.dispatch('input');
    await h.run('refreshSettings()');
    assert.equal(y.value, 'unfinished');
});

test('a saved but untracked edit directs the user to restart manually', async () => {
    const h = harness([{name: 'Mode', baseline: 'Cam'}], url => {
        if (url.endsWith('/current')) return Promise.resolve(response({values: {Mode: 'Cam'}}));
        if (url.endsWith('/update')) return Promise.resolve(response({success: false, saved: true}, 500));
        return Promise.resolve(response({changes: {}, restart_requested: false}));
    });
    h.run('setupAutoSave()'); await tick();
    const field = h.groups[0].field;
    field.value = 'Stream'; field.dispatch('input'); field.dispatch('change'); await tick();
    assert.match(h.groups[0].status.textContent, /saved.*restart tracking.*manually/i);
    await h.run('applyAndRestart()');
    assert.equal(h.requests.filter(r => r.url.includes('apply-and-restart')).length, 0);
});

test('conflicts require an explicit choice and keep mine retries CAS on latest, including further races', async () => {
    let attempts = 0;
    const h = harness([{name: 'count', baseline: 1, inputType: 'number'}], url => {
        if (url.endsWith('/current')) return Promise.resolve(response({values: {count: 1}}));
        if (url.endsWith('/update')) {
            attempts++;
            return Promise.resolve(attempts < 3 ? response({error: 'conflict', current: attempts + 1}, 409) : response({success: true, value: 9}));
        }
        return Promise.resolve(response({changes: {count: 9}, restart_requested: false}));
    });
    h.run('setupAutoSave()'); await tick();
    const field = h.groups[0].field;
    field.value = '9'; field.dispatch('input'); field.dispatch('change'); await tick();
    await h.run('applyAndRestart()');
    assert.equal(h.requests.filter(r => r.url.includes('apply-and-restart')).length, 0);
    for (let i = 0; i < 2; i++) {
        const keep = h.groups[0].status.children.find(child => child.textContent === 'Keep mine');
        assert.ok(keep); keep.dispatch('click'); await tick();
    }
    assert.deepEqual(h.requests.filter(r => r.url.endsWith('/update')).map(r => r.body.expected), [1, 2, 3]);
    assert.equal(h.groups[0].status.textContent, '');
});

test('use latest updates field without a write and refresh skips focused and dirty fields', async () => {
    let latest = 'a';
    const h = harness([{name: 'mode', baseline: 'a'}], url => {
        if (url.endsWith('/current')) return Promise.resolve(response({values: {mode: latest}}));
        if (url.endsWith('/update')) return Promise.resolve(response({error: 'conflict', current: 'c'}, 409));
        return Promise.resolve(response({changes: {}, restart_requested: false}));
    });
    h.run('setupAutoSave()'); await tick();
    const field = h.groups[0].field;
    h.document.activeElement = field; latest = 'b';
    await h.run('refreshSettings()'); assert.equal(field.value, 'a');
    field.value = 'mine'; field.dispatch('input'); field.dispatch('change'); await tick();
    h.groups[0].status.children.find(child => child.textContent === 'Use latest').dispatch('click');
    assert.equal(field.value, 'c');
    assert.equal(h.requests.filter(r => r.url.endsWith('/update')).length, 1);
});

test('queued saves serialize and apply waits for all of them', async () => {
    const first = deferred();
    const second = deferred();
    let count = 0;
    const h = harness([{name: 'n', baseline: 1, inputType: 'number'}], url => {
        if (url.endsWith('/current')) return Promise.resolve(response({values: {n: 1}}));
        if (url.endsWith('/update')) return (++count === 1 ? first : second).promise;
        if (url.includes('apply-and-restart')) return Promise.resolve(response({success: true, restart_requested: true}));
        return Promise.resolve(response({changes: {n: 3}, restart_requested: false}));
    });
    h.run('setupAutoSave()'); await tick();
    const f = h.groups[0].field;
    f.value = '2'; f.dispatch('input'); f.dispatch('change'); await tick();
    f.value = '3'; f.dispatch('input'); f.dispatch('change');
    const applying = h.run('applyAndRestart()'); await tick();
    assert.equal(count, 1);
    first.resolve(response({success: true, value: 2})); await tick();
    assert.equal(count, 2);
    assert.equal(h.requests.filter(r => r.url.endsWith('/update'))[1].body.expected, 2);
    assert.equal(h.requests.filter(r => r.url.includes('apply-and-restart')).length, 0);
    second.resolve(response({success: true, value: 3}));
    await applying;
    assert.equal(h.requests.filter(r => r.url.includes('apply-and-restart')).length, 1);
});

test('checkbox, array enum, tuple, numbers and secrets use correct payloads without exposing secrets', async () => {
    const specs = [
        {name: 'flag', kind: 'bool', baseline: false, inputType: 'checkbox'},
        {name: 'resolution', kind: 'enum', baseline: [640, 480], select: true, value: '[640, 480]', options: ['[640, 480]', '[1280, 720]']},
        {name: 'size', kind: 'tuple', baseline: [1, 2], value: '1, 2'},
        {name: 'number', kind: 'float', baseline: 2, inputType: 'number'},
        {name: 'api_key', kind: 'password', sensitive: true, value: ''}
    ];
    const h = harness(specs, (url, options) => {
        if (url.endsWith('/current')) return Promise.resolve(response({values: {flag: false, resolution: [640, 480], size: [1, 2], number: 2, api_key: 'do-not-display'}}));
        if (url.endsWith('/update')) return Promise.resolve(response({success: true, value: JSON.parse(options.body).value}));
        return Promise.resolve(response({changes: {api_key: 'do-not-display'}, restart_requested: false}));
    });
    h.run('setupAutoSave()'); await tick();
    const [flag, resolution, size, number, secret] = h.groups.map(g => g.field);
    flag.checked = true; resolution.value = '[1280, 720]'; size.value = '4, 5'; number.value = '3.5'; secret.value = 'private-secret';
    for (const f of [flag, resolution, size, number, secret]) { f.dispatch('input'); f.dispatch('change'); }
    await tick();
    const payloads = h.requests.filter(r => r.url.endsWith('/update')).map(r => r.body);
    assert.deepEqual(payloads.map(p => p.value), [true, [1280, 720], [4, 5], 3.5, 'private-secret']);
    assert.equal('expected' in payloads[4], false);
    assert.equal(secret.value, '');
    assert.doesNotMatch(h.ids.changesList.textContent, /do-not-display|private-secret/);
    number.value = ''; number.dispatch('input'); number.dispatch('change');
    assert.match(h.groups[3].status.textContent, /Invalid/);
    assert.equal(h.requests.filter(r => r.url.endsWith('/update')).length, 5);
});