// javascript-node/tests/server.test.js
'use strict';

const assert = require('node:assert/strict');
const { spawn, spawnSync } = require('node:child_process');
const net = require('node:net');
const path = require('node:path');
const { once } = require('node:events');
const { after, before, test } = require('node:test');
const { createHowdyServer } = require('../server.js');

let server;
let base;

before(async () => {
  server = createHowdyServer();
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  base = `http://127.0.0.1:${server.address().port}`;
});

after(async () => {
  await new Promise((resolve, reject) => {
    server.close(error => error ? reject(error) : resolve());
  });
});

test('root GET returns the complete minimal Howdy page', async () => {
  const response = await fetch(base + '/');
  assert.equal(response.status, 200);
  assert.equal(response.headers.get('content-type'), 'text/html; charset=utf-8');
  const body = await response.text();
  assert.match(body, /^<!doctype html>/);
  assert.match(body, /<title>Howdy from Node\.js<\/title>/);
  assert.equal((body.match(/<h1>/g) ?? []).length, 1);
  assert.match(body, /<h1>Howdy, World!<\/h1>/);
  assert.equal(Number(response.headers.get('content-length')), Buffer.byteLength(body));
});

test('prefixed and query-string requests match the direct root response', async () => {
  const root = await (await fetch(base + '/')).text();
  for (const path of ['/javascript-node/', '/?probe=1', '/javascript-node/?probe=1']) {
    const response = await fetch(base + path);
    assert.equal(response.status, 200);
    assert.equal(await response.text(), root);
  }
});

test('HEAD returns the same metadata without a response body', async () => {
  const get = await fetch(base + '/');
  await get.arrayBuffer();
  const head = await fetch(base + '/', { method: 'HEAD' });
  assert.equal(head.status, 200);
  assert.equal(head.headers.get('content-type'), get.headers.get('content-type'));
  assert.equal(head.headers.get('content-length'), get.headers.get('content-length'));
  assert.equal(await head.text(), '');
});

test('unknown paths return 404, not a false successful demo', async () => {
  for (const path of ['/missing', '/javascript-node/missing']) {
    const response = await fetch(base + path);
    assert.equal(response.status, 404);
    assert.doesNotMatch(await response.text(), /Howdy, World!/);
  }
});

test('unsupported methods return 405 and advertise allowed methods', async () => {
  const response = await fetch(base + '/', { method: 'POST' });
  assert.equal(response.status, 405);
  assert.equal(response.headers.get('allow'), 'GET, HEAD');
  assert.equal(await response.text(), 'Method Not Allowed\n');
});

test('CLI refuses an invalid port', () => {
  const result = spawnSync(process.execPath, [path.join(__dirname, '../server.js')], {
    env: { ...process.env, HOST: '127.0.0.1', PORT: '0' },
    encoding: 'utf8',
    timeout: 5000,
  });
  assert.equal(result.error, undefined);
  assert.notEqual(result.status, 0);
  assert.match(result.stderr, /PORT must be an integer/);
});

test('CLI receives SIGTERM and exits cleanly', { timeout: 10000 }, async t => {
  const reservation = net.createServer();
  reservation.listen(0, '127.0.0.1');
  await once(reservation, 'listening');
  const port = reservation.address().port;
  await new Promise((resolve, reject) => {
    reservation.close(error => error ? reject(error) : resolve());
  });
  const child = spawn(process.execPath, [path.join(__dirname, '../server.js')], {
    env: { ...process.env, HOST: '127.0.0.1', PORT: String(port) },
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  t.after(() => {
    if (child.exitCode === null && child.signalCode === null) child.kill('SIGKILL');
  });
  const exited = once(child, 'exit');
  const [ready] = await Promise.race([
    once(child.stdout, 'data'),
    exited.then(() => assert.fail('server exited before readiness')),
  ]);
  assert.match(ready.toString(), /Howdy from Node.js listening/);
  const response = await fetch(`http://127.0.0.1:${port}/`);
  assert.equal(response.status, 200);
  assert.match(await response.text(), /Howdy, World!/);
  child.kill('SIGTERM');
  const [code, signal] = await exited;
  assert.equal(code, 0);
  assert.equal(signal, null);
});
