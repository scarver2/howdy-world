// javascript-inertia/render.ts
import { type InertiaPage } from "./types.js";

export function renderInertiaPage(page: InertiaPage, basePath: string): string {
    // Inertia v3 obtains its initial page from a JSON script element.
    // Script data is raw text: HTML entities would corrupt the JSON, and
    // any literal "<" could begin a closing script tag (case-insensitive).
    const json = JSON.stringify(page).replace(/</g, "\\u003c");

    return `<!doctype html>
<html>
  <head>
    <meta charset="utf-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1" />
    <title>Howdy from InertiaJS</title>
  </head>
  <body>
    <script data-page="app" type="application/json">${json}</script>
    <div id="app"></div>
    <script type="module" src="${basePath}bundle.js"></script>
  </body>
</html>`;
}
