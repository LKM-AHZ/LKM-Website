#!/usr/bin/env node
/**
 * Builds the OpenAPI spec Prism serves from the backend contract snapshot.
 *
 * The checked-in snapshot has no examples and leaves response containers
 * unconstrained, so a schema sampler produces empty arrays, negative integers
 * and a non-zero `ApiResp.code` — which the desktop client turns into an
 * `ApiException`. This script only rewrites the snapshot for mock serving:
 *
 *   - every response array gets `minItems: 2`
 *   - every response integer gets `minimum: 0`
 *   - every `ApiResp*` envelope is pinned to `code: 0` / `message: "ok"`
 *   - the identity, capability and health endpoints get explicit examples,
 *     because their schema is `additionalProperties: true` (or the values
 *     carry meaning) and cannot be generated.
 *
 * It never touches the runtime contract; only Prism reads the output.
 */
import fs from 'node:fs';
import path from 'node:path';

const demo = JSON.parse(fs.readFileSync(
  new URL('./demo-data.json', import.meta.url), 'utf8',
));

const [, , src, out, examplesPath] = process.argv;
if (!src || !out) {
  console.error('usage: patch-spec.mjs <openapi.json> <out.json> [examples.json]');
  process.exit(2);
}

const spec = JSON.parse(fs.readFileSync(src, 'utf8'));

/** Response graphs only: request bodies are validated by Prism, and a
 * `minItems` there would reject legitimate payloads. $refs are followed, so
 * component schemas reached from a response get patched too. */
const visited = new Set();

function walk(node) {
  if (!node || typeof node !== 'object') return;
  if (Array.isArray(node)) {
    node.forEach(walk);
    return;
  }
  if (visited.has(node)) return;
  visited.add(node);
  if (node.type === 'array' && node.minItems === undefined) node.minItems = 2;
  if (node.type === 'integer' && node.minimum === undefined) node.minimum = 0;
  if (typeof node.$ref === 'string' && node.$ref.startsWith('#/components/schemas/')) {
    const name = node.$ref.slice('#/components/schemas/'.length);
    const target = spec.components?.schemas?.[name];
    if (target) walk(target);
  }
  for (const value of Object.values(node)) walk(value);
}

for (const pathItem of Object.values(spec.paths ?? {})) {
  for (const op of Object.values(pathItem)) {
    if (!op || typeof op !== 'object' || !op.responses) continue;
    walk(op.responses);
  }
}

/** Pagination counters are meaningless at 0 in a mock run: the UI would show
 * "no more pages" next to generated items. Only fields reached above count. */
const counterNames = new Set(['page', 'pages', 'total', 'size', 'count', 'limit']);
function bumpCounters(schema) {
  if (!schema || typeof schema !== 'object') return;
  for (const [key, value] of Object.entries(schema)) {
    if (value && typeof value === 'object' && !Array.isArray(value)) {
      if (
        counterNames.has(key) &&
        value.type === 'integer' &&
        (value.minimum ?? 0) < 1
      ) {
        value.minimum = 1;
      }
      bumpCounters(value);
    }
  }
}
for (const schema of visited) {
  if (schema.properties) bumpCounters(schema.properties);
}

for (const [name, schema] of Object.entries(spec.components?.schemas ?? {})) {
  if (!name.startsWith('ApiResp') || !schema.properties) continue;
  schema.properties.code = { type: 'integer', enum: [0], example: 0 };
  if (schema.properties.message) {
    schema.properties.message = { type: 'string', enum: ['ok'], example: 'ok' };
  }
}

const iso = '2026-01-01T00:00:00Z';
const account = {
  id: '00000000-0000-4000-8000-000000000001',
  name: 'mockuser',
  nick: 'Mock User',
  language: 'zh_CN',
  region: '',
  is_superuser: true,
  automated_id: null,
  profile: {
    id: '00000000-0000-4000-8000-000000000001',
    bio: 'External mock account.',
    picture: null,
    background: null,
    verification: null,
    active_badge: null,
    username_color: null,
    links: [],
    experience: 1280,
    level: 7,
    social_credits: 100.0,
    social_credits_level: 1,
    leveling_progress: 0.42,
    created_at: iso,
    updated_at: iso,
    deleted_at: null,
  },
  perk_subscription: null,
  badges: [],
  contacts: [],
  activated_at: iso,
  created_at: iso,
  updated_at: iso,
  deleted_at: null,
};

const capability = { enabled: true, revision: 1 };
const meta = {
  capabilities: {
    affiliations: capability,
    auth: capability,
    accounts: capability,
    chat: capability,
    posts: capability,
  },
};

const health = {
  code: 0,
  message: 'ok',
  request_id: 'mock',
  data: {
    status: 'ok',
    db: { status: 'ok' },
    redis: { status: 'ok' },
    auth: { status: 'ok' },
  },
};

/** Recorded responses (`mock.sh record`) become examples, so untyped compat
 * endpoints serve real data instead of `{}`. Explicit examples below still
 * win for the endpoints whose values must stay consistent with the seeded
 * session. */
function ensureOperation(pathKey, method) {
  spec.paths ??= {};
  const item = (spec.paths[pathKey] ??= {});
  const operation = (item[method] ??= { responses: {} });
  operation.responses ??= {};
  const response = (operation.responses['200'] ??= {
    description: 'Recorded mock response',
    content: { 'application/json': {} },
  });
  response.content ??= {};
  const media = (response.content['application/json'] ??= {});
  return { response, media };
}

