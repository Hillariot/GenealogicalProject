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
    resolve(web, '../../services/search/src'),
    resolve(web, '../../integrations/openlist/src'),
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
  assert.equal(result.status, 0, 'Disposable fixture operation failed ' + result.stderr);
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
    api.once('exit', () => {
      clearTimeout(timeout);
      reject(new Error('Fixture stopped'));
    });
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
    await target.getByRole('button', { name: 'Войти в пространство' }).click();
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

  const person = await page
    .getByLabel('Относительно кого построить дерево', { exact: true })
    .inputValue();
  assert(person, 'An accessible occurrence must be selected automatically');
  await page.getByRole('button', { name: 'Увеличить дерево' }).click();
  await page.getByRole('button', { name: 'К центральной персоне' }).click();
  assert((await page.locator('.tree-canvas canvas').count()) > 0);
  const modes = page.locator('.tree-modes select');
  const graph = page.getByRole('img', { name: /Генеалогический граф/ });
  for (const mode of ['up', 'down', 'both', 'family', 'overview']) {
    await modes.selectOption(mode);
    await graph.waitFor();
  }
  await page.getByRole('button', { name: 'Без ограничения глубины' }).click();
  await page.locator('.tree-mini').click();
  await page.getByRole('button', { name: 'Во весь экран' }).click();
  await page.waitForFunction(() => !!document.fullscreenElement);
  await page.getByRole('button', { name: 'Во весь экран' }).click();
  await page.waitForFunction(() => !document.fullscreenElement);
  await modes.selectOption('family');
  await graph.waitFor();
  const picker = page.getByLabel('Относительно кого построить дерево', { exact: true });
  const alternate = await picker
    .locator('option')
    .evaluateAll((options) => options.find((o) => o.value && !o.selected)?.value);
  assert(alternate);
  await picker.selectOption(alternate);
  await graph.waitFor();
  assert.equal(new URL(page.url()).searchParams.get('participant_id'), alternate);
  await picker.selectOption(person);
  await graph.waitFor();
  assert.equal(new URL(page.url()).searchParams.get('participant_id'), person);
  const plot = page.locator('.tree-canvas canvas');
  await plot.scrollIntoViewIfNeeded();
  const box = await plot.boundingBox();
  const pixels = () => plot.evaluate((canvas) => canvas.toDataURL());
  const before = await pixels();
  await page.mouse.move(box.x + 80, box.y + 55);
  await page.mouse.down();
  await page.mouse.move(box.x + 148, box.y + 100, { steps: 5 });
  await page.mouse.up();
  await page.evaluate(
    () => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))),
  );
  const dragged = await pixels();
  assert(dragged !== before);
  await page.mouse.wheel(0, -130);
  await page.evaluate(
    () =>
      new Promise((r) =>
        requestAnimationFrame(() => requestAnimationFrame(() => requestAnimationFrame(r))),
      ),
  );
  assert((await pixels()) !== dragged);
  checks.push('root change, drag and mouse wheel change the painted canvas');
  await page.getByRole('button', { name: 'Свернуть всё' }).click();
  await page.getByRole('img', { name: /1 участников, 0 связей/ }).waitFor();
  await page.getByRole('button', { name: 'Развернуть всё' }).click();
  await page.getByRole('link', { name: 'К документу', exact: true }).click();
  await page.getByRole('heading', { name: 'A-03.3 проверка дерева' }).waitFor();
  await page.goBack();
  await graph.waitFor();
  checks.push('modes, overview, fit, minimap, fullscreen, collapse all, expand all, document');
  await page.getByRole('link', { name: 'Открыть карточку' }).click();
  await page.getByRole('heading', { name: 'Упоминание в документе', exact: true }).waitFor();
  checks.push('real FastAPI, automatic occurrence choice, canvas and existing person card');
  await page.goto(base + href);
  await page.getByRole('button', { name: 'Подтвердить связь', exact: true }).click();
  await page.getByText('Решение сохранено.', { exact: true }).waitFor();
  await page.goto(base + '/tree?' + new URLSearchParams({ participant_id: person }));
  await page
    .getByRole('button', { name: /Родитель → ребёнок · Подтверждено исследователем/ })
    .waitFor();
  await page.getByRole('button', { name: 'Обновить дерево', exact: true }).click();
  await page.getByRole('img', { name: /Генеалогический граф/ }).waitFor();
  assert.equal(
    await page.getByLabel('Относительно кого построить дерево', { exact: true }).inputValue(),
    person,
  );
  checks.push('authoritative review status and preserved selection after refresh');

  await page.goto(base + '/documents/new');
  await page.getByLabel(/Скан документа/).setInputFiles({
    name: 'synthetic-scale.png',
    mimeType: 'image/png',
    buffer: Buffer.from(
      'iVBORw0KGgoAAAANSUhEUgAAAAgAAAAICAIAAABLbSncAAAAFElEQVR4nGNUco5kwAaYsIoOWgkAmcUAzrD4498AAAAASUVORK5CYII=',
      'base64',
    ),
  });
  await page.getByLabel('Название документа').fill('UX-03 синтетическое дерево 1000');
  await page.getByRole('button', { name: 'Загрузить документ', exact: true }).click();
  await page
    .getByRole('heading', { name: 'UX-03 синтетическое дерево 1000', exact: true })
    .waitFor();
  const largeDocument = new URL(page.url()).pathname.split('/').at(-1);
  runFixture('--seed-tree', largeDocument);
  await page.goto(base + '/tree?' + new URLSearchParams({ document_id: largeDocument }));
  await page.getByLabel('Поиск по имени или фамилии', { exact: true }).fill('Тестов');
  await page
    .getByLabel('Относительно кого построить дерево', { exact: true })
    .locator('option')
    .filter({ hasText: 'Тестов' })
    .first()
    .waitFor({ state: 'attached' });
  const largeChoice = await page
    .getByLabel('Относительно кого построить дерево', { exact: true })
    .locator('option')
    .filter({ hasText: 'Тестов' })
    .first()
    .getAttribute('value');
  const started = Date.now();
  await page
    .getByLabel('Относительно кого построить дерево', { exact: true })
    .selectOption(largeChoice);
  await page
    .getByRole('img', { name: 'Генеалогический граф: 1000 участников, 999 связей', exact: true })
    .waitFor({ timeout: 120000 });
  const loadMs = Date.now() - started;
  const refreshMs = [];
  for (let i = 0; i < 5; i++) {
    const index = urls.length;
    const begin = Date.now();
    const response = page.waitForResponse(
      (r) => new URL(r.url()).pathname === '/api/v1/relationships/graph/snapshot',
    );
    await page.getByRole('button', { name: 'Обновить дерево', exact: true }).click();
    assert.equal((await response).status(), 200);
    await page
      .getByRole('img', { name: 'Генеалогический граф: 1000 участников, 999 связей', exact: true })
      .waitFor();
    refreshMs.push(Date.now() - begin);
    const reads = urls
      .slice(index)
      .filter((u) => new URL(u).pathname.startsWith('/api/v1/relationships'));
    assert.equal(reads.length, 1);
    assert.equal(new URL(reads[0]).searchParams.get('document_id'), largeDocument);
  }

  assert.equal(
    await page.getByLabel('Выбрать участника', { exact: true }).locator('option').count(),
    1001,
  );
  await page.getByLabel('Выбрать участника', { exact: true }).selectOption({ index: 601 });
  const list = page.getByLabel('Выбрать участника', { exact: true });
  const choice = await list.inputValue();
  const name = (await list.locator('option:checked').innerText()).split(' · ')[0];
  await page.getByRole('button', { name: 'Свернуть всё' }).click();
  await page.getByRole('img', { name: /1 участников, 0 связей/ }).waitFor();
  await page.getByLabel('Найти в этом дереве').fill('Тестов');
  await list.selectOption({ index: 1 });
  await page.getByLabel('Найти в этом дереве').fill(name);
  await list.selectOption(choice);
  assert.equal(await list.inputValue(), choice);
  await page.getByRole('img', { name: /1000 участников, 999 связей/ }).waitFor();
  await page.getByLabel('Найти в этом дереве').fill('');
  await page.getByRole('button', { name: 'Центрировать на участнике', exact: true }).click();
  await page.getByRole('button', { name: 'Переместить дерево влево', exact: true }).click();
  const out = resolve(
    process.env.A033_BROWSER_OUTPUT || resolve(web, '../../../../.verification/ux03-browser'),
  );
  mkdirSync(out, { recursive: true });
  const screenshots = [];
  for (const [width, height] of [
    [1440, 900],
    [390, 844],
    [320, 800],
  ]) {
    await page.setViewportSize({ width, height });
    await page.getByRole('img', { name: /Генеалогический граф/ }).press('Home');
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    const name = 'tree-1000-' + width + '.png';
    await page.locator('.tree-canvas').scrollIntoViewIfNeeded();
    await page.waitForFunction(() => document.querySelector('.tree-canvas canvas')?.width > 1);
    await page.screenshot({ path: resolve(out, name) });
    screenshots.push(name);
  }
  checks.push(
    '1000 connected people, all 999 links, one scoped snapshot per refresh, real API/DB, focus/zoom/pan and three viewports',
  );
  assert.deepEqual(errors, []);
  const result = {
    status: 'PASS',
    checks,
    loadMs,
    refreshMs,
    screenshots,
    data: 'Actual FastAPI and disposable SQLite or opt-in PostgreSQL; synthetic OCR input and explicit synthetic scale records, no mocked HTTP responses',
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
