const assert = require('node:assert/strict');
const {createHash} = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

test('compact Tutor chat reuses a saved legacy request ID', async () => {
    const stored = Object.create(null);
    const localStorage = new Proxy(stored, {
        get(target, key) {
            if (key === 'getItem') return name => target[name] ?? null;
            if (key === 'setItem') return (name, value) => { target[name] = value; };
            if (key === 'removeItem') return name => { delete target[name]; };
            return target[key];
        },
    });
    const posts = [];
    const window = {
        async fetch(url, options) {
            posts.push(JSON.parse(options.body));
            throw Error('Connection interrupted');
        },
    };
    vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../cloud.js'), 'utf8'), {
        window, localStorage, crypto: globalThis.crypto, TextEncoder,
        document: {getElementById: () => ({dataset: {participant: 'current'}})},
    });
    const compact = {trigger: 'message', session_id: 'feedback_session', selected_id: 'part', message: 'Why?', intent: 'dialogue'};
    const previous = {trigger: 'message', session_id: 'feedback_session', source_id: 'example',
        original_scene: {objects: []}, scene: {objects: []}, explanation: '', edits: [], task: 'Explain.',
        goals: [], selected_id: 'part', message: 'Why?', intent: 'dialogue', revision_reason: ''};
    const digest = value => createHash('sha256').update(JSON.stringify(value)).digest('hex');
    const oldKey = 'feedback-request-current-' + digest(previous);
    const newKey = 'feedback-request-current-' + digest(compact);
    const requestId = 'cc0d7585-b816-4324-81d9-666926829596';
    stored['feedback-request-other-' + digest(previous)] = 'different-participant';
    const unexpectedLegacyRead = () => { throw Error('Legacy request should not be read'); };
    await window.CloudPersistence.migrateFeedbackRetry(compact, unexpectedLegacyRead);

    stored[oldKey] = requestId;
    await window.CloudPersistence.migrateFeedbackRetry(compact, () => previous);
    assert.equal(stored[newKey], requestId);
    assert.equal(stored[oldKey], undefined);
    assert.equal(stored['feedback-request-other-' + digest(previous)], 'different-participant');

    const send = () => window.fetch('/api/feedback', {method: 'POST', body: JSON.stringify(compact)});
    await assert.rejects(send(), /Connection interrupted/);
    await window.CloudPersistence.migrateFeedbackRetry(compact, unexpectedLegacyRead);
    await assert.rejects(send(), /Connection interrupted/);
    assert.deepEqual(posts, [{...compact, _request_id: requestId}, {...compact, _request_id: requestId}]);
});
