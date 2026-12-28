# Howdy from [InertiaJS](https://inertiajs.com/)

## Run Locally

```bash
docker compose up --build
open http://localhost:3000/javascript-inertia/

```
or

```bash
npm ci
npm run dev
```

and visit http://localhost:3000/. The development command builds the client first. For client edits, run `npm run dev:client` in a second terminal to watch and rebuild the bundle.

## Build and Run

```bash
npm run typecheck
npm test
npm run build
node dist/server.js
```


```
  package.json
  server.ts
  render.ts
  tests/render.test.mjs
  public/
    app.js
    Pages/
      Home.js
```

&copy;2026 [Stan Carver II](http://stancarver.com)

![Made in Texas](../_dashboard/www/assets/made-in-texas.png)
