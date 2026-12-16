// Real browser layout/keyboard checks with mocked API data, no backend or model calls.
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { mkdirSync, writeFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import { document as source, researcher } from '../fixtures.ts';

const archiveResponse = {
  items: [
    {
      hit_id: 'synthetic-hit',
      evidence: {
        kind: 'ocr_text',
        quote: 'Петровъ Иванъ',
        document_id: 'doc-1',
        page_id: 'page-1',
        source_id: 'source-1',
        input_version_id: 'text-1',
        current: true,
        analysis: { score: 100 },
        archive_description: { repository: 'Государственный архив', fond: '123' },
      },
      relevance: { score: 95, positives: [], negatives: [], missing: [], uncertain: [] },
      match_review: { state: 'ocr_only' },
    },
  ],
  next_cursor: null,
  truncated: false,
};

const web = resolve(import.meta.dirname, '../..');
const out = resolve(web, '../../../../.verification/doc-ux-browser');
mkdirSync(out, { recursive: true });
const { chromium } = await import(pathToFileURL(process.env.PLAYWRIGHT_MODULE).href);
const vite = spawn(
  process.execPath,
  ['node_modules/vite/bin/vite.js', '--host', '127.0.0.1', '--port', '4317'],
  {
    cwd: web,
    windowsHide: true,
    stdio: 'ignore',
  },
);
let browser;
const checks = [];
const origin = 'http://127.0.0.1:4317';
try {
  for (let attempt = 0; ; attempt++) {
    try {
      if ((await fetch(origin)).ok) break;
    } catch {}
    assert(attempt < 100, 'Vite did not start');
    await new Promise((done) => setTimeout(done, 100));
  }
  browser = await chromium.launch({ channel: 'msedge', headless: true });
  const page = await browser.newPage();
  const errors = [];
  page.on('pageerror', (error) => errors.push(error.message));
  const requests = [];
  await page.route('**/api/v1/**', async (route) => {
    const url = new URL(route.request().url());
    let data;
    if (url.pathname === '/api/v1/auth/session')
      data = {
        user: researcher,
        csrf_token: 'synthetic-browser-csrf',
        expires_at: '2099-01-01T00:00:00Z',
      };
    else if (url.pathname === '/api/v1/documents') {
      requests.push(url.search);
      data = {
        items: url.searchParams.get('kind') ? [] : [source],
        total: 1,
        limit: 10,
        offset: 0,
      };
    } else if (url.pathname === '/api/v1/documents/doc-1') data = source;
    else if (url.pathname.endsWith('/jobs')) data = [];
    else if (url.pathname === '/api/v1/archive-search') data = archiveResponse;
    else
      return route.fulfill({ status: 404, json: { error: 'Synthetic fixture endpoint absent' } });
    await route.fulfill({ status: 200, json: data });
  });
  for (const width of [1280, 390, 320]) {
    await page.setViewportSize({ width, height: 900 });
    await page.goto(origin + '/documents/new');
    await page.getByRole('heading', { name: 'Новый документ' }).waitFor();
    assert(!(await page.locator('.upload-additional').evaluate((element) => element.open)));
    await page.getByText('Дополнительно — архивные реквизиты и нумерация').focus();
    await page.keyboard.press('Enter');
    assert(await page.locator('.upload-additional').evaluate((element) => element.open));
    await page.getByLabel('Фонд', { exact: true }).fill('123');
    assert(
      (await page.getByLabel('Название документа', { exact: true }).getAttribute('required')) !==
        null,
    );
    assert((await page.locator('input[type=file]').getAttribute('accept')).includes('.pdf'));
    await page.evaluate(() => scrollTo(0, 0));
    await page.screenshot({ path: resolve(out, `upload-${width}.png`), fullPage: true });
    assert(
      await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),
      `Upload overflow at ${width}`,
    );
    await page.goto(origin + '/documents?kind=revision_list&offset=20&limit=20');
    await page.getByRole('button', { name: 'Сбросить фильтры', exact: true }).click();
    await page.getByRole('link', { name: source.title, exact: true }).waitFor();
    assert.equal(await page.getByLabel('Тип документа').inputValue(), '');
    assert(requests.some((value) => !value.includes('kind=')));
    await page.screenshot({ path: resolve(out, `catalog-${width}.png`), fullPage: true });
    assert(
      await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),
      `Catalogue overflow at ${width}`,
    );
    await page.goto(origin + '/search');
    await page.getByLabel('Текст документа', { exact: true }).fill('Петров');
    await page.getByRole('button', { name: 'Найти в архиве' }).click();
    await page.getByText('Петровъ Иванъ', { exact: true }).waitFor();
    assert(await page.getByText(/Соответствие запросу:/).isVisible());
    await page.evaluate(() => scrollTo(0, 0));
    await page.screenshot({ path: resolve(out, `search-${width}.png`), fullPage: true });
    assert(
      await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),
      `Search overflow at ${width}`,
    );
    await page.getByRole('button', { name: 'Сбросить фильтры', exact: true }).click();
    assert.equal(await page.getByLabel('Текст документа', { exact: true }).inputValue(), '');
    checks.push(`Upload, keyboard details, catalogue reset/cards, search and reset at ${width}px`);
  }
  assert.deepEqual(errors, []);
  writeFileSync(
    resolve(out, 'result.json'),
    JSON.stringify({ status: 'PASS', mockedAPI: true, checks }, null, 2),
  );
  console.log(JSON.stringify({ status: 'PASS', checks }, null, 2));
} finally {
  await browser?.close();
  vite.kill();
}
