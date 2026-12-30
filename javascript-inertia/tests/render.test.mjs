// javascript-inertia/tests/render.test.mjs
import assert from "node:assert/strict";
import test from "node:test";
import { renderInertiaPage } from "../render.ts";

function initialPage(message, url = "/") {
    return { component: "Home", props: { errors: {}, message }, url, version: "dev" };
}

for (const basePath of ["/", "/javascript-inertia/"]) {
    test(`Inertia v3 bootstrap and bundle URL at ${basePath}`, () => {
        const page = initialPage("Howdy, World!", basePath);
        const html = renderInertiaPage(page, basePath);
        const payload = html.match(/<script data-page="app" type="application\/json">([\s\S]*?)<\/script>/);
        assert.ok(payload, "missing Inertia v3 initial-page element");
        assert.deepEqual(JSON.parse(payload[1]), page);
        assert.ok(html.includes('<div id="app"></div>'));
        assert.ok(html.includes(`<script type="module" src="${basePath}bundle.js"></script>`));
        assert.doesNotMatch(html, /<div[^>]*data-page=/);
    });
}

test("JSON survives hostile mixed-case closing tags and HTML-special characters", () => {
    const message = '</sCrIpT><script>window.injected=true</script>&"\'<>\\u003c';
    const page = initialPage(message, '/javascript-inertia/?test=<&"\'');
    const html = renderInertiaPage(page, "/javascript-inertia/");
    const payload = html.match(/<script data-page="app" type="application\/json">([\s\S]*?)<\/script>/);
    assert.ok(payload);
    assert.ok(!payload[1].includes("<"), "literal '<' must not enter raw script data");
    assert.deepEqual(JSON.parse(payload[1]), page);
    assert.equal([...html.matchAll(/<script\b/gi)].length, 2);
    assert.equal([...html.matchAll(/<\/script\s*>/gi)].length, 2);
    assert.ok(!html.includes("<script>window.injected"));
});