const recorded = new Map();
if (examplesPath && fs.existsSync(examplesPath)) {
  const parsed = JSON.parse(fs.readFileSync(examplesPath, 'utf8'));
  let applied = 0;
  for (const [key, entry] of Object.entries(parsed)) {
    const [method, pathKey] = key.split(' ');
    const { response, media } = ensureOperation(pathKey, method.toLowerCase());
    media.examples = { recorded: { value: entry.body } };
    response.headers ??= {};
    response.headers['X-Total'] ??= {
      description: 'Total item count (mock)',
      schema: { type: 'integer', example: entry.xTotal ?? 2 },
    };
    recorded.set(key, entry);
    applied += 1;
  }
  console.log(`[mock-spec] applied ${applied} recorded examples`);
}

/** The client paginates from the `X-Total` response header. Prism cannot add a
 * header the contract does not declare, so declare one on every GET 200 with
 * the recorded value when available. */
for (const [pathKey, item] of Object.entries(spec.paths ?? {})) {
  if (!item.get) continue;
  const response = item.get.responses?.['200'];
  if (!response) continue;
  response.headers ??= {};
  if (response.headers['X-Total']) continue;
  const total = recorded.get(`GET ${pathKey}`)?.xTotal ?? 2;
  response.headers['X-Total'] = {
    description: 'Total item count (mock)',
    schema: { type: 'integer', example: total },
  };
}

function setExample(pathKey, method, value) {
  const media =
    spec.paths?.[pathKey]?.[method]?.responses?.['200']?.content?.[
      'application/json'
    ];
  if (!media) {
    console.warn(`[mock-spec] no 200 JSON at ${method.toUpperCase()} ${pathKey}`);
    return;
  }
  media.examples = { mock: { value } };
}

setExample('/api/v1/stargate/accounts/me', 'get', account);
setExample('/api/v1/stargate/accounts/{username}', 'get', account);
setExample('/api/v1/meta', 'get', meta);
setExample('/api/v1/health', 'get', health);

// These compatibility endpoints deliberately have open object schemas. A
// schema sampler cannot infer SnPost/Publisher or meaningful feed types.
// Keep the GraphQL and REST read views on the same IDs and content.
const publisher = {
  id: account.id, name: account.name, nick: '小林', type: 0,
  bio: '记录生活，也分享技术。', account_id: account.id,
  picture: null, background: null, created_at: iso, updated_at: iso,
};
const posts = demo.content.map((row) => ({
  id: row.id, title: row.title, description: row.excerpt, content: row.content,
  slug: row.slug, language: 'zh-CN', type: 0, visibility: 0, content_type: 0,
  publisher_id: account.id, publisher, attachments: [], tags: [], categories: [],
  reactions_count: { thumbs_up: row.likeCount }, reactions_made: {},
  upvotes: row.likeCount, downvotes: 0, views_total: row.viewCount,
  views_unique: row.viewCount, replies_count: row.commentCount,
  created_at: row.createdAt, updated_at: row.createdAt, published_at: row.publishedAt,
}));
const feed = demo.content.map((row, index) => ({
  id: row.id, item_type: ({ column_post: 'column', blog_post: 'blog' })[row.contentType] ?? row.contentType,
  author_id: row.authorId, author_name: row.authorName, board_id: row.boardId,
  title: row.title, content_preview: row.excerpt, created_at: row.createdAt,
  sort_score: demo.content.length - index, url: `/content/posts/${row.id}`,
}));
const envelope = (data) => ({ code: 0, message: 'ok', data });
const demoResponses = {
  '/api/v1/sphere/posts': posts,
  '/api/v1/sphere/posts/featured': posts.slice(0, 2),
  '/api/v1/sphere/posts/bookmarks': posts.slice(0, 1),
  '/api/v1/sphere/posts/drafts': [],
  '/api/v1/sphere/posts/{post_id}': posts[0],
  '/api/v1/sphere/publishers': [publisher],
  '/api/v1/sphere/publishers/of/{account_id}': [publisher],
  '/api/v1/sphere/publishers/{identifier}': publisher,
  '/api/v1/sphere/publishers/{publisher_name}/posts': posts,
  '/api/v1/stargate/accounts/id/{user_id}': account,
  '/api/v1/timeline': envelope({ items: feed, next_cursor: null }),
};
for (const [pathKey, value] of Object.entries(demoResponses)) {
  // User recordings take priority. Do not invent routes absent from the contract.
  if (recorded.has(`GET ${pathKey}`)) continue;
  const response = spec.paths?.[pathKey]?.get?.responses?.['200'];
  const media = response?.content?.['application/json'];
  if (!media) continue;
  media.examples = { demo: { value } };
  if (pathKey === '/api/v1/sphere/posts/{post_id}') {
    for (const post of posts) media.examples[`demo-${post.id}`] = { value: post };
  }
  const total = Array.isArray(value) ? value.length : value.data?.items?.length;
  if (total !== undefined && response.headers?.['X-Total']) {
    response.headers['X-Total'].schema.example = total;
  }
}

fs.mkdirSync(path.dirname(out), { recursive: true });
fs.writeFileSync(out, JSON.stringify(spec, null, 2));
console.log(
  `[mock-spec] wrote ${out} (${Object.keys(spec.paths).length} paths, ` +
    `${Object.keys(spec.components?.schemas ?? {}).length} schemas)`,
);
