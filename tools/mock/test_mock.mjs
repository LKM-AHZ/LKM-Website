#!/usr/bin/env node
/**
 * Self-check for the mock spec pipeline.
 *
 * Runs examples-from-recordings.mjs and patch-spec.mjs on a tiny fixture and
 * asserts the pieces Prism depends on: template matching, missing-path
 * creation, recorded examples, envelope code pinning, minItems and X-Total.
 *
 * usage: node tools/mock/test_mock.mjs
 */
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'lkm-mock-'));

const spec = {
  openapi: '3.0.0',
  info: { title: 't', version: '1' },
  paths: {
    '/api/v1/posts': {
      get: {
        responses: {
          200: {
            content: {
              'application/json': { schema: { $ref: '#/components/schemas/ApiResp_Page' } },
            },
          },
        },
      },
    },
    '/api/v1/posts/{post_id}': {
      get: {
        responses: {
          200: {
            content: {
              'application/json': {
                schema: {
                  type: 'object',
                  additionalProperties: true,
                  title: 'BarePost',
                },
              },
            },
          },
        },
      },
    },
  },
  components: {
    schemas: {
      ApiResp_Page: {
        type: 'object',
        required: ['code', 'message'],
        properties: {
          code: { type: 'integer' },
          message: { type: 'string' },
          data: {
            type: 'object',
            properties: {
              items: { type: 'array', items: { additionalProperties: true, type: 'object' } },
              page: { type: 'integer' },
              total: { type: 'integer' },
            },
          },
        },
      },
    },
  },
};

const specPath = path.join(tmp, 'spec.json');
fs.writeFileSync(specPath, JSON.stringify(spec));

const recordings = path.join(tmp, 'recordings');
fs.mkdirSync(path.join(recordings, 'mappings'), { recursive: true });
fs.mkdirSync(path.join(recordings, '__files'), { recursive: true });
function record(name, url, body, headers = {}) {
  const file = `${name}.json`;
  fs.writeFileSync(path.join(recordings, '__files', file), JSON.stringify(body));
  fs.writeFileSync(
    path.join(recordings, 'mappings', `${name}.mapping.json`),
    JSON.stringify({
      request: { url, method: 'GET' },
      response: { status: 200, bodyFileName: file, headers },
    }),
  );
}
record('page', '/api/v1/posts?page=1', { code: 0, message: 'ok', data: { items: [{ id: 'p1' }], page: 1, total: 7 } }, { 'X-Total': '7' });
record('post', '/api/v1/posts/p1', { id: 'p1', title: 'Recorded' });
record('missing', '/api/v1/gap/endpoint', [{ id: 'g1' }], { 'X-Total': '1' });

const examplesPath = path.join(tmp, 'examples.json');
const outPath = path.join(tmp, 'out.json');

execFileSync(process.execPath, [path.join(here, 'examples-from-recordings.mjs'), specPath, recordings, examplesPath]);
const examples = JSON.parse(fs.readFileSync(examplesPath, 'utf8'));
assert.ok(examples['GET /api/v1/posts'], 'page recorded');
assert.ok(examples['GET /api/v1/posts/{post_id}'], 'concrete path matched to template');
assert.ok(examples['GET /api/v1/gap/endpoint'], 'unmatched path kept verbatim');

execFileSync(process.execPath, [path.join(here, 'patch-spec.mjs'), specPath, outPath, examplesPath]);
const out = JSON.parse(fs.readFileSync(outPath, 'utf8'));

const page = out.paths['/api/v1/posts'].get.responses['200'];
assert.equal(page.content['application/json'].examples.recorded.value.data.total, 7);
assert.equal(out.components.schemas.ApiResp_Page.properties.code.enum[0], 0);
assert.equal(page.headers['X-Total'].schema.example, 7, 'recorded X-Total kept');
const items = out.components.schemas.ApiResp_Page.properties.data.properties.items;
assert.equal(items.minItems, 2, '$ref-reached array gets minItems');

const post = out.paths['/api/v1/posts/{post_id}'].get.responses['200'];
assert.equal(post.content['application/json'].examples.recorded.value.title, 'Recorded');

const gap = out.paths['/api/v1/gap/endpoint'].get.responses['200'];
assert.equal(gap.content['application/json'].examples.recorded.value[0].id, 'g1');
assert.equal(gap.headers['X-Total'].schema.example, 1);

// Real contract: the application's primary REST reads must not sample `{}`
// or the literal "string", and feed links must refer to those same post IDs.
const contract = path.resolve(here, '../../LKM-service/tests/contracts/openapi.json');
execFileSync(process.execPath, [path.join(here, 'patch-spec.mjs'), contract, outPath]);
const demoSpec = JSON.parse(fs.readFileSync(outPath, 'utf8'));
const response = (route) => demoSpec.paths[route].get.responses['200'];
const examplesAt = (route) => response(route).content['application/json'].examples;
const posts = examplesAt('/api/v1/sphere/posts').demo.value;
assert.ok(posts.length >= 2);
assert.equal(new Set(posts.map((post) => post.id)).size, posts.length);
assert.ok(posts.every((post) => post.title !== 'string' && post.content.length > 20));
assert.ok(posts.every((post) => post.publisher.name === 'mockuser'));
assert.equal(response('/api/v1/sphere/posts').headers['X-Total'].schema.example, posts.length);
for (const post of posts) {
  assert.deepEqual(examplesAt('/api/v1/sphere/posts/{post_id}')[`demo-${post.id}`].value, post);
}
const feed = examplesAt('/api/v1/timeline').demo.value;
assert.equal(feed.code, 0);
assert.deepEqual(feed.data.items.map((row) => row.id), posts.map((row) => row.id));
assert.equal(feed.data.next_cursor, null);
// Recordings keep priority over defaults on compatibility routes.
fs.writeFileSync(examplesPath, JSON.stringify({
  'GET /api/v1/sphere/posts': { body: [{ id: 'recorded-post' }], xTotal: 1 },
}));
execFileSync(process.execPath, [path.join(here, 'patch-spec.mjs'), contract, outPath, examplesPath]);
const recordedSpec = JSON.parse(fs.readFileSync(outPath, 'utf8'));
assert.equal(recordedSpec.paths['/api/v1/sphere/posts'].get.responses['200']
  .content['application/json'].examples.recorded.value[0].id, 'recorded-post');

fs.rmSync(tmp, { recursive: true, force: true });
console.log('[mock-test] ok');
