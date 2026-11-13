// Optional native-browser acceptance. Existing FastAPI + Vite, synthetic OCR only.
// WEB_TEST_PYTHON, PLAYWRIGHT_MODULE and optionally WEB_TEST_BROWSER select installed tools.
// GENEALOGY_WEB_TEST_POSTGRES_URL uses the existing guarded disposable-schema fixture.
import assert from 'node:assert/strict';
import { spawn, spawnSync } from 'node:child_process';
import { randomBytes } from 'node:crypto';
import { mkdirSync, mkdtempSync, writeFileSync } from 'node:fs';
import { createServer } from 'node:net';
import { resolve, delimiter } from 'node:path';
import { createInterface } from 'node:readline';
import { pathToFileURL } from 'node:url';
const web = resolve(import.meta.dirname, '../..');
const python = process.env.WEB_TEST_PYTHON;
assert(python, 'Set WEB_TEST_PYTHON to the installed test environment');
const { chromium } = await import(
  process.env.PLAYWRIGHT_MODULE ? pathToFileURL(process.env.PLAYWRIGHT_MODULE).href : 'playwright'
);
const password = randomBytes(24).toString('base64url');
mkdirSync(resolve(web, '.test-runtime'), { recursive: true });
const root = mkdtempSync(resolve(web, '.test-runtime/a033-browser-'));
const env = {
  ...process.env,
  GENEALOGY_WEB_TEST_PASSWORD: password,
  PYTHONPATH: [
    resolve(web, '../api/src'),
    resolve(web, '../../services/genealogy/src'),
    resolve(web, '../../services/extraction/src'),
    resolve(web, '../../services/recognition/src'),
    process.env.PYTHONPATH,
  ]
    .filter(Boolean)
    .join(delimiter),
};
const fixture = resolve(web, 'tests/backend/fixture.py');
const api = spawn(python, [fixture, root], {
  env,
  cwd: web,
  windowsHide: true,
  stdio: ['ignore', 'pipe', 'pipe'],
});
let vite;
let browser;
let log = '';
const checks = [];
api.stderr.on('data', (data) => {
  log += String(data);
});
function runFixture(...args) {
  const result = spawnSync(python, [fixture, root, ...args], {
    env,
    cwd: web,
    windowsHide: true,
    timeout: 90000,
    encoding: 'utf8',
  });
  assert.equal(result.status, 0, 'Disposable fixture operation failed');
}
async function available(url) {
  for (let n = 0; n < 300; n++) {
    try {
      if ((await fetch(url)).ok) return;
    } catch {}
    await new Promise((done) => setTimeout(done, 100));
  }
  throw new Error('Local test server did not start');
}
try {
  const origin = await new Promise((done, reject) => {
    const timeout = setTimeout(() => reject(new Error('API fixture startup failed')), 90000);
    api.on('error', reject);
    createInterface({ input: api.stdout }).on('line', (line) => {
      try {
        const value = JSON.parse(line);
        if (value.port) {
          clearTimeout(timeout);
          done('http://127.0.0.1:' + value.port);
        }
      } catch {}
    });
  });
  await available(origin + '/health/live');
  const port = await new Promise((done) => {
    const server = createServer();
    server.listen(0, '127.0.0.1', () => {
      const value = server.address().port;
      server.close(() => done(value));
    });
  });
  const base = 'http://127.0.0.1:' + port;
  vite = spawn(
    process.execPath,
    [
      resolve(web, 'node_modules/vite/bin/vite.js'),
      '--host',
      '127.0.0.1',
      '--port',
      String(port),
      '--strictPort',
    ],
    {
      cwd: web,
      env: { ...env, WEB_API_PROXY_TARGET: origin },
      windowsHide: true,
      stdio: ['ignore', 'pipe', 'pipe'],
    },
  );
  vite.stderr.on('data', (data) => {
    log += String(data);
  });
  await available(base);
  browser = await chromium.launch({
    headless: true,
    ...(process.env.WEB_TEST_BROWSER
      ? { executablePath: process.env.WEB_TEST_BROWSER }
      : { channel: 'msedge' }),
    args: ['--disable-background-networking'],
  });
  console.log('Local API and Vite ready; Edge started');
  const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
  context.setDefaultTimeout(60000);
  const page = await context.newPage();
  const urls = [];
  const errors = [];
  page.on('request', (request) => urls.push(request.url()));
  page.on('pageerror', (error) => errors.push(error.message));
  async function login(target, role = 'researcher') {
    await target.getByLabel('Логин').fill('web-test-' + role);
    await target.getByLabel('Пароль').fill(password);
    await target.getByRole('button', { name: 'Войти в пространство →' }).click();
    await target.getByRole('heading', { name: 'Архив документов' }).waitFor();
  }

  await page.goto(base + '/tree');
  await page.getByLabel('Логин').waitFor();
  await login(page);
  await page
    .getByRole('link', { name: /Загрузить документ/ })
    .last()
    .click();
  await page.getByLabel(/Скан документа/).setInputFiles({
    name: 'synthetic-scan.png',
    mimeType: 'image/png',
    buffer: Buffer.from(
      'iVBORw0KGgoAAAANSUhEUgAAAAgAAAAICAIAAABLbSncAAAAFElEQVR4nGNUco5kwAaYsIoOWgkAmcUAzrD4498AAAAASUVORK5CYII=',
      'base64',
    ),
  });
  await page.getByLabel('Название документа').fill('A-03.3 проверка дерева');
  await page.getByRole('button', { name: 'Загрузить документ', exact: true }).click();
  await page.getByRole('heading', { name: 'A-03.3 проверка дерева' }).waitFor();
  const did = new URL(page.url()).pathname.split('/').at(-1);
  console.log('Uploaded test document; seeding synthetic relationship input');
  runFixture('--seed-relationships', did);
  console.log('Fixture seeded');
  await page.getByRole('link', { name: 'Родственные связи этого документа' }).click();
  await page.getByRole('button', { name: 'Повторить анализ документа' }).click();
  const relationLink = page.getByRole('link', { name: 'Родитель → ребёнок', exact: true });
  await relationLink.waitFor();
  const href = await relationLink.getAttribute('href');
  await page.getByRole('link', { name: /Генеалогическое дерево/ }).click();
  await page.getByRole('img', { name: /Генеалогический граф/ }).waitFor();
  await page.getByLabel('Выбрать участника').selectOption({ index: 1 });
  await page.getByRole('link', { name: /Родитель → ребёнок · Предположение/ }).waitFor();
  const first = await page.getByLabel('Выбрать участника').inputValue();
  await page.getByRole('button', { name: 'Увеличить дерево' }).click();
  await page.getByRole('button', { name: 'Центрировать на участнике' }).click();
  assert((await page.locator('.tree-canvas canvas').count()) > 0);
  await page.getByRole('link', { name: 'Открыть карточку' }).click();
  await page.getByText('Это упоминание, а не объединённая карточка Person.').waitFor();
  checks.push('real FastAPI data, canvas renderer, selection and existing mention card');
  const detail = await context.newPage();
  await detail.goto(base + '/login');
  await login(detail);
  await detail.goto(base + href);
  // In-memory authentication survives SPA links but not a hard navigation.
  if (await detail.getByLabel('Логин').count()) {
    await login(detail);
    await detail
      .getByRole('link', { name: /Родственные связи/ })
      .first()
      .click();
    await detail.getByRole('link', { name: 'Родитель → ребёнок', exact: true }).click();
  }
  await detail.getByRole('button', { name: 'Подтвердить связь' }).click();
  await detail.getByText('Решение сохранено.', { exact: true }).waitFor();
  await page.getByRole('link', { name: /Генеалогическое дерево/ }).click();
  const read = page.waitForResponse(
    (response) => response.url().includes('/api/v1/relationships?') && response.ok(),
  );
  await page.getByRole('button', { name: 'Обновить дерево' }).click();
  const realPage = await (await read).json();
  await page.getByLabel('Выбрать участника').selectOption(first);
  await page.getByRole('link', { name: /Родитель → ребёнок · Подтверждено/ }).waitFor();
  checks.push('confirmed status from real API after refresh');
  const out = resolve(
    process.env.A033_BROWSER_OUTPUT || resolve(web, '../../../../.verification/a033-browser'),
  );
  mkdirSync(out, { recursive: true });
  await page.evaluate(() => window.scrollTo(0, 0));
  await page.screenshot({ path: resolve(out, 'tree-real.png'), fullPage: true });
  const template = realPage.items[0];
  const rows = Array.from({ length: 999 }, (_, i) => ({
    ...template,
    id: 'perf-' + i,
    source_endpoint: 'perf-' + Math.floor(i / 2),
    target_endpoint: 'perf-' + (i + 1),
    status: i % 2 ? 'confirmed' : 'proposed',
    type: i % 11 === 0 ? 'adoptive_parent' : 'parent',
    direction: 'parent_to_child',
    result: {
      subject: { label: 'Участник ' + Math.floor(i / 2) },
      object: { label: 'Участник ' + (i + 1) },
    },
  }));
  let requests = 0;
  await page.route('**/api/v1/relationships?*', (route) => {
    const offset = Number(new URL(route.request().url()).searchParams.get('offset'));
    requests++;
    return route.fulfill({
      json: {
        items: rows.slice(offset, offset + 100),
        total: 999,
        limit: 100,
        offset,
        publication_threshold: 35,
      },
    });
  });
  await page.bringToFront();
  const started = Date.now();
  await page.getByRole('button', { name: 'Обновить дерево' }).click();
  await page
    .getByRole('img', { name: 'Генеалогический граф: 1000 участников, 999 связей' })
    .waitFor();
  const loadMs = Date.now() - started;
  assert.equal(requests, 10);
  await page.getByLabel('Поиск участника').fill('Участник 600');
  await page.getByLabel('Выбрать участника').selectOption('n:perf-600');
  await page.getByRole('button', { name: 'Центрировать на участнике' }).click();
  await page.getByRole('button', { name: 'Увеличить дерево' }).click();
  await page.getByRole('button', { name: 'Переместить дерево влево' }).click();
  const frameMs = await page.evaluate(async () => {
    const samples = [];
    let previous = performance.now();
    for (let i = 0; i < 20; i++) {
      await new Promise(requestAnimationFrame);
      const now = performance.now();
      samples.push(now - previous);
      previous = now;
    }
    return samples.sort((a, b) => a - b)[10];
  });
  await page.evaluate(() => window.scrollTo(0, 0));
  await page.screenshot({ path: resolve(out, 'tree-1000-focus.png'), fullPage: true });
  await page.getByRole('button', { name: 'Вписать дерево' }).click();
  await page.evaluate(() => window.scrollTo(0, 0));
  await page.screenshot({ path: resolve(out, 'tree-1000-overview.png'), fullPage: true });
  assert(loadMs < 15000, '1000-node fixture exceeded 15s including ten HTTP test responses');
  checks.push('1000 connected nodes, 999 edges, 10 API pages, focus/zoom/pan, canvas screenshots');
  // A realistic API cap must not silently drop additional hypotheses between the same people.
  const dense = [
    ...rows,
    ...rows.map((row) => ({ ...row, id: 'alternative-' + row.id })),
    { ...rows[0], id: 'extra-one' },
    { ...rows[1], id: 'extra-two' },
  ];
  const byPerson = new Map();
  for (const row of dense)
    for (const id of [row.source_endpoint, row.target_endpoint]) {
      const list = byPerson.get(id) || [];
      list.push(row);
      byPerson.set(id, list);
    }
  await page.unroute('**/api/v1/relationships?*');
  let connectedRequests = 0;
  await page.route('**/api/v1/relationships?*', (route) => {
    connectedRequests++;
    const query = new URL(route.request().url()).searchParams;
    if (!query.has('participant_id'))
      return route.fulfill({ status: 422, json: { detail: 'Catalogue cap' } });
    const items = byPerson.get(query.get('participant_id')) || [];
    const offset = Number(query.get('offset'));
    return route.fulfill({
      json: {
        items: items.slice(offset, offset + 100),
        total: items.length,
        limit: 100,
        offset,
        publication_threshold: 35,
      },
    });
  });
  await page.getByLabel('ID участника (центр связанного графа)').fill('perf-0');
  const connectedStarted = Date.now();
  await page.getByRole('button', { name: 'Показать', exact: true }).click();
  await page
    .getByRole('img', { name: 'Генеалогический граф: 1000 участников, 2000 связей' })
    .waitFor({ timeout: 120000 });
  const connectedLoadMs = Date.now() - connectedStarted;
  assert.equal(connectedRequests, 1001);
  checks.push(
    'global HTTP 422 fallback through participant_id: all 2000 edges for 1000 people retained',
  );
  assert.deepEqual(errors, []);
  const result = {
    status: 'PASS',
    checks,
    loadMs,
    connectedLoadMs,
    connectedRequests,
    medianIdleFrameMs: Math.round(frameMs * 100) / 100,
    data: 'Small graph uses real API, migrations, SQLite, synthetic OCR; 1000-node graph is a browser HTTP fixture',
    screenshots: ['tree-real.png', 'tree-1000-focus.png', 'tree-1000-overview.png'],
  };
  writeFileSync(resolve(out, 'result.json'), JSON.stringify(result, null, 2));
  console.log(JSON.stringify(result, null, 2));
} catch (error) {
  console.error(error);
  console.error(log);
  throw error;
} finally {
  if (browser) await browser.close();
  vite?.kill();
  api.kill();
  const cleanup = spawnSync(python, [fixture, root, '--cleanup'], {
    env,
    cwd: web,
    windowsHide: true,
    timeout: 90000,
  });
  if (cleanup.status !== 0) console.error('Fixture cleanup failed or timed out');
}
