// Production bundle and real disposable API; no external source or model calls.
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
assert(python);
const { chromium } = await import(pathToFileURL(process.env.PLAYWRIGHT_MODULE).href);
const active = Number(process.env.CATALOG_ACTIVE || 0);
const repeats = Number(process.env.CATALOG_REPEATS || 10);
const mode = process.env.CATALOG_MODE || 'after';
const database = process.env.GENEALOGY_WEB_TEST_POSTGRES_URL ? 'postgres' : 'sqlite';
const password = randomBytes(24).toString('base64url');
mkdirSync(resolve(web, '.test-runtime'), { recursive: true });
const root = mkdtempSync(resolve(web, '.test-runtime/v335-catalog-'));
const env = {
  ...process.env,
  GENEALOGY_WEB_TEST_PASSWORD: password,
  PYTHONPATH: [
    process.env.CATALOG_API_ROOT || resolve(web, '../api/src'),
    resolve(web, '../../services/genealogy/src'),
    resolve(web, '../../services/search/src'),
    resolve(web, '../../services/extraction/src'),
    resolve(web, '../../services/recognition/src'),
    resolve(web, '../../integrations/openlist/src'),
    process.env.PYTHONPATH,
  ]
    .filter(Boolean)
    .join(delimiter),
};
const api = spawn(python, [resolve(web, 'tests/backend/catalog_perf.py'), root, String(active)], {
  env,
  cwd: web,
  windowsHide: true,
  stdio: ['ignore', 'pipe', 'pipe'],
});
let browser, vite;
let log = '';
api.stderr.on('data', (d) => (log += String(d)));
const out = resolve(web, '../../../../.verification/v335-catalog');
mkdirSync(out, { recursive: true });
try {
  const origin = await new Promise((ok, fail) => {
    const timer = setTimeout(() => fail(Error('API startup ' + log)), 90000);
    api.on('exit', (code) => {
      clearTimeout(timer);
      fail(Error('API exited ' + code + ' ' + log));
    });
    createInterface({ input: api.stdout }).on('line', (line) => {
      try {
        const x = JSON.parse(line);
        if (x.port) {
          clearTimeout(timer);
          ok('http://127.0.0.1:' + x.port);
        }
      } catch {}
    });
  });
  const port = await new Promise((ok) => {
    const s = createServer().listen(0, '127.0.0.1', () => {
      const p = s.address().port;
      s.close(() => ok(p));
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
      ...(process.env.CATALOG_DIST ? ['--outDir', process.env.CATALOG_DIST] : []),
    ],
    { cwd: web, env: { ...env, WEB_API_PROXY_TARGET: origin }, windowsHide: true, stdio: 'ignore' },
  );
  for (let i = 0; ; i++) {
    try {
      if ((await fetch(base)).ok) break;
    } catch {}
    assert(i < 200);
    await new Promise((r) => setTimeout(r, 100));
  }
  browser = await chromium.launch({
    channel: 'msedge',
    headless: true,
    args: ['--disable-background-networking'],
  });
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  page.setDefaultTimeout(45000);
  await page.goto(base + '/documents');
  await page.getByLabel('Логин').fill('web-test-researcher');
  await page.getByLabel('Пароль').fill(password);
  await page.getByRole('button', { name: 'Войти в пространство' }).click();
  await page.locator('.catalog-table tbody tr').first().waitFor();
  let requests = [],
    responses = [];
  page.on('request', (req) => {
    if (/\/api\/v1\/documents(?:[/?]|$)/.test(req.url()))
      requests.push({ url: req.url(), method: req.method() });
  });
  page.on('response', (resp) => {
    if (/\/api\/v1\/documents(?:[/?]|$)/.test(resp.url()))
      responses.push({
        sql: Number(resp.headers()['x-test-sql-count'] || 0),
        sql_ms: Number(resp.headers()['x-test-sql-ms'] || 0),
        api_ms: Number(resp.headers()['x-test-api-ms'] || 0),
      });
  });
  const runs = [];
  for (const limit of [10, 20, 50])
    for (let i = 0; i < repeats; i++) {
      requests = [];
      responses = [];
      await page.goto(base + '/documents?limit=' + limit, { waitUntil: 'domcontentloaded' });
      await page.locator('.catalog-table tbody tr').first().waitFor();
      const first = await page.evaluate(() => performance.now());
      await page.waitForFunction(
        (n) =>
          document.querySelectorAll('.catalog-table tbody tr').length === n &&
          [...document.querySelectorAll('.catalog-table tbody tr')].every(
            (tr) => tr.innerText.includes('Тестовый архив') && !tr.innerText.includes('Получаем'),
          ),
        limit,
      );
      const all = await page.evaluate(() => performance.now());
      const resources = await page.evaluate(() =>
        performance
          .getEntriesByType('resource')
          .filter((e) => e.name.includes('/api/v1/documents'))
          .map((e) => ({
            bytes: e.encodedBodySize,
            queue: e.requestStart - e.fetchStart,
            ttfb: e.responseStart - e.requestStart,
          })),
      );
      runs.push({
        limit,
        first_ms: first,
        all_ms: all,
        http: requests.length,
        sql: responses.reduce((a, b) => a + b.sql, 0),
        sql_ms: responses.reduce((a, b) => a + b.sql_ms, 0),
        api_ms: responses.reduce((a, b) => a + b.api_ms, 0),
        bytes: resources.reduce((a, b) => a + b.bytes, 0),
        queue_ms: resources.reduce((a, b) => a + b.queue, 0),
        ttfb_ms: resources.reduce((a, b) => a + b.ttfb, 0),
      });
    }
  await page.screenshot({ path: resolve(out, `${mode}-${database}-${active}-50.png`) });
  await page.evaluate(() => {
    window.savedRows = [...document.querySelectorAll('.catalog-table tbody tr')].slice(22, 25);
    window.tableDisappeared = false;
    window.observer = new MutationObserver(() => {
      if (!document.querySelector('.catalog-table')) window.tableDisappeared = true;
    });
    window.observer.observe(document.body, { childList: true, subtree: true });
  });
  const row = page.locator('.catalog-table tbody tr').nth(25);
  await row.scrollIntoViewIfNeeded();
  requests = [];
  await row.getByRole('button', { name: /Удалить/ }).click();
  await page.getByRole('button', { name: 'Удалить документ', exact: true }).click();
  await page.getByText('Документ удалён.', { exact: false }).first().waitFor();
  await page.waitForFunction(
    () =>
      document.querySelectorAll('.catalog-table tbody tr').length === 50 &&
      [...document.querySelectorAll('.catalog-table tbody tr')].every(
        (tr) => tr.innerText.includes('Тестовый архив') && !tr.innerText.includes('Получаем'),
      ),
  );
  const deletion = await page.evaluate(() => ({
    retained: window.savedRows.filter((e) => e.isConnected).length,
    tableDisappeared: window.tableDisappeared,
    scroll: document.scrollingElement.scrollTop,
  }));
  deletion.http = requests.length;
  await page.screenshot({ path: resolve(out, `${mode}-${database}-${active}-deleted.png`) });
  if (mode === 'after') {
    assert.equal(deletion.retained, 3);
    assert.equal(deletion.tableDisappeared, false);
    assert(deletion.http <= 2);
  }
  if (process.env.CATALOG_EXTRA === '1') {
    await page.getByText('Всего документов: 119', { exact: true }).waitFor();
    await page.waitForFunction(() => document.activeElement?.classList.contains('document-title'));
    assert.equal(
      await page.evaluate(() => document.activeElement.closest('tr')?.dataset.documentId),
      'synthetic-026',
    );
    // Controlled failure and polling on the same production bundle and API.
    // Only the intercepted status response is synthetic; catalogue rows, auth
    // and successful removal still use the real database and HTTP routes.
    const row = page.locator('.catalog-table tbody tr').nth(3);
    const key = await row.getAttribute('data-document-id');
    const target = page.locator(`tr[data-document-id="${key}"]`);
    const retained = await target.elementHandle();
    await page.route('**/api/v1/documents/' + key, async (route) => {
      if (route.request().method() === 'DELETE') {
        await new Promise((ok) => setTimeout(ok, 250));
        await route.fulfill({ status: 503, json: { error: 'synthetic failure' } });
      } else await route.continue();
    });
    await target.getByRole('button', { name: /Удалить/ }).click();
    await page.getByRole('button', { name: 'Удалить документ', exact: true }).click();
    await page
      .getByText(/Не удалось удалить документ/)
      .first()
      .waitFor();
    assert(await retained.evaluate((node) => node.isConnected));
    assert.equal(await page.locator('.catalog-table tbody tr').count(), 50);
    await page.getByText('Всего документов: 119', { exact: true }).waitFor();
    await page.unroute('**/api/v1/documents/' + key);

    if (active) {
      const first = page.locator('.catalog-table tbody tr').first();
      const stable = await first.elementHandle();
      let polls = 0;
      await page.route('**/api/v1/documents?*', async (route) => {
        const response = await route.fetch();
        const data = await response.json();
        polls++;
        if (polls >= 2 && data.items[0]?.latest_job) {
          data.items[0].latest_job.status = 'running';
          data.items[0].latest_job.stage = 'person_mentions';
        }
        await route.fulfill({ response, json: data });
      });
      await first.getByText('Выполняется', { exact: true }).waitFor({ timeout: 20000 });
      assert(await stable.evaluate((node) => node.isConnected));
      assert(await retained.evaluate((node) => node.isConnected));
      assert(polls >= 2);
      await page.unroute('**/api/v1/documents?*');
    }
    const viewports = [];
    for (const [width, height] of [
      [1920, 1080],
      [1440, 900],
      [1366, 768],
      [390, 844],
      [320, 720],
    ]) {
      await page.setViewportSize({ width, height });
      await page.goto(base + '/documents?limit=10');
      await page.locator('.catalog-table tbody tr').first().waitFor();
      const overflow = await page.evaluate(
        () => document.documentElement.scrollWidth > innerWidth + 1,
      );
      assert(!overflow, `catalogue viewport ${width}`);
      await page.screenshot({ path: resolve(out, `extra-catalog-${width}.png`) });
      if (width <= 700) await page.getByRole('button', { name: 'Открыть меню' }).click();
      await page.getByRole('link', { name: 'Открытый список', exact: true }).click();
      await page.getByRole('heading', { name: 'Открытый список', exact: true }).waitFor();
      await page.getByRole('link', { name: 'Генеалогический поиск', exact: false }).click();
      await page.getByLabel('Источник поиска').waitFor();
      assert.equal(await page.getByLabel('Источник поиска').inputValue(), 'documents');
      assert(
        !(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth + 1)),
        `search viewport ${width}`,
      );
      await page.screenshot({ path: resolve(out, `extra-search-${width}.png`) });
      viewports.push(`${width}x${height}`);
    }
    writeFileSync(
      resolve(out, 'extra.json'),
      JSON.stringify(
        {
          failedDeletionRetained: true,
          focusMovedToNeighbour: true,
          totalAfterRemoval: 119,
          statusChangedWithoutRemount: Boolean(active),
          viewports,
        },
        null,
        2,
      ),
    );
  }
  writeFileSync(
    resolve(
      out,
      `${mode}-${database}-${active}${process.env.CATALOG_EXTRA === '1' ? '-extra' : ''}.json`,
    ),
    JSON.stringify({ mode, database, active, runs, deletion }, null, 2),
  );
  console.log(JSON.stringify({ mode, database, active, count: runs.length, deletion }));
} finally {
  await browser?.close();
  vite?.kill();
  api.kill();
  spawnSync(python, [resolve(web, 'tests/backend/fixture.py'), root, '--cleanup'], {
    env,
    cwd: web,
    windowsHide: true,
    timeout: 30000,
  });
}
