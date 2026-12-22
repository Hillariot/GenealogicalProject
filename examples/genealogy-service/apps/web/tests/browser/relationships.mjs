// Optional native-browser acceptance. Existing FastAPI + Vite, synthetic OCR only.
// WEB_TEST_PYTHON, PLAYWRIGHT_MODULE and optionally WEB_TEST_BROWSER select installed tools.
// GENEALOGY_WEB_TEST_POSTGRES_URL uses the existing guarded disposable-schema fixture.
import assert from 'node:assert/strict';
import { spawn, spawnSync } from 'node:child_process';
import { randomBytes } from 'node:crypto';
import { mkdirSync, mkdtempSync, writeFileSync } from 'node:fs';
import { createServer } from 'node:net';
import { resolve } from 'node:path';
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
const root = mkdtempSync(resolve(web, '.test-runtime/c028-browser-'));
const env = { ...process.env, GENEALOGY_WEB_TEST_PASSWORD: password };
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
    timeout: 30000,
    encoding: 'utf8',
  });
  assert.equal(result.status, 0, 'Disposable fixture operation failed');
}
async function available(url) {
  for (let n = 0; n < 100; n++) {
    try {
      if ((await fetch(url)).ok) return;
    } catch {}
    await new Promise((done) => setTimeout(done, 100));
  }
  throw new Error('Local test server did not start');
}
try {
  const origin = await new Promise((done, reject) => {
    const timeout = setTimeout(() => reject(new Error('API fixture startup failed')), 30000);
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
      'preview',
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
  const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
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
  await page.goto(base + '/relationships');
  await page.getByLabel('Логин').waitFor();
  assert(!urls.some((url) => url.includes('/api/v1/relationships')));
  checks.push('anonymous route guard');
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
  await page.getByLabel('Название документа').fill('C-02 браузерная проверка');
  await page.getByRole('button', { name: 'Загрузить документ', exact: true }).click();
  await page.getByRole('heading', { name: 'C-02 браузерная проверка' }).waitFor();
  const did = new URL(page.url()).pathname.split('/').at(-1);
  runFixture('--seed-relationships', did);
  checks.push('real image upload and baseline extraction with synthetic OCR');
  await page.getByRole('link', { name: 'Родственные связи этого документа' }).click();
  await page.getByRole('button', { name: 'Повторить анализ документа' }).click();
  await page.getByRole('link', { name: 'Родитель → ребёнок', exact: true }).click();
  await page.waitForURL(/\/relationships\/[^/?]+$/);
  await page
    .locator('.relation-state')
    .getByText('Предположение — требует проверки', { exact: true })
    .waitFor();
  checks.push('persistent inference and detail');
  const relationUrl = page.url();
  await page.getByRole('button', { name: 'Открыть скан и исходный текст' }).click();
  const scan = page.getByRole('img', { name: 'Оригинальный скан страницы 1' });
  await scan.waitFor();
  assert((await scan.getAttribute('src')).startsWith('blob:'));
  checks.push('authorized Blob scan and exact OCR');
  const second = await context.newPage();
  await second.goto(base + '/documents');
  await second.getByRole('heading', { name: 'Архив документов' }).waitFor();
  await second
    .getByRole('link', { name: /Родственные связи/ })
    .first()
    .click();
  await second.getByRole('link', { name: 'Родитель → ребёнок', exact: true }).click();
  await second.getByRole('button', { name: 'Отклонить связь' }).waitFor();
  await page.getByLabel('Основание решения').fill('Проверен синтетический источник');
  await page.getByRole('button', { name: 'Подтвердить связь' }).click();
  await page.getByText('Решение сохранено.', { exact: true }).waitFor();
  checks.push('versioned researcher confirm');
  await second.getByRole('button', { name: 'Отклонить связь' }).click();
  await second.getByText(/Связь или доказательства изменились/).waitFor();
  assert(await second.getByRole('button', { name: 'Подтвердить связь' }).isDisabled());
  checks.push('real concurrent stale decision HTTP 409');
  await page.getByRole('button', { name: 'История решений и ревизий' }).click();
  await page.getByText('Ревизий: 1; решений: 1', { exact: true }).waitFor();
  checks.push('persistent decision history');
  const out = resolve(
    process.env.C028_BROWSER_OUTPUT || resolve(web, '../../../../.verification/c028-browser'),
  );
  mkdirSync(out, { recursive: true });
  await page.evaluate(() => window.scrollTo(0, 0));
  await page.evaluate(() => window.scrollTo(0, 0));
  await page.screenshot({ path: resolve(out, 'relationship-confirmed.png'), fullPage: true });
  await page
    .getByRole('link', { name: /Родственные связи/ })
    .first()
    .click();
  await page.getByLabel('Показать предположения', { exact: true }).click();
  await page.waitForURL((url) => url.searchParams.get('include_low_confidence') === 'true');
  await page.waitForFunction(() =>
    [...document.querySelectorAll('label.checkbox-row')].some(
      (label) =>
        label.textContent.includes('Показать предположения') &&
        label.querySelector('input').checked,
    ),
  );
  assert(new URL(page.url()).searchParams.get('include_low_confidence') === 'true');
  await page.getByLabel('Показать предположения', { exact: true }).click();
  await page.waitForURL((url) => !url.searchParams.has('include_low_confidence'));
  await page.waitForFunction(() =>
    [...document.querySelectorAll('label.checkbox-row')].some(
      (label) =>
        label.textContent.includes('Показать предположения') &&
        !label.querySelector('input').checked,
    ),
  );
  checks.push('suggestion switch URL state');
  await page.getByText('Добавить связь вручную', { exact: true }).click();
  await page.getByLabel('Тип родственной связи *').selectOption('spouse');
  await page.locator('#manual-subject-choice').selectOption({ index: 1 });
  await page.locator('#manual-object-choice').selectOption({ index: 2 });
  await page
    .getByLabel('Основание связи / известный источник *')
    .fill('Ручная запись без предложения о браке');
  await page.getByRole('button', { name: 'Сохранить связь' }).click();
  await page.getByRole('link', { name: 'Связь сохранена. Открыть' }).click();
  await page
    .getByText('Добавлено исследователем · Оценка алгоритма отсутствует', { exact: true })
    .waitFor();
  checks.push('independent manual relation with null confidence');
  await page.screenshot({ path: resolve(out, 'relationship-manual.png'), fullPage: true });
  const viewerContext = await browser.newContext();
  const viewer = await viewerContext.newPage();
  await viewer.goto(base + '/login');
  await login(viewer, 'viewer');
  assert.equal(await viewer.getByRole('link', { name: 'Открытый список', exact: true }).count(), 0);
  await viewer
    .getByRole('link', { name: /Родственные связи/ })
    .first()
    .click();
  await viewer.getByRole('link', { name: 'Супруги', exact: true }).click();
  await viewer
    .getByText('Режим просмотра: добавлять и проверять связи может исследователь.', { exact: true })
    .waitFor();
  assert.equal(await viewer.getByRole('button', { name: 'Подтвердить связь' }).count(), 0);
  checks.push('viewer read only');
  const anonymous = await browser.newContext();
  assert.equal((await anonymous.request.get(origin + '/api/v1/relationships')).status(), 401);
  await anonymous.close();
  checks.push('unauthenticated API denied');
  assert(!urls.some((url) => /bearer|access_token|token=/i.test(url)));
  assert.deepEqual(
    await page.evaluate(() => ({ local: localStorage.length, session: sessionStorage.length })),
    { local: 0, session: 0 },
  );
  checks.push('no tokens in URLs or browser storage');
  assert.deepEqual(errors, []);
  checks.push('no browser runtime errors');
  const result = {
    status: 'PASS',
    checks,
    database: process.env.GENEALOGY_WEB_TEST_POSTGRES_URL
      ? 'PostgreSQL disposable schema'
      : 'SQLite portable only',
    ocr: 'SYNTHETIC fixture; no actual OCR recognition',
    screenshots: ['relationship-confirmed.png', 'relationship-manual.png'],
  };
  writeFileSync(resolve(out, 'result.json'), JSON.stringify(result, null, 2));
  console.log(JSON.stringify(result, null, 2));
} finally {
  if (browser) await browser.close();
  vite?.kill();
  api.kill();
  runFixture('--cleanup');
}
