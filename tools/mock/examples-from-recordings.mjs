#!/usr/bin/env node
/**
 * Turns a WireMock recording into OpenAPI response examples for Prism.
 *
 * The backend contract leaves many compat endpoints as untyped objects, so
 * Prism can only answer `{}` for them. Once the desktop has been pointed at
 * `mock.sh record` and browsed once, the recorded real responses here become
 * examples for the matching spec operations, and Prism serves them verbatim.
 *
 * Recorded concrete URLs (e.g. `/api/v1/sphere/posts/123`) are matched back
 * onto spec templates (`/api/v1/sphere/posts/{post_id}`).
 *
 * usage: examples-from-recordings.mjs <openapi.json> <recordings-dir> <out.json>
 */
import fs from 'node:fs';
import path from 'node:path';

const [, , specPath, recordingsDir, out] = process.argv;
if (!specPath || !recordingsDir || !out) {
  console.error(
    'usage: examples-from-recordings.mjs <openapi.json> <recordings-dir> <out.json>',
  );
  process.exit(2);
}

const spec = JSON.parse(fs.readFileSync(specPath, 'utf8'));
const mappingsDir = path.join(recordingsDir, 'mappings');
const filesDir = path.join(recordingsDir, '__files');

if (!fs.existsSync(mappingsDir)) {
  console.log('[mock-examples] no mappings, skipping');
  process.exit(0);
}

function escapeRegex(value) {
  return value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

function templateRegex(template) {
  const pattern = template
    .split('/')
    .map((segment) =>
      /^\{[^}]+\}$/.test(segment) ? '[^/]+' : escapeRegex(segment),
    )
    .join('/');
  return new RegExp(`^${pattern}$`);
}

const routes = [];
for (const [template, item] of Object.entries(spec.paths ?? {})) {
  for (const method of ['get', 'post', 'put', 'patch', 'delete']) {
    if (!item[method]) continue;
    routes.push({ method: method.toUpperCase(), template, regex: templateRegex(template) });
  }
}

function matchRoute(method, url) {
  const pathname = url.split('?')[0];
  // Exact templates win over parameterized ones so `/posts/featured` is not
  // mistaken for `/posts/{post_id}`.
  let fallback = null;
  for (const route of routes) {
    if (route.method !== method || !route.regex.test(pathname)) continue;
    if (!route.template.includes('{')) return route;
    fallback ??= route;
  }
  return fallback;
}

function readBody(response) {
  if (typeof response.body === 'string') {
    try {
      return JSON.parse(response.body);
    } catch {
      return null;
    }
  }
  if (response.bodyFileName) {
    const file = path.join(filesDir, response.bodyFileName);
    if (!fs.existsSync(file)) return null;
    try {
      return JSON.parse(fs.readFileSync(file, 'utf8'));
    } catch {
      return null;
    }
  }
  return null;
}

const examples = {};
let scanned = 0;
let kept = 0;

for (const name of fs.readdirSync(mappingsDir)) {
  if (!name.endsWith('.json')) continue;
  scanned += 1;
  let mapping;
  try {
    mapping = JSON.parse(fs.readFileSync(path.join(mappingsDir, name), 'utf8'));
  } catch {
    continue;
  }
  const request = mapping.request ?? {};
  const response = mapping.response ?? {};
  const method = String(request.method ?? '').toUpperCase();
  const url = request.urlPath ?? request.url ?? request.urlPattern;
  if (!method || typeof url !== 'string') continue;
  if (response.status !== 200 && response.status !== 201) continue;
  const body = readBody(response);
  if (body === undefined || body === null) continue;

  // The backend contract omits some compat endpoints entirely (the client
  // still calls them). Fall back to the recorded concrete path so the mock
  // spec can gain that operation; a parameterized path cannot be inferred, but
  // the exact screen that was browsed works.
  const matched = matchRoute(method, url);
  const pathKey = matched?.template ?? url.split('?')[0];

  const headers = response.headers ?? {};
  const total = Object.entries(headers).find(
    ([key]) => key.toLowerCase() === 'x-total',
  )?.[1];

  const key = `${method} ${pathKey}`;
  if (examples[key]) continue;
  examples[key] = {
    body,
    ...(total !== undefined && !Number.isNaN(Number(total))
      ? { xTotal: Number(total) }
      : {}),
  };
  kept += 1;
}

fs.mkdirSync(path.dirname(out), { recursive: true });
fs.writeFileSync(out, JSON.stringify(examples, null, 2));
console.log(
  `[mock-examples] ${kept}/${scanned} recordings matched -> ${out}`,
);
