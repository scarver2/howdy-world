// javascript-node/server.js
'use strict';

const { createServer } = require('node:http');

const page = `<!doctype html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Howdy from Node.js</title>
</head>
<body>
  <h1>Howdy, World!</h1>
</body>
</html>
`;

function createHowdyServer() {
  return createServer((request, response) => {
    const path = request.url.split('?', 1)[0];

    if (path !== '/' && path !== '/javascript-node/') {
      response.writeHead(404, { 'Content-Type': 'text/plain; charset=utf-8' });
      response.end('Not Found\n');
      return;
    }

    if (request.method !== 'GET' && request.method !== 'HEAD') {
      response.writeHead(405, {
        Allow: 'GET, HEAD',
        'Content-Type': 'text/plain; charset=utf-8',
      });
      response.end('Method Not Allowed\n');
      return;
    }

    response.writeHead(200, {
      'Content-Type': 'text/html; charset=utf-8',
      'Content-Length': Buffer.byteLength(page),
    });
    response.end(request.method === 'HEAD' ? undefined : page);
  });
}

if (require.main === module) {
  const host = process.env.HOST ?? '127.0.0.1';
  const port = Number(process.env.PORT ?? '3000');
  if (!Number.isInteger(port) || port < 1 || port > 65535) {
    throw new Error('PORT must be an integer between 1 and 65535');
  }
  const server = createHowdyServer();
  server.listen(port, host, () => {
    console.log(`Howdy from Node.js listening on ${host}:${port}`);
  });

  // An explicit signal handler allows the Node process to shut down cleanly
  // even as PID 1 in a container. Bound the wait for active HTTP connections.
  let stopping = false;
  function shutdown() {
    if (stopping) return;
    stopping = true;
    const timer = setTimeout(() => server.closeAllConnections(), 5000).unref();
    server.close(error => {
      clearTimeout(timer);
      if (error) {
        console.error(error.message);
        process.exitCode = 1;
      }
    });
  }
  process.once('SIGTERM', shutdown);
  process.once('SIGINT', shutdown);
}

module.exports = { createHowdyServer };
