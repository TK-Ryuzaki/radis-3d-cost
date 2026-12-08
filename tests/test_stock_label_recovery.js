const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const stockScript = fs.readFileSync(path.join(__dirname, '../app/static/stock.js'), 'utf8');
const ids = ['a'.repeat(32), 'b'.repeat(32)];
const requestId = 'c'.repeat(32);
const jobId = 'd'.repeat(32);

function makeBrowser(fetchImpl, values = new Map()) {
  const elements = new Map();
  const getElement = id => {
    if (!elements.has(id)) elements.set(id, {
      hidden: false, textContent: '', max: 1, value: 0,
      classList: {add() {}, remove() {}, toggle() {}},
      setAttribute() {}, replaceChildren() {}, append() {}, focus() {},
    });
    return elements.get(id);
  };
  const window = {
    radisAuth: {user: {username: 'stock-operator'}},
    crypto: {randomUUID: () => `${requestId.slice(0, 8)}-${requestId.slice(8, 12)}-${requestId.slice(12, 16)}-${requestId.slice(16, 20)}-${requestId.slice(20)}`},
  };
  const context = {
    window,
    document: {addEventListener() {}, getElementById: getElement, querySelectorAll: () => []},
    localStorage: {
      getItem: key => values.get(key) ?? null,
      setItem: (key, value) => values.set(key, String(value)),
      removeItem: key => values.delete(key),
    },
    fetch: fetchImpl,
    console,
    setTimeout,
    clearTimeout,
    Date,
    JSON,
    Math,
    Number,
    String,
    Array,
    Set,
    Map,
    Promise,
    Error,
    TypeError,
    encodeURIComponent,
  };
  vm.createContext(context);
  vm.runInContext(stockScript, context, {filename: 'stock.js'});
  context.renderFilaments = () => {};
  context.updateFilamentPrintProgress = (_ids, _total, accepted) => Number(accepted) || 0;
  context.getPending = () => context.readPendingFilamentPrintQueue();
  return {context, elements, storage: values};
}

function jsonResponse(status, payload) {
  return {ok: status >= 200 && status < 300, status, json: async () => payload};
}

function finishedJobResponse() {
  return jsonResponse(200, {
    job_id: jobId, status: 'finished',
    progress: {completed: 2, total: 2},
    result: {status: 'finished', accepted: 2, total: 2},
  });
}

test('session expiry during polling resumes the saved original job after reload', async () => {
  let postCount = 0;
  let sessionExpired = true;
  const transmissions = new Map();
  const fetchImpl = async (url, options = {}) => {
    if (url.endsWith('/print-queue')) {
      postCount += 1;
      const body = JSON.parse(options.body);
      assert.equal(body.request_id, requestId);
      for (const id of ids) transmissions.set(id, (transmissions.get(id) || 0) + 1);
      return jsonResponse(202, {job_id: jobId, total: 2, format: 'description'});
    }
    if (url.includes('/print-jobs/')) {
      if (sessionExpired) return jsonResponse(401, {detail: 'Connexion requise.'});
      return finishedJobResponse();
    }
    throw new Error(`Unexpected request: ${url}`);
  };
  const browser = makeBrowser(fetchImpl);
  const {context} = browser;
  const queue = {request_id: requestId, ids, format: 'description', job_id: null};
  assert.equal(context.savePendingFilamentPrintQueue(queue), true);

  await context.followPendingFilamentPrintQueue(queue);
  assert.deepEqual(JSON.parse(JSON.stringify(context.getPending())), {request_id: requestId, ids, format: 'description', job_id: jobId});
  assert.equal(postCount, 1);

  // Reload/re-authentication reuses localStorage and polls the original job;
  // it does not submit another batch.
  sessionExpired = false;
  const reloaded = makeBrowser(fetchImpl, browser.storage);
  await reloaded.context.resumePendingFilamentPrintQueue();
  assert.equal(postCount, 1);
  assert.equal(reloaded.context.getPending(), null);
  assert.deepEqual([...transmissions.values()], [1, 1]);
});

test('a created batch whose HTTP response is lost is recovered with the same request ID', async () => {
  let acceptedBatches = 0;
  let postCount = 0;
  const jobsByRequest = new Map();
  const transmissions = new Map();
  const fetchImpl = async (url, options = {}) => {
    if (url.endsWith('/print-queue')) {
      postCount += 1;
      const body = JSON.parse(options.body);
      assert.equal(body.request_id, requestId);
      let job = jobsByRequest.get(body.request_id);
      if (!job) {
        acceptedBatches += 1;
        job = {job_id: jobId, ids: body.ids};
        jobsByRequest.set(body.request_id, job);
        for (const id of body.ids) transmissions.set(id, (transmissions.get(id) || 0) + 1);
      }
      if (postCount === 1) throw new TypeError('The browser never received the response');
      return jsonResponse(202, {job_id: job.job_id, total: 2, format: body.format, reused: true});
    }
    if (url.includes('/print-jobs/')) return finishedJobResponse();
    throw new Error(`Unexpected request: ${url}`);
  };
  const browser = makeBrowser(fetchImpl);
  const {context} = browser;
  const queue = {request_id: requestId, ids, format: 'description', job_id: null};
  assert.equal(context.savePendingFilamentPrintQueue(queue), true);

  await context.followPendingFilamentPrintQueue(queue);
  assert.equal(context.getPending().job_id, null);
  const reloaded = makeBrowser(fetchImpl, browser.storage);
  await reloaded.context.resumePendingFilamentPrintQueue();

  assert.equal(acceptedBatches, 1);
  assert.equal(postCount, 2);
  assert.equal(reloaded.context.getPending(), null);
  assert.deepEqual([...transmissions.values()], [1, 1]);
});
