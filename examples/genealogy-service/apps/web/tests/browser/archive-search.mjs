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
assert(
  process.env.GENEALOGY_WEB_TEST_POSTGRES_URL,
  'Archive search requires the guarded PostgreSQL fixture',
);
const python = process.env.WEB_TEST_PYTHON;
assert(python, 'Set WEB_TEST_PYTHON to the installed test environment');
const { chromium } = await import(
  process.env.PLAYWRIGHT_MODULE ? pathToFileURL(process.env.PLAYWRIGHT_MODULE).href : 'playwright'
);
const password = randomBytes(24).toString('base64url');
mkdirSync(resolve(web, '.test-runtime'), { recursive: true });
const root = mkdtempSync(resolve(web, '.test-runtime/c037-browser-'));
const env = {
  ...process.env,
  GENEALOGY_WEB_TEST_PASSWORD: password,
  PYTHONPATH: [
    resolve(web, '../api/src'),
    resolve(web, '../../services/genealogy/src'),
    resolve(web, '../../services/search/src'),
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

  const out = resolve(web, '../../../../.verification/c037-browser');
  mkdirSync(out, { recursive: true });
  const auth = await fetch(origin + '/api/v1/auth/login', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ login: 'web-test-researcher', password }),
  });
  assert.equal(auth.status, 200);
  const { access_token } = await auth.json();
  const headers = { Authorization: 'Bearer ' + access_token };
  const bytes = Buffer.from(
    'iVBORw0KGgoAAAANSUhEUgAAAAgAAAAICAIAAABLbSncAAAAFElEQVR4nGNUco5kwAaYsIoOWgkAmcUAzrD4498AAAAASUVORK5CYII=',
    'base64',
  );
  async function upload(did, number) {
    const form = new FormData();
    form.set('file', new File([bytes], 'synthetic.png', { type: 'image/png' }));
    if (did) {
      form.set('page_number', String(number));
      form.set('archive_sheet', String(number) + ' об.');
    } else {
      form.set('kind', 'metric_book');
      form.set(
        'title',
        'Метрическая книга прихода села Ивановского Тульской губернии — исторический источник для проверки поиска',
      );
      form.set('repository', 'Тестовый архив');
      form.set('fond', '123');
      form.set('archive_file', '45');
    }
    const response = await fetch(origin + '/api/v1/documents' + (did ? '/' + did + '/pages' : ''), {
      method: 'POST',
      headers,
      body: form,
    });
    assert.equal(response.status, 201);
    return response.json();
  }
  const doc = await upload();
  for (let n = 2; n <= 11; n++) await upload(doc.id, n);
  runFixture('--seed-ocr', doc.id);
  checks.push(
    'real PostgreSQL migrated disposable schema and immutable synthetic OCR/extraction inputs',
  );
  await page.goto(base + '/login');
  await login(page);
  let posts = 0;
  page.on('request', (request) => {
    if (request.url().endsWith('/api/v1/archive-search')) posts++;
  });
  await page.getByRole('link', { name: /Поиск по документам/ }).click();
  assert.equal(posts, 0);
  await page.getByLabel('Фамилия', { exact: true }).fill('Петров');
  await page.getByLabel('Режим поиска').selectOption('fuzzy');
  await page.getByLabel('Результатов на странице').selectOption('10');
  await page.getByText('Дополнительные фильтры', { exact: true }).click();
  await page.getByLabel('Точность даты').selectOption('approximate');
  await page.getByLabel('Дата или начало периода').fill('1860');
  await page.getByLabel('Место', { exact: true }).fill('Тула');
  const firstRead = page.waitForResponse((r) => r.url().endsWith('/api/v1/archive-search'));
  await page.getByLabel('Фамилия', { exact: true }).press('Enter');
  const first = await firstRead;
  assert.equal(first.status(), 200, first.status() === 200 ? undefined : await first.text());
  const result = await first.json();
  assert(result.has_more);
  assert.equal(result.items.length, 10);
  await page.getByRole('link', { name: 'Открыть документ и цитируемый OCR' }).first().waitFor();
  assert.equal(posts, 1);
  checks.push(
    'explicit fuzzy name + approximate date + place: React to real FastAPI to PostgreSQL',
  );
  await page.getByText('Дополнительные фильтры', { exact: true }).click();
  await page.screenshot({ path: resolve(out, 'search-results.png'), fullPage: true });
  const secondRead = page.waitForResponse((r) => r.url().endsWith('/api/v1/archive-search'));
  await page.getByRole('button', { name: 'Следующая страница' }).click();
  const secondResult = await (await secondRead).json();
  await page.getByText(/Совпадений в выборке:.*Страница 2/).waitFor();
  assert.equal(posts, 2);
  checks.push('real cursor pagination without duplicate POST');
  const sourceRead = page.waitForResponse(
    (r) => r.url().includes('/results/') && r.request().method() === 'GET',
  );
  await page.getByRole('link', { name: 'Открыть документ и цитируемый OCR' }).first().click();
  assert.equal((await sourceRead).status(), 200);
  await page.getByRole('heading', { name: 'Текст цитируемой версии' }).waitFor();
  await page.getByAltText(/Оригинальный скан страницы/).waitFor();
  assert.equal(await page.locator('mark').count(), 1);
  const originalText = await page.locator('pre.source-text').textContent();
  assert(originalText.includes('ѣ, і, ѳ, ѵ'));
  await page.screenshot({ path: resolve(out, 'search-source.png'), fullPage: true });
  checks.push('exact page + OCR version + original quote + validated highlight + protected scan');
  await page.goBack();
  await page.getByText(/Совпадений в выборке:.*Страница 2/).waitFor();
  assert.equal(posts, 2);
  assert.equal(await page.getByLabel('Фамилия', { exact: true }).inputValue(), 'Петров');
  checks.push('browser back restores filters and current result page without POST');
  await page.getByRole('link', { name: 'Проверить сохранённые соответствия' }).first().click();
  await page.getByRole('heading', { name: 'Совпадения упоминания' }).waitFor();
  checks.push('navigation to existing C-01 real pair catalogue');
  await page.goBack();
  await page.getByRole('button', { name: 'Найти в архиве' }).waitFor();
  const oldEvidence = secondResult.items[0].evidence;
  const artifactResponse = await fetch(origin + oldEvidence.text_url, { headers });
  assert.equal(artifactResponse.status, 200);
  const artifact = await artifactResponse.json();
  const correction = await fetch(origin + oldEvidence.text_url + '/corrections', {
    method: 'POST',
    headers: { ...headers, 'Content-Type': 'application/json' },
    body: JSON.stringify({
      correction_id: 'browser-archive-correction',
      based_on_sha256: artifact.sha256,
      text: 'Неразобранный фрагмент без выделенного упоминания.',
    }),
  });
  assert.equal(correction.status, 201);
  await page.getByRole('link', { name: 'Открыть документ и цитируемый OCR' }).first().click();
  await page.getByRole('heading', { name: 'Текст цитируемой версии' }).waitFor();
  assert((await page.locator('pre.source-text').textContent()).includes('Петров'));
  await page.getByText(/Она может отличаться от актуального/).waitFor();
  await page.screenshot({ path: resolve(out, 'search-historical-version.png'), fullPage: true });
  await page.goBack();
  await page.getByRole('button', { name: 'Найти в архиве' }).waitFor();
  checks.push('old search links retain exact immutable OCR after a real correction');
  await page.getByLabel('Фамилия', { exact: true }).fill('');
  await page.getByLabel('Текст документа').fill('Неразобранный');
  await page.getByRole('button', { name: 'Найти в архиве' }).click();
  await page.getByRole('heading', { name: 'Личность ещё не установлена' }).first().waitFor();
  assert.equal(
    await page.getByRole('link', { name: 'Проверить сохранённые соответствия' }).count(),
    0,
  );
  checks.push('real OCR-only query has no fictitious decision');
  await page.getByLabel('Текст документа').fill('несуществующееслово');
  await page.getByRole('button', { name: 'Найти в архиве' }).click();
  await page.getByRole('heading', { name: 'Ничего не найдено' }).waitFor();
  checks.push('real empty result');
  await page.setViewportSize({ width: 390, height: 844 });
  await page.screenshot({ path: resolve(out, 'search-mobile.png'), fullPage: true });
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth));
  checks.push('390px layout without horizontal overflow');
  const viewerContext = await browser.newContext();
  const viewer = await viewerContext.newPage();
  await viewer.goto(base + '/login');
  await login(viewer, 'viewer');
  await viewer.getByRole('link', { name: /Поиск по документам/ }).click();
  await viewer.getByLabel('Текст документа').fill('Петров');
  await viewer.getByRole('button', { name: 'Найти в архиве' }).click();
  await viewer.getByRole('link', { name: 'Открыть документ и цитируемый OCR' }).first().waitFor();
  const viewerAuth = await fetch(origin + '/api/v1/auth/login', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ login: 'web-test-viewer', password }),
  });
  const viewerSession = await viewerAuth.json();
  const viewerHeaders = {
    Authorization: 'Bearer ' + viewerSession.access_token,
    'Content-Type': 'application/json',
  };
  assert.equal(
    (
      await fetch(origin + '/api/v1/archive-search', {
        method: 'POST',
        headers: viewerHeaders,
        body: JSON.stringify({ text: { text: 'Петров' } }),
      })
    ).status,
    200,
  );
  assert.equal(
    (
      await fetch(origin + '/api/v1/archive-search', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ text: { text: 'Петров' } }),
      })
    ).status,
    401,
  );
  assert.equal(
    (await fetch(origin + '/api/v1/matches/index', { method: 'POST', headers: viewerHeaders }))
      .status,
    403,
  );
  checks.push('viewer can search; anonymous search and viewer index writes are denied');
  assert(!urls.some((url) => /bearer|access_token|token=/i.test(url)));
  assert.deepEqual(errors, []);
  const report = {
    status: 'PASS',
    database: 'PostgreSQL disposable schema',
    ocr: 'Synthetic fixture; existing baseline extraction; no recognition model/worker',
    checks,
    screenshots: [
      'search-results.png',
      'search-source.png',
      'search-historical-version.png',
      'search-mobile.png',
    ],
  };
  writeFileSync(resolve(out, 'result.json'), JSON.stringify(report, null, 2));
  console.log(JSON.stringify(report, null, 2));
} finally {
  if (browser) await browser.close();
  vite?.kill();
  api.kill();
  runFixture('--cleanup');
}
