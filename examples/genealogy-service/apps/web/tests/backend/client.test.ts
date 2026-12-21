import { emptyFilters, searchRequest } from '../../src/api/archiveSearch';
import { runPython } from './process';
import { afterAll, beforeAll, expect, it } from 'vitest';
import { spawn, spawnSync, type ChildProcess } from 'node:child_process';
import { randomBytes } from 'node:crypto';
import { mkdirSync, mkdtempSync, readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { createInterface } from 'node:readline';
import { ApiClient } from '../../src/api/client';
import type { Document } from '../../src/api/types';

const root = resolve(import.meta.dirname, '../..');
const python = process.env.WEB_TEST_PYTHON || resolve(root, '../../../../.venv/Scripts/python.exe');
const password = randomBytes(24).toString('base64url');
let server: ChildProcess;
let origin: string;
let directory: string;
let startupLog = '';
const makeClient = () => {
  let cookie = '';
  return new ApiClient(async (path, init) => {
    const headers = new Headers(init?.headers);
    if (cookie) headers.set('Cookie', cookie);
    const response = await fetch(origin + path, { ...init, headers });
    const value = response.headers.get('set-cookie');
    if (value) cookie = value.split(';')[0];
    return response;
  });
};
beforeAll(async () => {
  mkdirSync(resolve(root, '.test-runtime'), { recursive: true });
  directory = mkdtempSync(resolve(root, '.test-runtime/backend-'));
  server = spawn(python, [resolve(root, 'tests/backend/fixture.py'), directory], {
    cwd: root,
    env: { ...process.env, GENEALOGY_WEB_TEST_PASSWORD: password },
    windowsHide: true,
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  server.stderr?.on('data', (chunk) => {
    startupLog += String(chunk);
  });
  origin = await new Promise<string>((resolve, reject) => {
    const timer = setTimeout(
      () => reject(new Error('Fixture startup timed out: ' + startupLog)),
      180000,
    );
    server.on('error', (error) => {
      clearTimeout(timer);
      reject(error);
    });
    server.on('exit', (code) => {
      clearTimeout(timer);
      if (code) reject(new Error('Fixture exited: ' + startupLog));
    });
    const lines = createInterface({ input: server.stdout! });
    lines.on('line', (line) => {
      try {
        const { port } = JSON.parse(line);
        if (port) {
          clearTimeout(timer);
          resolve('http://127.0.0.1:' + port);
        }
      } catch {
        /* backend logs */
      }
    });
  });
  for (let attempt = 0; attempt < 50; attempt++) {
    try {
      if ((await fetch(origin + '/health/live')).ok) return;
    } catch {
      /* lifespan starting */
    }
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
  throw new Error('Fixture did not become ready: ' + startupLog);
}, 240000);
afterAll(() => {
  if (process.platform === 'win32' && server?.pid) {
    spawnSync('taskkill', ['/PID', String(server.pid), '/T', '/F'], {
      windowsHide: true,
      timeout: 10000,
    });
  } else server?.kill();
  if (directory)
    spawnSync(python, [resolve(root, 'tests/backend/fixture.py'), directory, '--cleanup'], {
      windowsHide: true,
      timeout: 120000,
    });
}, 240000);
it('uses real FastAPI/OpenAPI, both roles, multipart upload, catalogue, page addition and job state transitions', async () => {
  for (const path of ['/docs', '/redoc', '/openapi.json', '/docs/oauth2-redirect']) {
    expect((await fetch(origin + path)).status).toBe(404);
  }
  const openapi = JSON.parse(readFileSync(resolve(root, 'src/api/openapi.json'), 'utf8'));
  for (const path of [
    '/api/v1/auth/login',
    '/api/v1/auth/me',
    '/api/v1/auth/logout',
    '/api/v1/documents',
    '/api/v1/documents/{document_id}/pages',
    '/api/v1/documents/{document_id}/jobs',
    '/api/v1/jobs/{job_id}',
  ])
    expect(openapi.paths[path]).toBeDefined();
  expect(
    openapi.paths['/api/v1/documents'].post.requestBody.content['multipart/form-data'].schema
      .required,
  ).toContain('file');
  const researcher = makeClient();
  const viewer = makeClient();
  expect((await researcher.login('web-test-researcher', password)).user.role).toBe('researcher');
  expect((await viewer.login('web-test-viewer', password)).user.role).toBe('viewer');
  // A real decodable 8x8 PNG, no OCR or synthetic processing handler.
  const image = Buffer.from(
    'iVBORw0KGgoAAAANSUhEUgAAAAgAAAAICAIAAABLbSncAAAAFElEQVR4nGNUco5kwAaYsIoOWgkAmcUAzrD4498AAAAASUVORK5CYII=',
    'base64',
  );
  const payload = () => {
    const data = new FormData();
    data.set('file', new File([image], 'scan.png', { type: 'image/png' }));
    data.set('kind', 'metric_book');
    data.set('title', 'Тестовый источник');
    data.set('repository', 'Тестовый архив');
    data.set('fond', '123');
    data.set('inventory', '2');
    data.set('archive_file', '45а');
    data.set('archive_sheet', '2 об.');
    data.set('scan_number', '01');
    return data;
  };
  await expect(viewer.upload(payload())).rejects.toMatchObject({ status: 403 });
  const document = (await researcher.upload(payload())) as Document;
  expect(document.archive_reference).toMatchObject({
    repository: 'Тестовый архив',
    fond: '123',
    file: '45а',
  });
  expect((await viewer.documents('metric_book', 0)).items.map((item) => item.id)).toContain(
    document.id,
  );
  const page = new FormData();
  page.set('file', new File([image], 'second.png', { type: 'image/png' }));
  page.set('page_number', '2');
  await researcher.upload(page, document.id);
  expect((await viewer.document(document.id)).pages).toHaveLength(2);
  await expect(researcher.upload(page, document.id)).rejects.toMatchObject({ status: 409 });
  expect(await viewer.jobs(document.id)).toEqual([]);
  // Enqueue via the existing protected API; the processing worker remains disabled.
  const authResponse = await fetch(origin + '/api/v1/auth/login', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ login: 'web-test-researcher', password }),
  });
  const { access_token } = await authResponse.json();
  const enqueued = await fetch(origin + '/api/v1/documents/' + document.id + '/process', {
    method: 'POST',
    headers: { Authorization: 'Bearer ' + access_token, 'Content-Type': 'application/json' },
    body: JSON.stringify({ kind: 'recognition' }),
  });
  expect(enqueued.status).toBe(202);
  const queued = await enqueued.json();
  expect((await viewer.jobs(document.id))[0]).toMatchObject({
    status: 'queued',
    processing_enabled: false,
  });
  for (const state of ['running', 'completed']) {
    const transition = await runPython(
      python,
      [resolve(root, 'tests/backend/fixture.py'), directory, '--job', queued.id, '--state', state],
      180000,
    );
    expect(transition.status, transition.stderr).toBe(0);
    expect((await viewer.job(queued.id)).status).toBe(state);
  }
  expect((await viewer.job(queued.id)).pipeline_status).toBe('incomplete_module_c');
  const bad = payload();
  bad.set('file', new File(['not an image'], 'bad.pdf', { type: 'application/pdf' }));
  // PDFs are supported now. Distinguish invalid PDF content from an unsupported format.
  await expect(researcher.upload(bad)).rejects.toMatchObject({ status: 422 });
  const unsupported = payload();
  unsupported.set(
    'file',
    new File(['not an image'], 'bad.bin', { type: 'application/octet-stream' }),
  );
  await expect(researcher.upload(unsupported)).rejects.toMatchObject({ status: 415 });
  await viewer.logout();
  await expect(viewer.me()).rejects.toMatchObject({ status: 401 });
});

it('loads protected scans and immutable OCR versions, appends corrections, handles conflicts and freezes all page inputs for extraction', async () => {
  const researcher = makeClient();
  const viewer = makeClient();
  await researcher.login('web-test-researcher', password);
  await viewer.login('web-test-viewer', password);
  const bytes = Buffer.from(
    'iVBORw0KGgoAAAANSUhEUgAAAAgAAAAICAIAAABLbSncAAAAFElEQVR4nGNUco5kwAaYsIoOWgkAmcUAzrD4498AAAAASUVORK5CYII=',
    'base64',
  );
  const first = new FormData();
  first.set('file', new File([bytes], 'original.png', { type: 'image/png' }));
  first.set('kind', 'metric_book');
  first.set('title', 'OCR acceptance, synthetic');
  const doc = (await researcher.upload(first)) as Document;
  const second = new FormData();
  second.set('file', new File([bytes], 'second.png', { type: 'image/png' }));
  second.set('page_number', '2');
  await researcher.upload(second, doc.id);
  const full = await viewer.document(doc.id);
  const seed = await runPython(
    python,
    [resolve(root, 'tests/backend/fixture.py'), directory, '--seed-ocr', doc.id],
    180000,
  );
  expect(seed.status, seed.stderr).toBe(0);
  const before = await viewer.allResults(doc.id);
  const original = before.find(
    (version) => version.page_id === full.pages[0].id && version.kind === 'recognition',
  )!;
  const other = before.find(
    (version) => version.page_id === full.pages[1].id && version.kind === 'recognition',
  )!;
  expect((original.payload.data as { text: string }).text).toContain('ѣ, і, ѳ, ѵ');
  expect((await viewer.structured(doc.id)).pages[0].status).toBe('available');
  const scan = await viewer.image(doc.id, full.pages[0].id);
  expect(Buffer.from(await scan.arrayBuffer())).toEqual(bytes);
  const direct = await fetch(origin + full.pages[0].image_url);
  expect(direct.status).toBe(401);
  const text = '  Исправлено: Въ селѣ\nѣ, і, ѳ, ѵ.  ';
  const body = { correction_id: 'web-ocr-correction-1', based_on_sha256: original.sha256, text };
  await expect(viewer.correct(doc.id, original.id, body)).rejects.toMatchObject({ status: 403 });
  await expect(
    researcher.correct(doc.id, original.id, { ...body, based_on_sha256: 'f'.repeat(64) }),
  ).rejects.toMatchObject({ status: 409 });
  const saved = await researcher.correct(doc.id, original.id, body);
  expect(saved.kind).toBe('correction');
  expect(saved.parent_version_id).toBe(original.id);
  expect((saved.payload.data as { text: string }).text).toBe(text);
  expect((await researcher.correct(doc.id, original.id, body)).id).toBe(saved.id);
  await expect(
    researcher.correct(doc.id, original.id, { ...body, text: 'Different' }),
  ).rejects.toMatchObject({ status: 409 });
  expect(await viewer.result(doc.id, original.id)).toEqual(original);
  expect(Buffer.from(await (await viewer.image(doc.id, full.pages[0].id)).arrayBuffer())).toEqual(
    bytes,
  );
  expect((await viewer.structured(doc.id)).pages[0].status).toBe('stale');
  await expect(viewer.reprocess(doc.id, [saved.id, other.id])).rejects.toMatchObject({
    status: 403,
  });
  await expect(researcher.reprocess(doc.id, [saved.id])).rejects.toMatchObject({ status: 409 });
  const queued = await researcher.reprocess(doc.id, [saved.id, other.id]);
  expect(queued.kind).toBe('extraction');
  expect(queued.status).toBe('queued');
  const after = await viewer.allResults(doc.id);
  expect(after.some((version) => version.id === original.id)).toBe(true);
  expect((await viewer.job(queued.id)).pipeline_status).toBe('incomplete_module_c');
});

it.runIf(Boolean(process.env.GENEALOGY_WEB_TEST_POSTGRES_URL))(
  'integrates C-03.6 through the real ApiClient and PostgreSQL, exact sources and invalidated cursor',
  async () => {
    const researcher = makeClient();
    const viewer = makeClient();
    await researcher.login('web-test-researcher', password);
    await viewer.login('web-test-viewer', password);
    const bytes = Buffer.from(
      'iVBORw0KGgoAAAANSUhEUgAAAAgAAAAICAIAAABLbSncAAAAFElEQVR4nGNUco5kwAaYsIoOWgkAmcUAzrD4498AAAAASUVORK5CYII=',
      'base64',
    );
    const first = new FormData();
    first.set('file', new File([bytes], 'scan.png', { type: 'image/png' }));
    first.set('kind', 'metric_book');
    first.set('title', 'C-03.7 API compatibility');
    const doc = (await researcher.upload(first)) as Document;
    const second = new FormData();
    second.set('file', new File([bytes], 'page2.png', { type: 'image/png' }));
    second.set('page_number', '2');
    await researcher.upload(second, doc.id);
    const seeded = await runPython(python, [
      resolve(root, 'tests/backend/fixture.py'),
      directory,
      '--seed-ocr',
      doc.id,
    ]);
    expect(seeded.status, seeded.stderr).toBe(0);
    const body = {
      ...searchRequest({
        ...emptyFilters,
        surname: 'Петров',
        given_name: 'Иван',
        patronymic: 'Петрович',
        mode: 'fuzzy',
        date: '1860',
        precision: 'approximate',
        place: 'Тула',
        document: doc.id,
      }),
      limit: 1,
    };
    await expect(makeClient().archiveSearch(body)).rejects.toMatchObject({ status: 401 });
    const firstPage = await researcher.archiveSearch(body);
    expect((await viewer.archiveSearch(body)).items).toEqual(firstPage.items);
    expect(firstPage.items).toHaveLength(1);
    expect(firstPage.has_more).toBe(true);
    expect(firstPage.items[0].match_review.can_decide_hit).toBe(false);
    const next = await researcher.archiveSearch({ ...body, cursor: firstPage.next_cursor });
    expect(next.items[0].hit_id).not.toBe(firstPage.items[0].hit_id);
    const evidence = firstPage.items[0].evidence;
    const artifact = await researcher.result(doc.id, evidence.input_version_id);
    expect(artifact.page_id).toBe(evidence.page_id);
    expect((await researcher.image(doc.id, evidence.page_id)).size).toBeGreaterThan(0);
    await researcher.correct(doc.id, artifact.id, {
      correction_id: 'archive-search-ocr-only',
      based_on_sha256: artifact.sha256,
      text: 'Неразобранный фрагмент исторического документа без выделенных упоминаний.',
    });
    expect((await researcher.result(doc.id, artifact.id)).id).toBe(artifact.id);
    const textOnly = await researcher.archiveSearch(
      searchRequest({ ...emptyFilters, text: 'Неразобранный', document: doc.id }),
    );
    expect(textOnly.items.length).toBeGreaterThan(0);
    expect(textOnly.items.every((hit) => hit.match_review.state === 'ocr_only')).toBe(true);
    await researcher.upload(first);
    await expect(
      researcher.archiveSearch({ ...body, cursor: firstPage.next_cursor }),
    ).rejects.toMatchObject({ status: 409 });
    expect((await researcher.archiveSearch(body)).items).toHaveLength(1);
  },
);

it('deletes through the real cookie/CSRF API without granting viewer rights or reviving the document', async () => {
  const researcher = makeClient();
  const viewer = makeClient();
  await researcher.login('web-test-researcher', password);
  await viewer.login('web-test-viewer', password);
  const before = await researcher.documents('', 0);
  const invalid = new FormData();
  invalid.set('file', new File(['bad'], 'scan.png', { type: 'image/png' }));
  invalid.set('kind', 'metric_book');
  invalid.set('title', 'Invalid, must not persist');
  await expect(researcher.upload(invalid)).rejects.toMatchObject({ status: 415 });
  expect((await researcher.documents('', 0)).total).toBe(before.total);
  const bytes = Buffer.from(
    'iVBORw0KGgoAAAANSUhEUgAAAAgAAAAICAIAAABLbSncAAAAFElEQVR4nGNUco5kwAaYsIoOWgkAmcUAzrD4498AAAAASUVORK5CYII=',
    'base64',
  );
  const form = new FormData();
  form.set('file', new File([bytes], 'delete.png', { type: 'image/png' }));
  form.set('kind', 'metric_book');
  form.set('title', 'Disposable delete API');
  const doc = (await researcher.upload(form)) as Document;
  await expect(viewer.deleteDocument(doc.id)).rejects.toMatchObject({ status: 403 });
  expect((await researcher.document(doc.id)).id).toBe(doc.id);
  expect(await researcher.deleteDocument(doc.id)).toEqual({
    document_id: doc.id,
    deleted: true,
    cleanup_pending: false,
  });
  await expect(researcher.document(doc.id)).rejects.toMatchObject({ status: 404 });
  expect((await researcher.deleteDocument(doc.id)).deleted).toBe(true);
  expect((await researcher.documents('', 0)).total).toBe(before.total);
});
